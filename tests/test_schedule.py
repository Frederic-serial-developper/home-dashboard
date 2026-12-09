"""Tests de quai.schedule : plage active, bornes, minuit, jours, prochaine plage."""

import unittest
from datetime import time

from helpers import make_config, paris

from quai.config import PanelConfig, SlotConfig
from quai.schedule import find_active_slot, find_next_slot, is_slot_active

PANEL = (PanelConfig(line="U", station="X", direction="Y"),)
MATIN = SlotConfig("Matin", time(6, 0), time(10, 0), panels=PANEL)
SOIR = SlotConfig("Soir", time(17, 0), time(21, 0), panels=PANEL)
NUIT = SlotConfig("Nuit", time(22, 0), time(1, 0), panels=PANEL)
SEMAINE = SlotConfig("Semaine", time(6, 0), time(10, 0), days=frozenset(range(5)), panels=PANEL)

# 9 décembre 2026 : un mercredi. 12 = samedi, 14 = lundi.
WED = (2026, 12, 9)


class ActiveSlotTest(unittest.TestCase):
    def test_before_during_after(self):
        self.assertFalse(is_slot_active(MATIN, paris(*WED, 5, 59)))
        self.assertTrue(is_slot_active(MATIN, paris(*WED, 7, 38)))
        self.assertFalse(is_slot_active(MATIN, paris(*WED, 12, 0)))

    def test_exact_bounds(self):
        self.assertTrue(is_slot_active(MATIN, paris(*WED, 6, 0)))       # 06:00 inclus
        self.assertTrue(is_slot_active(MATIN, paris(*WED, 9, 59, 59)))
        self.assertFalse(is_slot_active(MATIN, paris(*WED, 10, 0)))     # 10:00 exclu

    def test_overnight_slot(self):
        self.assertTrue(is_slot_active(NUIT, paris(*WED, 22, 0)))
        self.assertTrue(is_slot_active(NUIT, paris(*WED, 23, 59)))
        self.assertTrue(is_slot_active(NUIT, paris(2026, 12, 10, 0, 30)))
        self.assertFalse(is_slot_active(NUIT, paris(2026, 12, 10, 1, 0)))
        self.assertFalse(is_slot_active(NUIT, paris(*WED, 21, 59)))

    def test_day_filter(self):
        self.assertTrue(is_slot_active(SEMAINE, paris(*WED, 7)))
        self.assertFalse(is_slot_active(SEMAINE, paris(2026, 12, 12, 7)))   # samedi

    def test_overnight_day_filter_uses_start_day(self):
        friday_night = SlotConfig("Ven", time(22), time(1), days=frozenset({4}), panels=PANEL)
        self.assertTrue(is_slot_active(friday_night, paris(2026, 12, 11, 23)))   # vendredi 23h
        self.assertTrue(is_slot_active(friday_night, paris(2026, 12, 12, 0, 30)))  # samedi 0h30
        self.assertFalse(is_slot_active(friday_night, paris(2026, 12, 12, 23)))  # samedi 23h

    def test_overlap_first_wins(self):
        large = SlotConfig("Large", time(5), time(12), panels=PANEL)
        active = find_active_slot([large, MATIN], paris(*WED, 7))
        self.assertEqual(active.slot.name, "Large")
        active = find_active_slot([MATIN, large], paris(*WED, 7))
        self.assertEqual(active.slot.name, "Matin")

    def test_ends_at(self):
        active = find_active_slot([MATIN, SOIR], paris(*WED, 7, 38))
        self.assertEqual(active.ends_at, paris(*WED, 10, 0))
        active = find_active_slot([NUIT], paris(*WED, 23))
        self.assertEqual(active.ends_at, paris(2026, 12, 10, 1, 0))

    def test_none_outside(self):
        self.assertIsNone(find_active_slot([MATIN, SOIR], paris(*WED, 14)))

    def test_forced_slot(self):
        active = find_active_slot([MATIN, SOIR], paris(*WED, 14), forced="soir")
        self.assertEqual(active.slot.name, "Soir")
        self.assertTrue(active.forced)
        self.assertIsNone(find_active_slot([MATIN], paris(*WED, 14), forced="Inconnue"))

    def test_forced_none(self):
        self.assertIsNone(find_active_slot([MATIN], paris(*WED, 7), forced="aucune"))

    def test_with_parsed_config(self):
        c = make_config()
        self.assertEqual(find_active_slot(c.slots, paris(*WED, 18)).slot.name, "Soir")


class NextSlotTest(unittest.TestCase):
    def test_same_day(self):
        nxt = find_next_slot([MATIN, SOIR], paris(*WED, 14, 32))
        self.assertEqual(nxt.slot.name, "Soir")
        self.assertEqual(nxt.starts_at, paris(*WED, 17, 0))

    def test_next_day(self):
        nxt = find_next_slot([MATIN, SOIR], paris(*WED, 22))
        self.assertEqual((nxt.slot.name, nxt.starts_at), ("Matin", paris(2026, 12, 10, 6, 0)))

    def test_after_weekend(self):
        nxt = find_next_slot([SEMAINE], paris(2026, 12, 11, 12))  # vendredi midi
        self.assertEqual(nxt.starts_at, paris(2026, 12, 14, 6, 0))  # lundi

    def test_exactly_at_start_is_not_next(self):
        nxt = find_next_slot([MATIN, SOIR], paris(*WED, 6, 0))
        self.assertEqual(nxt.slot.name, "Soir")

    def test_no_slots(self):
        self.assertIsNone(find_next_slot([], paris(*WED, 12)))


if __name__ == "__main__":
    unittest.main()
