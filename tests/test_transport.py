"""Tests du service transports avec faux appels réseau et heure figée."""

import copy
import json
import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import BASE_CONFIG, FakeClock, FakeFetch, fixed_now, load_fixture, make_config, paris

from quai.http_client import HttpError, RateLimited
from quai.stops import StopResolver
from quai.transport import MSG_BAD_KEY, MSG_NO_KEY, MSG_OFFLINE, MSG_QUOTA, TransportService, check_report

MORNING = paris(2026, 12, 9, 7, 38, 10)
AFTERNOON = paris(2026, 12, 9, 14, 32)


def routes():
    return {
        "stop-monitoring": load_fixture("stop_monitoring_la_verriere.json"),
        "line_reports": load_fixture("line_reports_n.json"),
        "zones-d-arrets": load_fixture("zones_d_arrets.json"),
        "navitia/stop_points": load_fixture("navitia_departures_la_defense_u.json"),
    }


def service(now=MORNING, fetch=None, config=None, forced=None, clock=None):
    fetch = fetch or FakeFetch(routes())
    clock = clock or FakeClock()
    config = config or make_config()
    resolver = StopResolver(None, fetch, clock=clock)
    return TransportService(config, fetch, fixed_now(now), resolver, forced, cache_clock=clock), fetch, clock


class BackgroundRefreshTest(unittest.TestCase):
    """Réseau lent : l'écran garde ses départs au lieu d'attendre jusqu'à 8 s par source."""

    def test_slow_network_does_not_block_snapshot(self):
        gate = threading.Event()
        data = routes()
        slow = {"on": False}

        def maybe_slow(payload):
            def respond():
                if slow["on"]:
                    gate.wait(5)
                return payload
            return respond

        fetch = FakeFetch({k: maybe_slow(v) for k, v in data.items()})
        clock = FakeClock()
        svc = TransportService(make_config(), fetch, fixed_now(MORNING), StopResolver(None, fetch, clock=clock),
                               None, cache_clock=clock, refresh_wait_s=0.05)
        first = svc.snapshot()
        self.assertTrue(first["panels"][0]["departures"])
        clock.advance(3600)  # toutes les données ont expiré
        slow["on"] = True
        started = time.monotonic()
        second = svc.snapshot()
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(second["panels"][0]["departures"], first["panels"][0]["departures"])
        gate.set()
        for cache in list(svc._departures.values()) + list(svc._traffic.values()):
            self.assertTrue(cache.wait_refresh(5))
        self.assertEqual(fetch.count("stop-monitoring"), 2)


#: Soir du 16/12 : à La Défense, « Prochains passages » ne montre pas les U qui partent du terminus.
EVENING = paris(2026, 12, 16, 17, 53)


def evening_service(fetch=None):
    """Cartes du soir avec leur zone d'arrêt, comme dans config.example.toml."""
    slots = copy.deepcopy(BASE_CONFIG["slots"])
    for panel, stop in zip(slots[1]["panels"], ("470549", "43238")):
        panel["stop_area_id"] = stop
    return service(EVENING, fetch=fetch, config=make_config(slots=slots))


class NavitiaFallbackTest(unittest.TestCase):
    """Moins de 3 départs dans « Prochains passages » : complément Navitia."""

    def test_terminus_departures_from_navitia(self):
        svc, fetch, _ = evening_service()
        panel = svc.snapshot()["panels"][0]
        self.assertEqual((panel["line"], panel["station"]), ("U", "La Défense"))
        self.assertIsNone(panel["error"])
        deps = panel["departures"]
        self.assertEqual([d["expected"][11:16] for d in deps[:3]], ["17:59", "18:17", "18:29"])
        self.assertEqual(deps[0]["status"], "unknown")  # horaire prévu, sans temps réel
        self.assertEqual((deps[1]["status"], deps[1]["delay_min"], deps[1]["aimed"][11:16]), ("delayed", 3, "18:14"))
        self.assertEqual((deps[0]["destination"], deps[0]["mission"]), ("La Verrière", "VERI"))
        self.assertIsNotNone(panel["updated_at"])
        self.assertIn("C01741", next(url for url, _ in fetch.calls if "navitia/stop_points" in url))

    def test_not_called_when_enough_departures(self):
        svc, fetch, _ = service()
        self.assertTrue(all(len(p["departures"]) >= 3 for p in svc.snapshot()["panels"]))
        self.assertEqual(fetch.count("navitia/stop_points"), 0)

    def test_kept_only_if_more_departures(self):
        # Le matin, Navitia ne renvoie que des trains vers La Verrière : rien pour « Defense ».
        data = routes()
        data["stop-monitoring"] = {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": [
            {"MonitoredStopVisit": []}]}}}
        svc, fetch, _ = service(fetch=FakeFetch(data))
        panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["departures"], [])
        self.assertIsNone(panel["error"])
        self.assertEqual(fetch.count("navitia/stop_points"), 2)

    def test_stop_monitoring_down(self):
        data = routes()
        data["stop-monitoring"] = HttpError("HTTP 503", status=503)
        svc, _, _ = evening_service(FakeFetch(data))
        panel = svc.snapshot()["panels"][0]
        self.assertIsNone(panel["error"])
        self.assertEqual(len(panel["departures"]), 6)

    def test_both_down(self):
        data = routes()
        data["stop-monitoring"] = HttpError("HTTP 503", status=503)
        data["navitia/stop_points"] = HttpError("HTTP 503", status=503)
        svc, _, _ = evening_service(FakeFetch(data))
        with self.assertLogs("quai.transport", "WARNING"):
            panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["error"], "Service PRIM indisponible (HTTP 503)")

    def test_navitia_error_leaves_card_unchanged(self):
        data = routes()
        data["navitia/stop_points"] = {"unexpected": True}
        svc, _, _ = evening_service(FakeFetch(data))
        with self.assertLogs("quai.transport", "WARNING"):
            panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["departures"], [])
        self.assertIsNone(panel["error"])

    def test_merged_with_realtime_departures(self):
        # « Prochains passages » annonce deux trains du soir : un supprimé (17:59), un en retard
        # avec sa voie (18:14 → 18:18). Navitia comble les autres, sans doublon.
        def visit(ident, aimed, expected, status, platform=None):
            call = {"AimedDepartureTime": aimed, "ExpectedDepartureTime": expected, "DepartureStatus": status}
            if platform:
                call["DeparturePlatformName"] = {"value": platform}
            return {"ItemIdentifier": {"value": ident}, "MonitoredVehicleJourney": {
                "LineRef": {"value": "STIF:Line::C01741:"}, "DestinationName": [{"value": "La Verrière"}],
                "MonitoredCall": call}}
        data = routes()
        data["stop-monitoring"] = {"Siri": {"ServiceDelivery": {"StopMonitoringDelivery": [{"MonitoredStopVisit": [
            visit("A", "2026-12-16T16:59:00.000Z", "2026-12-16T16:59:00.000Z", "cancelled"),
            visit("B", "2026-12-16T17:14:00.000Z", "2026-12-16T17:18:00.000Z", "delayed", "3"),
        ]}]}}}
        svc, _, _ = evening_service(FakeFetch(data))
        deps = svc.snapshot()["panels"][0]["departures"]
        self.assertEqual([(d["id"][:1], d["expected"][11:16]) for d in deps[:4]],
                         [("A", "17:59"), ("B", "18:18"), ("n", "18:29"), ("n", "18:44")])
        self.assertEqual((deps[0]["status"], deps[1]["platform"], deps[1]["delay_min"]), ("cancelled", "3", 4))
        self.assertEqual(len(deps), 6)  # 6 trains Navitia, dont 2 déjà annoncés en temps réel

    def test_not_called_while_rate_limited(self):
        # Même clé PRIM, même quota : pendant un 429, Navitia n'est pas sollicité non plus.
        data = routes()
        data["stop-monitoring"] = RateLimited("429", status=429)
        svc, fetch, clock = evening_service(FakeFetch(data))
        panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["error"], MSG_QUOTA)
        self.assertEqual(fetch.count("navitia/stop_points"), 0)

    def test_not_called_while_rate_limited_with_old_data(self):
        svc, fetch, clock = evening_service()
        svc.snapshot()
        calls = fetch.count("navitia/stop_points")
        self.assertGreater(calls, 0)
        clock.advance(31)
        fetch.routes["stop-monitoring"] = RateLimited("429", status=429)
        panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["notice"], MSG_QUOTA)
        self.assertEqual(fetch.count("navitia/stop_points"), calls)
        # La carte du terminus garde les départs Navitia déjà reçus.
        self.assertEqual(panel["departures"][0]["expected"][11:16], "17:59")

    def test_cached_and_in_health(self):
        svc, fetch, clock = evening_service()
        svc.snapshot()
        svc.snapshot()
        calls = fetch.count("navitia/stop_points")
        clock.advance(31)
        svc.snapshot()
        self.assertEqual(fetch.count("navitia/stop_points"), calls * 2)
        self.assertTrue(any(k.startswith("navitia:") for k in svc.health()))


class LineWarningTest(unittest.TestCase):
    """« Aucun train de la ligne » : signalé une fois, puis de nouveau s'il revient après être résolu."""

    def test_warning_again_after_recovery(self):
        full = load_fixture("stop_monitoring_la_verriere.json")
        without_u = copy.deepcopy(full)
        for delivery in without_u["Siri"]["ServiceDelivery"]["StopMonitoringDelivery"]:
            delivery["MonitoredStopVisit"] = [
                v for v in delivery["MonitoredStopVisit"]
                if "C01741" not in json.dumps(v["MonitoredVehicleJourney"].get("LineRef"))]
        current = {"payload": without_u}
        data = routes()
        data["stop-monitoring"] = lambda: current["payload"]
        svc, _, clock = service(fetch=FakeFetch(data))

        def warnings():
            with self.assertLogs("quai.transport", "WARNING") as logs:
                svc.snapshot()
                logging.getLogger("quai.transport").warning("fin")
            return [line for line in logs.output if "Aucun train de la ligne U" in line]

        self.assertEqual(len(warnings()), 1)
        clock.advance(60)
        self.assertEqual(warnings(), [], "pas répété tant que le problème dure")
        current["payload"] = full
        clock.advance(60)
        self.assertEqual(warnings(), [])
        current["payload"] = without_u
        clock.advance(60)
        self.assertEqual(len(warnings()), 1, "signalé de nouveau quand il revient")


class ParallelAndPrefetchTest(unittest.TestCase):
    def test_panels_built_in_parallel(self):
        # Deux gares différentes, chacune lente : la réponse attend la plus lente, pas la somme.
        data = routes()
        payload = data["stop-monitoring"]

        def slow():
            time.sleep(0.5)
            return payload
        data["stop-monitoring"] = slow
        slots = copy.deepcopy(BASE_CONFIG["slots"])
        slots[0]["panels"][1]["stop_area_id"] = "43238"
        svc, fetch, _ = service(fetch=FakeFetch(data), config=make_config(slots=slots))
        started = time.monotonic()
        panels = svc.snapshot()["panels"]
        self.assertLess(time.monotonic() - started, 0.9)
        self.assertEqual([p["line"] for p in panels], ["U", "N"], "ordre des cartes conservé")
        self.assertEqual(fetch.count("stop-monitoring"), 2)

    def test_prefetch_refreshes_before_expiry(self):
        svc, fetch, clock = service()
        svc.snapshot()
        clock.advance(26)
        svc.snapshot(ahead_s=5)  # préchargement : rechargé 4 s avant l'expiration
        self.assertEqual(fetch.count("stop-monitoring"), 2)
        clock.advance(5)
        svc.snapshot()  # la requête de l'écran trouve une donnée fraîche
        self.assertEqual(fetch.count("stop-monitoring"), 2)

    def test_prefetch_outside_slot_makes_no_call(self):
        svc, fetch, _ = service(AFTERNOON)
        svc.snapshot(ahead_s=5)
        self.assertEqual(fetch.calls, [])


class TrafficReportCacheTest(unittest.TestCase):
    """L'état du trafic n'est recalculé que si la réponse, la minute ou le filtre change."""

    def test_reused_within_the_minute(self):
        now = [MORNING]
        fetch = FakeFetch(routes())
        svc = TransportService(make_config(), fetch, lambda: now[0], StopResolver(None, fetch), None,
                               cache_clock=FakeClock())
        import quai.transport as transport
        with mock.patch.object(transport, "parse_line_reports", wraps=transport.parse_line_reports) as parse:
            first = svc.snapshot()
            calls = parse.call_count  # validation au chargement + calcul, pour U et N
            again = svc.snapshot()
            self.assertEqual(parse.call_count, calls)
            self.assertEqual([p["traffic"] for p in again["panels"]], [p["traffic"] for p in first["panels"]])
            now[0] = paris(2026, 12, 9, 7, 39, 5)
            svc.snapshot()
            self.assertEqual(parse.call_count, calls + 2, "nouvelle minute : recalcul")
            svc.reconfigure(make_config(traffic={"only_delays": False}))
            changed = svc.snapshot()
            self.assertEqual(parse.call_count, calls + 4, "filtre changé : recalcul")
        self.assertEqual(len(changed["panels"][1]["traffic"]["messages"]), 2)


class OutageLogTest(unittest.TestCase):
    """Panne qui dure : une ligne de journal au début, une au retour, rien entre les deux."""

    def test_outage_logged_once(self):
        fetch = FakeFetch(routes())
        svc, _, clock = service(fetch=fetch)
        svc.snapshot()
        fetch.routes["stop-monitoring"] = HttpError("Connexion impossible")
        with self.assertLogs("quai.transport", "INFO") as logs:
            for _ in range(5):
                clock.advance(61)
                svc.snapshot()
            fetch.routes["stop-monitoring"] = load_fixture("stop_monitoring_la_verriere.json")
            clock.advance(61)
            svc.snapshot()
        departures = [line for line in logs.output if "Départs La Verrière" in line]
        self.assertEqual(departures, [
            "WARNING:quai.transport:Départs La Verrière (43147) : Connexion impossible",
            "INFO:quai.transport:Départs La Verrière (43147) : de nouveau disponible"])


class EndSlotTest(unittest.TestCase):
    """Plage terminée plus tôt (« tout le monde est rentré ») depuis l'écran ou le téléphone."""

    def test_end_then_resume(self):
        now = [MORNING]
        fetch = FakeFetch(routes())
        svc = TransportService(make_config(), fetch, lambda: now[0], StopResolver(None, fetch), None,
                               cache_clock=FakeClock())
        self.assertEqual(svc.end_slot(), {"name": "Matin", "ends_at": "10:00"})
        data = svc.snapshot()
        self.assertFalse(data["active"])
        self.assertEqual(data["panels"], [])
        self.assertEqual((data["ended"]["name"], data["ended"]["ends_at"]), ("Matin", "10:00"))
        self.assertEqual(data["next_slot"]["name"], "Soir")
        # L'aperçu reste possible, y compris celui de la plage terminée.
        self.assertTrue(svc.snapshot(preview="Matin")["slot"]["preview"])
        self.assertEqual(svc.resume_slot(), {"name": "Matin", "ends_at": "10:00"})
        data = svc.snapshot()
        self.assertTrue(data["active"])
        self.assertIsNone(data["ended"])
        self.assertIsNone(svc.resume_slot())

    def test_end_expires_with_the_slot(self):
        now = [MORNING]
        fetch = FakeFetch(routes())
        svc = TransportService(make_config(), fetch, lambda: now[0], StopResolver(None, fetch), None,
                               cache_clock=FakeClock())
        svc.end_slot()
        now[0] = paris(2026, 12, 9, 10, 0)
        self.assertIsNone(svc.snapshot()["ended"])
        # Le soir, la plage suivante s'affiche normalement, et le lendemain matin aussi.
        now[0] = paris(2026, 12, 9, 17, 30)
        self.assertTrue(svc.snapshot()["active"])
        now[0] = paris(2026, 12, 10, 7, 0)
        self.assertTrue(svc.snapshot()["active"])

    def test_kept_after_restart(self):
        now = [MORNING]
        fetch = FakeFetch(routes())
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "sub" / "transport.json"

            def restarted():
                return TransportService(make_config(), fetch, lambda: now[0], StopResolver(None, fetch), None,
                                        cache_clock=FakeClock(), state_file=state)

            restarted().end_slot()
            self.assertEqual(restarted().snapshot()["ended"]["name"], "Matin")
            # Reprise : le redémarrage suivant montre de nouveau les trains.
            self.assertIsNotNone(restarted().resume_slot())
            self.assertTrue(restarted().snapshot()["active"])
            # Une fin anticipée périmée (plage finie pendant l'arrêt) est ignorée.
            restarted().end_slot()
            now[0] = paris(2026, 12, 10, 7, 0)
            data = restarted().snapshot()
            self.assertTrue(data["active"])
            self.assertIsNone(data["ended"])

    def test_unreadable_state_ignored(self):
        fetch = FakeFetch(routes())
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "transport.json"
            for content in ("{", '{"ended": {"name": "Matin"}}', '{"ended": {"name": "Matin", "ends_at": "x"}}',
                            '{"ended": {"name": "Matin", "ends_at": "2026-12-09T10:00:00"}}', "[]"):
                state.write_text(content, encoding="utf-8")
                with self.subTest(content=content):
                    svc = TransportService(make_config(), fetch, fixed_now(MORNING), StopResolver(None, fetch),
                                           None, cache_clock=FakeClock(), state_file=state)
                    self.assertTrue(svc.snapshot()["active"])

    def test_nothing_to_end(self):
        self.assertIsNone(service(AFTERNOON)[0].end_slot())
        self.assertIsNone(service(AFTERNOON, forced="Matin")[0].end_slot())


class OutsideSlotTest(unittest.TestCase):
    def test_no_network_call_outside_slot(self):
        svc, fetch, _ = service(AFTERNOON)
        data = svc.snapshot()
        self.assertFalse(data["active"])
        self.assertEqual(data["panels"], [])
        self.assertEqual(data["next_slot"]["name"], "Soir")
        self.assertEqual(data["next_slot"]["starts_at"], "17:00")
        self.assertEqual(fetch.calls, [])

    def test_forced_slot(self):
        svc, _, _ = service(AFTERNOON, forced="Matin")
        data = svc.snapshot()
        self.assertTrue(data["active"])
        self.assertTrue(data["slot"]["forced"])
        self.assertFalse(data["slot"]["preview"])

    def test_preview_outside_slot(self):
        svc, _, _ = service(AFTERNOON)
        data = svc.snapshot(preview="soir")
        self.assertTrue(data["active"])
        self.assertEqual(data["slot"]["name"], "Soir")
        self.assertTrue(data["slot"]["preview"])
        self.assertFalse(data["slot"]["forced"])
        self.assertEqual(len(data["panels"]), 2)

    def test_preview_unknown_slot(self):
        svc, fetch, _ = service(AFTERNOON)
        data = svc.snapshot(preview="Inconnue")
        self.assertFalse(data["active"])
        self.assertEqual(fetch.calls, [])

    def test_preview_replaces_active_slot(self):
        svc, _, _ = service()
        data = svc.snapshot(preview="Soir")
        self.assertEqual(data["slot"]["name"], "Soir")
        self.assertTrue(data["slot"]["preview"])
        self.assertEqual(data["panels"][0]["station"], "La Défense")

    def test_preview_of_active_slot_is_not_a_preview(self):
        svc, _, _ = service()
        data = svc.snapshot(preview="matin")
        self.assertEqual(data["slot"]["name"], "Matin")
        self.assertFalse(data["slot"]["preview"])
        self.assertEqual(svc.snapshot(preview="Inconnue")["slot"]["name"], "Matin")


SATURDAY_MORNING = paris(2026, 12, 12, 7, 38)
SUNDAY_EVENING = paris(2026, 12, 13, 18, 0)
WEEKDAYS_ONLY = {"schedule": {"weekdays_only": True}}


class WeekdaysOnlyTest(unittest.TestCase):
    """Option ``[schedule] weekdays_only`` : le week-end, disposition Ambiance sans appel réseau."""

    def test_weekend_shows_clock_without_network_call(self):
        for now in (SATURDAY_MORNING, SUNDAY_EVENING):
            svc, fetch, _ = service(now, config=make_config(**WEEKDAYS_ONLY))
            data = svc.snapshot()
            self.assertFalse(data["active"], now)
            self.assertEqual(data["panels"], [])
            self.assertEqual(data["next_slot"]["name"], "Matin")
            self.assertEqual(data["next_slot"]["starts_at_iso"], paris(2026, 12, 14, 6, 0).isoformat())
            self.assertEqual(fetch.calls, [])

    def test_weekend_unchanged_when_disabled(self):
        svc, fetch, _ = service(SATURDAY_MORNING)
        data = svc.snapshot()
        self.assertTrue(data["active"])
        self.assertEqual(data["slot"]["name"], "Matin")
        self.assertGreater(len(fetch.calls), 0)

    def test_weekdays_unchanged_when_enabled(self):
        svc, _, _ = service(MORNING, config=make_config(**WEEKDAYS_ONLY))
        data = svc.snapshot()
        self.assertTrue(data["active"])
        self.assertEqual(data["slot"]["name"], "Matin")
        self.assertEqual(len(data["panels"]), 2)
        svc, _, _ = service(AFTERNOON, config=make_config(**WEEKDAYS_ONLY))
        self.assertEqual(svc.snapshot()["next_slot"]["starts_at"], "17:00")

    def test_preview_still_works_on_weekend(self):
        svc, _, _ = service(SATURDAY_MORNING, config=make_config(**WEEKDAYS_ONLY))
        data = svc.snapshot(preview="Matin")
        self.assertTrue(data["active"])
        self.assertTrue(data["slot"]["preview"])
        self.assertEqual(len(data["panels"]), 2)

    def test_forced_slot_still_works_on_weekend(self):
        svc, _, _ = service(SATURDAY_MORNING, config=make_config(**WEEKDAYS_ONLY), forced="Soir")
        data = svc.snapshot()
        self.assertTrue(data["active"])
        self.assertTrue(data["slot"]["forced"])

    def test_reconfigure_applies_immediately(self):
        svc, _, _ = service(SATURDAY_MORNING)
        self.assertTrue(svc.snapshot()["active"])
        svc.reconfigure(make_config(**WEEKDAYS_ONLY))
        self.assertFalse(svc.snapshot()["active"])
        svc.reconfigure(make_config())
        self.assertTrue(svc.snapshot()["active"])


class ActiveSlotTest(unittest.TestCase):
    def test_panels(self):
        svc, fetch, _ = service()
        data = svc.snapshot()
        self.assertTrue(data["active"])
        self.assertEqual(data["slot"]["name"], "Matin")
        self.assertEqual(data["slot"]["ends_at"], "10:00")
        self.assertEqual(data["slot"]["ends_at_iso"], "2026-12-09T10:00:00+01:00")
        self.assertFalse(data["slot"]["forced"])
        u, n = data["panels"]
        self.assertEqual((u["line"], u["color"], u["direction"]), ("U", "#B90845", "La Défense"))
        self.assertEqual(len(u["departures"]), 4)
        self.assertEqual(u["departures"][0]["expected"], "2026-12-09T07:42:00+01:00")
        self.assertEqual(n["departures"][0]["status"], "delayed")
        self.assertEqual(n["traffic"]["level"], "disrupted")
        # only_delays par défaut : le message de travaux est écarté.
        self.assertEqual(len(n["traffic"]["messages"]), 1)
        self.assertIsNone(u["error"])
        self.assertFalse(u["stale"])
        # Une seule requête pour les deux cartes de La Verrière, avec la clé en en-tête.
        self.assertEqual(fetch.count("stop-monitoring"), 1)
        url, headers = [c for c in fetch.calls if "stop-monitoring" in c[0]][0]
        self.assertIn("STIF%3AStopArea%3ASP%3A43147%3A", url)
        self.assertEqual(headers["apikey"], "test-key-123456")

    def test_cache_30s(self):
        svc, fetch, clock = service()
        svc.snapshot()
        clock.advance(29)
        svc.snapshot()
        self.assertEqual(fetch.count("stop-monitoring"), 1)
        clock.advance(2)
        svc.snapshot()
        self.assertEqual(fetch.count("stop-monitoring"), 2)
        self.assertEqual(fetch.count("line_reports"), 2)  # U et N, cache de 2 min

    def test_network_error_keeps_data_and_marks_stale(self):
        svc, fetch, clock = service()
        first = svc.snapshot()["panels"][0]
        clock.advance(31)
        fetch.routes["stop-monitoring"] = HttpError("Connexion impossible")
        panel = svc.snapshot()["panels"][0]
        self.assertTrue(panel["stale"])
        self.assertEqual(panel["departures"], first["departures"])
        self.assertEqual(panel["updated_at"], first["updated_at"])
        self.assertIsNone(panel["error"])

    def test_network_error_without_data(self):
        fetch = FakeFetch(routes())
        fetch.routes["stop-monitoring"] = HttpError("Connexion impossible")
        fetch.routes["line_reports"] = HttpError("Connexion impossible")
        svc, _, _ = service(fetch=fetch)
        panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["error"], MSG_OFFLINE)
        self.assertIsNone(panel["traffic"])

    def test_missing_key(self):
        config = make_config(prim={"api_key": ""})
        svc, fetch, _ = service(config=config)
        panels = svc.snapshot()["panels"]
        self.assertEqual(panels[0]["error"], MSG_NO_KEY)
        self.assertEqual(fetch.calls, [])

    def test_rejected_key(self):
        fetch = FakeFetch(routes())
        fetch.routes["stop-monitoring"] = HttpError("HTTP 401", status=401)
        svc, _, _ = service(fetch=fetch)
        self.assertEqual(svc.snapshot()["panels"][0]["error"], MSG_BAD_KEY)

    def test_rate_limit_spaces_calls(self):
        fetch = FakeFetch(routes())
        fetch.routes["stop-monitoring"] = RateLimited("429", status=429)
        svc, _, clock = service(fetch=fetch)
        panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["notice"], MSG_QUOTA)
        clock.advance(31)
        svc.snapshot()
        self.assertEqual(fetch.count("stop-monitoring"), 1)  # attente portée à 60 s
        clock.advance(30)
        svc.snapshot()
        self.assertEqual(fetch.count("stop-monitoring"), 2)

    def test_station_lookup(self):
        svc, fetch, _ = service(paris(2026, 12, 9, 18, 0))
        fetch.routes["zones-d-arrets"] = {"results": [
            {"zdaid": "470549", "zdaname": "La Défense", "zdatown": "Puteaux", "zdatype": "railStation"},
            {"zdaid": "43238", "zdaname": "Gare Montparnasse", "zdatown": "Paris 15e", "zdatype": "railStation"},
        ]}
        svc.snapshot()
        urls = [url for url, _ in fetch.calls if "stop-monitoring" in url]
        self.assertTrue(any("470549" in u for u in urls))
        self.assertTrue(any("43238" in u for u in urls))

    def test_station_not_found(self):
        svc, fetch, _ = service(paris(2026, 12, 9, 18, 0))
        fetch.routes["zones-d-arrets"] = {"results": []}
        panel = svc.snapshot()["panels"][0]
        self.assertEqual(panel["error"], "Gare introuvable : « La Défense »")

    def test_refresh_and_health(self):
        svc, fetch, _ = service()
        svc.snapshot()
        svc.refresh()
        svc.snapshot()
        self.assertEqual(fetch.count("stop-monitoring"), 2)
        health = svc.health()
        self.assertIn("departures:43147", health)
        self.assertIsNotNone(health["departures:43147"]["last_success"])

    def test_interrupted_line_shows_no_other_line(self):
        # Ligne U absente de la réponse, ligne N présente : la carte U reste vide, même si
        # un train N allait vers la même destination.
        fixture = load_fixture("stop_monitoring_la_verriere.json")
        for delivery in fixture["Siri"]["ServiceDelivery"]["StopMonitoringDelivery"]:
            delivery["MonitoredStopVisit"] = [
                v for v in delivery["MonitoredStopVisit"]
                if "C01741" not in str(v["MonitoredVehicleJourney"].get("LineRef"))]
            for visit in delivery["MonitoredStopVisit"]:
                visit["MonitoredVehicleJourney"]["DestinationName"] = [{"value": "La Défense"}]
        fetch = FakeFetch({**routes(), "stop-monitoring": fixture})
        svc, _, _ = service(fetch=fetch)
        u, n = svc.snapshot()["panels"]
        self.assertEqual(u["departures"], [])
        self.assertIsNone(u["error"])
        report = check_report(make_config(), fetch, StopResolver(None, fetch), MORNING)
        self.assertIn("[Matin] ligne U vers La Défense : 0 départ(s) retenu(s)  ⚠ aucun train de cette ligne", report)

    def test_check_report(self):
        fetch = FakeFetch(routes())
        report = check_report(make_config(), fetch, StopResolver(None, fetch), MORNING)
        self.assertIn("La Verrière", report)
        self.assertIn("[Matin] ligne U vers La Défense : 4 départ(s) retenu(s)", report)
        self.assertEqual(check_report(make_config(prim={"api_key": ""}), fetch, None, MORNING), MSG_NO_KEY)


if __name__ == "__main__":
    unittest.main()
