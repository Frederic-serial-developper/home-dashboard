"""Recherche de l'identifiant de zone d'arrêt (ZdAId) d'une gare.

L'API « Prochains passages » demande un identifiant numérique, pas un nom.
On le cherche dans le référentiel ouvert « Zones d'arrêt » d'IDFM (sans clé),
puis on le garde dans ``.cache/stops.json`` : la recherche n'a lieu qu'une fois.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .http_client import FetchJson, HttpError, build_url
from .siri import normalize

log = logging.getLogger(__name__)

ZONES_URL = "https://data.iledefrance-mobilites.fr/api/explore/v2.1/catalog/datasets/zones-d-arrets/records"
RAIL_TYPE = "railStation"

#: Mots trop courants pour distinguer une gare (« Gare Montparnasse » ≈ « Paris Montparnasse »).
_STOP_WORDS = {"la", "le", "les", "de", "du", "des", "d", "l", "gare", "paris", "station", "sur", "en"}


class StopNotFound(Exception):
    """Aucune gare ne correspond au nom configuré."""


@dataclass(frozen=True)
class StopArea:
    """Une zone d'arrêt du référentiel IDFM."""

    id: str
    name: str
    town: str
    type: str


def _tokens(name: str) -> List[str]:
    words = normalize(name).split()
    significant = [w for w in words if w not in _STOP_WORDS and len(w) > 1]
    return significant or words


def _quote(text: str) -> str:
    return text.replace("\\", " ").replace('"', " ")


def search_stop_areas(name: str, fetch: FetchJson, rail_only: bool = True, limit: int = 50) -> List[StopArea]:
    """Cherche les zones d'arrêt dont le nom contient un des mots significatifs de ``name``.

    Les résultats sont triés du plus pertinent au moins pertinent (voir :func:`score`).
    """
    tokens = _tokens(name)
    if not tokens:
        return []
    clauses = " or ".join(f'search(zdaname, "{_quote(t)}")' for t in tokens)
    where = f"({clauses})"
    if rail_only:
        where = f'zdatype="{RAIL_TYPE}" and {where}'
    url = build_url(ZONES_URL, {"where": where, "limit": limit,
                                "select": "zdaid,zdaname,zdatown,zdatype"})
    payload = fetch(url, {}, 15.0)
    areas = parse_stop_areas(payload)
    return sorted(areas, key=lambda a: (-score(name, a), len(a.name)))


def parse_stop_areas(payload: Any) -> List[StopArea]:
    """Lit la réponse du référentiel (API Opendatasoft v2.1)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Réponse du référentiel des zones d'arrêt inattendue")
    areas = []
    for record in payload["results"]:
        if isinstance(record, dict) and record.get("zdaid"):
            areas.append(StopArea(str(record["zdaid"]), str(record.get("zdaname", "")),
                                  str(record.get("zdatown", "")), str(record.get("zdatype", ""))))
    return areas


def score(query: str, area: StopArea) -> int:
    """Pertinence d'une zone : longueur cumulée des mots de la requête présents dans son nom.

    Les mots longs pèsent plus : « Montparnasse » l'emporte sur « Paris ».
    Un nom identique (sans accents) reçoit un bonus.
    """
    name_words = set(normalize(area.name).split())
    value = sum(len(t) for t in _tokens(query) if t in name_words)
    if normalize(area.name) == normalize(query):
        value += 100
    return value


class StopResolver:
    """Donne l'identifiant de zone d'arrêt d'une gare, avec cache sur disque.

    :param cache_path: fichier JSON ``{nom normalisé: identifiant}``.
    """

    #: Après un échec réseau, on attend avant de réessayer (ne pas saturer le référentiel).
    RETRY_S = 60.0

    def __init__(self, cache_path: Optional[Path], fetch: FetchJson,
                 clock: Callable[[], float] = time.time) -> None:
        self._path = cache_path
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._known: Dict[str, str] = self._read()
        self._failures: Dict[str, Tuple[float, Exception]] = {}

    def _read(self) -> Dict[str, str]:
        if not self._path or not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            log.warning("Cache des gares illisible, il sera recréé : %s", self._path)
            return {}

    def _write(self) -> None:
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._known, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError as exc:
            log.warning("Impossible d'écrire %s : %s", self._path, exc)

    def resolve(self, station: str, configured_id: str = "") -> str:
        """Renvoie l'identifiant de la gare.

        :raises StopNotFound: la gare n'existe pas dans le référentiel.
        :raises HttpError: le référentiel est injoignable (nouvel essai plus tard).
        """
        if configured_id:
            return configured_id
        key = normalize(station)
        with self._lock:
            if key in self._known:
                return self._known[key]
            failure = self._failures.get(key)
            if failure and self._clock() - failure[0] < self.RETRY_S:
                raise failure[1]
            try:
                areas = search_stop_areas(station, self._fetch)
            except (HttpError, ValueError) as exc:
                self._failures[key] = (self._clock(), exc)
                raise
            if not areas or score(station, areas[0]) == 0:
                error = StopNotFound(f"Gare introuvable : « {station} »")
                self._failures[key] = (self._clock(), error)
                raise error
            best = areas[0]
            log.info("Gare « %s » → zone d'arrêt %s (%s, %s)", station, best.id, best.name, best.town)
            self._known[key] = best.id
            self._failures.pop(key, None)
            self._write()
            return best.id
