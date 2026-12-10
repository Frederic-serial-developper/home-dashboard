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
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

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


@dataclass(frozen=True)
class TrafficMessage:
    """Un message d'info trafic prêt à afficher (texte brut)."""

    title: str
    text: str
    level: str

    def to_dict(self) -> Dict[str, str]:
        return {"title": self.title, "text": self.text, "level": self.level}


@dataclass(frozen=True)
class TrafficReport:
    """État du trafic d'une ligne : niveau global et messages en cours."""

    level: str = NORMAL
    messages: Tuple[TrafficMessage, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {"level": self.level, "messages": [m.to_dict() for m in self.messages]}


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


def _parse_navitia_time(text: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.strptime(text or "", "%Y%m%dT%H%M%S")
    except ValueError:
        return None


def is_active(disruption: Dict[str, Any], now: datetime) -> bool:
    """Vrai si la perturbation est en cours.

    Le champ ``status`` fait foi s'il est présent ; sinon on regarde si ``now``
    (heure locale) tombe dans une des périodes d'application.
    """
    status = disruption.get("status")
    if status:
        return status == "active"
    local_now = now.replace(tzinfo=None)
    for period in disruption.get("application_periods") or []:
        begin = _parse_navitia_time(period.get("begin"))
        end = _parse_navitia_time(period.get("end"))
        if begin and begin <= local_now and (end is None or local_now < end):
            return True
    return False


def is_equipment_outage(disruption: Dict[str, Any]) -> bool:
    """Vrai si la perturbation concerne un équipement en gare (ascenseur, escalier mécanique…)."""
    tags = normalize(" ".join(str(t) for t in disruption.get("tags") or []))
    return any(word in tags for word in EQUIPMENT_TAG_WORDS)


def disruption_level(disruption: Dict[str, Any]) -> str:
    """``disrupted`` pour une interruption ou forte perturbation, ``info`` sinon.

    Une panne d'équipement en gare reste ``info``, quelle que soit sa gravité déclarée.
    """
    if is_equipment_outage(disruption):
        return INFO
    severity = disruption.get("severity") or {}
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
    severity = disruption.get("severity") or {}
    if str(severity.get("effect", "")).upper() in DELAY_EFFECTS:
        return True
    context = normalize(f"{disruption.get('cause', '')} {disruption.get('category', '')}")
    if any(word in context for word in WORKS_WORDS):
        return False
    text = normalize(" ".join(strip_html(str(m.get("text", "")))
                              for m in disruption.get("messages") or [] if isinstance(m, dict)))
    return any(keyword in text for keyword in DELAY_KEYWORDS)


def _messages_by_channel(disruption: Dict[str, Any]) -> Tuple[str, str]:
    """Renvoie (titre, texte) à partir des messages de la perturbation."""
    title, text, fallback = "", "", ""
    for message in disruption.get("messages") or []:
        content = strip_html(str(message.get("text", "")))
        if not content:
            continue
        channel = message.get("channel") or {}
        types = [str(t).lower() for t in channel.get("types") or []]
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


def parse_line_reports(payload: Any, now: datetime, only_delays: bool = False) -> TrafficReport:
    """Construit l'état du trafic à partir d'une réponse ``line_reports``.

    Les perturbations futures ou passées sont ignorées ; les messages identiques
    (même texte) ne sont affichés qu'une fois ; les plus graves viennent en premier.
    Avec ``only_delays``, seuls les retards et suppressions sont gardés
    (voir :func:`is_delay_or_cancellation`).
    """
    if not isinstance(payload, dict):
        raise ValueError("Réponse info trafic inattendue")
    seen = set()
    messages: List[TrafficMessage] = []
    for disruption in payload.get("disruptions") or []:
        if not isinstance(disruption, dict) or not is_active(disruption, now):
            continue
        if only_delays and not is_delay_or_cancellation(disruption):
            continue
        title, text = _messages_by_channel(disruption)
        key = normalize(text or title)
        if not key or key in seen:
            continue
        seen.add(key)
        messages.append(TrafficMessage(title, text, disruption_level(disruption)))
    messages.sort(key=lambda m: -_RANK[m.level])
    level = messages[0].level if messages else NORMAL
    return TrafficReport(level, tuple(messages))
