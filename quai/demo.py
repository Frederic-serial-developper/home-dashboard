"""Fausses données pour le mode démo (``python3 -m quai --demo``).

Plutôt que de court-circuiter les services, on fournit une fausse fonction de
téléchargement qui renvoie des réponses au **format réel** des API (SIRI,
Navitia, Open-Meteo, référentiel des gares, Wikipédia). Toute la chaîne de lecture et
de filtrage est donc exercée, sans réseau ni clé.

Les horaires sont calés sur l'horloge (trains toutes les 15 min) pour que
l'affichage reste stable d'un rafraîchissement à l'autre.
"""

from __future__ import annotations

import math
from datetime import datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Tuple

from .http_client import HttpError

DEMO_API_KEY = "demo"

#: (code ligne, destination, minutes de passage dans l'heure, mission, voie)
_SERVICES: Tuple[Tuple[str, str, Tuple[int, ...], str, str], ...] = (
    ("C01741", "La Défense", (12, 27, 42, 57), "DEFI", "2"),
    ("C01741", "La Verrière", (5, 20, 35, 50), "VERI", "4"),
    ("C01736", "Paris Montparnasse", (3, 18, 33, 48), "PALO", "1"),
    ("C01736", "Rambouillet", (9, 39), "RAMI", "3"),
    ("C01736", "Dreux", (24,), "DOVA", "3"),
    ("C01736", "Plaisir - Grignon", (54,), "PEGU", "3"),
)

_STOPS = (
    {"zdaid": "43147", "zdaname": "La Verrière", "zdatown": "La Verrière", "zdatype": "railStation"},
    {"zdaid": "470549", "zdaname": "La Défense", "zdatown": "Puteaux", "zdatype": "railStation"},
    {"zdaid": "43238", "zdaname": "Gare Montparnasse", "zdatown": "Paris 15e", "zdatype": "railStation"},
)


def _iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _value(text: str) -> List[Dict[str, str]]:
    return [{"value": text}]


def stop_monitoring(now: datetime) -> Dict[str, Any]:
    """Réponse SIRI Lite plausible : tous les trains des lignes U et N, deux heures à venir."""
    visits = []
    start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    for code, destination, minutes, mission, platform in _SERVICES:
        upcoming = 0
        for hour in range(4):
            for minute in minutes:
                aimed = start + timedelta(hours=hour, minutes=minute)
                if aimed < now - timedelta(minutes=5) or aimed > now + timedelta(hours=2):
                    continue
                expected, status, at_stop = aimed, "onTime", False
                # Quelques situations à montrer : retard, suppression, train à quai.
                if code == "C01736" and destination == "Paris Montparnasse":
                    if upcoming == 0:
                        expected, status = aimed + timedelta(minutes=3), "delayed"
                    elif upcoming == 2:
                        status = "cancelled"
                if code == "C01741" and upcoming == 0 and 0 <= (aimed - now).total_seconds() <= 120:
                    at_stop = True
                if aimed >= now:
                    upcoming += 1
                call: Dict[str, Any] = {
                    "StopPointName": _value("Gare"),
                    "VehicleAtStop": at_stop,
                    "DestinationDisplay": _value(destination),
                    "AimedDepartureTime": _iso_z(aimed),
                    "ExpectedDepartureTime": _iso_z(expected),
                    "DepartureStatus": status,
                }
                if not (code == "C01736" and destination == "Dreux"):  # une voie inconnue
                    call["DeparturePlatformName"] = {"value": platform}
                visits.append({
                    "RecordedAtTime": _iso_z(now),
                    "ItemIdentifier": f"DEMO:{code}:{mission}:{aimed:%Y%m%d%H%M}",
                    "MonitoringRef": {"value": "STIF:StopPoint:Q:00000:"},
                    "MonitoredVehicleJourney": {
                        "LineRef": {"value": f"STIF:Line::{code}:"},
                        "DestinationName": _value(destination),
                        "JourneyNote": _value(mission),
                        "MonitoredCall": call,
                    },
                })
    return {"Siri": {"ServiceDelivery": {
        "ResponseTimestamp": _iso_z(now),
        "StopMonitoringDelivery": [{"ResponseTimestamp": _iso_z(now), "Status": "true",
                                    "MonitoredStopVisit": visits}],
    }}}


def line_reports(line_code: str, now: datetime) -> Dict[str, Any]:
    """Info trafic : ligne N avec des retards et des travaux (info), ligne U normale,
    plus une perturbation future. Avec ``traffic.only_delays``, seuls les retards s'affichent."""
    local = now.replace(tzinfo=None)
    fmt = "%Y%m%dT%H%M%S"
    future = {
        "id": "demo-future", "status": "future",
        "severity": {"name": "perturbée", "effect": "SIGNIFICANT_DELAYS"},
        "application_periods": [{"begin": (local + timedelta(days=3)).strftime(fmt),
                                 "end": (local + timedelta(days=4)).strftime(fmt)}],
        "messages": [{"text": "Mouvement social prévu", "channel": {"types": ["title"]}}],
    }
    disruptions = [future]
    if line_code == "C01736":
        disruptions.append({
            "id": "demo-delays", "status": "active", "cause": "perturbation",
            "severity": {"name": "perturbée", "effect": "OTHER_EFFECT"},
            "application_periods": [{"begin": (local - timedelta(minutes=30)).strftime(fmt),
                                     "end": (local + timedelta(hours=2)).strftime(fmt)}],
            "messages": [
                {"text": "Retards possibles entre Versailles et Rambouillet", "channel": {"types": ["title"]}},
                {"text": "<p>En raison d'un incident de signalisation à Trappes, des retards "
                         "de 10 à 15 minutes sont à prévoir.</p>",
                 "channel": {"types": ["web"]}},
            ],
        })
        disruptions.append({
            "id": "demo-works", "status": "active", "cause": "travaux",
            "severity": {"name": "information", "effect": "OTHER_EFFECT"},
            "application_periods": [{"begin": (local - timedelta(days=1)).strftime(fmt),
                                     "end": (local + timedelta(days=10)).strftime(fmt)}],
            "messages": [
                {"text": "Travaux : horaires modifiés le week-end", "channel": {"types": ["title"]}},
                {"text": "<p>En raison de travaux de modernisation des voies, les trains "
                         "circulent selon des horaires adaptés les samedis et dimanches."
                         "<br>Pensez à consulter vos horaires avant de partir.</p>",
                 "channel": {"types": ["web"]}},
            ],
        })
    return {"disruptions": disruptions, "line_reports": []}


def open_meteo(now: datetime) -> Dict[str, Any]:
    """Prévisions plausibles sur 7 jours, avec une courbe de température journalière."""
    local = now.replace(tzinfo=None)
    today = local.date()
    codes_cycle = (3, 2, 61, 1, 0, 80, 3, 45, 2, 63, 71, 95)
    hourly: Dict[str, List[Any]] = {"time": [], "temperature_2m": [], "weather_code": [],
                                    "precipitation_probability": [], "is_day": []}
    for h in range(7 * 24):
        moment = datetime.combine(today, time()) + timedelta(hours=h)
        temp = 6 + 4 * math.sin((moment.hour - 9) / 24 * 2 * math.pi) + (h // 24) % 3
        code = codes_cycle[(h // 3) % len(codes_cycle)]
        hourly["time"].append(moment.strftime("%Y-%m-%dT%H:%M"))
        hourly["temperature_2m"].append(round(temp, 1))
        hourly["weather_code"].append(code)
        hourly["precipitation_probability"].append(70 if code >= 51 else 10)
        hourly["is_day"].append(1 if 8 <= moment.hour < 17 else 0)
    daily: Dict[str, List[Any]] = {"time": [], "weather_code": [], "temperature_2m_max": [],
                                   "temperature_2m_min": [], "precipitation_probability_max": [],
                                   "sunrise": [], "sunset": []}
    day_codes = (3, 0, 61, 2, 71, 95, 1)
    for d in range(7):
        day = today + timedelta(days=d)
        daily["time"].append(day.isoformat())
        daily["weather_code"].append(day_codes[d])
        daily["temperature_2m_max"].append(9 + d % 3)
        daily["temperature_2m_min"].append(2 + d % 2)
        daily["precipitation_probability_max"].append(60 if day_codes[d] >= 51 else 10)
        daily["sunrise"].append(f"{day.isoformat()}T08:31")
        daily["sunset"].append(f"{day.isoformat()}T16:55")
    is_day = 1 if 8 <= local.hour < 17 else 0
    return {
        "current": {"time": local.strftime("%Y-%m-%dT%H:%M"), "temperature_2m": 8.2,
                    "apparent_temperature": 5.1, "relative_humidity_2m": 82, "is_day": is_day,
                    "weather_code": 3, "wind_speed_10m": 14.0},
        "hourly": hourly,
        "daily": daily,
    }


#: Quelques faits pour le mode démo (les mêmes chaque jour), au format de l'API Wikipédia.
_EPHEMERIS = (
    (1969, "Neil Armstrong et Buzz Aldrin (photo) marchent sur la Lune lors de la mission Apollo 11"),
    (1889, "inauguration de la tour Eiffel à Paris, à l'occasion de l'Exposition universelle."),
    (1837, "ouverture de la ligne de chemin de fer de Paris à Saint-Germain-en-Laye, la première de France "
           "conçue pour les voyageurs."),
    (1804, "Napoléon Bonaparte est sacré empereur des Français à Notre-Dame de Paris (tableau)."),
    (-44, "à Rome, Jules César est assassiné par des sénateurs."),
)


def onthisday() -> Dict[str, Any]:
    """Réponse « Éphéméride » de Wikipédia, avec renvois d'illustration et année négative."""
    return {"selected": [{"text": text, "year": year, "pages": []} for year, text in _EPHEMERIS]}


def make_demo_fetch(now: Callable[[], datetime]):
    """Renvoie une fonction de téléchargement qui répond sans réseau, selon l'URL demandée."""

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> Any:
        current = now()
        if "stop-monitoring" in url:
            return stop_monitoring(current)
        if "navitia/stop_points" in url:
            # Les départs de démo sont tous dans « Prochains passages » : rien à compléter.
            return {"context": {"timezone": "Europe/Paris"}, "departures": []}
        if "line_reports" in url:
            code = "C01736" if "C01736" in url else "C01741"
            return line_reports(code, current)
        if "open-meteo" in url:
            return open_meteo(current)
        if "onthisday" in url:
            return onthisday()
        if "zones-d-arrets" in url:
            return {"total_count": len(_STOPS), "results": list(_STOPS)}
        raise HttpError(f"URL inconnue en mode démo : {url}")

    return fetch
