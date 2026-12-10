"""Tests de quai.schedule : plage active, bornes, minuit, jours, week-end, prochaine plage."""

import unittest
from datetime import time

from helpers import make_config, paris

from quai.config import PanelConfig, SlotConfig
from quai.schedule import WEEKEND, find_active_slot, find_next_slot, is_slot_active, slot_runs_on

PANEL = (PanelConfig(line="U", station="X", direction="Y"),)
MATIN = SlotConfig("Matin", time(6, 0), time(10, 0), panels=PANEL)
SOIR = SlotConfig("Soir", time(17, 0), time(21, 0), panels=PANEL)
NUIT = SlotConfig("Nuit", time(22, 0), time(1, 0), panels=PANEL)
SEMAINE = SlotConfig("Semaine", time(6, 0), time(10, 0), days=frozenset(range(5)), panels=PANEL)

# 9 décembre 2026 : un mercredi. 11 = vendredi, 12 = samedi, 13 = dimanche, 14 = lundi.
WED = (2026, 12, 9)
FRI, SAT, SUN, MON = (2026, 12, 11), (2026, 12, 12), (2026, 12, 13), (2026, 12, 14)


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


class WeekdaysOnlyTest(unittest.TestCase):
    """Option ``[schedule] weekdays_only`` : aucune plage le samedi ni le dimanche."""

    def test_weekend_days(self):
        self.assertEqual(WEEKEND, frozenset({5, 6}))
        self.assertEqual(paris(*SAT).weekday(), 5)
        self.assertEqual(paris(*SUN).weekday(), 6)

    def test_slot_runs_on(self):
        for day in range(5):
            self.assertTrue(slot_runs_on(MATIN, day, weekdays_only=True), day)
        for day in (5, 6):
            self.assertFalse(slot_runs_on(MATIN, day, weekdays_only=True), day)
            self.assertTrue(slot_runs_on(MATIN, day, weekdays_only=False), day)
        # Le filtre de jours de la plage s'applique toujours en plus.
        mardi = SlotConfig("Mardi", time(6), time(10), days=frozenset({1}), panels=PANEL)
        self.assertFalse(slot_runs_on(mardi, 0, weekdays_only=True))
        self.assertTrue(slot_runs_on(mardi, 1, weekdays_only=True))

    def test_disabled_by_default_keeps_weekend_slots(self):
        # Sans l'option, rien ne change : une plage sans jours tourne le week-end.
        self.assertTrue(is_slot_active(MATIN, paris(*SAT, 7)))
        self.assertEqual(find_active_slot([MATIN, SOIR], paris(*SUN, 18)).slot.name, "Soir")
        self.assertEqual(find_next_slot([MATIN, SOIR], paris(*SAT, 12)).starts_at, paris(*SAT, 17))

    def test_weekend_inactive(self):
        for day in (SAT, SUN):
            for hour in (6, 7, 9, 17, 20):
                self.assertFalse(is_slot_active(MATIN, paris(*day, hour), weekdays_only=True))
                self.assertIsNone(find_active_slot([MATIN, SOIR], paris(*day, hour), weekdays_only=True))

    def test_weekdays_still_active(self):
        for day in (WED, FRI, MON):
            self.assertEqual(find_active_slot([MATIN, SOIR], paris(*day, 7), weekdays_only=True).slot.name,
                             "Matin")
            self.assertEqual(find_active_slot([MATIN, SOIR], paris(*day, 18), weekdays_only=True).slot.name,
                             "Soir")

    def test_bounds_around_weekend(self):
        # Vendredi 20:59 encore actif, lundi 06:00 de nouveau actif.
        self.assertTrue(is_slot_active(SOIR, paris(*FRI, 20, 59), weekdays_only=True))
        self.assertFalse(is_slot_active(SOIR, paris(*FRI, 21, 0), weekdays_only=True))
        self.assertFalse(is_slot_active(MATIN, paris(*SUN, 23, 59), weekdays_only=True))
        self.assertTrue(is_slot_active(MATIN, paris(*MON, 6, 0), weekdays_only=True))

    def test_overnight_slot_follows_start_day(self):
        # Commencée vendredi, la plage continue samedi après minuit ;
        # celle du dimanche soir ne commence pas, ni ne déborde sur lundi.
        self.assertTrue(is_slot_active(NUIT, paris(*FRI, 23), weekdays_only=True))
        self.assertTrue(is_slot_active(NUIT, paris(*SAT, 0, 30), weekdays_only=True))
        self.assertFalse(is_slot_active(NUIT, paris(*SAT, 23), weekdays_only=True))
        self.assertFalse(is_slot_active(NUIT, paris(*SUN, 0, 30), weekdays_only=True))
        self.assertFalse(is_slot_active(NUIT, paris(*SUN, 23), weekdays_only=True))
        self.assertFalse(is_slot_active(NUIT, paris(*MON, 0, 30), weekdays_only=True))
        self.assertTrue(is_slot_active(NUIT, paris(*MON, 22), weekdays_only=True))

    def test_ends_at_unchanged_on_weekdays(self):
        active = find_active_slot([MATIN, SOIR], paris(*FRI, 18), weekdays_only=True)
        self.assertEqual(active.ends_at, paris(*FRI, 21, 0))

    def test_forced_slot_ignores_weekend(self):
        # --force-slot et le bouton « Voir » montrent la plage quel que soit le jour.
        active = find_active_slot([MATIN, SOIR], paris(*SAT, 14), forced="Soir", weekdays_only=True)
        self.assertEqual(active.slot.name, "Soir")
        self.assertTrue(active.forced)
        self.assertIsNone(find_active_slot([MATIN], paris(*WED, 7), forced="aucune", weekdays_only=True))

    def test_next_slot_skips_weekend(self):
        cases = [
            (paris(*FRI, 21, 0), paris(*MON, 6, 0)),   # fin de la plage du vendredi soir
            (paris(*SAT, 7), paris(*MON, 6, 0)),
            (paris(*SUN, 23, 59), paris(*MON, 6, 0)),
            (paris(*FRI, 12), paris(*FRI, 17, 0)),     # vendredi : la plage du soir reste due
            (paris(*MON, 5, 59), paris(*MON, 6, 0)),
        ]
        for now, expected in cases:
            nxt = find_next_slot([MATIN, SOIR], now, weekdays_only=True)
            self.assertEqual((nxt.slot.name, nxt.starts_at), ("Matin" if expected.hour == 6 else "Soir", expected),
                             now)

    def test_weekend_only_slots_never_run(self):
        samedi = SlotConfig("Marché", time(9), time(12), days=frozenset({5}), panels=PANEL)
        self.assertFalse(is_slot_active(samedi, paris(*SAT, 10), weekdays_only=True))
        self.assertIsNone(find_next_slot([samedi], paris(*WED, 12), weekdays_only=True))
        self.assertEqual(find_next_slot([samedi], paris(*WED, 12)).starts_at, paris(*SAT, 9))


if __name__ == "__main__":
    unittest.main()
