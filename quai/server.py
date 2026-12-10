"""Serveur HTTP : routes JSON de l'API interne et fichiers statiques de l'interface.

Le serveur ne contient aucune logique métier : il route les requêtes vers les
services et sérialise leurs réponses en JSON.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import time
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .config import Config
from .transport import TransportService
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


@dataclass
class QuaiApp:
    """Regroupe la configuration et les services ; produit les réponses HTTP."""

    config: Config
    weather: WeatherService
    transport: TransportService
    web_root: Path = WEB_ROOT
    demo: bool = False
    started_at: float = field(default_factory=time.time)

    @property
    def instance_id(self) -> str:
        """Change à chaque démarrage : l'interface se recharge après une mise à jour."""
        return f"{__version__}-{int(self.started_at)}"

    # ───────────── Routes ─────────────

    def handle(self, method: str, raw_path: str) -> Response:
        """Point d'entrée unique, indépendant de ``http.server`` (facile à tester)."""
        parts = urlsplit(raw_path)
        path = parts.path
        if path.startswith("/api/"):
            # ``?slot=Soir`` : aperçu d'une plage hors de ses horaires.
            preview = (parse_qs(parts.query).get("slot") or [None])[0]
            routes: Dict[Tuple[str, str], Callable[[], Any]] = {
                ("GET", "/api/config"): self.api_config,
                ("GET", "/api/weather"): self.weather.snapshot,
                ("GET", "/api/transport"): lambda: self.transport.snapshot(preview),
                ("GET", "/api/health"): self.api_health,
                ("POST", "/api/refresh"): self.api_refresh,
            }
            handler = routes.get((method, path))
            if handler is None:
                return _json({"error": "route inconnue"}, HTTPStatus.NOT_FOUND)
            try:
                return _json(handler())
            except Exception:  # noqa: BLE001 - une route ne doit jamais faire tomber le serveur
                log.exception("Erreur sur %s %s", method, path)
                return _json({"error": "erreur interne"}, HTTPStatus.INTERNAL_SERVER_ERROR)
        if method not in ("GET", "HEAD"):
            return _json({"error": "méthode non autorisée"}, HTTPStatus.METHOD_NOT_ALLOWED)
        return self.static(path)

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

    def api_health(self) -> Dict[str, Any]:
        """État du serveur et de chaque source, pour le diagnostic."""
        sources = {"weather": self.weather.health()}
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
        """Force le rechargement de toutes les sources (toucher « À jour »)."""
        self.weather.refresh()
        self.transport.refresh()
        return {"ok": True}

    def static(self, path: str) -> Response:
        """Sert un fichier de ``web/`` ; toute sortie du dossier renvoie 404."""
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
        headers = {"Content-Type": content_type, "Cache-Control": "no-cache"}
        return HTTPStatus.OK, headers, target.read_bytes()


def _json(data: Any, status: int = HTTPStatus.OK) -> Response:
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}, body


def _not_found() -> Response:
    return HTTPStatus.NOT_FOUND, {"Content-Type": "text/plain; charset=utf-8"}, "Introuvable".encode("utf-8")


def make_handler(app: QuaiApp) -> type:
    """Crée la classe de gestion des requêtes liée à ``app``."""

    class Handler(BaseHTTPRequestHandler):
        server_version = f"quai/{__version__}"
        protocol_version = "HTTP/1.1"

        def _respond(self, method: str) -> None:
            status, headers, body = app.handle(method, self.path)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - nom imposé par http.server
            self._respond("GET")

        def do_HEAD(self) -> None:  # noqa: N802
            self._respond("HEAD")

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(min(length, 65536))
            self._respond("POST")

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - %s", self.address_string(), fmt % args)

    return Handler


def create_server(app: QuaiApp, host: str, port: int) -> ThreadingHTTPServer:
    """Crée (sans le démarrer) le serveur HTTP multi-thread."""
    server = ThreadingHTTPServer((host, port), make_handler(app))
    server.daemon_threads = True
    return server
