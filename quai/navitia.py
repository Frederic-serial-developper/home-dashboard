"""Lecture des départs Navitia de PRIM : complément de « Prochains passages ».

« Prochains passages » (SIRI) ne publie pas, ou seulement au dernier moment, les
trains qui partent de leur terminus (U à La Défense, N à Paris Montparnasse) : il
n'y montre que les trains qui arrivent. Navitia, lui, part des horaires prévus et
les corrige avec le temps réel quand il en a. Il sert donc de complément quand
« Prochains passages » donne trop peu de départs pour une carte.

Le point d'arrêt Navitia porte l'identifiant de la zone d'arrêt SIRI :
``stop_point:IDFM:monomodalStopPlace:<ZdAId>``, aucune correspondance à chercher.

Structure utile d'une réponse (simplifiée) ::

    context.timezone                          "Europe/Paris"
    departures[]
        .display_informations
            .direction                        "La Verrière (La Verrière)"
            .headsign                         "VERI"   (code mission)
            .trip_short_name                  "165347" (numéro du train)
        .stop_date_time
            .departure_date_time              "20261216T175900"  (heure locale)
            .base_departure_date_time         heure prévue
            .data_freshness                   realtime | base_schedule
        .links[]                              {"type": "vehicle_journey", "id": …}
"""

from __future__ import annotations

import re
from datetime import datetime, tzinfo
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .siri import Departure

#: Assez pour garder 8 départs dans une direction quand la gare en dessert plusieurs
#: (à Montparnasse, un train N sur trois environ va vers Rambouillet).
DEPARTURES_COUNT = 30
DEFAULT_TZ = ZoneInfo("Europe/Paris")

_CITY_RE = re.compile(r"\s*\([^()]*\)\s*$")


class NavitiaError(ValueError):
    """Réponse Navitia inutilisable."""


def departures_url(base_url: str, stop_area_id: str, line_code: str, count: int = DEPARTURES_COUNT) -> str:
    """URL des prochains départs d'une ligne depuis une zone d'arrêt (identifiant SIRI ``ZdAId``)."""
    return (f"{base_url}/v2/navitia/stop_points/stop_point%3AIDFM%3AmonomodalStopPlace%3A{stop_area_id}"
            f"/lines/line%3AIDFM%3A{line_code}/departures"
            f"?count={count}&data_freshness=realtime&depth=0&disable_geojson=true")


def _dict(node: Any) -> Dict[str, Any]:
    return node if isinstance(node, dict) else {}


def _time(text: Any, tz: tzinfo) -> Optional[datetime]:
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, "%Y%m%dT%H%M%S").replace(tzinfo=tz)
    except ValueError:
        return None


def _timezone(payload: Dict[str, Any]) -> tzinfo:
    name = _dict(payload.get("context")).get("timezone")
    if isinstance(name, str) and name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return DEFAULT_TZ


def clean_direction(text: str) -> str:
    """``"La Défense (Puteaux)"`` → ``"La Défense"`` : la commune entre parenthèses est retirée."""
    return _CITY_RE.sub("", text or "").strip()


def parse_departures(payload: Any, line_code: str) -> List[Departure]:
    """Départs lisibles de la réponse, sans filtre ni tri.

    Les départs sans temps réel (``base_schedule``) ont le statut ``unknown`` :
    l'écran les montre comme les autres, sans retard annoncé.

    :param line_code: code de la ligne demandée (``C01741``), repris dans chaque départ.
    :raises NavitiaError: si la réponse n'a pas la structure attendue.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("departures"), list):
        raise NavitiaError("Réponse « départs » Navitia inattendue")
    tz = _timezone(payload)
    result: List[Departure] = []
    for item in payload["departures"]:
        item = _dict(item)
        info = _dict(item.get("display_informations"))
        stop_time = _dict(item.get("stop_date_time"))
        expected = _time(stop_time.get("departure_date_time"), tz)
        if expected is None:
            continue
        aimed = _time(stop_time.get("base_departure_date_time"), tz) or expected
        if stop_time.get("data_freshness") == "realtime":
            seconds = (expected - aimed).total_seconds()
            delay = int((seconds + 30) // 60) if seconds > 0 else 0
            status = "delayed" if delay > 0 else "on_time"
        else:
            delay, status = 0, "unknown"
        journey = next((link.get("id") for link in item.get("links") or []
                        if isinstance(link, dict) and link.get("type") == "vehicle_journey"), None)
        number = info.get("trip_short_name")
        ident = f"navitia-{journey or number or line_code}-{aimed.strftime('%Y%m%dT%H%M')}"
        result.append(Departure(
            id=ident,
            expected=expected,
            aimed=aimed,
            status=status,
            delay_min=delay,
            destination=clean_direction(str(info.get("direction") or "")),
            platform=None,
            mission=(str(info.get("headsign")).strip() or None) if info.get("headsign") else None,
            at_stop=False,
            line_code=line_code,
        ))
    return result
