"""Tests de la lecture des départs Navitia."""

import unittest

from helpers import load_fixture

from quai.navitia import NavitiaError, clean_direction, departures_url, parse_departures


class NavitiaTest(unittest.TestCase):
    def test_url_uses_siri_stop_area_id(self):
        url = departures_url("https://prim.example/marketplace", "470549", "C01741")
        self.assertIn("/v2/navitia/stop_points/stop_point%3AIDFM%3AmonomodalStopPlace%3A470549/", url)
        self.assertIn("/lines/line%3AIDFM%3AC01741/departures?", url)
        self.assertIn("data_freshness=realtime", url)

    def test_parse(self):
        deps = parse_departures(load_fixture("navitia_departures_la_defense_u.json"), "C01741")
        self.assertEqual(len(deps), 6)
        first, second = deps[0], deps[1]
        self.assertEqual(first.expected.isoformat(), "2026-12-16T17:59:00+01:00")
        self.assertEqual((first.status, first.delay_min, first.line_code), ("unknown", 0, "C01741"))
        self.assertEqual((second.status, second.delay_min), ("delayed", 3))
        self.assertEqual(second.aimed.isoformat(), "2026-12-16T18:14:00+01:00")
        self.assertEqual(len({d.id for d in deps}), 6)

    def test_realtime_on_time(self):
        payload = {"departures": [{"display_informations": {"direction": "Rambouillet (Rambouillet)"},
                                   "stop_date_time": {"departure_date_time": "20261216T180100",
                                                      "base_departure_date_time": "20261216T180100",
                                                      "data_freshness": "realtime"}}]}
        (dep,) = parse_departures(payload, "C01736")
        self.assertEqual((dep.status, dep.destination, dep.mission), ("on_time", "Rambouillet", None))
        self.assertEqual(dep.expected.utcoffset().total_seconds(), 3600)  # Europe/Paris par défaut

    def test_unreadable_departures_skipped(self):
        payload = {"departures": [None, {"stop_date_time": {"departure_date_time": "demain"}}]}
        self.assertEqual(parse_departures(payload, "C01741"), [])

    def test_bad_payload(self):
        for payload in (None, [], {"error": {"message": "x"}}, {"departures": "x"}):
            with self.assertRaises(NavitiaError):
                parse_departures(payload, "C01741")

    def test_clean_direction(self):
        self.assertEqual(clean_direction("La Défense (Puteaux)"), "La Défense")
        self.assertEqual(clean_direction("Paris Montparnasse"), "Paris Montparnasse")
        self.assertEqual(clean_direction(""), "")


if __name__ == "__main__":
    unittest.main()
