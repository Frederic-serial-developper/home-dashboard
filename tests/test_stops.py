"""Tests de quai.stops : recherche et cache des identifiants de gare."""

import json
import tempfile
import unittest
from pathlib import Path

from helpers import FakeClock, FakeFetch, load_fixture

from quai.http_client import HttpError
from quai.stops import StopArea, StopNotFound, StopResolver, parse_stop_areas, score, search_stop_areas


class SearchTest(unittest.TestCase):
    def test_best_match_prefers_long_words(self):
        fetch = FakeFetch({"zones-d-arrets": load_fixture("zones_d_arrets.json")})
        areas = search_stop_areas("Paris Montparnasse", fetch)
        self.assertEqual(areas[0].id, "43238")
        url = fetch.calls[0][0]
        self.assertIn("railStation", url)
        self.assertIn("montparnasse", url)

    def test_score(self):
        self.assertGreater(score("La Défense", StopArea("1", "La Défense", "", "")),
                           score("La Défense", StopArea("2", "Esplanade de la Défense", "", "")))
        self.assertEqual(score("Montparnasse", StopArea("3", "Cormeilles-en-Parisis", "", "")), 0)

    def test_malformed(self):
        with self.assertRaises(ValueError):
            parse_stop_areas({"error": "x"})


class ResolverTest(unittest.TestCase):
    def test_configured_id_used_as_is(self):
        fetch = FakeFetch()
        self.assertEqual(StopResolver(None, fetch).resolve("La Verrière", "43147"), "43147")
        self.assertEqual(fetch.calls, [])

    def test_lookup_saved_to_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".cache" / "stops.json"
            fetch = FakeFetch({"zones-d-arrets": load_fixture("zones_d_arrets.json")})
            self.assertEqual(StopResolver(path, fetch).resolve("Paris Montparnasse"), "43238")
            self.assertEqual(json.loads(path.read_text())["paris montparnasse"], "43238")
            # Un nouveau démarrage relit le fichier, sans appel réseau.
            fresh = FakeFetch()
            self.assertEqual(StopResolver(path, fresh).resolve("Paris Montparnasse"), "43238")
            self.assertEqual(fresh.calls, [])

    def test_not_found(self):
        fetch = FakeFetch({"zones-d-arrets": {"results": []}})
        with self.assertRaises(StopNotFound):
            StopResolver(None, fetch).resolve("Gare imaginaire")

    def test_network_failure_retried_later(self):
        clock = FakeClock()
        fetch = FakeFetch({"zones-d-arrets": HttpError("Connexion impossible")})
        resolver = StopResolver(None, fetch, clock=clock)
        for _ in range(3):
            with self.assertRaises(HttpError):
                resolver.resolve("La Défense")
        self.assertEqual(len(fetch.calls), 1)
        clock.advance(61)
        fetch.routes["zones-d-arrets"] = {"results": [
            {"zdaid": "470549", "zdaname": "La Défense", "zdatown": "Puteaux", "zdatype": "railStation"}]}
        self.assertEqual(resolver.resolve("La Défense"), "470549")

    def test_corrupt_cache_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stops.json"
            path.write_text("{pas du json")
            fetch = FakeFetch({"zones-d-arrets": load_fixture("zones_d_arrets.json")})
            self.assertEqual(StopResolver(path, fetch).resolve("Gare Montparnasse"), "43238")


if __name__ == "__main__":
    unittest.main()
