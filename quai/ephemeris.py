"""Éphéméride : faits marquants survenus à la date du jour, d'après Wikipédia.

Source : la sélection « Éphéméride » de la page d'accueil de Wikipédia en français
(API REST, gratuite et sans clé). Une demi-douzaine de faits par jour, choisis par
les contributeurs ; textes sous licence CC BY-SA.

Les faits ne changent qu'avec la date : un appel par jour suffit (avec un nouvel
essai de temps en temps si le premier échoue).
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

from .cache import TtlCache
from .config import Config
from .http_client import FetchJson

log = logging.getLogger(__name__)

API_URL = "https://fr.wikipedia.org/api/rest_v1/feed/onthisday/selected/{month:02d}/{day:02d}"

#: Les faits du jour sont gardés 6 heures, puis rechargés (au cas où la page a été corrigée).
TTL_S = 6 * 3600
#: Après un échec, nouvel essai au bout de 5 minutes.
RETRY_S = 300

MSG_OFFLINE = "Éphéméride indisponible"

#: Renvois vers l'illustration de la page d'accueil, sans objet ici : « (photo) », « (tableau) »…
_MEDIA_RE = re.compile(
    r"\s*\((?:photo|photographie|image|illustration|tableau|peinture|portrait|miniature|gravure|"
    r"dessin|carte|affiche|statue|sculpture|buste|médaille|vitrail|fresque|timbre|logo|"
    r"ci-contre|ci-dessus|ci-dessous)(?:\s+ci-contre)?\)",
    re.IGNORECASE,
)
_SPACES_RE = re.compile(r"[ \t\r\n]+")


def ephemeris_url(day: date) -> str:
    """URL de la sélection du jour (seuls le mois et le jour comptent)."""
    return API_URL.format(month=day.month, day=day.day)


def clean_text(text: str) -> str:
    """Texte prêt à afficher : sans renvoi d'illustration, majuscule initiale, point final."""
    text = _MEDIA_RE.sub("", text)
    text = _SPACES_RE.sub(" ", text).strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    if text[-1] not in ".!?…»":
        text += "."
    return text


def year_label(year: int) -> str:
    """« 1642 », ou « 44 av. J.-C. » pour une année négative."""
    return f"{-year} av. J.-C." if year < 0 else str(year)


def parse_events(payload: Any) -> List[Dict[str, Any]]:
    """Transforme la réponse Wikipédia en faits, du plus récent au plus ancien.

    :raises ValueError: si la réponse n'a pas la forme attendue.
    """
    try:
        raw = payload["selected"]
        if not isinstance(raw, list):
            raise TypeError
    except (KeyError, TypeError) as exc:
        raise ValueError("Réponse Wikipédia inattendue") from exc
    events = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        year, text = item.get("year"), item.get("text")
        if not isinstance(year, int) or isinstance(year, bool) or not isinstance(text, str):
            continue
        text = clean_text(text)
        if text:
            events.append({"year": year, "year_label": year_label(year), "text": text})
    events.sort(key=lambda e: e["year"], reverse=True)
    return events


class EphemerisService:
    """Fournit les faits du jour à l'interface, avec un cache par date.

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
        self._cache_kwargs: Dict[str, Any] = {"clock": cache_clock} if cache_clock else {}
        if refresh_wait_s is not None:
            self._cache_kwargs["wait_s"] = refresh_wait_s
        self._lock = threading.Lock()
        self._day: Optional[date] = None
        self._cache: TtlCache[List[Dict[str, Any]]] = self._new_cache()

    def _new_cache(self) -> TtlCache[List[Dict[str, Any]]]:
        return TtlCache(TTL_S, retry_s=RETRY_S, max_backoff_s=3600, label="Éphéméride", logger=log,
                        **self._cache_kwargs)

    def _cache_for(self, day: date) -> TtlCache[List[Dict[str, Any]]]:
        # Nouveau jour : les faits de la veille ne valent plus, on repart d'un cache vide.
        with self._lock:
            if day != self._day:
                self._day = day
                self._cache = self._new_cache()
            return self._cache

    def refresh(self) -> None:
        """Force un rechargement au prochain accès."""
        self._cache.invalidate()

    def snapshot(self, ahead_s: float = 0.0) -> Dict[str, Any]:
        """Données pour ``GET /api/ephemeris``.

        :param ahead_s: rechargement anticipé (préchargement, voir :class:`~quai.cache.TtlCache`).
        """
        if not self._config.ephemeris.enabled:
            return {"enabled": False, "date": None, "events": [], "error": None}
        today = self._now().date()
        result = self._cache_for(today).get(
            lambda: parse_events(self._fetch(ephemeris_url(today), {}, 10.0)), ahead_s)
        return {
            "enabled": True,
            "date": today.isoformat(),
            "events": result.value or [],
            "error": MSG_OFFLINE if result.value is None and result.error is not None else None,
            "source": "Wikipédia",
        }

    def reconfigure(self, config: Config) -> None:
        """Remplace la configuration (réglages modifiés depuis l'admin)."""
        self._config = config

    def health(self) -> Dict[str, Any]:
        """État de la source pour ``/api/health``."""
        state = self._cache.peek()
        tz = self._config.tz
        return {
            "last_success": datetime.fromtimestamp(state.updated_at, tz).isoformat() if state.updated_at else None,
            "last_error": str(state.error) if state.error else None,
        }

