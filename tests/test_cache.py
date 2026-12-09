"""Tests de quai.cache : fraîcheur, expiration, conservation, espacement 429."""

import threading
import unittest

from helpers import FakeClock

from quai.cache import TtlCache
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


if __name__ == "__main__":
    unittest.main()
