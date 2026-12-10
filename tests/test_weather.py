"""Tests de quai.weather sur une vraie réponse Open-Meteo (Paris, 9 décembre 2026 à 19:45)."""

import unittest

from helpers import FakeClock, FakeFetch, fixed_now, load_fixture, make_config, paris

from quai.http_client import HttpError, RateLimited
from quai.weather import WMO_CODES, WeatherService, condition, describe_error, parse_forecast, weather_url

NOW = paris(2026, 12, 9, 19, 47)


class ConditionTest(unittest.TestCase):
    def test_all_codes_have_label_and_known_icon(self):
        icons = {"clear-day", "clear-night", "partly-day", "partly-night", "cloudy", "fog",
                 "drizzle", "rain", "snow", "storm"}
        for code in WMO_CODES:
            for is_day in (True, False):
                label, icon = condition(code, is_day)
                self.assertTrue(label)
                self.assertIn(icon, icons, code)

    def test_day_night_variants(self):
        self.assertEqual(condition(0, True), ("Ciel dégagé", "clear-day"))
        self.assertEqual(condition(0, False)[1], "clear-night")
        self.assertEqual(condition(2, False), ("Partiellement nuageux", "partly-night"))
        self.assertEqual(condition(61, False), ("Pluie faible", "rain"))

    def test_unknown_code(self):
        self.assertEqual(condition(42), ("Conditions inconnues", "cloudy"))
        self.assertEqual(condition(None)[1], "cloudy")


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.data = parse_forecast(load_fixture("open_meteo.json"), NOW)

    def test_current(self):
        current = self.data["current"]
        self.assertEqual(current["temp"], 11.1)
        self.assertEqual(current["feels_like"], 9.3)
        self.assertEqual(current["humidity"], 87)
        self.assertEqual(current["wind_kmh"], 10)
        self.assertEqual(current["label"], "Averses faibles")
        self.assertFalse(current["is_day"])
        self.assertIsNotNone(current["rain_prob"])

    def test_next_hours_start_at_next_full_hour(self):
        hourly = self.data["hourly"]
        self.assertEqual(len(hourly), 12)
        self.assertEqual([h["time"] for h in hourly[:6]], ["20:00", "21:00", "22:00", "23:00", "00:00", "01:00"])
        self.assertIsInstance(hourly[0]["temp"], int)

    def test_daily_starts_tomorrow(self):
        daily = self.data["daily"]
        self.assertEqual(len(daily), 6)
        self.assertEqual(daily[0]["date"], "2026-12-10")
        self.assertEqual(daily[0]["weekday"], "Jeu")
        self.assertLessEqual(daily[0]["min"], daily[0]["max"])
        self.assertEqual(self.data["today"]["date"], "2026-12-09")

    def test_sun(self):
        self.assertEqual(self.data["sun"], {"sunrise": "08:31", "sunset": "16:53"})

    def test_morning_window(self):
        data = parse_forecast(load_fixture("open_meteo.json"), paris(2026, 12, 10, 7, 38))
        self.assertEqual(data["hourly"][0]["time"], "08:00")
        self.assertEqual(data["daily"][0]["weekday"], "Ven")

    def test_malformed(self):
        with self.assertRaises(ValueError):
            parse_forecast({"current": {}}, NOW)

    def test_url(self):
        url = weather_url(make_config())
        self.assertIn("latitude=48.7636", url)
        self.assertIn("timezone=Europe%2FParis", url)


class ServiceTest(unittest.TestCase):
    def test_cache_and_stale(self):
        clock = FakeClock()
        fetch = FakeFetch({"open-meteo": load_fixture("open_meteo.json")})
        service = WeatherService(make_config(), fetch, fixed_now(NOW), cache_clock=clock)
        first = service.snapshot()
        self.assertFalse(first["stale"])
        service.snapshot()
        self.assertEqual(fetch.count("open-meteo"), 1)  # cache de 10 min

        clock.advance(601)
        fetch.routes["open-meteo"] = HttpError("Connexion impossible")
        stale = service.snapshot()
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["current"]["temp"], 11.1)
        self.assertEqual(stale["updated_at"], first["updated_at"])
        self.assertIn("Connexion", service.health()["last_error"])

    def test_no_data_at_startup(self):
        fetch = FakeFetch({"open-meteo": HttpError("Connexion impossible")})
        service = WeatherService(make_config(), fetch, fixed_now(NOW), cache_clock=FakeClock())
        data = service.snapshot()
        self.assertEqual(data["error"], "Connexion indisponible")
        self.assertIsNone(data["updated_at"])

    def test_error_messages(self):
        # Avant : toujours « Connexion indisponible », même pour une réponse illisible.
        cases = ((HttpError("Connexion impossible"), "Connexion indisponible"),
                 (HttpError("HTTP 503", status=503), "Service météo indisponible (HTTP 503)"),
                 (RateLimited("429", status=429), "Service météo saturé — nouvel essai plus tard"),
                 ({"inattendu": True}, "Données météo illisibles"))
        for response, expected in cases:
            fetch = FakeFetch({"open-meteo": response})
            service = WeatherService(make_config(), fetch, fixed_now(NOW), cache_clock=FakeClock())
            self.assertEqual(service.snapshot()["error"], expected, response)
        self.assertEqual(describe_error(None), "Connexion indisponible")

    def test_refresh_forces_reload(self):
        fetch = FakeFetch({"open-meteo": load_fixture("open_meteo.json")})
        service = WeatherService(make_config(), fetch, fixed_now(NOW), cache_clock=FakeClock())
        service.snapshot()
        service.refresh()
        service.snapshot()
        self.assertEqual(fetch.count("open-meteo"), 2)


if __name__ == "__main__":
    unittest.main()
