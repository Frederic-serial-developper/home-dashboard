"""Outils communs aux tests : configuration type, faux téléchargements, horloge figée."""

from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

from quai.config import Config, parse_config

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROJECT = Path(__file__).resolve().parent.parent
PARIS = ZoneInfo("Europe/Paris")

#: Équivalent en dictionnaire de config.example.toml (les tests tournent sans tomllib).
BASE_CONFIG: Dict[str, Any] = {
    "general": {"port": 8080, "timezone": "Europe/Paris"},
    "prim": {"api_key": "test-key-123456"},
    "weather": {"name": "Maurepas", "latitude": 48.7636, "longitude": 1.9206},
    "night_mode": {"enabled": True, "start": "23:00", "end": "06:30"},
    "lines": {
        "U": {"label": "Ligne U", "line_ref": "C01741", "color": "#B90845"},
        "N": {"label": "Ligne N", "line_ref": "C01736", "color": "#00A88F"},
    },
    "slots": [
        {"name": "Matin", "start": "06:00", "end": "10:00", "panels": [
            {"line": "U", "station": "La Verrière", "stop_area_id": "43147",
             "direction": "La Défense", "destination_match": ["Defense"]},
            {"line": "N", "station": "La Verrière", "stop_area_id": "43147",
             "direction": "Paris Montparnasse", "destination_match": ["Montparnasse"]},
        ]},
        {"name": "Soir", "start": "17:00", "end": "21:00", "panels": [
            {"line": "U", "station": "La Défense", "direction": "La Verrière",
             "destination_match": ["Verriere"]},
            {"line": "N", "station": "Paris Montparnasse", "direction": "Rambouillet",
             "destination_match": ["Rambouillet", "Verriere"]},
        ]},
    ],
}


def make_config(**overrides: Any) -> Config:
    """Configuration type ; ``overrides`` remplace des sections entières."""
    data = copy.deepcopy(BASE_CONFIG)
    data.update(copy.deepcopy(overrides))
    return parse_config(data, environ={})


def load_fixture(name: str) -> Any:
    """Charge une réponse d'API enregistrée."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def paris(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    """Raccourci : date et heure à Paris."""
    return datetime(year, month, day, hour, minute, second, tzinfo=PARIS)


class FakeFetch:
    """Faux téléchargement : renvoie une réponse (ou lève une erreur) selon un motif d'URL."""

    def __init__(self, routes: Optional[Dict[str, Any]] = None) -> None:
        self.routes: Dict[str, Any] = routes or {}
        self.calls: List[Tuple[str, Mapping[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> Any:
        self.calls.append((url, dict(headers)))
        for pattern, response in self.routes.items():
            if pattern in url:
                if isinstance(response, Exception):
                    raise response
                return response() if callable(response) else response
        raise AssertionError(f"Appel inattendu : {url}")

    def count(self, pattern: str) -> int:
        return sum(1 for url, _ in self.calls if pattern in url)


class FakeClock:
    """Horloge manipulable (secondes epoch) pour les caches."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def fixed_now(moment: datetime) -> Callable[[], datetime]:
    return lambda: moment
