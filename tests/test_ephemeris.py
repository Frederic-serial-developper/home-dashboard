"""Tests de quai.ephemeris sur une vraie réponse Wikipédia (sélection du 13 décembre)."""

import unittest
from datetime import date

from helpers import FakeClock, FakeFetch, load_fixture, make_config, paris

from quai.demo import onthisday
from quai.ephemeris import RETRY_S, TTL_S, EphemerisService, clean_text, ephemeris_url, parse_events, year_label
from quai.http_client import HttpError


class CleanTextTest(unittest.TestCase):
    def test_capital_and_final_period(self):
        self.assertEqual(clean_text("début du concile de Trente."), "Début du concile de Trente.")
        self.assertEqual(clean_text("fédération de l'Australie"), "Fédération de l'Australie.")
        self.assertEqual(clean_text("ouverture du « Grand Paris »"), "Ouverture du « Grand Paris »")

    def test_media_references_removed(self):
        self.assertEqual(clean_text("les Vendéens sont écrasés à la bataille du Mans (tableau) lors de la guerre."),
                         "Les Vendéens sont écrasés à la bataille du Mans lors de la guerre.")
        self.assertEqual(clean_text("Pluton (photo), déclassée."), "Pluton, déclassée.")
        self.assertEqual(clean_text("Charlemagne est couronné par Léon III (miniature)."),
                         "Charlemagne est couronné par Léon III.")
        self.assertEqual(clean_text("Shivaji (Portrait ci-contre) est couronné."), "Shivaji est couronné.")
        # Une vraie parenthèse reste.
        self.assertEqual(clean_text("la ville (alors capitale) est prise."), "La ville (alors capitale) est prise.")

    def test_spaces_and_empty(self):
        self.assertEqual(clean_text("  à   Rome,\njules  "), "À Rome, jules.")
        self.assertEqual(clean_text("   "), "")
        self.assertEqual(clean_text("(photo)"), "")


class ParseTest(unittest.TestCase):
    def test_real_response(self):
        events = parse_events(load_fixture("onthisday_fr_1213.json"))
        self.assertEqual(len(events), 6)
        self.assertEqual([e["year"] for e in events], sorted((e["year"] for e in events), reverse=True))
        self.assertEqual(events[0], {"year": 1963, "year_label": "1963",
                                     "text": "Adoption d'une charte du droit de l'espace par les Nations unies."})
        mans = next(e for e in events if e["year"] == 1793)
        self.assertNotIn("(tableau)", mans["text"])
        self.assertTrue(all(e["text"][0].isupper() for e in events))

    def test_negative_year_and_sorting(self):
        events = parse_events(onthisday())
        self.assertEqual(events[-1]["year_label"], "44 av. J.-C.")
        self.assertEqual(events[0]["year"], 1969)
        self.assertTrue(events[0]["text"].endswith("Apollo 11."))

    def test_bad_items_skipped(self):
        payload = {"selected": [{"year": "1900", "text": "x"}, {"year": 1901}, "texte", {"year": True, "text": "x"},
                                {"year": 1902, "text": "(photo)"}, {"year": 1903, "text": "ok"}]}
        self.assertEqual(parse_events(payload), [{"year": 1903, "year_label": "1903", "text": "Ok."}])
        self.assertEqual(parse_events({"selected": []}), [])

    def test_unexpected_shape(self):
        for payload in (None, {}, {"selected": "x"}, []):
            with self.assertRaises(ValueError, msg=payload):
                parse_events(payload)

    def test_year_label_and_url(self):
        self.assertEqual(year_label(1642), "1642")
        self.assertEqual(year_label(-44), "44 av. J.-C.")
        self.assertEqual(ephemeris_url(date(2026, 3, 5)),
                         "https://fr.wikipedia.org/api/rest_v1/feed/onthisday/selected/03/05")


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.now = paris(2026, 12, 13, 14, 30)
        self.clock = FakeClock()
        self.fetch = FakeFetch({"onthisday": load_fixture("onthisday_fr_1213.json")})
        self.service = EphemerisService(make_config(), self.fetch, lambda: self.now, cache_clock=self.clock)

    def test_snapshot_and_cache(self):
        data = self.service.snapshot()
        self.assertTrue(data["enabled"])
        self.assertEqual(data["date"], "2026-12-13")
        self.assertEqual(len(data["events"]), 6)
        self.assertIsNone(data["error"])
        self.assertIn("/selected/12/13", self.fetch.calls[0][0])
        self.service.snapshot()
        self.clock.advance(TTL_S - 1)
        self.service.snapshot()
        self.assertEqual(self.fetch.count("onthisday"), 1)
        self.clock.advance(2)
        self.service.snapshot()
        self.assertEqual(self.fetch.count("onthisday"), 2)

    def test_new_day_fetches_new_facts(self):
        self.service.snapshot()
        self.now = paris(2026, 12, 14, 0, 0, 5)
        data = self.service.snapshot()
        self.assertEqual(data["date"], "2026-12-14")
        self.assertIn("/selected/12/14", self.fetch.calls[-1][0])
        self.assertEqual(self.fetch.count("onthisday"), 2)

    def test_error_keeps_facts_of_the_day(self):
        self.service.snapshot()
        self.fetch.routes["onthisday"] = HttpError("Connexion impossible")
        self.clock.advance(TTL_S + 1)
        data = self.service.snapshot()
        self.assertEqual(len(data["events"]), 6)
        self.assertIsNone(data["error"])
        self.assertEqual(self.service.health()["last_error"], "Connexion impossible")

    def test_error_without_facts(self):
        self.fetch.routes["onthisday"] = HttpError("HTTP 503", status=503)
        data = self.service.snapshot()
        self.assertEqual(data["events"], [])
        self.assertEqual(data["error"], "Éphéméride indisponible")
        # Nouvel essai seulement après RETRY_S.
        self.service.snapshot()
        self.assertEqual(self.fetch.count("onthisday"), 1)
        self.fetch.routes["onthisday"] = load_fixture("onthisday_fr_1213.json")
        self.clock.advance(RETRY_S)
        self.assertEqual(len(self.service.snapshot()["events"]), 6)

    def test_refresh_forces_reload(self):
        self.service.snapshot()
        self.service.refresh()
        self.service.snapshot()
        self.assertEqual(self.fetch.count("onthisday"), 2)

    def test_disabled_makes_no_call(self):
        service = EphemerisService(make_config(ephemeris={"enabled": False}), self.fetch, lambda: self.now)
        self.assertEqual(service.snapshot(), {"enabled": False, "date": None, "events": [], "error": None})
        self.assertEqual(self.fetch.calls, [])
        service.reconfigure(make_config())
        self.assertEqual(len(service.snapshot()["events"]), 6)

    def test_health(self):
        self.assertIsNone(self.service.health()["last_success"])
        self.service.snapshot()
        self.assertIsNotNone(self.service.health()["last_success"])


if __name__ == "__main__":
    unittest.main()
