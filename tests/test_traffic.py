"""Tests de quai.traffic sur une réponse « Messages info trafic » enregistrée."""

import unittest

from helpers import load_fixture, paris

from quai.traffic import (
    DISRUPTED,
    INFO,
    NORMAL,
    disruption_level,
    is_active,
    is_delay_or_cancellation,
    is_equipment_outage,
    parse_line_reports,
    strip_html,
)

NOW = paris(2026, 12, 9, 7, 38)


class TrafficTest(unittest.TestCase):
    def setUp(self):
        self.payload = load_fixture("line_reports_n.json")

    def test_active_disruption_level(self):
        report = parse_line_reports(self.payload, NOW)
        self.assertEqual(report.level, DISRUPTED)
        self.assertEqual(report.messages[0].level, DISRUPTED)
        self.assertEqual(report.messages[0].title, "Ligne N : trafic interrompu entre Plaisir et Rambouillet")
        self.assertIn("Reprise estimée : 10h00.", report.messages[0].text)

    def test_future_and_past_ignored_and_duplicates_removed(self):
        report = parse_line_reports(self.payload, NOW)
        texts = [m.text for m in report.messages]
        self.assertEqual(len(texts), 2)
        self.assertNotIn("Mouvement social", texts)
        self.assertNotIn("Ancien incident", texts)

    def test_info_level(self):
        payload = {"disruptions": [d for d in self.payload["disruptions"] if d["id"] == "d-works"]}
        report = parse_line_reports(payload, NOW)
        self.assertEqual(report.level, INFO)
        self.assertEqual(report.messages[0].text, "Travaux : horaires modifiés le week-end.")
        self.assertEqual(report.messages[0].title, report.messages[0].text)

    def test_normal_level(self):
        report = parse_line_reports({"disruptions": []}, NOW)
        self.assertEqual(report.to_dict(), {"level": NORMAL, "messages": [], "upcoming": []})

    def test_disrupted_by_severity_name(self):
        self.assertEqual(disruption_level({"severity": {"name": "Bloquante", "effect": "UNKNOWN_EFFECT"}}), DISRUPTED)
        self.assertEqual(disruption_level({"severity": {"effect": "SIGNIFICANT_DELAYS"}}), DISRUPTED)
        self.assertEqual(disruption_level({}), INFO)

    def test_active_from_periods_when_no_status(self):
        disruption = {"application_periods": [{"begin": "20261209T070000", "end": "20261209T080000"}]}
        self.assertTrue(is_active(disruption, NOW))
        self.assertFalse(is_active(disruption, paris(2026, 12, 9, 8, 0)))
        self.assertFalse(is_active({"application_periods": []}, NOW))

    def test_strip_html(self):
        html = "<p>Ligne&nbsp;N&#160;: <b>travaux</b><br/>du 1er au 3&nbsp;mai</p><p></p>"
        self.assertEqual(strip_html(html), "Ligne N : travaux\ndu 1er au 3 mai")
        self.assertEqual(strip_html(""), "")

    def test_only_delays_drops_works_and_information(self):
        report = parse_line_reports(self.payload, NOW, only_delays=True)
        self.assertEqual(report.level, DISRUPTED)
        self.assertEqual([m.title for m in report.messages],
                         ["Ligne N : trafic interrompu entre Plaisir et Rambouillet"])

    def test_only_delays_normal_when_nothing_left(self):
        payload = {"disruptions": [d for d in self.payload["disruptions"] if d["id"].startswith("d-works")]}
        self.assertEqual(parse_line_reports(payload, NOW, only_delays=True).level, NORMAL)
        self.assertEqual(parse_line_reports(payload, NOW).level, INFO)

    def test_delay_detected_by_effect(self):
        for effect in ("NO_SERVICE", "REDUCED_SERVICE", "significant_delays"):
            self.assertTrue(is_delay_or_cancellation({"severity": {"effect": effect}}), effect)
        # L'effet l'emporte, même pour des travaux.
        self.assertTrue(is_delay_or_cancellation({"cause": "travaux", "severity": {"effect": "NO_SERVICE"}}))

    def test_equipment_outage_ignored(self):
        # Forme réelle publiée par IDFM pour une panne d'ascenseur.
        lift = {"tags": ["Ascenseur"], "cause": "perturbation", "category": "Incidents",
                "severity": {"name": "perturbée", "effect": "SIGNIFICANT_DELAYS"},
                "messages": [{"text": "LA DEFENSE Panne de l'ascenseur situé Souterrain <> Quais 2/4"}]}
        self.assertTrue(is_equipment_outage(lift))
        self.assertFalse(is_delay_or_cancellation(lift))
        self.assertEqual(disruption_level(lift), INFO)
        self.assertFalse(is_equipment_outage({"tags": []}))
        self.assertFalse(is_equipment_outage({}))

        lift["status"] = "active"
        payload = {"disruptions": [lift]}
        self.assertEqual(parse_line_reports(payload, NOW, only_delays=True).level, NORMAL)
        self.assertEqual(parse_line_reports(payload, NOW).level, INFO)

    def test_delay_detected_by_text(self):
        def disruption(text, **extra):
            return {"severity": {"effect": "OTHER_EFFECT"}, "messages": [{"text": text}], **extra}

        for text in ("<p>Retards de 10&nbsp;min</p>", "Trains SUPPRIMÉS entre A et B",
                     "Trafic interrompu", "Le train 123 ne circule pas", "Train annulé"):
            self.assertTrue(is_delay_or_cancellation(disruption(text, cause="perturbation")), text)
        self.assertFalse(is_delay_or_cancellation(disruption("Ascenseur hors service en gare")))
        self.assertFalse(is_delay_or_cancellation(disruption("Nouveaux horaires à partir du 15")))
        self.assertFalse(is_delay_or_cancellation({}))

    def test_works_ignored_even_with_delay_words(self):
        works = {"cause": "travaux", "messages": [{"text": "Trains supprimés le week-end"}]}
        self.assertFalse(is_delay_or_cancellation(works))
        works_category = {"category": "Travaux", "messages": [{"text": "Retards possibles"}]}
        self.assertFalse(is_delay_or_cancellation(works_category))

    def test_upcoming_works_announced(self):
        # Interruption du soir publiée « future » : annoncée sans changer le niveau.
        evening = paris(2026, 12, 14, 19, 19)
        works = {
            "id": "w", "status": "future", "cause": "travaux",
            "severity": {"effect": "SIGNIFICANT_DELAYS"},
            "application_periods": [{"begin": "20261215T225700", "end": "20261216T021300"},
                                    {"begin": "20261214T225700", "end": "20261215T021300"},
                                    {"begin": "20261209T225700", "end": "20261210T021300"}],
            "messages": [{"text": "<p>Le trafic est interrompu entre La Verrière et La Défense.</p>"}],
        }
        report = parse_line_reports({"disruptions": [works]}, evening, only_delays=True)
        self.assertEqual(report.level, NORMAL)
        self.assertEqual(report.messages, ())
        self.assertEqual(len(report.upcoming), 1)
        upcoming = report.upcoming[0]
        self.assertEqual((upcoming.start, upcoming.works, upcoming.level), ("22:57", True, DISRUPTED))
        self.assertIn("interrompu", upcoming.text)
        self.assertEqual(report.to_dict()["upcoming"][0]["start"], "22:57")

    def test_upcoming_outside_window_or_equipment_ignored(self):
        far = {"status": "future", "severity": {"effect": "NO_SERVICE"},
               "application_periods": [{"begin": "20261210T080000", "end": "20261210T090000"}],
               "messages": [{"text": "Trafic interrompu demain"}]}
        lift = {"status": "future", "tags": ["Ascenseur"],
                "application_periods": [{"begin": "20261209T090000", "end": "20261209T100000"}],
                "messages": [{"text": "Panne d'un ascenseur"}]}
        strike = {"status": "future", "cause": "perturbation", "severity": {"effect": "REDUCED_SERVICE"},
                  "application_periods": [{"begin": "20261209T170000", "end": "20261209T200000"}],
                  "messages": [{"text": "Mouvement social : trains supprimés"}]}
        report = parse_line_reports({"disruptions": [far, lift, strike]}, NOW)
        self.assertEqual([(u.start, u.works) for u in report.upcoming], [("17:00", False)])

    def test_malformed(self):
        with self.assertRaises(ValueError):
            parse_line_reports([], NOW)


if __name__ == "__main__":
    unittest.main()
