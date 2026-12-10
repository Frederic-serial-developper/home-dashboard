"""Tests du serveur HTTP en mode démo (vraies requêtes sur un port local)."""

import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime

from helpers import make_config, paris

from quai.demo import DEMO_API_KEY, make_demo_fetch
from quai.server import QuaiApp, create_server
from quai.stops import StopResolver
from quai.transport import TransportService
from quai.weather import WeatherService


def build_app(now, forced=None):
    config = make_config(prim={"api_key": DEMO_API_KEY})
    clock = lambda: now  # noqa: E731
    fetch = make_demo_fetch(clock)
    return QuaiApp(
        config=config,
        weather=WeatherService(config, fetch, clock),
        transport=TransportService(config, fetch, clock, StopResolver(None, fetch), forced),
        demo=True,
    )


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = build_app(paris(2026, 12, 9, 7, 38, 10))
        cls.server = create_server(cls.app, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request(self, path, method="GET"):
        req = urllib.request.Request(self.base + path, method=method, data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def get_json(self, path, method="GET"):
        status, headers, body = self.request(path, method)
        self.assertEqual(status, 200, body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        return json.loads(body)

    def test_config_route_hides_key(self):
        data = self.get_json("/api/config")
        self.assertEqual(data["timezone"], "Europe/Paris")
        self.assertEqual(data["night_mode"], {"enabled": True, "start": "23:00", "end": "06:30"})
        self.assertNotIn("api_key", data)
        self.assertEqual(data["preview_slot"], "")
        self.assertEqual(data["slots"], ["Matin", "Soir"])

    def test_config_route_never_exposes_real_key(self):
        app = build_app(paris(2026, 12, 9, 7, 38))
        app.config = make_config(prim={"api_key": "s3cr3t-cle-prim"})
        _, _, body = app.handle("GET", "/api/config")
        self.assertNotIn(b"s3cr3t", body)

    def test_weather_route(self):
        data = self.get_json("/api/weather")
        self.assertEqual(data["current"]["label"], "Couvert")
        self.assertEqual(len(data["hourly"]), 12)
        self.assertEqual(len(data["daily"]), 6)

    def test_transport_route(self):
        data = self.get_json("/api/transport")
        self.assertTrue(data["active"])
        u, n = data["panels"]
        self.assertTrue(all("Défense" in d["destination"] for d in u["departures"]))
        statuses = {d["status"] for d in n["departures"]}
        self.assertTrue({"delayed", "cancelled"} <= statuses)
        self.assertEqual(n["traffic"]["level"], "info")
        self.assertEqual([m["title"] for m in n["traffic"]["messages"]],
                         ["Retards possibles entre Versailles et Rambouillet"])

    def test_health_and_refresh(self):
        health = self.get_json("/api/health")
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["demo"])
        self.assertEqual(self.get_json("/api/refresh", "POST"), {"ok": True})

    def test_static_files(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn(b"<html", body)
        status, headers, _ = self.request("/js/app.js")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/javascript; charset=utf-8"))
        status, headers, _ = self.request("/fonts/InterVariable.woff2")
        self.assertEqual((status, headers["Content-Type"]), (200, "font/woff2"))

    def test_path_traversal_refused(self):
        for path in ("/../config.example.toml", "/%2e%2e/config.example.toml",
                     "/css/../../quai/__init__.py", "/..%2f..%2fetc/passwd"):
            status, _, _ = self.request(path)
            self.assertEqual(status, 404, path)

    def test_unknown_routes(self):
        self.assertEqual(self.request("/api/nope")[0], 404)
        self.assertEqual(self.request("/absent.html")[0], 404)
        self.assertEqual(self.request("/index.html", "POST")[0], 405)


class AmbianceTest(unittest.TestCase):
    def test_outside_slot(self):
        app = build_app(paris(2026, 12, 9, 14, 32))
        status, _, body = app.handle("GET", "/api/transport")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertFalse(data["active"])
        self.assertEqual(data["next_slot"]["starts_at"], "17:00")

    def test_preview_query(self):
        app = build_app(paris(2026, 12, 9, 14, 32))
        status, _, body = app.handle("GET", "/api/transport?slot=Soir")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(data["active"])
        self.assertTrue(data["slot"]["preview"])
        self.assertEqual(data["slot"]["name"], "Soir")

    def test_route_error_returns_500(self):
        app = build_app(paris(2026, 12, 9, 14, 32))
        app.weather.snapshot = lambda: 1 / 0
        status, _, body = app.handle("GET", "/api/weather")
        self.assertEqual(status, 500)
        self.assertIn("erreur", json.loads(body)["error"])


if __name__ == "__main__":
    unittest.main()
