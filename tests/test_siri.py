"""Tests de quai.siri sur une réponse « Prochains passages » enregistrée.

Heure de référence : mercredi 9 décembre 2026, 07:38:10 à Paris (06:38:10 UTC).
"""

import copy
import unittest
from datetime import datetime, timezone

from helpers import PARIS, load_fixture, paris

from quai.siri import (
    Departure, SiriError, all_departures, extract_line_code, matches_destination, merge_departures,
    normalize, parse_datetime, parse_departures, stop_visits, summarize,
)

NOW = paris(2026, 12, 9, 7, 38, 10)
U, N = "C01741", "C01736"


def departures(payload=None, line=U, match=("Defense",), now=NOW, limit=8):
    if payload is None:
        payload = load_fixture("stop_monitoring_la_verriere.json")
    return parse_departures(payload,
                            line_code=line, destination_match=match, now=now, limit=limit)


class HelpersTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("La Défense"), "la defense")
        self.assertEqual(normalize("Paris-Montparnasse  Hall 1&2"), "paris montparnasse hall 1 2")

    def test_matches_destination_without_accents(self):
        self.assertTrue(matches_destination("La Défense", ["defense"]))
        self.assertTrue(matches_destination("LA DEFENSE", ["Défense"]))
        self.assertTrue(matches_destination("La Verrière", ["Rambouillet", "Verriere"]))
        self.assertFalse(matches_destination("Rambouillet", ["Montparnasse"]))
        self.assertTrue(matches_destination("N'importe où", []))

    def test_extract_line_code(self):
        self.assertEqual(extract_line_code("STIF:Line::C01741:"), U)
        self.assertIsNone(extract_line_code("STIF:Line::XYZ:"))
        self.assertIsNone(extract_line_code(None))

    def test_parse_datetime(self):
        expected = datetime(2026, 12, 9, 6, 42, tzinfo=timezone.utc)
        self.assertEqual(parse_datetime("2026-12-09T06:42:00.000Z"), expected)
        self.assertEqual(parse_datetime("2026-12-09T06:42:00Z"), expected)
        self.assertEqual(parse_datetime("2026-12-09T07:42:00+01:00"), expected)
        self.assertEqual(parse_datetime("2026-12-09T06:42:00.1234567Z").second, 0)
        self.assertIsNone(parse_datetime("demain"))
        self.assertIsNone(parse_datetime(None))


class ParseTest(unittest.TestCase):
    def test_reads_recorded_response(self):
        deps = all_departures(load_fixture("stop_monitoring_la_verriere.json"))
        self.assertEqual(len(deps), 11)

    def test_line_and_destination_filter(self):
        result = departures()
        self.assertTrue(result.line_filter_applied)
        self.assertEqual([d.mission for d in result.departures], ["DEFI"] * 4)
        self.assertTrue(all(d.line_code == U for d in result.departures))

    def test_accentless_destination_kept(self):
        # U2 a pour destination « La Defense » (sans accent).
        ids = [d.id for d in departures().departures]
        self.assertIn("SNCF_ACCES_CLOUD:Item::U2:LOC", ids)

    def test_sorted_and_first_fields(self):
        first = departures().departures[0]
        self.assertEqual(first.expected.astimezone(PARIS).strftime("%H:%M"), "07:42")
        self.assertEqual(first.platform, "2")
        self.assertTrue(first.at_stop)
        self.assertEqual(first.status, "on_time")
        times = [d.expected for d in departures().departures]
        self.assertEqual(times, sorted(times))

    def test_delay_computed(self):
        result = departures(line=N, match=("Montparnasse",))
        first = result.departures[0]
        self.assertEqual(first.status, "delayed")
        self.assertEqual(first.delay_min, 3)
        as_dict = first.to_dict(PARIS)
        self.assertEqual(as_dict["aimed"], "2026-12-09T07:45:00+01:00")
        self.assertEqual(as_dict["expected"], "2026-12-09T07:48:00+01:00")

    def test_small_delay_rounding(self):
        # U5 : 30 s de retard → arrondi à 1 min.
        last = departures().departures[-1]
        self.assertEqual((last.status, last.delay_min), ("delayed", 1))

    def test_cancelled(self):
        result = departures(line=N, match=("Montparnasse",))
        cancelled = [d for d in result.departures if d.status == "cancelled"]
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0].expected.astimezone(PARIS).strftime("%H:%M"), "08:15")

    def test_missing_platform(self):
        u4 = [d for d in departures().departures if d.id.endswith("U4:LOC")][0]
        self.assertIsNone(u4.platform)

    def test_past_departures_removed(self):
        ids = [d.id for d in departures().departures]
        self.assertNotIn("SNCF_ACCES_CLOUD:Item::U0:LOC", ids)

    def test_departure_just_left_still_shown_one_minute(self):
        result = departures(now=paris(2026, 12, 9, 7, 42, 50))
        self.assertTrue(result.departures[0].id.endswith("U1:LOC"))
        result = departures(now=paris(2026, 12, 9, 7, 43, 1))
        self.assertFalse(result.departures[0].id.endswith("U1:LOC"))

    def test_limit(self):
        self.assertEqual(len(departures(limit=2).departures), 2)

    def test_arrival_only_terminus(self):
        result = departures(match=("Verriere",))
        self.assertEqual(len(result.departures), 1)
        self.assertEqual(result.departures[0].status, "on_time")

    def test_unknown_line_shows_no_other_line(self):
        # Ligne absente de la réponse (interrompue, ou line_ref erroné) : on n'affiche
        # pas les trains des autres lignes qui vont au même endroit.
        result = departures(line="C99999", match=("Montparnasse",))
        self.assertTrue(result.line_filter_applied)
        self.assertFalse(result.line_seen)
        self.assertEqual(result.departures, [])

    def test_line_interrupted_with_empty_destination_filter(self):
        result = departures(line="C99999", match=())
        self.assertEqual(result.departures, [])

    def test_fallback_when_no_line_codes(self):
        # Réponse sans aucun code de ligne (format changé) : repli sur la destination.
        payload = copy.deepcopy(load_fixture("stop_monitoring_la_verriere.json"))
        for delivery in payload["Siri"]["ServiceDelivery"]["StopMonitoringDelivery"]:
            for visit in delivery["MonitoredStopVisit"]:
                visit["MonitoredVehicleJourney"].pop("LineRef", None)
        result = departures(payload, line=N, match=("Montparnasse",))
        self.assertFalse(result.line_filter_applied)
        self.assertTrue(result.line_seen)
        self.assertEqual(len(result.departures), 3)

    def test_line_seen(self):
        result = departures()
        self.assertTrue(result.line_filter_applied and result.line_seen)

    def test_empty_response(self):
        payload = {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": [{"MonitoredStopVisit": []}]}}}
        result = departures(payload)
        self.assertEqual(result.departures, [])
        self.assertTrue(result.line_filter_applied)

    def test_malformed_response(self):
        for payload in ({}, [], {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": "x"}}}):
            with self.assertRaises(SiriError):
                departures(payload)

    def test_service_error_condition(self):
        payload = {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": [
            {"Status": "false", "ErrorCondition": {"ErrorInformation": {"ErrorText": "Unknown MonitoringRef"}}}]}}}
        with self.assertRaises(SiriError) as ctx:
            stop_visits(payload)
        self.assertIn("Unknown MonitoringRef", str(ctx.exception))

    def test_error_condition_in_unexpected_shapes(self):
        for condition, expected in (("Panne", "Panne"), ({"ErrorInformation": "x"}, "erreur inconnue"),
                                    ({"ErrorText": {"value": "Quota"}}, "Quota"), (["Liste"], "Liste")):
            payload = {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": [
                {"Status": "false", "ErrorCondition": condition}]}}}
            with self.assertRaises(SiriError, msg=condition) as ctx:
                stop_visits(payload)
            self.assertIn(expected, str(ctx.exception))

    def test_unexpected_visit_shapes_ignored(self):
        payload = {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": [{"MonitoredStopVisit": [
            {"MonitoredVehicleJourney": "x"},
            {"MonitoredVehicleJourney": {"MonitoredCall": ["x"], "FramedVehicleJourneyRef": "y"}}]}]}}}
        self.assertEqual(all_departures(payload), [])

    def test_visit_without_time_ignored(self):
        payload = {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": [{"MonitoredStopVisit": [
            {"MonitoredVehicleJourney": {"LineRef": {"value": "STIF:Line::C01741:"}, "MonitoredCall": {}}}]}]}}}
        self.assertEqual(all_departures(payload), [])

    def test_summarize(self):
        rows = summarize(load_fixture("stop_monitoring_la_verriere.json"))
        self.assertIn((N, "Paris Montparnasse", 3), rows)
        self.assertIn((U, "La Défense", 4), rows)



def dep(ident, hm, status="on_time", aimed=None):
    """Départ du soir : ``hm`` heure réelle, ``aimed`` heure prévue (« HH:MM »)."""
    at = lambda text: paris(2026, 12, 16, int(text[:2]), int(text[3:]))  # noqa: E731
    return Departure(id=ident, expected=at(hm), aimed=at(aimed or hm), status=status, delay_min=0,
                     destination="La Verrière")


class MergeTest(unittest.TestCase):
    def test_realtime_kept_and_gaps_filled(self):
        realtime = [dep("rt-late", "18:18", "delayed", aimed="18:14")]
        scheduled = [dep("nv-1", "17:59"), dep("nv-2", "18:17", aimed="18:14"), dep("nv-3", "18:29")]
        merged = merge_departures(realtime, scheduled)
        self.assertEqual([d.id for d in merged], ["nv-1", "rt-late", "nv-3"])

    def test_cancelled_realtime_hides_scheduled_twin(self):
        merged = merge_departures([dep("rt", "17:59", "cancelled")], [dep("nv", "17:59"), dep("nv2", "18:14")])
        self.assertEqual([d.id for d in merged], ["rt", "nv2"])

    def test_same_train_tolerance(self):
        # 1 min d'écart : même train ; 2 min : deux trains.
        self.assertEqual(len(merge_departures([dep("rt", "18:00")], [dep("nv", "18:01")])), 1)
        self.assertEqual(len(merge_departures([dep("rt", "18:00")], [dep("nv", "18:02")])), 2)

    def test_limit_and_empty(self):
        scheduled = [dep(f"nv{i}", f"18:{10 * i:02d}") for i in range(6)]
        self.assertEqual(len(merge_departures([], scheduled, limit=4)), 4)
        self.assertEqual(merge_departures([], []), [])


if __name__ == "__main__":
    unittest.main()
