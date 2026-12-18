"""Tests de quai.admin : validation des réglages, écriture de config.toml, routes /api/admin."""

import json
import tempfile
import threading
import time as clock
import unittest
from datetime import time
from pathlib import Path

from helpers import PROJECT, make_config, paris

from quai.admin import (
    AdminService,
    SettingsError,
    apply_settings,
    check_written,
    set_toml_value,
    settings_of,
    source_labels,
    write_settings,
)
from quai.config import THEMES, load_config, tomllib
from quai.updater import UpdateError
from quai.demo import DEMO_API_KEY, make_demo_fetch
from quai.ephemeris import EphemerisService
from quai.server import QuaiApp
from quai.stops import StopResolver
from quai.transport import TransportService
from quai.weather import WeatherService

SAMPLE = """\
[general]
port = 8080
show_seconds = true        # secondes en petit

[night_mode]
# Écran assombri pendant cette plage
enabled = true
start = "23:00"   # début
end = "06:30"

# ── Lignes ──
[lines.U]
color = "#B90845"

[[slots]]
name = "Matin"
"""


class ApplySettingsTest(unittest.TestCase):
    def test_values(self):
        values = settings_of(make_config())["values"]
        self.assertEqual(values["night_mode.start"], "23:00")
        self.assertTrue(values["traffic.only_delays"])
        self.assertIs(values["schedule.weekdays_only"], False)
        self.assertIs(values["ephemeris.enabled"], True)
        self.assertEqual(settings_of(make_config())["slots"], ["Matin", "Soir"])

    def test_apply(self):
        config, written = apply_settings(make_config(), {
            "night_mode.start": "9:05", "general.show_seconds": False,
            "traffic.only_delays": False, "preview.slot": "soir",
        })
        self.assertEqual(config.night_mode.start, time(9, 5))
        self.assertFalse(config.general.show_seconds)
        self.assertFalse(config.traffic.only_delays)
        self.assertEqual(config.preview.slot, "Soir")
        self.assertEqual(written["night_mode.start"], "09:05")
        self.assertEqual(written["preview.slot"], "Soir")
        self.assertNotIn("schedule.weekdays_only", written)
        self.assertFalse(config.schedule.weekdays_only)

    def test_apply_weekdays_only(self):
        base = make_config()
        config, written = apply_settings(base, {"schedule.weekdays_only": True})
        self.assertTrue(config.schedule.weekdays_only)
        self.assertEqual(written, {"schedule.weekdays_only": True})
        self.assertTrue(settings_of(config)["values"]["schedule.weekdays_only"])
        # Le reste de la configuration est intact.
        self.assertEqual(config.slots, base.slots)
        self.assertEqual(config.night_mode, base.night_mode)
        config, _ = apply_settings(config, {"schedule.weekdays_only": False})
        self.assertFalse(config.schedule.weekdays_only)

    def test_apply_ephemeris(self):
        base = make_config()
        config, written = apply_settings(base, {"ephemeris.enabled": False})
        self.assertFalse(config.ephemeris.enabled)
        self.assertEqual(written, {"ephemeris.enabled": False})
        self.assertEqual(config.slots, base.slots)
        with self.assertRaises(SettingsError):
            apply_settings(base, {"ephemeris.enabled": "non"})

    def test_theme_list_sent_to_admin(self):
        themes = settings_of(make_config())["themes"]
        self.assertEqual([t["id"] for t in themes], list(THEMES))
        self.assertEqual(themes[5], {"id": "orbite", "name": "Orbite", "description": themes[5]["description"]})
        self.assertTrue(all(t["description"] for t in themes))

    def test_every_theme_has_its_preview_card(self):
        # La liste vient du serveur : un thème ajouté dans config.py doit aussi avoir sa vignette.
        css = (PROJECT / "web" / "css" / "style.css").read_text(encoding="utf-8")
        for theme in THEMES:
            with self.subTest(theme=theme):
                self.assertIn(f"adm-theme__preview--{theme}", css)

    def test_apply_theme(self):
        base = make_config()
        self.assertEqual(settings_of(base)["values"]["general.theme"], "classique")
        config, written = apply_settings(base, {"general.theme": "Ciel"})
        self.assertEqual(config.general.theme, "ciel")
        self.assertEqual(written, {"general.theme": "ciel"})
        # Le reste des réglages généraux est intact.
        self.assertEqual(config.general.show_seconds, base.general.show_seconds)
        self.assertEqual(config.general.port, base.general.port)
        for theme, expected in (("aurore", "aurore"), ("Fenêtre", "fenetre"), ("palettes", "palettes"),
                                ("orbite", "orbite"), ("néon", "neon")):
            self.assertEqual(apply_settings(base, {"general.theme": theme})[1], {"general.theme": expected})
        for bad in ("plage", "", 1, True):
            with self.assertRaises(SettingsError):
                apply_settings(base, {"general.theme": bad})

    def test_rejects(self):
        base = make_config()
        for changes in ({}, {"general.port": 80}, {"night_mode.enabled": "oui"},
                        {"night_mode.start": "25:00"}, {"preview.slot": "Midi"},
                        {"night_mode.start": "06:30", "night_mode.end": "06:30"},
                        {"schedule.weekdays_only": "true"}, {"schedule.weekdays_only": 1},
                        {"schedule.weekend": True}):
            with self.assertRaises(SettingsError, msg=changes):
                apply_settings(base, changes)


EXAMPLE = (PROJECT / "config.example.toml").read_text(encoding="utf-8")


@unittest.skipIf(tomllib is None, "tomllib indisponible (Python < 3.11)")
class CheckWrittenTest(unittest.TestCase):
    def test_valid(self):
        text = set_toml_value(EXAMPLE, "night_mode", "start", "22:00")
        check_written(text, {"night_mode.start": "22:00"})

    def test_invalid_toml(self):
        with self.assertRaises(SettingsError):
            check_written(EXAMPLE + "\n[night_mode]\nstart = \"22:00\"\n", {"night_mode.start": "22:00"})

    def test_value_not_taken_into_account(self):
        with self.assertRaisesRegex(SettingsError, "night_mode.start"):
            check_written(EXAMPLE, {"night_mode.start": "22:00"})


class TomlWriteTest(unittest.TestCase):
    def test_replace_keeps_comments(self):
        text = set_toml_value(SAMPLE, "night_mode", "start", "22:15")
        self.assertIn('start = "22:15"   # début\n', text)
        text = set_toml_value(text, "general", "show_seconds", False)
        self.assertIn("show_seconds = false        # secondes en petit\n", text)
        self.assertEqual(len(text.splitlines()), len(SAMPLE.splitlines()))

    def test_add_key_to_section(self):
        text = set_toml_value(SAMPLE, "general", "hide_cursor", True)
        lines = text.splitlines()
        self.assertEqual(lines[lines.index("show_seconds = true        # secondes en petit") + 1], "hide_cursor = true")

    def test_add_section_before_lines(self):
        text = set_toml_value(SAMPLE, "preview", "slot", "Matin")
        self.assertLess(text.index("[preview]"), text.index("# ── Lignes ──"))
        self.assertIn('[preview]\nslot = "Matin"\n\n# ── Lignes ──', text)

    def test_add_schedule_section_before_lines(self):
        # Ancien config.toml sans section [schedule] : elle est créée avant les lignes.
        text = set_toml_value(SAMPLE, "schedule", "weekdays_only", True)
        self.assertIn('[schedule]\nweekdays_only = true\n\n# ── Lignes ──', text)

    @unittest.skipIf(tomllib is None, "tomllib indisponible (Python < 3.11)")
    def test_weekdays_only_written_to_old_file(self):
        old = EXAMPLE[:EXAMPLE.index("[schedule]")] + EXAMPLE[EXAMPLE.index("# ── Lignes"):]
        self.assertNotIn("[schedule]", old)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(old, encoding="utf-8")
            write_settings(path, {"schedule.weekdays_only": True})
            config = load_config(path)
            self.assertTrue(config.schedule.weekdays_only)
            self.assertEqual(len(config.slots), 2)
            write_settings(path, {"schedule.weekdays_only": False})
            self.assertFalse(load_config(path).schedule.weekdays_only)
            self.assertEqual(path.read_text(encoding="utf-8").count("[schedule]"), 1)

    def test_add_section_to_empty_file(self):
        self.assertEqual(set_toml_value("", "traffic", "only_delays", False), "[traffic]\nonly_delays = false\n")

    def test_string_escaping(self):
        text = set_toml_value(SAMPLE, "preview", "slot", 'A "B"')
        self.assertIn('slot = "A \\"B\\""', text)

    @unittest.skipIf(tomllib is None, "tomllib indisponible (Python < 3.11)")
    def test_written_file_reads_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text((PROJECT / "config.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
            write_settings(path, {"night_mode.start": "22:00", "night_mode.enabled": False,
                                  "traffic.only_delays": False, "preview.slot": "Soir",
                                  "general.show_seconds": False, "schedule.weekdays_only": True,
                                  "ephemeris.enabled": False, "general.theme": "ciel"})
            config = load_config(path)
            self.assertEqual(config.general.theme, "ciel")
            self.assertEqual(config.night_mode.start, time(22, 0))
            self.assertFalse(config.night_mode.enabled)
            self.assertFalse(config.traffic.only_delays)
            self.assertEqual(config.preview.slot, "Soir")
            self.assertFalse(config.general.show_seconds)
            self.assertTrue(config.schedule.weekdays_only)
            self.assertFalse(config.ephemeris.enabled)
            self.assertEqual(len(config.slots), 2)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["config.toml"])


def build_app(config_path=None, restart=None, close_kiosk=None, updater=None, now=None):
    now = now or paris(2026, 12, 9, 7, 38)
    config = make_config(prim={"api_key": DEMO_API_KEY})
    clock = lambda: now  # noqa: E731
    fetch = make_demo_fetch(clock)
    app = QuaiApp(
        config=config,
        weather=WeatherService(config, fetch, clock),
        transport=TransportService(config, fetch, clock, StopResolver(None, fetch)),
        ephemeris=EphemerisService(config, fetch, clock),
    )
    app.admin = AdminService(config_path, app.reconfigure, restart, close_kiosk, updater)
    return app


def post(app, path, payload, content_type="application/json"):
    status, _, body = app.handle("POST", path, json.dumps(payload).encode(), content_type)
    return status, json.loads(body)


class DescribeChangesTest(unittest.TestCase):
    def test_texts(self):
        from quai.admin import describe_changes
        self.assertEqual(describe_changes({"night_mode.end": "06:45"}), "Mode nuit : fin 06:45")
        self.assertEqual(describe_changes({"general.show_seconds": False}), "Secondes masquées")
        self.assertEqual(describe_changes({"preview.slot": ""}), "Bouton « Voir » : prochaine plage")
        self.assertEqual(describe_changes({"schedule.weekdays_only": True}), "Trains en semaine seulement")
        self.assertEqual(describe_changes({"general.theme": "ciel"}), "Thème : Ciel")
        self.assertEqual(describe_changes({"general.theme": "classique"}), "Thème : Classique")
        self.assertEqual(describe_changes({"general.theme": "fenetre"}), "Thème : Fenêtre")
        self.assertEqual(describe_changes({"general.theme": "neon"}), "Thème : Néon")
        self.assertEqual(describe_changes({"ephemeris.enabled": True, "traffic.only_delays": False}),
                         "2 réglages modifiés")


class AdminRoutesTest(unittest.TestCase):
    def test_get(self):
        app = build_app()
        app.transport.snapshot()
        status, _, body = app.handle("GET", "/api/admin")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(data["settings"]["values"]["night_mode.end"], "06:30")
        self.assertIn("departures:43147", data["health"]["sources"])
        self.assertEqual(data["labels"]["departures:43147"], "Départs La Verrière")
        self.assertFalse(data["system"]["can_restart"])
        self.assertFalse(data["system"]["can_close_kiosk"])
        self.assertFalse(data["system"]["can_update"])
        self.assertNotIn("api_key", body.decode())

    def test_update_applies_everywhere_in_memory(self):
        app = build_app()
        status, data = post(app, "/api/admin/settings", {"changes": {"general.show_seconds": False,
                                                                     "preview.slot": "Soir"}})
        self.assertEqual(status, 200)
        self.assertFalse(data["saved"])
        self.assertFalse(app.config.general.show_seconds)
        _, _, body = app.handle("GET", "/api/config")
        self.assertEqual(json.loads(body)["preview_slot"], "Soir")
        self.assertIs(app.transport._config, app.config)

    def test_update_theme(self):
        app = build_app()
        _, _, body = app.handle("GET", "/api/config")
        self.assertEqual(json.loads(body)["theme"], "classique")
        status, data = post(app, "/api/admin/settings", {"changes": {"general.theme": "ciel"}})
        self.assertEqual(status, 200)
        self.assertEqual(data["values"]["general.theme"], "ciel")
        _, _, body = app.handle("GET", "/api/config")
        self.assertEqual(json.loads(body)["theme"], "ciel")
        status, data = post(app, "/api/admin/settings", {"changes": {"general.theme": "plage"}})
        self.assertEqual(status, 400)
        self.assertEqual(app.config.general.theme, "ciel")
        status, data = post(app, "/api/admin/settings", {"changes": {"general.theme": "neon"}})
        self.assertEqual(status, 200)
        _, _, body = app.handle("GET", "/api/config")
        self.assertEqual(json.loads(body)["theme"], "neon")

    def test_update_weekdays_only_switches_display(self):
        # Samedi matin : trains affichés, puis heure seule une fois l'option cochée.
        app = build_app(now=paris(2026, 12, 12, 7, 38))
        _, _, body = app.handle("GET", "/api/transport")
        self.assertTrue(json.loads(body)["active"])
        status, data = post(app, "/api/admin/settings", {"changes": {"schedule.weekdays_only": True}})
        self.assertEqual(status, 200)
        self.assertTrue(data["values"]["schedule.weekdays_only"])
        _, _, body = app.handle("GET", "/api/transport")
        transport = json.loads(body)
        self.assertFalse(transport["active"])
        self.assertEqual(transport["next_slot"]["name"], "Matin")
        _, _, body = app.handle("GET", "/api/transport?slot=Matin")
        self.assertTrue(json.loads(body)["slot"]["preview"])
        _, _, body = app.handle("GET", "/api/admin")
        self.assertTrue(json.loads(body)["settings"]["values"]["schedule.weekdays_only"])

    def test_update_ephemeris_applies_immediately(self):
        app = build_app()
        _, _, body = app.handle("GET", "/api/ephemeris")
        self.assertEqual(len(json.loads(body)["events"]), 5)
        status, data = post(app, "/api/admin/settings", {"changes": {"ephemeris.enabled": False}})
        self.assertEqual(status, 200)
        self.assertFalse(data["values"]["ephemeris.enabled"])
        _, _, body = app.handle("GET", "/api/ephemeris")
        self.assertEqual(json.loads(body), {"enabled": False, "date": None, "events": [], "error": None})
        _, _, body = app.handle("GET", "/api/admin")
        admin = json.loads(body)
        self.assertNotIn("ephemeris", admin["health"]["sources"])
        self.assertEqual(admin["labels"]["ephemeris"], "Éphéméride (Wikipédia)")

    def test_update_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(EXAMPLE, encoding="utf-8")
            app = build_app(path)
            status, data = post(app, "/api/admin/settings", {"changes": {"night_mode.enabled": False}})
            self.assertEqual(status, 200)
            self.assertTrue(data["saved"])
            self.assertIn("enabled = false\n", path.read_text(encoding="utf-8"))

    @unittest.skipIf(tomllib is None, "tomllib indisponible (Python < 3.11)")
    def test_unsupported_file_left_untouched(self):
        # Table en ligne : la modification ciblée ajouterait une 2e section [night_mode],
        # le fichier deviendrait invalide et le service ne redémarrerait plus.
        text = EXAMPLE.replace('[night_mode]\n', '').replace(
            'enabled = true\nstart = "23:00"\nend = "06:30"\n',
            'night_mode = { enabled = true, start = "23:00", end = "06:30" }\n')
        self.assertIn("night_mode = {", text)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(text, encoding="utf-8")
            app = build_app(path)
            status, data = post(app, "/api/admin/settings", {"changes": {"night_mode.enabled": False}})
            self.assertEqual(status, 400)
            self.assertIn("à la main", data["error"])
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            self.assertTrue(app.config.night_mode.enabled, "rien n'est appliqué en mémoire non plus")
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["config.toml"])

    def test_concurrent_updates_are_not_lost(self):
        # Sans verrou, chaque requête partait de la même configuration et la dernière
        # effaçait les modifications des autres.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(EXAMPLE, encoding="utf-8")
            app = build_app(path)
            reconfigure = app.admin.on_change

            def slow_change(config):
                clock.sleep(0.02)
                reconfigure(config)

            app.admin.on_change = slow_change
            changes = [{"night_mode.enabled": False}, {"general.show_seconds": False},
                       {"traffic.only_delays": False}, {"preview.slot": "Soir"},
                       {"night_mode.start": "22:00"}]
            threads = [threading.Thread(target=post, args=(app, "/api/admin/settings", {"changes": c}))
                       for c in changes]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            c = app.config
            self.assertEqual((c.night_mode.enabled, c.general.show_seconds, c.traffic.only_delays,
                              c.preview.slot, c.night_mode.start),
                             (False, False, False, "Soir", time(22, 0)))
            written = path.read_text(encoding="utf-8")
            for line in ("enabled = false", "show_seconds = false", "only_delays = false",
                         'slot = "Soir"', 'start = "22:00"'):
                self.assertIn(line, written)

    def test_invalid_update(self):
        app = build_app()
        status, data = post(app, "/api/admin/settings", {"changes": {"night_mode.start": "nope"}})
        self.assertEqual(status, 400)
        self.assertIn("Heure invalide", data["error"])
        self.assertEqual(app.config.night_mode.start, time(23, 0))

    def test_json_required(self):
        app = build_app()
        status, _ = post(app, "/api/admin/settings", {"changes": {"general.show_seconds": False}}, "text/plain")
        self.assertEqual(status, 415)
        self.assertTrue(app.config.general.show_seconds)

    def test_restart(self):
        calls = []
        app = build_app(restart=lambda: calls.append(1))
        self.assertEqual(post(app, "/api/admin/restart", {}), (200, {"ok": True}))
        self.assertEqual(calls, [1])
        self.assertEqual(post(build_app(), "/api/admin/restart", {})[0], 400)

    def test_update_routes(self):
        class FakeUpdater:
            def __init__(self):
                self.fail_install = False

            def current(self):
                return "abc1234"

            def deploy_pending(self):
                return True

            def last_rollback(self):
                return {"from": "bad0000", "to": "abc1234", "at": "2026-12-14T08:00:00+00:00"}

            def check(self):
                return {"current": "abc1234", "available": 1, "commits": [], "deploy_changed": False}

            def install(self):
                if self.fail_install:
                    raise UpdateError("Mise à jour annulée : des tests échouent", "FAIL: test_x")
                return {"previous": "abc1234", "current": "def5678", "deploy_changed": False}

        calls = []
        fake = FakeUpdater()
        app = build_app(restart=lambda: calls.append("restart"), updater=fake)
        system = json.loads(app.handle("GET", "/api/admin")[2])["system"]
        self.assertEqual((system["can_update"], system["commit"], system["deploy_pending"]), (True, "abc1234", True))
        self.assertEqual(system["rolled_back"]["from"], "bad0000")
        self.assertEqual(post(app, "/api/admin/update/check", {})[1]["available"], 1)
        self.assertEqual(calls, [])
        self.assertEqual(post(app, "/api/admin/update/install", {}), (200, fake.install()))
        self.assertEqual(calls, ["restart"])
        fake.fail_install = True
        status, data = post(app, "/api/admin/update/install", {})
        self.assertEqual((status, data["details"]), (409, "FAIL: test_x"))
        self.assertEqual(calls, ["restart"], "pas de redémarrage après un échec")
        self.assertEqual(post(app, "/api/admin/update/check", {}, "text/plain")[0], 415)
        self.assertEqual(post(build_app(), "/api/admin/update/check", {})[0], 400)

    def test_close_kiosk(self):
        calls = []
        app = build_app(close_kiosk=lambda: calls.append(1))
        _, _, body = app.handle("GET", "/api/admin")
        self.assertTrue(json.loads(body)["system"]["can_close_kiosk"])
        self.assertEqual(post(app, "/api/admin/close-kiosk", {}), (200, {"ok": True}))
        self.assertEqual(calls, [1])
        self.assertEqual(post(app, "/api/admin/close-kiosk", {}, "text/plain")[0], 415)
        self.assertEqual(calls, [1])
        self.assertEqual(post(build_app(), "/api/admin/close-kiosk", {})[0], 400)

    def test_admin_page_and_unknown_route(self):
        app = build_app()
        status, headers, body = app.handle("GET", "/admin")
        self.assertEqual(status, 200)
        self.assertIn(b"js-admin", body)
        self.assertEqual(app.handle("GET", "/api/admin/nope")[0], 404)

    def test_labels(self):
        labels = source_labels(make_config())
        self.assertEqual(labels["traffic:C01736"], "Info trafic Ligne N")
        self.assertEqual(labels["weather"], "Météo")


if __name__ == "__main__":
    unittest.main()
