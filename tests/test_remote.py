"""Tests du relais des commandes de la télécommande vers l'écran."""

import threading
import time
import unittest

from helpers import FakeClock

from quai.remote import SCREEN_TIMEOUT_S, RemoteError, RemoteHub, events_after


class RemoteHubTest(unittest.TestCase):
    def test_first_call_does_not_replay_old_events(self):
        hub = RemoteHub()
        hub.command("peek", by="A")
        self.assertEqual(hub.wait(-1, timeout=0), {"events": [], "last": 1})

    def test_events_after(self):
        hub = RemoteHub()
        hub.command("peek", by="A")
        hub.command("dim", True, by="A")
        result = hub.wait(1, timeout=0)
        self.assertEqual(result["last"], 2)
        self.assertEqual(result["events"], [{"id": 2, "type": "command", "action": "dim", "value": True, "by": "A"}])
        self.assertEqual(hub.wait(2, timeout=0)["events"], [])

    def test_after_beyond_last_resyncs(self):
        hub = RemoteHub()
        hub.command("peek")
        self.assertEqual(hub.wait(99, timeout=0), {"events": [], "last": 1})

    def test_wait_wakes_up_on_publish(self):
        hub = RemoteHub()
        threading.Timer(0.05, lambda: hub.command("switch", by="A")).start()
        started = time.monotonic()
        result = hub.wait(0, timeout=5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(result["events"][0]["action"], "switch")

    def test_invalid_commands(self):
        hub = RemoteHub()
        with self.assertRaises(RemoteError):
            hub.command("rm -rf")
        with self.assertRaises(RemoteError):
            hub.command("dim", "oui")
        # La valeur n'est gardée que pour la luminosité.
        self.assertIsNone(hub.command("peek", "x")["value"])

    def test_screen_state_and_connection(self):
        clock = FakeClock()
        hub = RemoteHub(clock)
        self.assertEqual(hub.screen(), {"connected": False})
        hub.wait(-1, timeout=0, screen={"layout": "ambient", "dimmed": "1", "hint": "Trains à partir de 17:00",
                                        "peek": "", "slot": "", "autre": "ignoré"})
        self.assertEqual(hub.screen(), {"connected": True, "layout": "ambient", "dimmed": True, "peek": "",
                                        "slot": "", "hint": "Trains à partir de 17:00", "ended": ""})
        clock.advance(SCREEN_TIMEOUT_S + 1)
        self.assertFalse(hub.screen()["connected"])

    def _waiter(self, hub, client, results):
        def run():
            started = time.monotonic()
            results.append((hub.wait(0, timeout=5, client=client), time.monotonic() - started))
        thread = threading.Thread(target=run)
        thread.start()
        return thread

    def _wait_for_waiting(self, hub, count):
        for _ in range(200):
            with hub._cond:
                if hub._waiting == count:
                    return
            time.sleep(0.01)
        self.fail(f"{count} requête(s) en attente attendue(s)")

    def test_new_request_releases_the_abandoned_one(self):
        hub = RemoteHub()
        results = []
        old = self._waiter(hub, "page-1", results)
        self._wait_for_waiting(hub, 1)
        new = self._waiter(hub, "page-1", results)
        old.join(2)
        self.assertFalse(old.is_alive(), "l'ancienne requête est libérée tout de suite")
        self.assertEqual(results[0][0]["events"], [])
        self._wait_for_waiting(hub, 1)  # l'écran n'est compté qu'une fois
        hub.command("switch")
        new.join(2)
        self.assertEqual(results[1][0]["events"][0]["action"], "switch")

    def test_other_pages_do_not_interfere(self):
        # Deux onglets sur le Pi (développement) : chacun garde sa requête, pas de ping-pong.
        hub = RemoteHub()
        results = []
        threads = [self._waiter(hub, name, results) for name in ("a", "b", "")]
        self._wait_for_waiting(hub, 3)
        time.sleep(0.1)
        self.assertEqual(results, [])
        hub.command("switch")
        for thread in threads:
            thread.join(2)
        self.assertEqual(len(results), 3)

    def test_clients_kept_are_bounded(self):
        hub = RemoteHub()
        for i in range(50):
            hub.wait(-1, timeout=0, client=f"page-{i}")
        self.assertLessEqual(len(hub._latest), 8)

    def test_events_after_parses_query(self):
        hub = RemoteHub()
        hub.command("peek")
        query = {"after": ["0"], "wait": ["0"], "layout": ["commute"], "dimmed": ["0"], "slot": ["Matin" * 20]}
        result = events_after(hub, query)
        self.assertEqual(len(result["events"]), 1)
        self.assertEqual(len(hub.screen()["slot"]), 40)
        self.assertEqual(events_after(hub, {"after": ["abc"], "wait": ["xyz"]}, timeout=0)["events"], [])
        events_after(hub, {"after": ["-1"], "wait": ["0"], "client": ["x" * 100]})
        self.assertEqual(list(hub._latest), ["x" * 40])


if __name__ == "__main__":
    unittest.main()
