"""Tests de quai.cache : fraîcheur, expiration, conservation, espacement 429."""

import logging
import threading
import time
import unittest
from datetime import timezone

from helpers import FakeClock

from quai.cache import CacheResult, TtlCache
from quai.http_client import HttpError, RateLimited


class Loader:
    def __init__(self):
        self.calls = 0
        self.error = None

    def __call__(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.calls


class TtlCacheTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.cache = TtlCache(30, clock=self.clock)
        self.loader = Loader()

    def test_fresh_value(self):
        self.assertEqual(self.cache.get(self.loader).value, 1)
        self.clock.advance(29)
        result = self.cache.get(self.loader)
        self.assertEqual((result.value, self.loader.calls), (1, 1))
        self.assertFalse(result.stale)

    def test_expiration(self):
        self.cache.get(self.loader)
        self.clock.advance(30)
        self.assertEqual(self.cache.get(self.loader).value, 2)

    def test_keeps_last_value_on_error(self):
        self.cache.get(self.loader)
        updated = self.cache.peek().updated_at
        self.clock.advance(31)
        self.loader.error = HttpError("panne")
        result = self.cache.get(self.loader)
        self.assertEqual(result.value, 1)
        self.assertTrue(result.stale)
        self.assertEqual(result.updated_at, updated)
        self.assertIsInstance(result.error, HttpError)

    def test_retry_after_error(self):
        cache = TtlCache(600, retry_s=60, clock=self.clock)
        self.loader.error = HttpError("panne")
        self.assertIsNone(cache.get(self.loader).value)
        self.clock.advance(59)
        cache.get(self.loader)
        self.assertEqual(self.loader.calls, 1)
        self.clock.advance(1)
        self.loader.error = None
        self.assertEqual(cache.get(self.loader).value, 2)
        self.assertFalse(cache.peek().stale)

    def test_rate_limit_backoff_doubles_up_to_max(self):
        self.loader.error = RateLimited("429", status=429)
        intervals = []
        for _ in range(6):
            before = self.loader.calls
            waited = 0
            while self.loader.calls == before:
                self.cache.get(self.loader)
                self.clock.advance(1)
                waited += 1
            intervals.append(waited)
        # 1er appel immédiat, puis 60 s, 120 s, 240 s, 300 s (plafond), 300 s.
        self.assertEqual(intervals, [1, 60, 120, 240, 300, 300])
        self.assertTrue(self.cache.peek().rate_limited)

    def test_backoff_reset_after_success(self):
        self.loader.error = RateLimited("429", status=429)
        self.cache.get(self.loader)
        self.clock.advance(60)
        self.loader.error = None
        self.cache.get(self.loader)
        self.assertFalse(self.cache.peek().rate_limited)

    def test_invalidate(self):
        self.cache.get(self.loader)
        self.cache.invalidate()
        self.assertEqual(self.cache.get(self.loader).value, 2)

    def test_invalidate_ignored_during_backoff(self):
        self.loader.error = RateLimited("429", status=429)
        self.cache.get(self.loader)
        self.cache.invalidate()
        self.cache.get(self.loader)
        self.assertEqual(self.loader.calls, 1)

    def test_single_call_for_concurrent_requests(self):
        gate = threading.Event()
        calls = []

        def slow():
            calls.append(1)
            gate.wait(2)
            return "ok"

        cache = TtlCache(30)
        threads = [threading.Thread(target=cache.get, args=(slow,)) for _ in range(5)]
        for t in threads:
            t.start()
        gate.set()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)


class BackgroundRefreshTest(unittest.TestCase):
    """Valeur expirée rechargée en arrière-plan : une source lente ne bloque plus la requête."""

    def setUp(self):
        self.clock = FakeClock()
        self.cache = TtlCache(30, clock=self.clock, wait_s=0.05)
        self.gate = threading.Event()
        self.calls = 0
        self.error = None

    def loader(self):
        self.calls += 1
        if self.calls > 1:
            self.gate.wait(5)  # réseau lent pour les rechargements
        if self.error:
            raise self.error
        return self.calls

    def expire(self):
        self.cache.get(self.loader)  # premier chargement : sur place
        self.clock.advance(30)

    def test_first_load_is_synchronous(self):
        self.assertEqual(self.cache.get(self.loader).value, 1)

    def test_slow_refresh_returns_previous_value_quickly(self):
        self.expire()
        started = time.monotonic()
        result = self.cache.get(self.loader)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(result.value, 1)
        self.assertFalse(result.stale)
        self.gate.set()
        self.assertTrue(self.cache.wait_refresh(5))
        self.assertEqual(self.cache.get(self.loader).value, 2)
        self.assertEqual(self.calls, 2)

    def test_fast_refresh_is_returned_at_once(self):
        self.expire()
        self.gate.set()
        cache = TtlCache(30, clock=self.clock, wait_s=2)
        cache.get(lambda: "ancien")
        self.clock.advance(30)
        self.assertEqual(cache.get(lambda: "nouveau").value, "nouveau")

    def test_single_background_call_for_concurrent_requests(self):
        self.expire()
        for _ in range(5):
            self.assertEqual(self.cache.get(self.loader).value, 1)
        self.gate.set()
        self.cache.wait_refresh(5)
        self.assertEqual(self.calls, 2, "un seul rechargement en cours à la fois")

    def test_background_error_keeps_value(self):
        self.expire()
        self.error = HttpError("panne")
        self.gate.set()
        self.cache.get(self.loader)
        self.cache.wait_refresh(5)
        result = self.cache.get(self.loader)
        self.assertEqual(result.value, 1)
        self.assertTrue(result.stale)
        self.assertEqual(self.calls, 2, "nouvel essai seulement après retry_s")

    def test_background_rate_limit_backs_off(self):
        self.expire()
        self.error = RateLimited("quota", status=429)
        self.gate.set()
        self.cache.get(self.loader)
        self.cache.wait_refresh(5)
        self.assertTrue(self.cache.peek().rate_limited)
        self.clock.advance(59)
        self.cache.get(self.loader)
        self.assertEqual(self.calls, 2)

    def test_wait_refresh_without_refresh(self):
        self.assertTrue(self.cache.wait_refresh(0))



class AheadTest(unittest.TestCase):
    """Préchargement : rechargement un peu avant l'expiration, jamais pendant une panne."""

    def setUp(self):
        self.clock = FakeClock()
        self.cache = TtlCache(30, retry_s=10, clock=self.clock)
        self.loader = Loader()

    def test_reloads_ahead_of_expiry(self):
        self.cache.get(self.loader)
        self.clock.advance(24)
        self.assertEqual(self.cache.get(self.loader, ahead_s=5).value, 1, "trop tôt")
        self.clock.advance(2)
        self.assertEqual(self.cache.get(self.loader, ahead_s=5).value, 2)
        self.clock.advance(5)  # l'ancienne valeur aurait expiré ici : la nouvelle sert sans appel
        self.assertEqual(self.cache.get(self.loader).value, 2)
        self.assertEqual(self.loader.calls, 2)

    def test_no_advance_after_a_failure_or_429(self):
        for error in (HttpError("x"), RateLimited("429")):
            cache = TtlCache(30, retry_s=10, clock=self.clock)
            loader = Loader()
            loader.error = error
            cache.get(loader)
            self.clock.advance(6)
            cache.get(loader, ahead_s=5)
            self.assertEqual(loader.calls, 1, type(error).__name__)


class ErrorLogTest(unittest.TestCase):
    """Une panne est journalisée quand elle commence ou change, pas à chaque appel."""

    def setUp(self):
        self.clock = FakeClock()
        self.logger = logging.getLogger("test.cache")
        self.cache = TtlCache(30, retry_s=10, clock=self.clock, label="Météo", logger=self.logger)
        self.loader = Loader()

    def records(self, steps):
        """Appelle le cache à chaque étape (erreur ou None, avance de l'horloge) ; renvoie le journal."""
        with self.assertLogs("test.cache", "INFO") as logs:
            for error in steps:
                self.loader.error = error
                self.cache.get(self.loader)
                self.clock.advance(31)
            self.logger.info("fin")
        return [line for line in logs.output if not line.endswith(":fin")]

    def test_repeated_error_logged_once(self):
        down = HttpError("Connexion impossible")
        self.assertEqual(self.records([None, down, down, down]),
                         ["WARNING:test.cache:Météo : Connexion impossible"])

    def test_recovery_and_new_error(self):
        lines = self.records([HttpError("A"), HttpError("A"), None, None, HttpError("A"),
                              RateLimited("Quota dépassé")])
        self.assertEqual(lines, ["WARNING:test.cache:Météo : A", "INFO:test.cache:Météo : de nouveau disponible",
                                 "WARNING:test.cache:Météo : A", "WARNING:test.cache:Météo : Quota dépassé"])

    def test_background_refresh_logs_too(self):
        cache = TtlCache(30, clock=self.clock, wait_s=1.0, label="Départs", logger=self.logger)
        cache.get(self.loader)
        self.clock.advance(31)
        self.loader.error = HttpError("HTTP 503", status=503)
        with self.assertLogs("test.cache", "WARNING") as logs:
            cache.get(self.loader)
            self.assertTrue(cache.wait_refresh(2))
        self.assertEqual(logs.output, ["WARNING:test.cache:Départs : HTTP 503"])

    def test_silent_without_logger(self):
        cache = TtlCache(30, clock=self.clock)
        self.loader.error = HttpError("x")
        cache.get(self.loader)  # aucun journal, aucune erreur


class HealthTest(unittest.TestCase):
    def test_never_loaded(self):
        self.assertEqual(CacheResult(None, None, None).health(timezone.utc),
                         {"last_success": None, "last_error": None})

    def test_success_then_error(self):
        state = CacheResult({"a": 1}, 0.0 + 86400, HttpError("panne"))
        self.assertEqual(state.health(timezone.utc),
                         {"last_success": "1970-01-02T00:00:00+00:00", "last_error": "panne"})


if __name__ == "__main__":
    unittest.main()
