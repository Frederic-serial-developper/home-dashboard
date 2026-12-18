"""Recherche de l'identifiant de zone d'arrêt (ZdAId) d'une gare.

L'API « Prochains passages » demande un identifiant numérique, pas un nom.
On le cherche dans le référentiel ouvert « Zones d'arrêt » d'IDFM (sans clé),
puis on le garde dans ``.cache/stops.json`` : la recherche n'est refaite qu'au
bout de :data:`StopResolver.CACHE_TTL_S` (30 jours), et l'ancien identifiant
reste utilisé si elle échoue.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .fileio import atomic_write_text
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

    :param cache_path: fichier JSON ``{nom normalisé: {"id": …, "resolved_at": epoch}}``
        (l'ancien format ``{nom normalisé: identifiant}`` est relu, comme expiré).
    """

    #: Après un échec réseau, on attend avant de réessayer (ne pas saturer le référentiel).
    RETRY_S = 60.0
    #: Une gare trouvée automatiquement est recherchée de nouveau au bout de 30 jours
    #: (référentiel corrigé, ou gare mal identifiée la première fois).
    CACHE_TTL_S = 30 * 86400.0

    def __init__(self, cache_path: Optional[Path], fetch: FetchJson,
                 clock: Callable[[], float] = time.time) -> None:
        self._path = cache_path
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        #: Nom normalisé → (identifiant, instant de la recherche).
        self._known: Dict[str, Tuple[str, float]] = self._read()
        self._failures: Dict[str, Tuple[float, Exception]] = {}

    def _read(self) -> Dict[str, Tuple[str, float]]:
        if not self._path or not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("Cache des gares illisible, il sera recréé : %s", self._path)
            return {}
        known: Dict[str, Tuple[str, float]] = {}
        for key, entry in (data.items() if isinstance(data, dict) else ()):
            if isinstance(entry, dict) and entry.get("id"):
                at = entry.get("resolved_at")
                known[str(key)] = (str(entry["id"]), float(at) if isinstance(at, (int, float)) else 0.0)
            elif isinstance(entry, (str, int)) and str(entry):
                known[str(key)] = (str(entry), 0.0)  # ancien format, sans date : à revérifier
        return known

    def _write(self) -> None:
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            data = {k: {"id": v[0], "resolved_at": v[1]} for k, v in self._known.items()}
            atomic_write_text(self._path, json.dumps(data, ensure_ascii=False, indent=2))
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
            now = self._clock()
            known = self._known.get(key)
            if known and now - known[1] < self.CACHE_TTL_S:
                return known[0]
            failure = self._failures.get(key)
            if failure and now - failure[0] < self.RETRY_S:
                if known:
                    return known[0]
                raise failure[1]
            try:
                areas = search_stop_areas(station, self._fetch)
                if not areas or score(station, areas[0]) == 0:
                    raise StopNotFound(f"Gare introuvable : « {station} »")
            except (HttpError, ValueError, StopNotFound) as exc:
                self._failures[key] = (now, exc)
                if known:
                    # Recherche périodique impossible : l'identifiant connu reste valable.
                    log.warning("Gare « %s » : nouvelle recherche impossible (%s), identifiant %s conservé",
                                station, exc, known[0])
                    return known[0]
                # Une fois par essai (au plus toutes les RETRY_S) : pas à chaque requête de l'écran.
                log.warning("Gare « %s » : recherche impossible (%s)", station, exc)
                raise
            best = areas[0]
            if known and known[0] != best.id:
                log.warning("Gare « %s » : zone d'arrêt %s remplacée par %s (%s, %s)",
                            station, known[0], best.id, best.name, best.town)
            else:
                log.info("Gare « %s » → zone d'arrêt %s (%s, %s)", station, best.id, best.name, best.town)
            self._known[key] = (best.id, now)
            self._failures.pop(key, None)
            self._write()
            return best.id
