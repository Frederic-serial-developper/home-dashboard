"""Météo : appel à Open-Meteo, lecture de la réponse, codes météo → libellés et icônes.

Open-Meteo est gratuit et sans clé. On lui demande les heures dans le fuseau
configuré : les dates renvoyées sont donc des heures locales sans décalage.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from .cache import TtlCache
from .config import Config
from .http_client import FetchJson, HttpError, RateLimited, build_url

log = logging.getLogger(__name__)

API_URL = "https://api.open-meteo.com/v1/forecast"
WEEKDAYS_SHORT = ("Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim")

#: Code météo WMO → (libellé français, famille d'icône).
#: Les familles « clear » et « partly » ont une variante jour et nuit.
WMO_CODES: Dict[int, Tuple[str, str]] = {
    0: ("Ciel dégagé", "clear"),
    1: ("Plutôt dégagé", "clear"),
    2: ("Partiellement nuageux", "partly"),
    3: ("Couvert", "cloudy"),
    45: ("Brouillard", "fog"),
    48: ("Brouillard givrant", "fog"),
    51: ("Bruine faible", "drizzle"),
    53: ("Bruine", "drizzle"),
    55: ("Bruine forte", "drizzle"),
    56: ("Bruine verglaçante", "drizzle"),
    57: ("Bruine verglaçante forte", "drizzle"),
    61: ("Pluie faible", "rain"),
    63: ("Pluie", "rain"),
    65: ("Pluie forte", "rain"),
    66: ("Pluie verglaçante", "rain"),
    67: ("Pluie verglaçante forte", "rain"),
    71: ("Neige faible", "snow"),
    73: ("Neige", "snow"),
    75: ("Neige forte", "snow"),
    77: ("Grains de neige", "snow"),
    80: ("Averses faibles", "rain"),
    81: ("Averses", "rain"),
    82: ("Averses violentes", "rain"),
    85: ("Averses de neige", "snow"),
    86: ("Fortes averses de neige", "snow"),
    95: ("Orage", "storm"),
    96: ("Orage avec grêle", "storm"),
    99: ("Orage avec forte grêle", "storm"),
}

HOURLY_COUNT = 12
DAILY_COUNT = 6


MSG_OFFLINE = "Connexion indisponible"
MSG_UNREADABLE = "Données météo illisibles"
MSG_BUSY = "Service météo saturé — nouvel essai plus tard"


def describe_error(error: Optional[Exception]) -> str:
    """Message court pour l'écran : coupure réseau, refus du service ou réponse illisible."""
    if isinstance(error, RateLimited):
        return MSG_BUSY
    if isinstance(error, HttpError):
        return MSG_OFFLINE if error.status is None else f"Service météo indisponible (HTTP {error.status})"
    return MSG_UNREADABLE if error is not None else MSG_OFFLINE


def condition(code: Optional[int], is_day: bool = True) -> Tuple[str, str]:
    """Renvoie (libellé, icône) pour un code WMO. Icônes : voir ``web/js/icons.js``."""
    label, family = WMO_CODES.get(int(code) if code is not None else -1, ("Conditions inconnues", "cloudy"))
    if family in ("clear", "partly"):
        family = f"{family}-{'day' if is_day else 'night'}"
    return label, family


def weather_url(config: Config) -> str:
    """URL Open-Meteo pour le lieu et le fuseau configurés."""
    return build_url(API_URL, {
        "latitude": f"{config.weather.latitude:.4f}",
        "longitude": f"{config.weather.longitude:.4f}",
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,is_day,weather_code,wind_speed_10m",
        "hourly": "temperature_2m,weather_code,precipitation_probability,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        "timezone": config.general.timezone,
        "forecast_days": 7,
    })


def _local(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _at(values: Optional[List[Any]], index: int) -> Any:
    if not values or index >= len(values):
        return None
    return values[index]


def _round(value: Any) -> Optional[int]:
    return None if value is None else int(round(float(value)))


def parse_forecast(payload: Any, now: datetime) -> Dict[str, Any]:
    """Transforme une réponse Open-Meteo en données d'affichage.

    :param now: heure courante dans le fuseau configuré ; elle détermine
        les heures et jours « à venir ».
    :raises ValueError: si la réponse n'a pas la forme attendue.
    """
    try:
        current = payload["current"]
        hourly = payload["hourly"]
        daily = payload["daily"]
        hour_times = [_local(t) for t in hourly["time"]]
        day_dates = [_local(t).date() for t in daily["time"]]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Réponse Open-Meteo inattendue") from exc

    local_now = now.replace(tzinfo=None)
    this_hour = local_now.replace(minute=0, second=0, microsecond=0)

    # Probabilité de pluie « sur l'heure » : celle du créneau horaire en cours.
    rain_now = None
    if this_hour in hour_times:
        rain_now = _at(hourly.get("precipitation_probability"), hour_times.index(this_hour))

    is_day = bool(current.get("is_day", 1))
    label, icon = condition(current.get("weather_code"), is_day)
    result: Dict[str, Any] = {
        "current": {
            "temp": current.get("temperature_2m"),
            "feels_like": current.get("apparent_temperature"),
            "humidity": current.get("relative_humidity_2m"),
            "wind_kmh": _round(current.get("wind_speed_10m")),
            "code": current.get("weather_code"),
            "icon": icon,
            "label": label,
            "is_day": is_day,
            "rain_prob": rain_now,
        },
        "hourly": [],
        "daily": [],
        "today": None,
        "sun": None,
    }

    # Heures à venir : à partir de l'heure pleine suivante (à 07:38 → 08h, 09h…).
    start = this_hour + timedelta(hours=1)
    for i, moment in enumerate(hour_times):
        if moment < start:
            continue
        code = _at(hourly.get("weather_code"), i)
        day_flag = _at(hourly.get("is_day"), i)
        _, hour_icon = condition(code, True if day_flag is None else bool(day_flag))
        result["hourly"].append({
            "time": moment.strftime("%H:%M"),
            "temp": _round(_at(hourly.get("temperature_2m"), i)),
            "icon": hour_icon,
            "rain_prob": _at(hourly.get("precipitation_probability"), i),
        })
        if len(result["hourly"]) >= HOURLY_COUNT:
            break

    for i, day in enumerate(day_dates):
        code = _at(daily.get("weather_code"), i)
        label_d, icon_d = condition(code, True)
        entry = {
            "date": day.isoformat(),
            "weekday": WEEKDAYS_SHORT[day.weekday()],
            "min": _round(_at(daily.get("temperature_2m_min"), i)),
            "max": _round(_at(daily.get("temperature_2m_max"), i)),
            "icon": icon_d,
            "label": label_d,
            "rain_prob": _at(daily.get("precipitation_probability_max"), i),
        }
        if day == local_now.date():
            result["today"] = entry
            sunrise, sunset = _at(daily.get("sunrise"), i), _at(daily.get("sunset"), i)
            if sunrise and sunset:
                result["sun"] = {"sunrise": _local(sunrise).strftime("%H:%M"),
                                 "sunset": _local(sunset).strftime("%H:%M")}
        elif day > local_now.date() and len(result["daily"]) < DAILY_COUNT:
            result["daily"].append(entry)
    return result


class WeatherService:
    """Fournit la météo à l'interface, avec cache et conservation en cas d'erreur.

    :param fetch: fonction de téléchargement (remplaçable dans les tests).
    :param now: horloge renvoyant l'heure courante avec fuseau.
    :param refresh_wait_s: rechargement en arrière-plan (voir :class:`~quai.cache.TtlCache`).
    """

    def __init__(self, config: Config, fetch: FetchJson, now: Callable[[], datetime],
                 cache_clock: Optional[Callable[[], float]] = None,
                 refresh_wait_s: Optional[float] = None) -> None:
        self._config = config
        self._fetch = fetch
        self._now = now
        kwargs: Dict[str, Any] = {"clock": cache_clock} if cache_clock else {}
        if refresh_wait_s is not None:
            kwargs["wait_s"] = refresh_wait_s
        # Après un échec, nouvel essai au bout d'une minute plutôt que 10.
        self._cache: TtlCache[Any] = TtlCache(config.refresh.weather_s, retry_s=60, label="Météo", logger=log,
                                              **kwargs)

    def _load(self) -> Any:
        payload = self._fetch(weather_url(self._config), {}, 10.0)
        parse_forecast(payload, self._now())  # valide la réponse avant de la garder
        return payload

    def refresh(self) -> None:
        """Force un rechargement au prochain accès."""
        self._cache.invalidate()

    def snapshot(self, ahead_s: float = 0.0) -> Dict[str, Any]:
        """Données pour ``GET /api/weather``.

        :param ahead_s: rechargement anticipé (préchargement, voir :class:`~quai.cache.TtlCache`).
        """
        result = self._cache.get(self._load, ahead_s)
        tz = self._config.tz
        if result.value is None:
            return {"updated_at": None, "stale": False, "error": describe_error(result.error),
                    "location": self._config.weather.name}
        data = parse_forecast(result.value, self._now())
        data.update({
            "updated_at": datetime.fromtimestamp(result.updated_at, tz).isoformat(),
            "stale": result.stale,
            "error": None,
            "location": self._config.weather.name,
        })
        return data

    def reconfigure(self, config: Config) -> None:
        """Remplace la configuration (réglages modifiés depuis l'admin)."""
        self._config = config

    def health(self) -> Dict[str, Any]:
        """État de la source pour ``/api/health``."""
        return _health(self._cache, self._config)


def _health(cache: TtlCache, config: Config) -> Dict[str, Any]:
    state = cache.peek()
    return {
        "last_success": (datetime.fromtimestamp(state.updated_at, config.tz).isoformat()
                         if state.updated_at else None),
        "last_error": str(state.error) if state.error else None,
    }
