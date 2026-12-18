"""Tests du préchargement des sources en arrière-plan."""

import threading
import unittest

from helpers import FakeClock

from quai.prefetch import Prefetcher


class PrefetcherTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.calls = []
        self.prefetcher = Prefetcher([self.calls.append], interval_s=5, idle_s=180, clock=self.clock)

    def test_runs_at_startup_with_the_interval_as_advance(self):
        self.assertTrue(self.prefetcher.run_once())
        self.assertEqual(self.calls, [5])

    def test_stops_when_nobody_looks_and_resumes(self):
        self.clock.advance(181)
        self.assertFalse(self.prefetcher.run_once())
        self.assertEqual(self.calls, [])
        self.prefetcher.touch()
        self.assertTrue(self.prefetcher.run_once())
        self.clock.advance(179)
        self.assertTrue(self.prefetcher.run_once())
        self.assertEqual(len(self.calls), 2)

    def test_failing_task_does_not_stop_the_others_and_is_logged_once(self):
        def broken(ahead):
            raise RuntimeError("bug")
        prefetcher = Prefetcher([broken, self.calls.append], clock=self.clock)
        with self.assertLogs("quai.prefetch", "ERROR") as logs:
            prefetcher.run_once()
            prefetcher.run_once()
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(len(self.calls), 2)

    def test_thread_start_and_stop(self):
        ran = threading.Event()
        prefetcher = Prefetcher([lambda ahead: ran.set()], interval_s=0.01)
        prefetcher.start()
        prefetcher.start()  # sans effet : un seul thread
        self.assertTrue(ran.wait(2))
        prefetcher.stop(timeout=2)
        self.assertFalse(prefetcher._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
