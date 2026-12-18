"""Serveur HTTP : routes JSON de l'API interne et fichiers statiques de l'interface.

Le serveur ne contient aucune logique métier : il route les requêtes vers les
services et sérialise leurs réponses en JSON.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import mimetypes
import platform
import re
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .admin import AdminService, SettingsError, describe_changes, settings_of, source_labels
from .config import Config
from .ephemeris import EphemerisService
from .phones import PairingError, Phone, PhoneRegistry, remote_key
from .prefetch import Prefetcher
from .remote import RemoteError, RemoteHub, events_after
from .transport import TransportService
from .updater import UpdateError
from .weather import WeatherService

log = logging.getLogger(__name__)

WEB_ROOT = Path(__file__).resolve().parent.parent / "web"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

Response = Tuple[int, Dict[str, str], bytes]

#: Taille maximale du corps d'une requête POST (les réglages tiennent en quelques centaines d'octets).
MAX_BODY = 65536
#: Une connexion silencieuse (keep-alive inutilisé, corps de requête qui n'arrive pas) est
#: fermée au bout de ce délai : elle ne bloque pas un thread indéfiniment. Plus long que
#: l'attente de la télécommande (``remote.WAIT_S``), qui ne doit pas être coupée.
REQUEST_TIMEOUT_S = 60.0
#: « À jour » touché plusieurs fois, ou un appareil qui insiste : un seul rechargement des
#: sources par intervalle (protège le quota PRIM).
REFRESH_MIN_INTERVAL_S = 10.0
#: En-têtes ajoutés par un proxy (nginx, Caddy…) : la requête vient alors d'un autre appareil,
#: même si elle arrive par 127.0.0.1.
FORWARD_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Real-IP")


#: Qui fait la requête : l'écran du Pi lui-même, un téléphone associé (clé complète), un
#: téléphone associé avec sa clé limitée (celle de l'adresse de sa page, voir quai.phones),
#: ou un autre appareil. Du plus au moins de droits.
ROLE_SCREEN, ROLE_PHONE, ROLE_LIMITED, ROLE_VIEWER = "screen", "phone", "limited", "viewer"
_ROLE_RANK = {ROLE_VIEWER: 0, ROLE_LIMITED: 1, ROLE_PHONE: 2, ROLE_SCREEN: 3}

#: Actions de l'admin, toutes en ``POST`` avec un corps JSON : chemin → (méthode de
#: :class:`QuaiApp`, rôle minimal). ``ROLE_LIMITED`` : tout téléphone associé, même avec sa
#: clé limitée ; ``ROLE_PHONE`` : un téléphone avec sa clé complète, ou l'écran ;
#: ``ROLE_SCREEN`` : l'écran du Pi seulement. Un autre appareil (``ROLE_VIEWER``) ne fait
#: que consulter ``GET /api/admin``. Toute la politique d'accès de l'admin tient ici.
ADMIN_ACTIONS: Dict[str, Tuple[str, str]] = {
    "/api/admin/settings": ("_admin_settings", ROLE_LIMITED),
    "/api/admin/remote": ("_admin_remote", ROLE_LIMITED),
    "/api/admin/restart": ("_admin_restart", ROLE_PHONE),
    "/api/admin/update/check": ("_admin_update_check", ROLE_PHONE),
    "/api/admin/update/install": ("_admin_update_install", ROLE_PHONE),
    "/api/admin/close-kiosk": ("_admin_close_kiosk", ROLE_SCREEN),
    "/api/admin/pair/start": ("_admin_pair_start", ROLE_SCREEN),
    "/api/admin/pair/cancel": ("_admin_pair_cancel", ROLE_SCREEN),
    "/api/admin/phones/revoke": ("_admin_revoke", ROLE_SCREEN),
}
#: Routes ``POST`` de l'admin, et celles réservées à l'écran du Pi (déduites de :data:`ADMIN_ACTIONS`).
ADMIN_POSTS = tuple(ADMIN_ACTIONS)
SCREEN_ONLY = tuple(path for path, (_, minimum) in ADMIN_ACTIONS.items() if minimum == ROLE_SCREEN)

#: Autres routes de l'API : (méthode, chemin) → méthode de :class:`QuaiApp`, qui reçoit la
#: :class:`Request` et renvoie la réponse. ``HEAD`` suit la route ``GET``.
API_ROUTES: Dict[Tuple[str, str], str] = {
    ("GET", "/api/config"): "_route_config",
    ("GET", "/api/weather"): "_route_weather",
    ("GET", "/api/ephemeris"): "_route_ephemeris",
    ("GET", "/api/transport"): "_route_transport",
    ("GET", "/api/health"): "_route_health",
    ("POST", "/api/refresh"): "_route_refresh",
    ("GET", "/api/screen/events"): "_route_screen_events",
    ("POST", "/api/phone/pair"): "_route_pair_phone",
}

#: Routes de données : tant qu'elles sont demandées, le préchargement continue (quai.prefetch).
DATA_ROUTES = ("/api/weather", "/api/transport", "/api/ephemeris")

MSG_LOCAL_ONLY = "Modification possible seulement depuis l'écran du Pi ou un téléphone associé"
MSG_SCREEN_ONLY = "Possible seulement depuis l'écran du Pi"
MSG_FULL_KEY = ("Cette adresse ne permet que la télécommande et les réglages : ouvrez la page dans le "
                "navigateur où le téléphone a été associé, ou utilisez l'écran du Pi")
#: En-tête qui porte la clé d'un téléphone associé.
PHONE_HEADER = "X-Quai-Phone"


def host_name(host_header: str) -> str:
    """Nom d'hôte d'un en-tête ``Host``, sans le port ni les crochets IPv6, en minuscules."""
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.rstrip(".")


def is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def is_loopback(client: str) -> bool:
    """Vrai si l'adresse du client est celle de la machine elle-même (127.0.0.1, ::1…)."""
    try:
        address = ipaddress.ip_address(client)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


def host_allowed(host_header: str, extra: Tuple[str, ...] = (), hostname: Optional[str] = None) -> bool:
    """Vrai si l'en-tête ``Host`` désigne bien ce serveur.

    Acceptés : ``localhost``, toute adresse IP, le nom de la machine (avec ou sans
    ``.local``) et les noms de ``general.allowed_hosts``. Un nom inconnu signale une
    page d'un autre site qui a fait pointer son domaine vers le Pi (« DNS rebinding »).
    Absent (HTTP/1.0) : accepté, les navigateurs l'envoient toujours.
    """
    name = host_name(host_header)
    if not name or is_ip(name):
        return True
    machine = (hostname if hostname is not None else socket.gethostname()).lower().removesuffix(".local")
    known = {"localhost", machine, f"{machine}.local", *extra}
    return name in known or name.endswith(".localhost")


@dataclass(frozen=True)
class Request:
    """Une requête déjà découpée, transmise aux routes."""

    method: str
    path: str
    query: str
    body: bytes
    content_type: str
    #: Vrai si elle vient de l'écran du Pi lui-même (adresse locale, sans proxy).
    local: bool

    def param(self, name: str) -> str:
        """Première valeur d'un paramètre de l'adresse (``?slot=Soir``), vide s'il est absent."""
        return (parse_qs(self.query).get(name) or [""])[0]


def _json_object(body: bytes) -> Dict[str, Any]:
    """Corps JSON d'une requête : un objet (vide si le corps l'est).

    :raises ValueError: pas du JSON, ou pas un objet. :raises UnicodeDecodeError: pas de l'UTF-8.
    """
    data = json.loads(body.decode("utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError("objet JSON attendu")
    return data


@dataclass
class QuaiApp:
    """Regroupe la configuration et les services ; produit les réponses HTTP."""

    config: Config
    weather: WeatherService
    transport: TransportService
    web_root: Path = WEB_ROOT
    demo: bool = False
    admin: Optional[AdminService] = None
    ephemeris: Optional[EphemerisService] = None
    phones: PhoneRegistry = field(default_factory=lambda: PhoneRegistry(None))
    remote: RemoteHub = field(default_factory=RemoteHub)
    #: Préchargement des sources ; prévenu de chaque requête de données (voir quai.prefetch).
    prefetcher: Optional[Prefetcher] = None
    started_at: float = field(default_factory=time.time)
    #: Horloge du délai entre deux rechargements forcés (remplaçable dans les tests).
    refresh_clock: Callable[[], float] = time.monotonic
    _last_refresh: Optional[float] = field(default=None, init=False, repr=False)

    @property
    def instance_id(self) -> str:
        """Change à chaque démarrage : l'interface se recharge après une mise à jour."""
        return f"{__version__}-{int(self.started_at)}"

    # ───────────── Routes ─────────────

    def reconfigure(self, config: Config) -> None:
        """Applique une configuration modifiée depuis l'admin, sans redémarrer."""
        self.config = config
        self.transport.reconfigure(config)
        self.weather.reconfigure(config)
        if self.ephemeris is not None:
            self.ephemeris.reconfigure(config)

    def handle(self, method: str, raw_path: str, body: bytes = b"", content_type: str = "",
               host: str = "localhost", client: str = "127.0.0.1", phone_token: str = "",
               forwarded: bool = False, if_none_match: str = "") -> Response:
        """Point d'entrée unique, indépendant de ``http.server`` (facile à tester).

        :param host: en-tête ``Host`` de la requête.
        :param client: adresse IP de l'appareil qui fait la requête.
        :param phone_token: clé d'un téléphone associé (en-tête ``X-Quai-Phone``), s'il y en a une.
        :param forwarded: la requête porte un en-tête de proxy (:data:`FORWARD_HEADERS`) : elle
            vient d'un autre appareil, même relayée par la machine elle-même.
        :param if_none_match: en-tête ``If-None-Match`` (fichiers déjà en cache dans le navigateur).
        """
        parts = urlsplit(raw_path)
        path = parts.path
        sensitive = (path.startswith(("/api/admin", "/api/screen", "/api/phone"))
                     or (path.startswith("/api/") and method == "POST"))
        if sensitive and not host_allowed(host, self.config.general.allowed_hosts):
            log.warning("Requête refusée : en-tête Host inconnu « %s » (%s %s)", host, method, path)
            return _json({"error": "hôte inconnu"}, HTTPStatus.FORBIDDEN)
        # L'écran du Pi parle directement au serveur ; un proxy local relaie d'autres appareils.
        request = Request(method, path, parts.query, body, content_type,
                          local=is_loopback(client) and not forwarded)
        if path.startswith("/api/admin"):
            # Une clé de téléphone désigne la page du téléphone, même ouverte sur le Pi
            # (l'écran lui-même n'en envoie jamais) : ses droits sont ceux d'un téléphone.
            phone, full = self.phones.access(phone_token)
            if phone:
                role = ROLE_PHONE if full else ROLE_LIMITED
            else:
                role = ROLE_SCREEN if request.local else ROLE_VIEWER
            return self._admin_route(request, role, phone, remote_key(phone_token) if full else None)
        if path.startswith("/api/"):
            return self._api_route(request)
        if method not in ("GET", "HEAD"):
            return _json({"error": "méthode non autorisée"}, HTTPStatus.METHOD_NOT_ALLOWED)
        if path == "/admin":
            if not request.local:
                # Depuis un téléphone : la page faite pour lui (télécommande, réglages…).
                return _redirect("/telephone", HTTPStatus.FOUND)
            # Même page que le tableau de bord ; l'interface ouvre l'admin d'elle-même.
            return self.static("/index.html", if_none_match)
        if path == "/telephone":
            return self.static("/telephone.html", if_none_match)
        for page in ("/admin", "/telephone"):
            if path.rstrip("/") == page:
                # « /admin/ » : les adresses relatives de la page (css/, api/…) seraient fausses.
                return _redirect(page + (f"?{parts.query}" if parts.query else ""))
        return self.static(path, if_none_match)

    # ───────────── API ─────────────

    def _api_route(self, request: "Request") -> Response:
        """Routes de :data:`API_ROUTES` (tout ``/api/`` sauf l'admin)."""
        if request.method == "POST" and not _is_json(request.content_type):
            # Comme pour l'admin : pas de requête « simple » possible depuis une autre page web.
            return _json({"error": "JSON attendu"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        name = API_ROUTES.get(("GET" if request.method == "HEAD" else request.method, request.path))
        if name is None:
            return _json({"error": "route inconnue"}, HTTPStatus.NOT_FOUND)
        if self.prefetcher is not None and request.path in DATA_ROUTES:
            self.prefetcher.touch()
        try:
            return getattr(self, name)(request)
        except Exception:  # noqa: BLE001 - une route ne doit jamais faire tomber le serveur
            log.exception("Erreur sur %s %s", request.method, request.path)
            return _json({"error": "erreur interne"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _route_config(self, request: "Request") -> Response:
        return _json(self.api_config())

    def _route_weather(self, request: "Request") -> Response:
        return _json(self.weather.snapshot())

    def _route_ephemeris(self, request: "Request") -> Response:
        return _json(self.api_ephemeris())

    def _route_transport(self, request: "Request") -> Response:
        # ``?slot=Soir`` : aperçu d'une plage hors de ses horaires.
        return _json(self.transport.snapshot(request.param("slot") or None))

    def _route_health(self, request: "Request") -> Response:
        return _json(self.api_health())

    def _route_refresh(self, request: "Request") -> Response:
        return _json(self.api_refresh())

    def _route_screen_events(self, request: "Request") -> Response:
        # Seul l'écran du Pi reçoit les commandes ; ailleurs, la page cesse d'écouter.
        if not request.local:
            return _json({"enabled": False, "events": [], "last": 0})
        return _json({"enabled": True, **events_after(self.remote, parse_qs(request.query))})

    # ───────────── Téléphones ─────────────

    def _route_pair_phone(self, request: "Request") -> Response:
        """Le téléphone échange le code du QR code (et son nom) contre une clé d'accès."""
        try:
            data = _json_object(request.body)
            phone, token = self.phones.pair(data.get("code"), data.get("name", ""))
        except PairingError as exc:
            return _json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
        except (ValueError, UnicodeDecodeError):
            return _json({"error": "Requête invalide"}, HTTPStatus.BAD_REQUEST)
        self.remote.publish("paired", by=phone.name, text="Téléphone associé")
        return _json({"token": token, "remote_token": remote_key(token), "name": phone.name})

    def pairing_address(self) -> str:
        """Adresse du Pi vue depuis un téléphone : son nom sur le réseau local (« raspberry.local »).

        En démo, toujours « raspberry » : les captures d'écran ne montrent pas le nom de l'ordinateur.
        """
        machine = "raspberry" if self.demo else socket.gethostname().lower().removesuffix(".local")
        port = self.config.general.port
        return f"http://{machine}.local{'' if port == 80 else f':{port}'}"

    def start_pairing(self) -> Dict[str, Any]:
        """Nouveau code d'association, et l'adresse à mettre dans le QR code."""
        if self.config.general.host in ("127.0.0.1", "localhost", "::1") and not self.demo:
            raise SettingsError('Le Pi n\'est pas joignable depuis le réseau : dans config.toml, '
                                'mettez host = "0.0.0.0" dans [general], puis redémarrez le service.')
        code, _ = self.phones.start_pairing()
        return {**self.phones.pairing_status(), "url": f"{self.pairing_address()}/telephone#code={code}"}

    # ───────────── Admin ─────────────

    def _admin_route(self, request: "Request", role: str, phone: Optional[Phone] = None,
                     remote_token: Optional[str] = None) -> Response:
        """Admin : consultation (``GET /api/admin``) et actions de :data:`ADMIN_ACTIONS`.

        :param remote_token: clé limitée du téléphone, si la requête porte sa clé complète.
        """
        if self.admin is None:
            return _json({"error": "admin indisponible"}, HTTPStatus.NOT_FOUND)
        if (request.method, request.path) == ("GET", "/api/admin"):
            return _json(self.api_admin(role, phone, remote_token))
        action = ADMIN_ACTIONS.get(request.path) if request.method == "POST" else None
        if action is None:
            return _json({"error": "route inconnue"}, HTTPStatus.NOT_FOUND)
        name, minimum = action
        # Depuis un appareil non associé, l'admin se consulte mais ne modifie rien.
        if role == ROLE_VIEWER:
            return _json({"error": MSG_LOCAL_ONLY}, HTTPStatus.FORBIDDEN)
        if _ROLE_RANK[role] < _ROLE_RANK[minimum]:
            message = MSG_SCREEN_ONLY if minimum == ROLE_SCREEN else MSG_FULL_KEY
            return _json({"error": message}, HTTPStatus.FORBIDDEN)
        # Exiger du JSON bloque les envois depuis une autre page web (pas de requête
        # « simple » possible en application/json sans accord du serveur).
        if not _is_json(request.content_type):
            return _json({"error": "JSON attendu"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        by = phone.name if phone else None
        try:
            return _json(getattr(self, name)(_json_object(request.body), by))
        except UpdateError as exc:
            return _json({"error": str(exc), "details": exc.details}, HTTPStatus.CONFLICT)
        except (ValueError, UnicodeDecodeError) as exc:
            message = str(exc) if isinstance(exc, (SettingsError, RemoteError)) else "Requête invalide"
            return _json({"error": message}, HTTPStatus.BAD_REQUEST)
        except Exception:  # noqa: BLE001
            log.exception("Erreur sur %s %s", request.method, request.path)
            return _json({"error": "erreur interne"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    @staticmethod
    def _origin(by: Optional[str]) -> str:
        """Complément des journaux : « (téléphone « … ») » pour une action d'un téléphone."""
        return f" (téléphone « {by} »)" if by else ""

    def _admin_settings(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        assert self.admin is not None
        changes = data.get("changes")
        result = self.admin.update(lambda: self.config, changes or {})
        log.info("Réglages modifiés depuis l'admin%s : %s", self._origin(by), ", ".join(changes or {}))
        # ``client`` : la page qui a fait le changement (elle l'a déjà appliqué, l'écho l'ignore).
        client = data.get("client")
        self.remote.publish("config", by=by, text=describe_changes(result["changed"]),
                            client=client[:40] if isinstance(client, str) else None)
        return result

    def _admin_restart(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        assert self.admin is not None
        log.info("Redémarrage demandé depuis l'admin%s", self._origin(by))
        result = self.admin.restart()
        self.remote.publish("notice", by=by, text="Redémarrage du service")
        return result

    def _admin_update_check(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        assert self.admin is not None
        return self.admin.update_check()

    def _admin_update_install(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        assert self.admin is not None
        log.info("Mise à jour demandée depuis l'admin%s", self._origin(by))
        result = self.admin.update_install()
        self.remote.publish("notice", by=by, text="Mise à jour installée, redémarrage")
        return result

    def _admin_close_kiosk(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        assert self.admin is not None
        log.info("Fermeture de l'affichage demandée depuis l'admin")
        return self.admin.close_kiosk()

    def _admin_remote(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        action = data.get("action")
        if action == "end_slot" and self.transport.end_slot() is None:
            raise RemoteError("Aucune plage de trains en cours")
        if action == "resume_slot" and self.transport.resume_slot() is None:
            raise RemoteError("Aucune plage à reprendre")
        self.remote.command(action, data.get("value"), by)
        return {"ok": True, "screen": self.remote.screen()}

    def _admin_pair_start(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        return self.start_pairing()

    def _admin_pair_cancel(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        self.phones.cancel_pairing()
        return {"ok": True}

    def _admin_revoke(self, data: Dict[str, Any], by: Optional[str]) -> Dict[str, Any]:
        if self.phones.revoke(data.get("id")) is None:
            raise SettingsError("Téléphone inconnu")
        return {"phones": self.phones.list()}

    def api_admin(self, role: str = ROLE_SCREEN, phone: Optional[Phone] = None,
                  remote_token: Optional[str] = None) -> Dict[str, Any]:
        """Réglages, état des sources et informations système pour l'admin.

        :param role: ``screen`` (écran du Pi), ``phone`` (téléphone associé), ``limited``
            (téléphone associé, clé limitée) ou ``viewer`` (autre appareil : lecture seule).
        :param phone: le téléphone associé qui fait la demande, s'il y en a un.
        :param remote_token: sa clé limitée, renvoyée quand il s'est présenté avec sa clé
            complète : la page la met dans son adresse à la place de la clé complète.
        """
        c = self.config
        assert self.admin is not None
        screen = role == ROLE_SCREEN
        # Un appareil non associé voit l'état des sources, pas les détails de l'installation.
        viewer = role == ROLE_VIEWER
        return {
            "screen": self.remote.screen(),
            # La liste des téléphones et le code d'association ne sont montrés que sur le Pi.
            "phones": self.phones.list() if screen else None,
            "pairing": self.phones.pairing_status() if screen else None,
            "settings": settings_of(c),
            "remote_token": remote_token,
            "health": self.api_health(),
            "labels": source_labels(c),
            "system": {
                "hostname": socket.gethostname().removesuffix(".local"),
                "host": c.general.host,
                "port": c.general.port,
                "python": None if viewer else platform.python_version(),
                "timezone": c.general.timezone,
                "config_file": str(self.admin.config_path) if self.admin.config_path and not viewer else None,
                "can_restart": self.admin.on_restart is not None,
                "can_close_kiosk": screen and self.admin.on_close_kiosk is not None,
                "can_update": self.admin.updater is not None,
                "commit": self.admin.updater.current() if self.admin.updater and not viewer else None,
                "deploy_pending": self.admin.updater.deploy_pending() if self.admin.updater else False,
                "rolled_back": self.admin.updater.last_rollback() if self.admin.updater and not viewer else None,
                "read_only": viewer,
                # Clé limitée : ni redémarrage ni mise à jour (la page le signale).
                "limited": role == ROLE_LIMITED,
                "role": role,
                "device": phone.name if phone else None,
                "pairing_address": self.pairing_address(),
            },
        }

    def api_config(self) -> Dict[str, Any]:
        """Réglages utiles à l'interface (jamais la clé API)."""
        c = self.config
        return {
            "version": __version__,
            "instance": self.instance_id,
            "demo": self.demo,
            "location": c.weather.name,
            "timezone": c.general.timezone,
            "show_seconds": c.general.show_seconds,
            "theme": c.general.theme,
            "hide_cursor": c.general.hide_cursor,
            "night_mode": {
                "enabled": c.night_mode.enabled,
                "start": c.night_mode.start.strftime("%H:%M"),
                "end": c.night_mode.end.strftime("%H:%M"),
            },
            "refresh": {"transport_s": c.refresh.transport_s, "weather_s": c.refresh.weather_s},
            "preview_slot": c.preview.slot,
            "slots": [slot.name for slot in c.slots],
        }

    def api_ephemeris(self) -> Dict[str, Any]:
        """Faits marquants du jour (disposition Ambiance)."""
        if self.ephemeris is None:
            return {"enabled": False, "date": None, "events": [], "error": None}
        return self.ephemeris.snapshot()

    def api_health(self) -> Dict[str, Any]:
        """État du serveur et de chaque source, pour le diagnostic."""
        sources = {"weather": self.weather.health()}
        if self.ephemeris is not None and self.config.ephemeris.enabled:
            sources["ephemeris"] = self.ephemeris.health()
        sources.update(self.transport.health())
        return {
            "status": "ok",
            "version": __version__,
            "instance": self.instance_id,
            "demo": self.demo,
            "uptime_s": int(time.time() - self.started_at),
            "now": datetime.now(self.config.tz).isoformat(),
            "prim_key": self.config.prim.has_key,
            "sources": sources,
        }

    def api_refresh(self) -> Dict[str, Any]:
        """Force le rechargement de toutes les sources (toucher « À jour »).

        Au plus une fois toutes les :data:`REFRESH_MIN_INTERVAL_S` secondes : la route est
        ouverte à tout le réseau local, et chaque rechargement coûte des appels PRIM.
        """
        now = self.refresh_clock()
        if self._last_refresh is not None and now - self._last_refresh < REFRESH_MIN_INTERVAL_S:
            log.debug("Rafraîchissement ignoré : le précédent date de moins de %d s", REFRESH_MIN_INTERVAL_S)
            return {"ok": True}
        self._last_refresh = now
        self.weather.refresh()
        self.transport.refresh()
        if self.ephemeris is not None:
            self.ephemeris.refresh()
        return {"ok": True}

    def static(self, path: str, if_none_match: str = "") -> Response:
        """Sert un fichier de ``web/`` ; toute sortie du dossier renvoie 404.

        Chaque fichier porte un ``ETag`` (date de modification et taille) : un navigateur
        qui a déjà la bonne version reçoit « 304 Not Modified », sans le contenu.
        """
        relative = unquote(path).lstrip("/") or "index.html"
        root = self.web_root.resolve()
        try:
            target = (root / relative).resolve()
            target.relative_to(root)
        except (ValueError, OSError):
            return _not_found()
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return _not_found()
        content_type = _CONTENT_TYPES.get(target.suffix.lower()) or (
            mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        stat = target.stat()
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        headers = {"Content-Type": content_type, "Cache-Control": "no-cache", "ETag": etag}
        if etag in [tag.strip() for tag in if_none_match.split(",")]:
            return HTTPStatus.NOT_MODIFIED, headers, b""
        return HTTPStatus.OK, headers, target.read_bytes()


def _json(data: Any, status: int = HTTPStatus.OK) -> Response:
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}, body


def _is_json(content_type: str) -> bool:
    return content_type.lower().startswith("application/json")


def _redirect(location: str, status: int = HTTPStatus.MOVED_PERMANENTLY) -> Response:
    return status, {"Location": location, "Content-Type": "text/plain; charset=utf-8"}, b""


def check_content_length(value: Optional[str]) -> Tuple[int, Optional[HTTPStatus]]:
    """Longueur annoncée du corps d'une requête, et le code d'erreur à renvoyer s'il y en a un.

    Absente : 0. Pas un entier positif : 400. Plus de :data:`MAX_BODY` octets : 413.
    """
    text = (value or "0").strip()
    if not re.fullmatch(r"[0-9]+", text):
        return 0, HTTPStatus.BAD_REQUEST
    length = int(text)
    if length > MAX_BODY:
        return 0, HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    return length, None


def _not_found() -> Response:
    return HTTPStatus.NOT_FOUND, {"Content-Type": "text/plain; charset=utf-8"}, "Introuvable".encode("utf-8")


def make_handler(app: QuaiApp, timeout: float = REQUEST_TIMEOUT_S) -> type:
    """Crée la classe de gestion des requêtes liée à ``app``.

    :param timeout: délai (s) au-delà duquel une connexion silencieuse est fermée.
    """

    class Handler(BaseHTTPRequestHandler):
        server_version = f"quai/{__version__}"
        protocol_version = "HTTP/1.1"

        def _respond(self, method: str, request_body: bytes = b"") -> None:
            content_type = self.headers.get("Content-Type") or ""
            status, headers, body = app.handle(method, self.path, request_body, content_type,
                                               host=self.headers.get("Host") or "",
                                               client=self.client_address[0],
                                               phone_token=self.headers.get(PHONE_HEADER) or "",
                                               forwarded=any(h in self.headers for h in FORWARD_HEADERS),
                                               if_none_match=self.headers.get("If-None-Match") or "")
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            if status != HTTPStatus.NOT_MODIFIED:  # une réponse 304 n'a jamais de corps
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if method != "HEAD" and status != HTTPStatus.NOT_MODIFIED:
                self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - nom imposé par http.server
            self._respond("GET")

        def do_HEAD(self) -> None:  # noqa: N802
            self._respond("HEAD")

        def do_POST(self) -> None:  # noqa: N802
            length, error = check_content_length(self.headers.get("Content-Length"))
            if error is not None:
                # Le corps n'est pas lu : la connexion ne peut pas servir à une autre requête.
                self.close_connection = True
                self.send_error(error)
                return
            try:
                body = self.rfile.read(length) if length else b""
            except OSError:  # délai dépassé (socket.timeout), connexion coupée
                self.close_connection = True
                return
            if len(body) < length:  # le client a fermé avant la fin du corps
                self.close_connection = True
                return
            self._respond("POST", body)

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - %s", self.address_string(), fmt % args)

    Handler.timeout = timeout
    return Handler


def create_server(app: QuaiApp, host: str, port: int, timeout: float = REQUEST_TIMEOUT_S) -> ThreadingHTTPServer:
    """Crée (sans le démarrer) le serveur HTTP multi-thread."""
    server = ThreadingHTTPServer((host, port), make_handler(app, timeout))
    server.daemon_threads = True
    return server
