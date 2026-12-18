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
from .phones import PairingError, Phone, PhoneRegistry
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


#: Routes ``POST`` de l'admin (toutes en JSON).
ADMIN_POSTS = ("/api/admin/settings", "/api/admin/restart", "/api/admin/close-kiosk",
               "/api/admin/update/check", "/api/admin/update/install", "/api/admin/remote",
               "/api/admin/pair/start", "/api/admin/pair/cancel", "/api/admin/phones/revoke")
#: Routes réservées à l'écran du Pi, même pour un téléphone associé.
SCREEN_ONLY = ("/api/admin/close-kiosk", "/api/admin/pair/start", "/api/admin/pair/cancel",
               "/api/admin/phones/revoke")

#: Routes de données : tant qu'elles sont demandées, le préchargement continue (quai.prefetch).
DATA_ROUTES = ("/api/weather", "/api/transport", "/api/ephemeris")

#: Qui fait la requête : l'écran du Pi lui-même, un téléphone associé, ou un autre appareil.
ROLE_SCREEN, ROLE_PHONE, ROLE_VIEWER = "screen", "phone", "viewer"

MSG_LOCAL_ONLY = "Modification possible seulement depuis l'écran du Pi ou un téléphone associé"
MSG_SCREEN_ONLY = "Possible seulement depuis l'écran du Pi"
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
        local = is_loopback(client) and not forwarded
        if path.startswith("/api/admin"):
            # Une clé de téléphone désigne la page du téléphone, même ouverte sur le Pi
            # (l'écran lui-même n'en envoie jamais) : ses droits sont ceux d'un téléphone.
            phone = self.phones.authenticate(phone_token)
            role = ROLE_PHONE if phone else ROLE_SCREEN if local else ROLE_VIEWER
            return self._admin_route(method, path, body, content_type, role, phone)
        if path == "/api/screen/events" and method in ("GET", "HEAD"):
            # Seul l'écran du Pi reçoit les commandes ; ailleurs, la page cesse d'écouter.
            if not local:
                return _json({"enabled": False, "events": [], "last": 0})
            return _json({"enabled": True, **events_after(self.remote, parse_qs(parts.query))})
        if path == "/api/phone/pair" and method == "POST":
            return self._pair_phone(body, content_type)
        if path.startswith("/api/"):
            if method == "POST" and not _is_json(content_type):
                # Comme pour l'admin : pas de requête « simple » possible depuis une autre page web.
                return _json({"error": "JSON attendu"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            # ``?slot=Soir`` : aperçu d'une plage hors de ses horaires.
            preview = (parse_qs(parts.query).get("slot") or [None])[0]
            routes: Dict[Tuple[str, str], Callable[[], Any]] = {
                ("GET", "/api/config"): self.api_config,
                ("GET", "/api/weather"): self.weather.snapshot,
                ("GET", "/api/ephemeris"): self.api_ephemeris,
                ("GET", "/api/transport"): lambda: self.transport.snapshot(preview),
                ("GET", "/api/health"): self.api_health,
                ("POST", "/api/refresh"): self.api_refresh,
            }
            handler = routes.get(("GET" if method == "HEAD" else method, path))
            if handler is None:
                return _json({"error": "route inconnue"}, HTTPStatus.NOT_FOUND)
            if self.prefetcher is not None and path in DATA_ROUTES:
                self.prefetcher.touch()
            try:
                return _json(handler())
            except Exception:  # noqa: BLE001 - une route ne doit jamais faire tomber le serveur
                log.exception("Erreur sur %s %s", method, path)
                return _json({"error": "erreur interne"}, HTTPStatus.INTERNAL_SERVER_ERROR)
        if method not in ("GET", "HEAD"):
            return _json({"error": "méthode non autorisée"}, HTTPStatus.METHOD_NOT_ALLOWED)
        if path == "/admin":
            if not local:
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

    # ───────────── Téléphones ─────────────

    def _pair_phone(self, body: bytes, content_type: str) -> Response:
        """Le téléphone échange le code du QR code (et son nom) contre une clé d'accès."""
        if not _is_json(content_type):
            return _json({"error": "JSON attendu"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        try:
            data = json.loads(body.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("objet JSON attendu")
            phone, token = self.phones.pair(data.get("code"), data.get("name", ""))
        except PairingError as exc:
            return _json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
        except (ValueError, UnicodeDecodeError):
            return _json({"error": "Requête invalide"}, HTTPStatus.BAD_REQUEST)
        self.remote.publish("paired", by=phone.name, text="Téléphone associé")
        return _json({"token": token, "name": phone.name})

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

    def _admin_route(self, method: str, path: str, body: bytes, content_type: str, role: str,
                     phone: Optional[Phone] = None) -> Response:
        if self.admin is None:
            return _json({"error": "admin indisponible"}, HTTPStatus.NOT_FOUND)
        if (method, path) == ("GET", "/api/admin"):
            return _json(self.api_admin(role, phone))
        if method != "POST" or path not in ADMIN_POSTS:
            return _json({"error": "route inconnue"}, HTTPStatus.NOT_FOUND)
        # Depuis un appareil non associé, l'admin se consulte mais ne modifie rien.
        if role == ROLE_VIEWER:
            return _json({"error": MSG_LOCAL_ONLY}, HTTPStatus.FORBIDDEN)
        if role != ROLE_SCREEN and path in SCREEN_ONLY:
            return _json({"error": MSG_SCREEN_ONLY}, HTTPStatus.FORBIDDEN)
        # Exiger du JSON bloque les envois depuis une autre page web (pas de requête
        # « simple » possible en application/json sans accord du serveur).
        if not _is_json(content_type):
            return _json({"error": "JSON attendu"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        by = phone.name if phone else None
        origin = f" (téléphone « {by} »)" if by else ""
        try:
            data = json.loads(body.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("objet JSON attendu")
            if path == "/api/admin/restart":
                log.info("Redémarrage demandé depuis l'admin%s", origin)
                result = self.admin.restart()
                self.remote.publish("notice", by=by, text="Redémarrage du service")
                return _json(result)
            if path == "/api/admin/update/check":
                return _json(self.admin.update_check())
            if path == "/api/admin/update/install":
                log.info("Mise à jour demandée depuis l'admin%s", origin)
                result = self.admin.update_install()
                self.remote.publish("notice", by=by, text="Mise à jour installée, redémarrage")
                return _json(result)
            if path == "/api/admin/close-kiosk":
                log.info("Fermeture de l'affichage demandée depuis l'admin")
                return _json(self.admin.close_kiosk())
            if path == "/api/admin/remote":
                action = data.get("action")
                if action == "end_slot" and self.transport.end_slot() is None:
                    raise RemoteError("Aucune plage de trains en cours")
                if action == "resume_slot" and self.transport.resume_slot() is None:
                    raise RemoteError("Aucune plage à reprendre")
                self.remote.command(action, data.get("value"), by)
                return _json({"ok": True, "screen": self.remote.screen()})
            if path == "/api/admin/pair/start":
                return _json(self.start_pairing())
            if path == "/api/admin/pair/cancel":
                self.phones.cancel_pairing()
                return _json({"ok": True})
            if path == "/api/admin/phones/revoke":
                if self.phones.revoke(data.get("id")) is None:
                    raise SettingsError("Téléphone inconnu")
                return _json({"phones": self.phones.list()})
            changes = data.get("changes")
            result = self.admin.update(lambda: self.config, changes or {})
            log.info("Réglages modifiés depuis l'admin%s : %s", origin, ", ".join(changes or {}))
            # ``client`` : la page qui a fait le changement (elle l'a déjà appliqué, l'écho l'ignore).
            client = data.get("client")
            self.remote.publish("config", by=by, text=describe_changes(result["changed"]),
                                client=client[:40] if isinstance(client, str) else None)
            return _json(result)
        except UpdateError as exc:
            return _json({"error": str(exc), "details": exc.details}, HTTPStatus.CONFLICT)
        except (ValueError, UnicodeDecodeError) as exc:
            message = str(exc) if isinstance(exc, (SettingsError, RemoteError)) else "Requête invalide"
            return _json({"error": message}, HTTPStatus.BAD_REQUEST)
        except Exception:  # noqa: BLE001
            log.exception("Erreur sur %s %s", method, path)
            return _json({"error": "erreur interne"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def api_admin(self, role: str = ROLE_SCREEN, phone: Optional[Phone] = None) -> Dict[str, Any]:
        """Réglages, état des sources et informations système pour l'admin.

        :param role: ``screen`` (écran du Pi), ``phone`` (téléphone associé) ou ``viewer``
            (autre appareil : lecture seule).
        :param phone: le téléphone associé qui fait la demande, s'il y en a un.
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
