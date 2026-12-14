"""Tests du serveur HTTP en mode démo (vraies requêtes sur un port local)."""

import json
import socket
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime

from helpers import make_config, paris

from quai.demo import DEMO_API_KEY, make_demo_fetch
from quai.admin import AdminService
from quai.ephemeris import EphemerisService
from quai.server import MAX_BODY, QuaiApp, check_content_length, create_server, host_allowed, host_name, is_loopback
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
        ephemeris=EphemerisService(config, fetch, clock),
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

    def request(self, path, method="GET", headers=None, data=None):
        if method == "POST" and data is None:
            data = b"{}"
            headers = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(self.base + path, method=method, data=data, headers=headers or {})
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

    def test_ephemeris_route(self):
        data = self.get_json("/api/ephemeris")
        self.assertTrue(data["enabled"])
        self.assertEqual(data["date"], "2026-12-09")
        self.assertEqual(data["source"], "Wikipédia")
        first, last = data["events"][0], data["events"][-1]
        self.assertEqual(first["year_label"], "1969")
        self.assertNotIn("(photo)", first["text"])
        self.assertEqual(last["year_label"], "44 av. J.-C.")

    def test_health_and_refresh(self):
        health = self.get_json("/api/health")
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["demo"])
        self.get_json("/api/ephemeris")
        self.assertIsNotNone(self.get_json("/api/health")["sources"]["ephemeris"]["last_success"])
        self.assertEqual(self.get_json("/api/refresh", "POST"), {"ok": True})

    def test_refresh_requires_json(self):
        # Un formulaire d'une autre page web ne peut pas forcer les rafraîchissements (quota PRIM).
        for content_type in ("text/plain", "application/x-www-form-urlencoded"):
            status, _, _ = self.request("/api/refresh", "POST", {"Content-Type": content_type}, b"x")
            self.assertEqual(status, 415, content_type)

    def test_head_on_api(self):
        status, headers, body = self.request("/api/health", "HEAD")
        self.assertEqual((status, body), (200, b""))
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertGreater(int(headers["Content-Length"]), 0)
        self.assertEqual(self.request("/api/refresh", "HEAD")[0], 404)

    def test_admin_trailing_slash_redirects(self):
        app = build_app(paris(2026, 12, 9, 7, 38))
        self.assertEqual(app.handle("GET", "/admin")[0], 200)
        status, headers, _ = app.handle("GET", "/admin/")
        self.assertEqual((status, headers["Location"]), (301, "/admin"))
        status, headers, _ = app.handle("GET", "/admin/?sheet=weather")
        self.assertEqual((status, headers["Location"]), (301, "/admin?sheet=weather"))
        self.assertEqual(app.handle("GET", "/admin/css/style.css")[0], 404)

    def raw(self, request: bytes) -> bytes:
        """Envoie une requête brute ; renvoie tout ce que le serveur répond avant de fermer."""
        with socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5) as sock:
            sock.sendall(request)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    return b"".join(chunks)
                chunks.append(chunk)

    def test_bad_content_length(self):
        # Avant : « -1 » bloquait le thread en attente d'un corps sans fin.
        for value, code in ((b"-1", b"400"), (b"abc", b"400"), (b"\xc2\xb2", b"400"),
                            (str(MAX_BODY + 1).encode(), b"413")):
            reply = self.raw(b"POST /api/refresh HTTP/1.1\r\nHost: localhost\r\n"
                             b"Content-Type: application/json\r\nContent-Length: " + value + b"\r\n\r\n")
            self.assertTrue(reply.startswith(b"HTTP/1.1 " + code), (value, reply[:40]))

    def test_keep_alive_after_post(self):
        body = b'{}'
        post = (b"POST /api/refresh HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                b"Content-Length: 2\r\n\r\n" + body)
        get = b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        reply = self.raw(post + get)
        self.assertEqual(reply.count(b"HTTP/1.1 200"), 2)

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
    def test_ephemeris_without_service(self):
        app = build_app(paris(2026, 12, 9, 14, 32))
        app.ephemeris = None
        status, _, body = app.handle("GET", "/api/ephemeris")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["enabled"])
        self.assertNotIn("ephemeris", app.api_health()["sources"])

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


class ContentLengthTest(unittest.TestCase):
    def test_check_content_length(self):
        self.assertEqual(check_content_length(None), (0, None))
        self.assertEqual(check_content_length(" 12 "), (12, None))
        self.assertEqual(check_content_length(str(MAX_BODY)), (MAX_BODY, None))
        self.assertEqual(check_content_length(str(MAX_BODY + 1))[1], 413)
        for value in ("-1", "abc", "1.5", "²", "1 2"):
            self.assertEqual(check_content_length(value)[1], 400, value)


class HostCheckTest(unittest.TestCase):
    """Protection contre le « DNS rebinding » : l'en-tête Host doit désigner ce serveur."""

    def test_host_name(self):
        self.assertEqual(host_name("Quai.local:8080"), "quai.local")
        self.assertEqual(host_name("[::1]:8080"), "::1")
        self.assertEqual(host_name("::1"), "::1")
        self.assertEqual(host_name("localhost."), "localhost")
        self.assertEqual(host_name(""), "")

    def test_allowed(self):
        for host in ("localhost:8080", "127.0.0.1:8080", "192.168.1.20", "[::1]:8080", "raspberrypi",
                     "RaspberryPi.local:8080", "app.localhost", "", "ecran.maison:8080"):
            self.assertTrue(host_allowed(host, ("ecran.maison",), hostname="raspberrypi"), host)

    def test_refused(self):
        for host in ("evil.example", "evil.example:8080", "raspberrypi.evil.example", "ecran.maison"):
            self.assertFalse(host_allowed(host, (), hostname="raspberrypi.local"), host)

    def test_loopback(self):
        for client in ("127.0.0.1", "127.0.1.1", "::1", "::ffff:127.0.0.1"):
            self.assertTrue(is_loopback(client), client)
        for client in ("192.168.1.30", "::ffff:192.168.1.30", "fe80::1", "", "nimporte"):
            self.assertFalse(is_loopback(client), client)

    def test_sensitive_routes_refuse_unknown_host(self):
        app = build_app(paris(2026, 12, 9, 7, 38))
        app.admin = AdminService(None, app.reconfigure)
        evil = {"host": "evil.example", "client": "127.0.0.1"}
        self.assertEqual(app.handle("GET", "/api/admin", **evil)[0], 403)
        self.assertEqual(app.handle("POST", "/api/admin/settings", b'{"changes": {"general.show_seconds": false}}',
                                    "application/json", **evil)[0], 403)
        self.assertTrue(app.config.general.show_seconds)
        self.assertEqual(app.handle("POST", "/api/refresh", b"{}", "application/json", **evil)[0], 403)

    def test_dashboard_works_under_any_name(self):
        # Pas de régression : l'écran reste consultable sous un nom DNS quelconque.
        app = build_app(paris(2026, 12, 9, 7, 38))
        for path in ("/", "/api/config", "/api/weather", "/api/transport", "/api/health", "/api/ephemeris"):
            self.assertEqual(app.handle("GET", path, host="ecran.maison", client="192.168.1.30")[0], 200, path)

    def test_allowed_hosts_from_config(self):
        app = build_app(paris(2026, 12, 9, 7, 38))
        app.admin = AdminService(None, app.reconfigure)
        app.config = make_config(general={"allowed_hosts": ["Ecran.Maison"]})
        self.assertEqual(app.handle("GET", "/api/admin", host="ecran.maison:8080")[0], 200)

    def test_real_server_checks_host(self):
        app = build_app(paris(2026, 12, 9, 7, 38))
        app.admin = AdminService(None, app.reconfigure)
        server = create_server(app, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}/api/admin"
            with urllib.request.urlopen(base, timeout=5) as resp:
                self.assertFalse(json.loads(resp.read())["system"]["read_only"])
            req = urllib.request.Request(base, headers={"Host": "evil.example"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()


class RemoteAdminTest(unittest.TestCase):
    """Depuis un autre appareil que le Pi, l'admin se consulte mais ne modifie rien."""

    def setUp(self):
        self.calls = []
        self.app = build_app(paris(2026, 12, 9, 7, 38))
        self.app.admin = AdminService(None, self.app.reconfigure, lambda: self.calls.append("restart"),
                                      lambda: self.calls.append("kiosk"))

    def test_read_only_flag(self):
        _, _, body = self.app.handle("GET", "/api/admin", client="192.168.1.30")
        self.assertTrue(json.loads(body)["system"]["read_only"])
        _, _, body = self.app.handle("GET", "/api/admin", client="127.0.0.1")
        self.assertFalse(json.loads(body)["system"]["read_only"])

    def test_writes_refused(self):
        for path in ("/api/admin/settings", "/api/admin/restart", "/api/admin/close-kiosk",
                     "/api/admin/update/check", "/api/admin/update/install"):
            status, _, body = self.app.handle("POST", path, b'{"changes": {"general.show_seconds": false}}',
                                              "application/json", host="192.168.1.20:8080",
                                              client="192.168.1.30")
            self.assertEqual(status, 403, path)
            self.assertIn("écran du Pi", json.loads(body)["error"])
        self.assertTrue(self.app.config.general.show_seconds)
        self.assertEqual(self.calls, [])

    def test_local_writes_accepted(self):
        status, _, _ = self.app.handle("POST", "/api/admin/restart", b"{}", "application/json", client="::1")
        self.assertEqual((status, self.calls), (200, ["restart"]))

    def test_refresh_still_allowed_remotely(self):
        status, _, _ = self.app.handle("POST", "/api/refresh", b"{}", "application/json",
                                       host="192.168.1.20:8080", client="192.168.1.30")
        self.assertEqual(status, 200)


PHONE_IP = "192.168.1.30"
JSON = "application/json"


class PhoneTest(unittest.TestCase):
    """Téléphones associés : association par code, droits, télécommande."""

    def setUp(self):
        self.calls = []
        self.app = build_app(paris(2026, 12, 9, 7, 38))
        self.app.admin = AdminService(None, self.app.reconfigure, lambda: self.calls.append("restart"),
                                      lambda: self.calls.append("kiosk"))

    def call(self, method, path, payload=None, token="", client=PHONE_IP):
        body = json.dumps(payload).encode() if payload is not None else b""
        status, headers, raw = self.app.handle(method, path, body, JSON, host="192.168.1.20:8080",
                                               client=client, phone_token=token)
        return status, json.loads(raw) if raw and headers.get("Content-Type", "").startswith("application/json") else raw

    def pair(self, name="Téléphone de Fred"):
        status, start = self.call("POST", "/api/admin/pair/start", {}, client="127.0.0.1")
        self.assertEqual(status, 200, start)
        code = start["url"].split("#code=")[1]
        status, data = self.call("POST", "/api/phone/pair", {"code": code, "name": name})
        self.assertEqual(status, 200, data)
        return data["token"]

    def test_pairing_url_uses_local_name(self):
        _, start = self.call("POST", "/api/admin/pair/start", {}, client="127.0.0.1")
        self.assertRegex(start["url"], r"^http://raspberry\.local:8080/telephone#code=[\w-]{20,}$")  # démo
        self.assertTrue(start["active"])

    def test_pairing_needs_reachable_server(self):
        self.app.demo = False  # host = 127.0.0.1 par défaut : injoignable depuis un téléphone
        status, data = self.call("POST", "/api/admin/pair/start", {}, client="127.0.0.1")
        self.assertEqual(status, 400)
        self.assertIn('host = "0.0.0.0"', data["error"])

    def test_pair_and_roles(self):
        token = self.pair()
        _, data = self.call("GET", "/api/admin", token=token)
        self.assertEqual((data["system"]["role"], data["system"]["device"]), ("phone", "Téléphone de Fred"))
        self.assertFalse(data["system"]["read_only"])
        self.assertFalse(data["system"]["can_close_kiosk"])
        self.assertIsNone(data["phones"])  # la liste n'est montrée que sur le Pi
        self.assertIsNone(data["pairing"])
        _, data = self.call("GET", "/api/admin", token="clé-inconnue")
        self.assertEqual(data["system"]["role"], "viewer")
        _, data = self.call("GET", "/api/admin", client="127.0.0.1")
        self.assertEqual(data["system"]["role"], "screen")
        self.assertEqual([p["name"] for p in data["phones"]], ["Téléphone de Fred"])
        self.assertEqual(data["pairing"]["paired"], "Téléphone de Fred")
        # La page du téléphone ouverte sur le Pi lui-même garde les droits d'un téléphone.
        _, data = self.call("GET", "/api/admin", token=token, client="127.0.0.1")
        self.assertEqual(data["system"]["role"], "phone")

    def test_pair_errors(self):
        status, data = self.call("POST", "/api/phone/pair", {"code": "faux", "name": "A"})
        self.assertEqual(status, 403)
        self.assertIn("nouveau QR code", data["error"])
        status, _, _ = self.app.handle("POST", "/api/phone/pair", b"{}", "text/plain", client=PHONE_IP)
        self.assertEqual(status, 415)
        self.assertEqual(self.call("POST", "/api/phone/pair", [1])[0], 400)
        status, _, _ = self.app.handle("POST", "/api/phone/pair", b"{}", JSON, host="evil.example", client=PHONE_IP)
        self.assertEqual(status, 403)

    def test_phone_can_change_settings_and_screen_is_told(self):
        token = self.pair()
        after = self.app.remote.last_id
        status, _ = self.call("POST", "/api/admin/settings", {"changes": {"night_mode.start": "23:30"}}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(self.app.config.night_mode.start.strftime("%H:%M"), "23:30")
        (event,) = self.app.remote.wait(after, timeout=0)["events"]
        self.assertEqual((event["type"], event["by"], event["text"]),
                         ("config", "Téléphone de Fred", "Mode nuit : début 23:30"))

    def test_phone_can_change_theme(self):
        token = self.pair()
        after = self.app.remote.last_id
        status, data = self.call("POST", "/api/admin/settings", {"changes": {"general.theme": "ciel"}}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(data["values"]["general.theme"], "ciel")
        self.assertEqual(self.app.config.general.theme, "ciel")
        (event,) = self.app.remote.wait(after, timeout=0)["events"]
        self.assertEqual((event["type"], event["text"]), ("config", "Thème : Ciel"))
        # Un appareil non associé ne peut pas changer le thème.
        status, _ = self.call("POST", "/api/admin/settings", {"changes": {"general.theme": "classique"}})
        self.assertEqual(status, 403)
        self.assertEqual(self.app.config.general.theme, "ciel")

    def test_phone_restart_but_not_screen_only_routes(self):
        token = self.pair()
        self.assertEqual(self.call("POST", "/api/admin/restart", {}, token=token)[0], 200)
        self.assertEqual(self.calls, ["restart"])
        for path in ("/api/admin/close-kiosk", "/api/admin/pair/start", "/api/admin/pair/cancel",
                     "/api/admin/phones/revoke"):
            status, data = self.call("POST", path, {}, token=token)
            self.assertEqual(status, 403, path)
            self.assertIn("écran du Pi", data["error"])
        self.assertEqual(self.calls, ["restart"])

    def test_viewer_cannot_command(self):
        status, _ = self.call("POST", "/api/admin/remote", {"action": "peek"})
        self.assertEqual(status, 403)
        self.assertEqual(self.app.remote.last_id, 0)

    def test_remote_command(self):
        token = self.pair()
        after = self.app.remote.last_id
        status, data = self.call("POST", "/api/admin/remote", {"action": "dim", "value": True}, token=token)
        self.assertEqual(status, 200)
        self.assertIn("connected", data["screen"])
        (event,) = self.app.remote.wait(after, timeout=0)["events"]
        self.assertEqual((event["action"], event["value"], event["by"]), ("dim", True, "Téléphone de Fred"))
        status, data = self.call("POST", "/api/admin/remote", {"action": "formater"}, token=token)
        self.assertEqual((status, data["error"]), (400, "Commande inconnue"))

    def test_end_and_resume_slot(self):
        token = self.pair()
        after = self.app.remote.last_id
        status, _ = self.call("POST", "/api/admin/remote", {"action": "end_slot"}, token=token)
        self.assertEqual(status, 200)
        (event,) = self.app.remote.wait(after, timeout=0)["events"]
        self.assertEqual((event["action"], event["by"]), ("end_slot", "Téléphone de Fred"))
        _, data = self.call("GET", "/api/transport")
        self.assertEqual((data["active"], data["ended"]["name"]), (False, "Matin"))
        status, data = self.call("POST", "/api/admin/remote", {"action": "end_slot"}, token=token)
        self.assertEqual((status, data["error"]), (400, "Aucune plage de trains en cours"))
        # L'écran du Pi lui-même peut reprendre la plage (bouton « Reprendre »).
        status, _ = self.call("POST", "/api/admin/remote", {"action": "resume_slot"}, client="127.0.0.1")
        self.assertEqual(status, 200)
        self.assertTrue(self.call("GET", "/api/transport")[1]["active"])
        status, data = self.call("POST", "/api/admin/remote", {"action": "resume_slot"}, token=token)
        self.assertEqual((status, data["error"]), (400, "Aucune plage à reprendre"))
        # Un appareil non associé ne peut pas terminer la plage.
        self.assertEqual(self.call("POST", "/api/admin/remote", {"action": "end_slot"})[0], 403)

    def test_screen_events_only_on_the_pi(self):
        self.app.remote.command("peek")
        status, data = self.call("GET", "/api/screen/events?after=0&wait=0")
        self.assertEqual((status, data["enabled"], data["events"]), (200, False, []))
        status, data = self.call("GET", "/api/screen/events?after=0&wait=0&layout=ambient&dimmed=1", client="::1")
        self.assertTrue(data["enabled"])
        self.assertEqual(data["events"][0]["action"], "peek")
        self.assertTrue(self.app.remote.screen()["dimmed"])

    def test_revoke(self):
        token = self.pair()
        phone_id = self.app.phones.list()[0]["id"]
        status, data = self.call("POST", "/api/admin/phones/revoke", {"id": phone_id}, client="127.0.0.1")
        self.assertEqual((status, data["phones"]), (200, []))
        self.assertEqual(self.call("POST", "/api/admin/remote", {"action": "peek"}, token=token)[0], 403)
        self.assertEqual(self.call("POST", "/api/admin/phones/revoke", {"id": phone_id}, client="127.0.0.1")[0], 400)

    def test_pages(self):
        status, headers, _ = self.app.handle("GET", "/admin", client=PHONE_IP)
        self.assertEqual((status, headers["Location"]), (302, "/telephone"))
        status, headers, body = self.app.handle("GET", "/telephone", client=PHONE_IP)
        self.assertEqual(status, 200)
        self.assertIn(b"js/phone.js", body)
        status, headers, _ = self.app.handle("GET", "/telephone/", client=PHONE_IP)
        self.assertEqual((status, headers["Location"]), (301, "/telephone"))
        status, _, body = self.app.handle("GET", "/admin", client="127.0.0.1")
        self.assertIn(b"js/app.js", body)


if __name__ == "__main__":
    unittest.main()
