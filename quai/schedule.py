"""Calcul de la plage horaire active et de la prochaine plage.

Fonctions pures : elles reçoivent l'heure courante (``datetime`` avec fuseau)
et la liste des plages, et ne font aucun appel extérieur.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional, Sequence

from .config import SlotConfig

#: Valeur de ``--force-slot`` qui force l'affichage hors plage.
FORCE_NONE = "aucune"


@dataclass(frozen=True)
class ActiveSlot:
    """Plage en cours et heure à laquelle elle se termine."""

    slot: SlotConfig
    ends_at: datetime
    forced: bool = False


@dataclass(frozen=True)
class NextSlot:
    """Prochaine plage à venir et heure à laquelle elle commence."""

    slot: SlotConfig
    starts_at: datetime


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _at(day: date, t: time, tz) -> datetime:
    return datetime.combine(day, t, tzinfo=tz)


def is_slot_active(slot: SlotConfig, now: datetime) -> bool:
    """Vrai si ``début ≤ heure < fin`` et que le jour est autorisé.

    Pour une plage qui passe minuit (ex. 22:00 → 01:00), la partie après minuit
    appartient au jour où la plage a commencé : le filtre de jours s'applique
    donc à la veille.
    """
    t = now.hour * 60 + now.minute
    start, end = _minutes(slot.start), _minutes(slot.end)
    weekday = now.weekday()
    if start < end:
        return start <= t < end and slot.applies_on(weekday)
    if t >= start:
        return slot.applies_on(weekday)
    if t < end:
        return slot.applies_on((weekday - 1) % 7)
    return False


def _end_of(slot: SlotConfig, now: datetime) -> datetime:
    """Prochaine occurrence de l'heure de fin de la plage après ``now``."""
    end = _at(now.date(), slot.end, now.tzinfo)
    if end <= now:
        end += timedelta(days=1)
    return end


def find_active_slot(
    slots: Sequence[SlotConfig], now: datetime, forced: Optional[str] = None
) -> Optional[ActiveSlot]:
    """Renvoie la plage active, la première de la liste en cas de chevauchement.

    :param forced: nom d'une plage à afficher quelle que soit l'heure
        (option ``--force-slot``), insensible à la casse. La valeur spéciale
        :data:`FORCE_NONE` force l'absence de plage (disposition « Ambiance »).
    """
    if forced and forced.lower() == FORCE_NONE:
        return None
    if forced:
        for slot in slots:
            if slot.name.lower() == forced.lower():
                return ActiveSlot(slot, _end_of(slot, now), forced=True)
        return None
    for slot in slots:
        if is_slot_active(slot, now):
            return ActiveSlot(slot, _end_of(slot, now))
    return None


def find_next_slot(
    slots: Sequence[SlotConfig], now: datetime, horizon_days: int = 8
) -> Optional[NextSlot]:
    """Renvoie la plage qui commence le plus tôt strictement après ``now``."""
    best: Optional[NextSlot] = None
    for offset in range(horizon_days + 1):
        day = now.date() + timedelta(days=offset)
        for slot in slots:
            if not slot.applies_on(day.weekday()):
                continue
            starts_at = _at(day, slot.start, now.tzinfo)
            if starts_at > now and (best is None or starts_at < best.starts_at):
                best = NextSlot(slot, starts_at)
        if best is not None:
            # Les jours suivants commencent forcément plus tard.
            return best
    return best
