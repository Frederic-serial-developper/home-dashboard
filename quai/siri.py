"""Lecture des réponses « Prochains passages » (SIRI Lite, ``stop-monitoring``) de PRIM.

Structure utile d'une réponse (simplifiée) ::

    Siri.ServiceDelivery.StopMonitoringDelivery[].MonitoredStopVisit[]
        .ItemIdentifier
        .MonitoredVehicleJourney
            .LineRef.value                     "STIF:Line::C01741:"
            .DestinationName[].value           "La Défense"
            .JourneyNote[].value               "DEFI"   (code mission)
            .MonitoredCall
                .AimedDepartureTime            "2026-12-09T06:42:00.000Z"
                .ExpectedDepartureTime
                .DepartureStatus               onTime | delayed | cancelled | …
                .DeparturePlatformName.value   "2"
                .VehicleAtStop                 true / false

Les heures sont en UTC ; elles sont converties dans le fuseau configuré.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_LINE_CODE_RE = re.compile(r"C\d{5}")
_FRACTION_RE = re.compile(r"\.(\d+)")


class SiriError(Exception):
    """Réponse inutilisable (format inattendu ou erreur signalée par le service)."""


@dataclass(frozen=True)
class Departure:
    """Un départ de train depuis la gare surveillée."""

    id: str
    expected: datetime
    aimed: Optional[datetime]
    status: str  # on_time | delayed | cancelled | unknown
    delay_min: int
    destination: str
    platform: Optional[str] = None
    mission: Optional[str] = None
    at_stop: bool = False
    line_code: Optional[str] = None

    def to_dict(self, tz: tzinfo) -> Dict[str, Any]:
        """Représentation JSON pour l'interface (heures avec décalage horaire)."""
        return {
            "id": self.id,
            "expected": self.expected.astimezone(tz).isoformat(),
            "aimed": self.aimed.astimezone(tz).isoformat() if self.aimed else None,
            "delay_min": self.delay_min,
            "status": self.status,
            "platform": self.platform,
            "mission": self.mission,
            "destination": self.destination,
            "at_stop": self.at_stop,
        }


@dataclass
class ParseResult:
    """Résultat du filtrage d'une réponse pour une carte."""

    departures: List[Departure] = field(default_factory=list)
    #: Faux si aucun train ne portait l'identifiant de ligne attendu (repli sur la destination).
    line_filter_applied: bool = True


# ─────────────────────────── Outils de lecture ───────────────────────────


def normalize(text: str) -> str:
    """Minuscules, sans accents, ponctuation remplacée par des espaces.

    >>> normalize("Paris-Montparnasse Défense")
    'paris montparnasse defense'
    """
    decomposed = unicodedata.normalize("NFKD", text or "")
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    cleaned = re.sub(r"[^a-z0-9]+", " ", no_accents.lower())
    return cleaned.strip()


def extract_line_code(ref: Optional[str]) -> Optional[str]:
    """``"STIF:Line::C01741:"`` → ``"C01741"``."""
    match = _LINE_CODE_RE.search(ref or "")
    return match.group(0) if match else None


def parse_datetime(text: Optional[str]) -> Optional[datetime]:
    """Lit une date ISO 8601 (``Z`` et fractions de seconde acceptés). Toujours avec fuseau."""
    if not text or not isinstance(text, str):
        return None
    cleaned = text.strip().replace("Z", "+00:00")
    # Python < 3.11 n'accepte que 3 ou 6 chiffres après la virgule.
    cleaned = _FRACTION_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), cleaned, count=1)
    try:
        value = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _text(node: Any) -> Optional[str]:
    """Extrait le texte d'un champ SIRI : ``{"value": …}``, liste de tels objets, ou texte."""
    if node is None:
        return None
    if isinstance(node, str):
        return node.strip() or None
    if isinstance(node, list):
        for item in node:
            value = _text(item)
            if value:
                return value
        return None
    if isinstance(node, dict):
        return _text(node.get("value"))
    return None


def stop_visits(payload: Any) -> List[Dict[str, Any]]:
    """Renvoie la liste brute des ``MonitoredStopVisit`` d'une réponse.

    :raises SiriError: si la réponse n'a pas la structure SIRI attendue, ou si le
        service signale une erreur sans renvoyer de passage.
    """
    try:
        deliveries = payload["Siri"]["ServiceDelivery"]["StopMonitoringDelivery"]
    except (KeyError, TypeError) as exc:
        raise SiriError("Réponse « Prochains passages » inattendue") from exc
    if not isinstance(deliveries, list):
        raise SiriError("Réponse « Prochains passages » inattendue")
    visits: List[Dict[str, Any]] = []
    errors: List[str] = []
    for delivery in deliveries:
        if not isinstance(delivery, dict):
            continue
        visits.extend(v for v in delivery.get("MonitoredStopVisit") or [] if isinstance(v, dict))
        condition = delivery.get("ErrorCondition")
        if condition:
            errors.append(_text(condition.get("ErrorInformation", {}).get("ErrorText"))
                          or _text(condition.get("ErrorText")) or "erreur inconnue")
    if not visits and errors:
        raise SiriError(f"Erreur du service : {errors[0]}")
    return visits


def _visit_to_departure(visit: Dict[str, Any]) -> Optional[Departure]:
    journey = visit.get("MonitoredVehicleJourney") or {}
    call = journey.get("MonitoredCall") or {}
    # Un train qui termine ici n'a pas d'heure de départ : on se rabat sur l'arrivée.
    aimed = parse_datetime(call.get("AimedDepartureTime")) or parse_datetime(call.get("AimedArrivalTime"))
    expected = (parse_datetime(call.get("ExpectedDepartureTime"))
                or parse_datetime(call.get("ExpectedArrivalTime")) or aimed)
    if expected is None:
        return None
    statuses = {str(call.get("DepartureStatus", "")).lower(), str(call.get("ArrivalStatus", "")).lower()}
    if "cancelled" in statuses:
        status, delay = "cancelled", 0
    elif aimed is None:
        status, delay = "unknown", 0
    else:
        seconds = (expected - aimed).total_seconds()
        delay = int((seconds + 30) // 60) if seconds > 0 else 0
        status = "delayed" if delay > 0 else "on_time"
    destination = (_text(journey.get("DestinationName")) or _text(call.get("DestinationDisplay"))
                   or _text(journey.get("DirectionName")) or "")
    platform = _text(call.get("DeparturePlatformName")) or _text(call.get("ArrivalPlatformName"))
    mission = _text(journey.get("JourneyNote")) or None
    ident = (_text(visit.get("ItemIdentifier"))
             or _text((journey.get("FramedVehicleJourneyRef") or {}).get("DatedVehicleJourneyRef"))
             or f"{extract_line_code(_text(journey.get('LineRef')))}-{(aimed or expected).isoformat()}")
    return Departure(
        id=ident,
        expected=expected,
        aimed=aimed,
        status=status,
        delay_min=delay,
        destination=destination,
        platform=platform,
        mission=mission,
        at_stop=bool(call.get("VehicleAtStop", False)),
        line_code=extract_line_code(_text(journey.get("LineRef"))),
    )


def all_departures(payload: Any) -> List[Departure]:
    """Tous les départs lisibles de la réponse, sans filtre ni tri."""
    result = []
    for visit in stop_visits(payload):
        departure = _visit_to_departure(visit)
        if departure is not None:
            result.append(departure)
    return result


def matches_destination(destination: str, keywords: Sequence[str]) -> bool:
    """Vrai si la destination contient l'un des mots-clés (sans accents ni majuscules).

    Une liste vide accepte toutes les destinations.
    """
    if not keywords:
        return True
    target = normalize(destination)
    return any(normalize(k) in target for k in keywords if normalize(k))


def filter_departures(
    departures: Iterable[Departure],
    *,
    line_code: Optional[str],
    destination_match: Sequence[str],
    now: datetime,
    limit: int = 8,
    past_tolerance_s: int = 60,
) -> ParseResult:
    """Garde les départs de la bonne ligne et direction, à venir, triés par heure.

    - Si aucun départ ne porte ``line_code`` (identifiant erroné ou format changé),
      le filtre de ligne est ignoré (``line_filter_applied = False``).
    - Un départ disparaît ``past_tolerance_s`` secondes après son heure
      (heure prévue pour un train supprimé).
    """
    candidates = list(departures)
    codes = {d.line_code for d in candidates}
    apply_line = bool(line_code) and line_code in codes
    if line_code and not apply_line and not candidates:
        apply_line = True  # réponse vide : rien à signaler
    threshold = now - timedelta(seconds=past_tolerance_s)

    kept: Dict[str, Departure] = {}
    for dep in candidates:
        if apply_line and dep.line_code != line_code:
            continue
        if not matches_destination(dep.destination, destination_match):
            continue
        reference = dep.aimed if dep.status == "cancelled" and dep.aimed else dep.expected
        if reference < threshold:
            continue
        kept.setdefault(dep.id, dep)

    ordered = sorted(kept.values(), key=_sort_key)
    return ParseResult(ordered[:limit], line_filter_applied=apply_line)


def _sort_key(dep: Departure) -> datetime:
    return dep.aimed if dep.status == "cancelled" and dep.aimed else dep.expected


def parse_departures(
    payload: Any,
    *,
    line_code: Optional[str],
    destination_match: Sequence[str],
    now: datetime,
    limit: int = 8,
) -> ParseResult:
    """Lecture + filtrage en une étape (voir :func:`filter_departures`)."""
    return filter_departures(
        all_departures(payload),
        line_code=line_code,
        destination_match=destination_match,
        now=now,
        limit=limit,
    )


def summarize(payload: Any) -> List[Tuple[Optional[str], str, int]]:
    """Pour ``--check`` : (code ligne, destination, nombre de départs), triés."""
    counts: Dict[Tuple[Optional[str], str], int] = {}
    for dep in all_departures(payload):
        key = (dep.line_code, dep.destination)
        counts[key] = counts.get(key, 0) + 1
    return sorted(((k[0], k[1], n) for k, n in counts.items()), key=lambda r: (r[0] or "", r[1]))
