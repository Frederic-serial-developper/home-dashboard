"""Tests de quai.config : lecture, valeurs par défaut et messages d'erreur."""

import copy
import tempfile
import unittest
from datetime import time
from pathlib import Path

from helpers import BASE_CONFIG, PROJECT, make_config

from quai import config as cfg
from quai.config import ConfigError, load_config, normalize_line_ref, parse_clock, parse_config


def _with(path, value):
    """Copie de la configuration type avec une valeur remplacée (chemin = liste de clés)."""
    data = copy.deepcopy(BASE_CONFIG)
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return data


class ValidConfigTest(unittest.TestCase):
    def test_valid_config(self):
        c = make_config()
        self.assertEqual(c.general.port, 8080)
        self.assertEqual(c.lines["U"].line_ref, "C01741")
        self.assertEqual(len(c.slots), 2)
        matin = c.slots[0]
        self.assertEqual((matin.start, matin.end), (time(6), time(10)))
        self.assertEqual(matin.panels[0].destination_match, ("Defense",))
        self.assertEqual(matin.panels[0].stop_area_id, "43147")
        self.assertTrue(c.prim.has_key)

    def test_defaults(self):
        c = parse_config({}, environ={})
        self.assertEqual(c.general.host, "127.0.0.1")
        self.assertEqual(c.general.timezone, "Europe/Paris")
        self.assertTrue(c.general.show_seconds)
        self.assertEqual(c.night_mode.start, time(23, 0))
        self.assertEqual(c.refresh.transport_s, 30)
        self.assertEqual(c.refresh.weather_s, 600)
        self.assertFalse(c.prim.has_key)
        self.assertEqual(c.slots, ())
        self.assertTrue(c.traffic.only_delays)
        panel = make_config().slots[0].panels[1]
        self.assertEqual(panel.walk_minutes, 0)

    def test_traffic_only_delays(self):
        self.assertFalse(parse_config({"traffic": {"only_delays": False}}, environ={}).traffic.only_delays)
        with self.assertRaises(ConfigError) as ctx:
            parse_config({"traffic": {"only_delay": True}}, environ={})
        self.assertIn("traffic.only_delay", str(ctx.exception))

    def test_preview_slot(self):
        self.assertEqual(make_config().preview.slot, "")
        self.assertEqual(make_config(preview={"slot": "matin"}).preview.slot, "Matin")
        with self.assertRaises(ConfigError) as ctx:
            make_config(preview={"slot": "Midi"})
        self.assertIn("preview.slot", str(ctx.exception))
        self.assertIn("Matin, Soir", str(ctx.exception))

    def test_schedule_weekdays_only(self):
        self.assertFalse(parse_config({}, environ={}).schedule.weekdays_only)
        self.assertFalse(make_config().schedule.weekdays_only)
        self.assertTrue(make_config(schedule={"weekdays_only": True}).schedule.weekdays_only)
        with self.assertRaises(ConfigError) as ctx:
            make_config(schedule={"weekdays_only": "oui"})
        self.assertIn("schedule.weekdays_only", str(ctx.exception))
        with self.assertRaises(ConfigError) as ctx:
            make_config(schedule={"weekend": True})
        self.assertIn("schedule.weekend", str(ctx.exception))

    def test_theme(self):
        self.assertEqual(parse_config({}, environ={}).general.theme, "classique")
        self.assertEqual(make_config(general={"theme": "ciel"}).general.theme, "ciel")
        self.assertEqual(make_config(general={"theme": " Ciel "}).general.theme, "ciel")
        # Les cinq thèmes animés, et les accents acceptés (« néon », « fenêtre »).
        for theme in ("aurore", "fenetre", "palettes", "orbite", "neon"):
            self.assertEqual(make_config(general={"theme": theme}).general.theme, theme)
        self.assertEqual(make_config(general={"theme": "Néon"}).general.theme, "neon")
        self.assertEqual(make_config(general={"theme": "fenêtre"}).general.theme, "fenetre")
        with self.assertRaises(ConfigError) as ctx:
            make_config(general={"theme": "plage"})
        self.assertIn("general.theme", str(ctx.exception))
        self.assertIn("classique, ciel", str(ctx.exception))

    def test_allowed_hosts(self):
        self.assertEqual(make_config().general.allowed_hosts, ())
        c = make_config(general={"allowed_hosts": [" Ecran.Maison ", "quai.lan"]})
        self.assertEqual(c.general.allowed_hosts, ("ecran.maison", "quai.lan"))

    def test_days(self):
        data = _with(["slots", 0, "days"], ["lun", "Mardi", "ven"])
        c = parse_config(data, environ={})
        self.assertEqual(c.slots[0].days, frozenset({0, 1, 4}))
        self.assertTrue(c.slots[0].applies_on(0))
        self.assertFalse(c.slots[0].applies_on(5))

    def test_stop_area_id_full_reference(self):
        data = _with(["slots", 0, "panels", 0, "stop_area_id"], "STIF:StopArea:SP:43147:")
        self.assertEqual(parse_config(data, environ={}).slots[0].panels[0].stop_area_id, "43147")

    def test_line_ref_formats(self):
        self.assertEqual(normalize_line_ref("STIF:Line::C01741:"), "C01741")
        self.assertEqual(normalize_line_ref("line:IDFM:C01736"), "C01736")
        self.assertIsNone(normalize_line_ref("U"))

    def test_parse_clock(self):
        self.assertEqual(parse_clock("6:05"), time(6, 5))
        self.assertIsNone(parse_clock("24:00"))
        self.assertIsNone(parse_clock("6h"))


class InvalidConfigTest(unittest.TestCase):
    def assertConfigError(self, data, *fragments):
        with self.assertRaises(ConfigError) as ctx:
            parse_config(data, environ={})
        for fragment in fragments:
            self.assertIn(fragment, str(ctx.exception))

    def test_invalid_time(self):
        self.assertConfigError(_with(["slots", 0, "start"], "6h"), "slots[0].start", "heure invalide")

    def test_unknown_line_in_slot(self):
        self.assertConfigError(_with(["slots", 1, "panels", 0, "line"], "P"),
                               "slots[1].panels[0].line", "ligne inconnue", "U, N")

    def test_invalid_color(self):
        self.assertConfigError(_with(["lines", "U", "color"], "rouge"), "lines.U.color", "couleur invalide")

    def test_invalid_line_ref(self):
        self.assertConfigError(_with(["lines", "N", "line_ref"], "ligne N"), "lines.N.line_ref")

    def test_unknown_field(self):
        self.assertConfigError(_with(["general", "prot"], 80), "general.prot", "champ inconnu")

    def test_missing_required(self):
        data = copy.deepcopy(BASE_CONFIG)
        del data["slots"][0]["end"]
        self.assertConfigError(data, "slots[0].end", "obligatoire")

    def test_same_start_and_end(self):
        self.assertConfigError(_with(["slots", 0, "end"], "06:00"), "slots[0].end")

    def test_unknown_day(self):
        self.assertConfigError(_with(["slots", 0, "days"], ["lundi", "xyz"]), "jour inconnu")

    def test_duplicate_slot_name(self):
        self.assertConfigError(_with(["slots", 1, "name"], "matin"), "en double")

    def test_bad_types(self):
        self.assertConfigError(_with(["general", "port"], "8080"), "general.port", "entier")
        self.assertConfigError(_with(["general", "port"], 70000), "hors limites")
        self.assertConfigError(_with(["general", "show_seconds"], "oui"), "true ou false")
        self.assertConfigError(_with(["weather", "latitude"], 120), "weather.latitude")
        self.assertConfigError(_with(["general", "timezone"], "Mars/Olympus"), "fuseau")
        self.assertConfigError(_with(["slots", 0, "panels"], []), "au moins une carte")
        self.assertConfigError(_with(["general", "allowed_hosts"], "ecran.maison"), "general.allowed_hosts")
        self.assertConfigError(_with(["general", "allowed_hosts"], [""]), "general.allowed_hosts")
        self.assertConfigError(_with(["slots", 0, "panels", 0, "destination_match"], [""]), "mots-clés")

    def test_refresh_lower_bound_protects_quota(self):
        self.assertConfigError({"refresh": {"transport_s": 5}}, "refresh.transport_s")


class ApiKeyTest(unittest.TestCase):
    def test_env_variable_overrides_file(self):
        c = parse_config(BASE_CONFIG, environ={cfg.ENV_API_KEY: "  from-env  "})
        self.assertEqual(c.prim.api_key, "from-env")

    def test_empty_env_variable_ignored(self):
        c = parse_config(BASE_CONFIG, environ={cfg.ENV_API_KEY: ""})
        self.assertEqual(c.prim.api_key, "test-key-123456")


    def test_ephemeris_enabled(self):
        self.assertTrue(parse_config({}, environ={}).ephemeris.enabled)
        self.assertFalse(make_config(ephemeris={"enabled": False}).ephemeris.enabled)
        with self.assertRaises(ConfigError) as ctx:
            make_config(ephemeris={"enabled": "oui"})
        self.assertIn("ephemeris.enabled", str(ctx.exception))
        with self.assertRaises(ConfigError) as ctx:
            make_config(ephemeris={"rotate_s": 20})
        self.assertIn("ephemeris.rotate_s", str(ctx.exception))


class FileTest(unittest.TestCase):
    def test_missing_file(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config(Path("/nonexistent/config.toml"))
        self.assertIn("config.example.toml", str(ctx.exception))

    @unittest.skipIf(cfg.tomllib is None, "tomllib nécessite Python 3.11")
    def test_example_file_is_valid(self):
        c = load_config(PROJECT / "config.example.toml", environ={})
        self.assertEqual([s.name for s in c.slots], ["Matin", "Soir"])
        self.assertEqual(c.slots[1].panels[1].destination_match, ("Rambouillet", "Verriere"))
        self.assertFalse(c.schedule.weekdays_only)
        self.assertTrue(c.ephemeris.enabled)

    @unittest.skipIf(cfg.tomllib is None, "tomllib nécessite Python 3.11")
    def test_invalid_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text("[general\nport = 1", encoding="utf-8")
            with self.assertRaises(ConfigError) as ctx:
                load_config(path, environ={})
            self.assertIn("TOML", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
