"""Lecture des messages d'info trafic (API PRIM « Messages info trafic v2 », ``line_reports``).

La réponse suit le format Navitia ::

    disruptions[]
        .id
        .status                  active | future | past
        .application_periods[]   {"begin": "20261209T050000", "end": "…"}  (heure locale)
        .severity.effect         NO_SERVICE | REDUCED_SERVICE | SIGNIFICANT_DELAYS | …
        .severity.name           ex. « bloquante », « perturbée », « information »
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


def disruption_level(disruption: Dict[str, Any]) -> str:
    """``disrupted`` pour une interruption ou forte perturbation, ``info`` sinon."""
    severity = disruption.get("severity") or {}
    if str(severity.get("effect", "")).upper() in DISRUPTED_EFFECTS:
        return DISRUPTED
    name = normalize(str(severity.get("name", "")))
    if any(word in name for word in DISRUPTED_SEVERITY_WORDS):
        return DISRUPTED
    return INFO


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


def parse_line_reports(payload: Any, now: datetime) -> TrafficReport:
    """Construit l'état du trafic à partir d'une réponse ``line_reports``.

    Les perturbations futures ou passées sont ignorées ; les messages identiques
    (même texte) ne sont affichés qu'une fois ; les plus graves viennent en premier.
    """
    if not isinstance(payload, dict):
        raise ValueError("Réponse info trafic inattendue")
    seen = set()
    messages: List[TrafficMessage] = []
    for disruption in payload.get("disruptions") or []:
        if not isinstance(disruption, dict) or not is_active(disruption, now):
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
