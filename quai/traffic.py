"""Lecture des messages d'info trafic (API PRIM « Messages info trafic v2 », ``line_reports``).

La réponse suit le format Navitia ::

    disruptions[]
        .id
        .status                  active | future | past
        .cause                   ex. « perturbation », « travaux »
        .application_periods[]   {"begin": "20261209T050000", "end": "…"}  (heure locale)
        .severity.effect         NO_SERVICE | REDUCED_SERVICE | SIGNIFICANT_DELAYS | …
        .severity.name           ex. « bloquante », « perturbée », « information »
        .tags[]                  ex. « Ascenseur » (pannes d'équipement en gare)
        .messages[]              {"text": "<p>…</p>", "channel": {"types": ["web"], …}}
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .siri import normalize

NORMAL, INFO, DISRUPTED = "normal", "info", "disrupted"
_RANK = {NORMAL: 0, INFO: 1, DISRUPTED: 2}

#: Effets qui correspondent à « trafic interrompu ou fortement perturbé ».
DISRUPTED_EFFECTS = {"NO_SERVICE", "REDUCED_SERVICE", "SIGNIFICANT_DELAYS"}
#: Mots qui, dans le nom de la gravité, signalent une perturbation forte.
DISRUPTED_SEVERITY_WORDS = ("bloquant", "interrompu")

#: Effets qui suffisent à classer un message comme retard ou suppression.
DELAY_EFFECTS = DISRUPTED_EFFECTS
#: Expressions (texte normalisé : minuscules, sans accents) qui signalent un
#: retard ou une suppression dans le texte d'un message.
DELAY_KEYWORDS = (
    "retard",
    "supprim",
    "interromp",
    "interruption",
    "annul",
    "ne circule pas",
    "ne circulent pas",
    "ne circulera pas",
    "ne circuleront pas",
    "trafic perturbe",
    "trafic tres perturbe",
)
#: Causes ou catégories correspondant à des travaux programmés.
WORKS_WORDS = ("travaux",)
#: Tags (normalisés) des pannes d'équipement en gare. IDFM les publie avec
#: l'effet SIGNIFICANT_DELAYS alors qu'elles ne retardent aucun train.
EQUIPMENT_TAG_WORDS = ("ascenseur", "escalator", "escalier")
#: Une perturbation à venir est annoncée si elle commence dans ce délai.
UPCOMING_WINDOW = timedelta(hours=12)
#: Fuseau des heures Navitia d'IDFM (``application_periods``), quel que soit celui de l'écran.
NAVITIA_TZ = ZoneInfo("Europe/Paris")


@dataclass(frozen=True)
class TrafficMessage:
    """Un message d'info trafic prêt à afficher (texte brut)."""

    title: str
    text: str
    level: str

    def to_dict(self) -> Dict[str, str]:
        return {"title": self.title, "text": self.text, "level": self.level}


@dataclass(frozen=True)
class UpcomingDisruption:
    """Une perturbation qui n'a pas encore commencé (« travaux prévus à 22:57 »)."""

    title: str
    text: str
    level: str
    start: str  # heure locale « HH:MM »
    works: bool  # travaux programmés
    tomorrow: bool = False  # commence le lendemain (« prévus demain à 05:00 »)

    def to_dict(self) -> Dict[str, Any]:
        return {"title": self.title, "text": self.text, "level": self.level,
                "start": self.start, "works": self.works, "tomorrow": self.tomorrow}


@dataclass(frozen=True)
class TrafficReport:
    """État du trafic d'une ligne : niveau global, messages en cours et à venir."""

    level: str = NORMAL
    messages: Tuple[TrafficMessage, ...] = ()
    upcoming: Tuple[UpcomingDisruption, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {"level": self.level, "messages": [m.to_dict() for m in self.messages],
                "upcoming": [u.to_dict() for u in self.upcoming]}


class _TextExtractor(HTMLParser):
    """Convertit du HTML simple en texte, en gardant les retours à la ligne."""

    _BREAKS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def strip_html(html_text: str) -> str:
    """Supprime les balises HTML et normalise les espaces et lignes vides."""
    parser = _TextExtractor()
    parser.feed(html_text or "")
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _parse_navitia_time(text: Any) -> Optional[datetime]:
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, "%Y%m%dT%H%M%S")
    except ValueError:
        return None


def _navitia_now(now: datetime) -> datetime:
    """``now`` à l'heure de Paris, sans fuseau : comparable aux heures Navitia."""
    return now.astimezone(NAVITIA_TZ).replace(tzinfo=None) if now.tzinfo else now


def _periods(disruption: Dict[str, Any]) -> List[Dict[str, Any]]:
    periods = disruption.get("application_periods")
    return [p for p in periods if isinstance(p, dict)] if isinstance(periods, list) else []


def _dict(node: Any) -> Dict[str, Any]:
    return node if isinstance(node, dict) else {}


def _messages(disruption: Dict[str, Any]) -> List[Dict[str, Any]]:
    messages = disruption.get("messages")
    return [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []


def is_active(disruption: Dict[str, Any], now: datetime) -> bool:
    """Vrai si la perturbation est en cours.

    Le champ ``status`` fait foi s'il est présent ; sinon on regarde si ``now``
    (heure locale) tombe dans une des périodes d'application.
    """
    status = disruption.get("status")
    if status:
        return status == "active"
    local_now = _navitia_now(now)
    for period in _periods(disruption):
        begin = _parse_navitia_time(period.get("begin"))
        end = _parse_navitia_time(period.get("end"))
        if begin and begin <= local_now and (end is None or local_now < end):
            return True
    return False


def next_start(disruption: Dict[str, Any], now: datetime) -> Optional[datetime]:
    """Début (heure de Paris, sans fuseau) de la prochaine période d'application, après ``now``."""
    local_now = _navitia_now(now)
    starts = [begin for period in _periods(disruption)
              for begin in [_parse_navitia_time(period.get("begin"))]
              if begin and begin > local_now]
    return min(starts, default=None)


def is_works(disruption: Dict[str, Any]) -> bool:
    """Vrai si la perturbation est liée à des travaux programmés."""
    context = normalize(f"{disruption.get('cause', '')} {disruption.get('category', '')}")
    if any(word in context for word in WORKS_WORDS):
        return True
    text = normalize(" ".join(strip_html(str(m.get("text", ""))) for m in _messages(disruption)))
    return "travaux" in text


def is_equipment_outage(disruption: Dict[str, Any]) -> bool:
    """Vrai si la perturbation concerne un équipement en gare (ascenseur, escalier mécanique…)."""
    tags = disruption.get("tags")
    tags = normalize(" ".join(str(t) for t in tags) if isinstance(tags, list) else "")
    return any(word in tags for word in EQUIPMENT_TAG_WORDS)


def disruption_level(disruption: Dict[str, Any]) -> str:
    """``disrupted`` pour une interruption ou forte perturbation, ``info`` sinon.

    Une panne d'équipement en gare reste ``info``, quelle que soit sa gravité déclarée.
    """
    if is_equipment_outage(disruption):
        return INFO
    severity = _dict(disruption.get("severity"))
    if str(severity.get("effect", "")).upper() in DISRUPTED_EFFECTS:
        return DISRUPTED
    name = normalize(str(severity.get("name", "")))
    if any(word in name for word in DISRUPTED_SEVERITY_WORDS):
        return DISRUPTED
    return INFO


def is_delay_or_cancellation(disruption: Dict[str, Any]) -> bool:
    """Vrai si la perturbation concerne des retards ou des suppressions de trains.

    Gardée si son effet est une interruption, une réduction de service ou des
    retards importants ; sinon, si elle n'est pas liée à des travaux et que
    son texte parle de retard, de suppression ou d'interruption. Les données
    IDFM renseignant souvent mal ``severity.effect``, le texte sert de filet.
    Les pannes d'équipement en gare (voir :func:`is_equipment_outage`) sont
    toujours écartées.
    """
    if is_equipment_outage(disruption):
        return False
    severity = _dict(disruption.get("severity"))
    if str(severity.get("effect", "")).upper() in DELAY_EFFECTS:
        return True
    context = normalize(f"{disruption.get('cause', '')} {disruption.get('category', '')}")
    if any(word in context for word in WORKS_WORDS):
        return False
    text = normalize(" ".join(strip_html(str(m.get("text", ""))) for m in _messages(disruption)))
    return any(keyword in text for keyword in DELAY_KEYWORDS)


def _messages_by_channel(disruption: Dict[str, Any]) -> Tuple[str, str]:
    """Renvoie (titre, texte) à partir des messages de la perturbation."""
    title, text, fallback = "", "", ""
    for message in _messages(disruption):
        content = strip_html(str(message.get("text", "")))
        if not content:
            continue
        channel = _dict(message.get("channel"))
        types = channel.get("types")
        types = [str(t).lower() for t in types] if isinstance(types, list) else []
        name = normalize(str(channel.get("name", "")))
        if not title and ("title" in types or "titre" in name):
            title = content
        elif not text and ("web" in types or "web" in name):
            text = content
        fallback = fallback or content
    if not text:
        text = fallback
    if not title:
        title = text.split("\n", 1)[0][:120]
    return title, text


def _display_time(navitia_time: datetime, now: datetime) -> datetime:
    """Heure Navitia (Paris) convertie dans le fuseau de ``now``, pour l'affichage."""
    if now.tzinfo is None:
        return navitia_time
    return navitia_time.replace(tzinfo=NAVITIA_TZ).astimezone(now.tzinfo)


def parse_line_reports(payload: Any, now: datetime, only_delays: bool = False) -> TrafficReport:
    """Construit l'état du trafic à partir d'une réponse ``line_reports``.

    Les perturbations passées sont ignorées ; celles qui commencent dans les
    :data:`UPCOMING_WINDOW` à venir sont gardées à part (``upcoming``), les plus
    proches d'abord ; les messages identiques (même texte) ne sont affichés
    qu'une fois ; les plus graves viennent en premier. Avec ``only_delays``,
    seuls les retards et suppressions sont gardés (voir
    :func:`is_delay_or_cancellation`). Les pannes d'équipement ne sont jamais
    annoncées à l'avance.
    """
    if not isinstance(payload, dict):
        raise ValueError("Réponse info trafic inattendue")
    disruptions = payload.get("disruptions")
    if not isinstance(disruptions, list):
        disruptions = []
    navitia_now = _navitia_now(now)
    seen = set()
    messages: List[TrafficMessage] = []
    upcoming: List[Tuple[datetime, UpcomingDisruption]] = []
    for disruption in disruptions:
        if not isinstance(disruption, dict):
            continue
        active = is_active(disruption, now)
        start = None if active else next_start(disruption, now)
        if not active and (start is None or start - navitia_now > UPCOMING_WINDOW
                           or disruption.get("status") == "past" or is_equipment_outage(disruption)):
            continue
        if only_delays and not is_delay_or_cancellation(disruption):
            continue
        title, text = _messages_by_channel(disruption)
        key = normalize(text or title)
        if not key or key in seen:
            continue
        seen.add(key)
        level = disruption_level(disruption)
        if active:
            messages.append(TrafficMessage(title, text, level))
        else:
            shown = _display_time(start, now)
            upcoming.append((start, UpcomingDisruption(title, text, level, shown.strftime("%H:%M"),
                                                       is_works(disruption), shown.date() > now.date())))
    messages.sort(key=lambda m: -_RANK[m.level])
    upcoming.sort(key=lambda item: item[0])
    level = messages[0].level if messages else NORMAL
    return TrafficReport(level, tuple(messages), tuple(u for _, u in upcoming))
