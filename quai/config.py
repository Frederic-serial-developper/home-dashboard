"""Lecture et validation du fichier de configuration ``config.toml``.

Toutes les erreurs sont signalées au démarrage par une :class:`ConfigError`
dont le message indique le champ en cause (ex. ``slots[0].start``), afin que
l'utilisateur puisse corriger son fichier sans lire le code.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:  # tomllib fait partie de la bibliothèque standard depuis Python 3.11.
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - seulement sur un vieux Python
    tomllib = None  # type: ignore[assignment]

#: Variable d'environnement qui, si elle est définie, remplace la clé du fichier.
ENV_API_KEY = "QUAI_PRIM_API_KEY"

#: Abréviations de jours acceptées dans ``days``, dans l'ordre de ``date.weekday()``.
DAY_NAMES: Tuple[str, ...] = ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")

#: Thèmes de l'écran : (identifiant, nom affiché, description pour l'admin). Seule liste
#: des thèmes : l'admin la reçoit du serveur ; le dessin de chacun est dans ``web/js/theme.js``.
THEME_CHOICES: Tuple[Tuple[str, str, str], ...] = (
    ("classique", "Classique", "Fond sombre, halo aux couleurs de la météo"),
    ("ciel", "Ciel", "Couleurs du ciel du moment, étoiles la nuit, course du soleil, année de l'éphéméride"),
    ("aurore", "Aurore", "Aurore boréale qui ondule sous les étoiles ; elle pâlit par temps couvert"),
    ("fenetre", "Fenêtre", "La ville derrière une vitre, avec la météo réelle : pluie, neige, brouillard, orage"),
    ("palettes", "Palettes", "Tableau de gare : l'heure, la date et l'éphéméride sur des volets qui basculent"),
    ("orbite", "Orbite", "L'heure en orbite : le soleil sur l'anneau du jour, du vrai lever au vrai coucher"),
    ("neon", "Néon", "Soleil couchant rétro, sol quadrillé qui défile, heure en tube néon"),
)
#: Nom affiché de chaque thème, et identifiants valides.
THEME_NAMES: Dict[str, str] = {theme: name for theme, name, _ in THEME_CHOICES}
THEMES: Tuple[str, ...] = tuple(THEME_NAMES)


def normalize_theme(value: str) -> str:
    """Identifiant d'un thème écrit librement : « Néon » → « neon », « fenêtre » → « fenetre »
    (casse, espaces autour et accents ignorés). Le résultat reste à comparer à :data:`THEMES`."""
    text = unicodedata.normalize("NFD", value.strip().lower())
    return "".join(c for c in text if not unicodedata.combining(c))

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_LINE_CODE_RE = re.compile(r"C\d{5}")
_STOP_ID_RE = re.compile(r"\d+")


class ConfigError(Exception):
    """Erreur de configuration, avec un message destiné à l'utilisateur."""


# ─────────────────────────── Objets de configuration ───────────────────────────


@dataclass(frozen=True)
class GeneralConfig:
    """Réglages généraux du serveur et de l'affichage."""

    host: str = "127.0.0.1"
    port: int = 8080
    timezone: str = "Europe/Paris"
    show_seconds: bool = True
    hide_cursor: bool = True
    #: Noms d'hôte acceptés en plus de localhost, du nom du Pi et des adresses IP
    #: (ex. un nom DNS du réseau local) pour l'admin et les actions (en-tête ``Host``).
    allowed_hosts: Tuple[str, ...] = ()
    #: Thème de l'écran, parmi :data:`THEMES`.
    theme: str = "classique"

    @property
    def tz(self) -> ZoneInfo:
        """Fuseau horaire sous forme d'objet utilisable par ``datetime``."""
        return ZoneInfo(self.timezone)


@dataclass(frozen=True)
class PrimConfig:
    """Accès à l'API PRIM d'Île-de-France Mobilités."""

    api_key: str = ""
    base_url: str = "https://prim.iledefrance-mobilites.fr/marketplace"

    @property
    def has_key(self) -> bool:
        """Vrai si une clé non vide est disponible."""
        return bool(self.api_key.strip())


@dataclass(frozen=True)
class WeatherConfig:
    """Lieu pour lequel la météo est affichée."""

    name: str = ""
    latitude: float = 48.8566
    longitude: float = 2.3522


@dataclass(frozen=True)
class NightModeConfig:
    """Plage horaire pendant laquelle l'écran est assombri."""

    enabled: bool = True
    start: time = time(23, 0)
    end: time = time(6, 30)


@dataclass(frozen=True)
class RefreshConfig:
    """Fréquences de rafraîchissement des sources de données, en secondes."""

    transport_s: int = 30
    traffic_s: int = 120
    weather_s: int = 600


@dataclass(frozen=True)
class TrafficConfig:
    """Choix des messages d'info trafic affichés."""

    #: Ne garder que les retards et suppressions (travaux et informations ignorés).
    only_delays: bool = True


@dataclass(frozen=True)
class PreviewConfig:
    """Aperçu des trains hors plage (bouton « Voir » de la disposition Ambiance)."""

    #: Plage montrée par l'aperçu ; vide = la prochaine plage.
    slot: str = ""


@dataclass(frozen=True)
class ScheduleConfig:
    """Réglages communs à toutes les plages horaires."""

    #: Plages actives du lundi au vendredi seulement : le week-end, l'écran
    #: reste sur l'heure (aucun train interrogé).
    weekdays_only: bool = False


@dataclass(frozen=True)
class EphemerisConfig:
    """Éphéméride de la disposition Ambiance (faits marquants du jour, Wikipédia)."""

    enabled: bool = True


@dataclass(frozen=True)
class LineConfig:
    """Une ligne de transport, réutilisable dans plusieurs plages."""

    id: str
    label: str
    line_ref: str
    color: str


@dataclass(frozen=True)
class PanelConfig:
    """Une carte de départs : une ligne, une gare, une direction."""

    line: str
    station: str
    direction: str
    destination_match: Tuple[str, ...] = ()
    stop_area_id: str = ""
    walk_minutes: int = 0


@dataclass(frozen=True)
class SlotConfig:
    """Une plage horaire pendant laquelle des cartes de départs sont affichées."""

    name: str
    start: time
    end: time
    days: FrozenSet[int] = frozenset()
    panels: Tuple[PanelConfig, ...] = ()

    def applies_on(self, weekday: int) -> bool:
        """Vrai si la plage s'applique ce jour-là (0 = lundi). Vide = tous les jours."""
        return not self.days or weekday in self.days


@dataclass(frozen=True)
class Config:
    """Configuration complète, validée."""

    general: GeneralConfig = field(default_factory=GeneralConfig)
    prim: PrimConfig = field(default_factory=PrimConfig)
    weather: WeatherConfig = field(default_factory=WeatherConfig)
    night_mode: NightModeConfig = field(default_factory=NightModeConfig)
    refresh: RefreshConfig = field(default_factory=RefreshConfig)
    lines: Mapping[str, LineConfig] = field(default_factory=dict)
    slots: Tuple[SlotConfig, ...] = ()
    traffic: TrafficConfig = field(default_factory=TrafficConfig)
    preview: PreviewConfig = field(default_factory=PreviewConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    ephemeris: EphemerisConfig = field(default_factory=EphemerisConfig)

    @property
    def tz(self) -> ZoneInfo:
        """Raccourci vers le fuseau horaire configuré."""
        return self.general.tz


# ─────────────────────────────── Lecture ───────────────────────────────


def load_config(path: Path, environ: Optional[Mapping[str, str]] = None) -> Config:
    """Lit et valide un fichier ``config.toml``.

    :raises ConfigError: fichier absent, TOML invalide ou valeur incorrecte.
    """
    path = Path(path)
    if not path.is_file():
        raise ConfigError(
            f"Fichier de configuration introuvable : {path}\n"
            "Copiez config.example.toml en config.toml puis adaptez-le."
        )
    if tomllib is None:  # pragma: no cover
        raise ConfigError("Python 3.11 ou plus est nécessaire pour lire config.toml.")
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} n'est pas un fichier TOML valide : {exc}") from exc
    return parse_config(data, environ)


def parse_config(data: Mapping[str, Any], environ: Optional[Mapping[str, str]] = None) -> Config:
    """Construit une :class:`Config` à partir du contenu TOML déjà décodé."""
    env = os.environ if environ is None else environ
    root = _Table(data, "")
    root.only(["general", "prim", "weather", "night_mode", "refresh", "traffic", "preview", "schedule",
               "ephemeris", "lines", "slots"])

    general = _parse_general(root.table("general"))
    prim = _parse_prim(root.table("prim"), env)
    weather = _parse_weather(root.table("weather"))
    night = _parse_night(root.table("night_mode"))
    refresh = _parse_refresh(root.table("refresh"))
    traffic = _parse_traffic(root.table("traffic"))
    lines = _parse_lines(root.table("lines"))
    slots = _parse_slots(root.list_of_tables("slots"), lines)
    preview = _parse_preview(root.table("preview"), slots)
    schedule = _parse_schedule(root.table("schedule"))
    ephemeris = _parse_ephemeris(root.table("ephemeris"))
    return Config(general, prim, weather, night, refresh, lines, slots, traffic, preview, schedule, ephemeris)


# ─────────────────────────── Sections ───────────────────────────


def _parse_general(t: "_Table") -> GeneralConfig:
    t.only(["host", "port", "timezone", "show_seconds", "hide_cursor", "allowed_hosts", "theme"])
    default = GeneralConfig()
    port = t.integer("port", default.port, minimum=1, maximum=65535)
    timezone = t.string("timezone", default.timezone)
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(f"{t.where('timezone')} : fuseau horaire inconnu « {timezone} »") from exc
    hosts = t.get("allowed_hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) and h.strip() for h in hosts):
        raise ConfigError(f"{t.where('allowed_hosts')} : liste de noms attendue, ex. [\"ecran.maison\"]")
    theme = normalize_theme(t.string("theme", default.theme))
    if theme not in THEMES:
        raise ConfigError(f"{t.where('theme')} : thème inconnu « {theme} » (choix : {', '.join(THEMES)})")
    return GeneralConfig(
        host=t.string("host", default.host),
        port=port,
        timezone=timezone,
        show_seconds=t.boolean("show_seconds", default.show_seconds),
        hide_cursor=t.boolean("hide_cursor", default.hide_cursor),
        allowed_hosts=tuple(h.strip().lower() for h in hosts),
        theme=theme,
    )


def _parse_prim(t: "_Table", env: Mapping[str, str]) -> PrimConfig:
    t.only(["api_key", "base_url"])
    default = PrimConfig()
    key = t.string("api_key", "")
    # La variable d'environnement prend le pas : pratique pour ne pas écrire
    # la clé dans un fichier versionné.
    env_key = env.get(ENV_API_KEY, "").strip()
    if env_key:
        key = env_key
    base_url = t.string("base_url", default.base_url).rstrip("/")
    return PrimConfig(api_key=key.strip(), base_url=base_url)


def _parse_weather(t: "_Table") -> WeatherConfig:
    t.only(["name", "latitude", "longitude"])
    default = WeatherConfig()
    return WeatherConfig(
        name=t.string("name", default.name),
        latitude=t.number("latitude", default.latitude, minimum=-90, maximum=90),
        longitude=t.number("longitude", default.longitude, minimum=-180, maximum=180),
    )


def _parse_night(t: "_Table") -> NightModeConfig:
    t.only(["enabled", "start", "end"])
    default = NightModeConfig()
    return NightModeConfig(
        enabled=t.boolean("enabled", default.enabled),
        start=t.clock("start", default.start),
        end=t.clock("end", default.end),
    )


def _parse_refresh(t: "_Table") -> RefreshConfig:
    t.only(["transport_s", "traffic_s", "weather_s"])
    default = RefreshConfig()
    # Bornes basses : protéger le quota PRIM et le service gratuit Open-Meteo.
    return RefreshConfig(
        transport_s=t.integer("transport_s", default.transport_s, minimum=15, maximum=600),
        traffic_s=t.integer("traffic_s", default.traffic_s, minimum=60, maximum=3600),
        weather_s=t.integer("weather_s", default.weather_s, minimum=300, maximum=7200),
    )


def _parse_traffic(t: "_Table") -> TrafficConfig:
    t.only(["only_delays"])
    return TrafficConfig(only_delays=t.boolean("only_delays", TrafficConfig().only_delays))


def _parse_schedule(t: "_Table") -> ScheduleConfig:
    t.only(["weekdays_only"])
    return ScheduleConfig(weekdays_only=t.boolean("weekdays_only", ScheduleConfig().weekdays_only))


def _parse_ephemeris(t: "_Table") -> EphemerisConfig:
    t.only(["enabled"])
    return EphemerisConfig(enabled=t.boolean("enabled", EphemerisConfig().enabled))


def _parse_preview(t: "_Table", slots: Tuple[SlotConfig, ...]) -> PreviewConfig:
    t.only(["slot"])
    name = t.string("slot", "").strip()
    if not name:
        return PreviewConfig()
    for slot in slots:
        if slot.name.lower() == name.lower():
            return PreviewConfig(slot=slot.name)
    known = ", ".join(s.name for s in slots) or "aucune"
    raise ConfigError(f"{t.where('slot')} : plage inconnue « {name} » (plages définies : {known})")


def _parse_lines(t: "_Table") -> Dict[str, LineConfig]:
    lines: Dict[str, LineConfig] = {}
    for line_id in t.keys():
        sub = t.table(line_id)
        sub.only(["label", "line_ref", "color"])
        raw_ref = sub.string("line_ref", None)
        code = normalize_line_ref(raw_ref)
        if code is None:
            raise ConfigError(
                f"{sub.where('line_ref')} : identifiant de ligne invalide « {raw_ref} » "
                "(attendu : C suivi de 5 chiffres, ex. C01741)"
            )
        color = sub.string("color", "#8A93A6")
        if not _COLOR_RE.match(color):
            raise ConfigError(f"{sub.where('color')} : couleur invalide « {color} » (attendu : #RRGGBB)")
        lines[line_id] = LineConfig(
            id=line_id,
            label=sub.string("label", f"Ligne {line_id}"),
            line_ref=code,
            color=color.upper(),
        )
    return lines


def _parse_slots(tables: List["_Table"], lines: Mapping[str, LineConfig]) -> Tuple[SlotConfig, ...]:
    slots: List[SlotConfig] = []
    seen_names = set()
    for slot_t in tables:
        slot_t.only(["name", "start", "end", "days", "panels"])
        name = slot_t.string("name", None)
        if not name.strip():
            raise ConfigError(f"{slot_t.where('name')} : le nom ne peut pas être vide")
        if name.lower() in seen_names:
            raise ConfigError(f"{slot_t.where('name')} : nom de plage en double « {name} »")
        seen_names.add(name.lower())
        start = slot_t.clock("start", None)
        end = slot_t.clock("end", None)
        if start == end:
            raise ConfigError(f"{slot_t.where('end')} : la fin doit être différente du début")
        panels = tuple(_parse_panel(p, lines) for p in slot_t.list_of_tables("panels"))
        if not panels:
            raise ConfigError(f"{slot_t.where('panels')} : au moins une carte est nécessaire")
        slots.append(SlotConfig(name, start, end, _parse_days(slot_t), panels))
    return tuple(slots)


def _parse_days(t: "_Table") -> FrozenSet[int]:
    raw = t.get("days", None)
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or not all(isinstance(d, str) for d in raw):
        raise ConfigError(f"{t.where('days')} : liste de jours attendue, ex. [\"lun\", \"mar\"]")
    days = set()
    for day in raw:
        key = day.strip().lower()[:3]
        if key not in DAY_NAMES:
            raise ConfigError(
                f"{t.where('days')} : jour inconnu « {day} » (valeurs : {', '.join(DAY_NAMES)})"
            )
        days.add(DAY_NAMES.index(key))
    return frozenset(days)


def _parse_panel(t: "_Table", lines: Mapping[str, LineConfig]) -> PanelConfig:
    t.only(["line", "station", "stop_area_id", "direction", "destination_match", "walk_minutes"])
    line = t.string("line", None)
    if line not in lines:
        known = ", ".join(lines) or "aucune"
        raise ConfigError(f"{t.where('line')} : ligne inconnue « {line} » (lignes définies : {known})")
    station = t.string("station", None)
    if not station.strip():
        raise ConfigError(f"{t.where('station')} : le nom de la gare est obligatoire")
    raw_stop = t.string("stop_area_id", "").strip()
    stop_id = ""
    if raw_stop:
        match = _STOP_ID_RE.search(raw_stop)
        if not match:
            raise ConfigError(f"{t.where('stop_area_id')} : identifiant numérique attendu, reçu « {raw_stop} »")
        stop_id = match.group(0)
    matches = t.get("destination_match", [])
    if isinstance(matches, str):
        matches = [matches]
    if not isinstance(matches, list) or not all(isinstance(m, str) and m.strip() for m in matches):
        raise ConfigError(f"{t.where('destination_match')} : liste de mots-clés non vides attendue")
    return PanelConfig(
        line=line,
        station=station.strip(),
        direction=t.string("direction", "").strip(),
        destination_match=tuple(m.strip() for m in matches),
        stop_area_id=stop_id,
        walk_minutes=t.integer("walk_minutes", 0, minimum=0, maximum=120),
    )


# ─────────────────────────── Outils ───────────────────────────


def normalize_line_ref(raw: str) -> Optional[str]:
    """Extrait le code IDFM ``Cxxxxx`` d'une référence de ligne.

    Accepte ``C01741``, ``STIF:Line::C01741:`` ou ``line:IDFM:C01741``.
    """
    match = _LINE_CODE_RE.search(raw or "")
    return match.group(0) if match else None


def parse_clock(text: str) -> Optional[time]:
    """Convertit ``"HH:MM"`` en :class:`datetime.time`, ou ``None`` si invalide."""
    match = _TIME_RE.match(text.strip()) if isinstance(text, str) else None
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


_MISSING = object()


class _Table:
    """Accès typé à une table TOML, avec le chemin du champ pour les messages d'erreur."""

    def __init__(self, data: Any, path: str) -> None:
        if not isinstance(data, Mapping):
            raise ConfigError(f"{path or 'racine'} : section attendue")
        self._data = data
        self._path = path

    def where(self, key: str) -> str:
        """Chemin complet d'un champ, ex. ``slots[0].start``."""
        return f"{self._path}.{key}" if self._path else key

    def keys(self) -> List[str]:
        return list(self._data.keys())

    def get(self, key: str, default: Any) -> Any:
        return self._data.get(key, default)

    def only(self, allowed: List[str]) -> None:
        """Refuse les champs inconnus : une faute de frappe ne passe pas inaperçue."""
        for key in self._data:
            if key not in allowed:
                raise ConfigError(
                    f"{self.where(key)} : champ inconnu (champs possibles : {', '.join(allowed)})"
                )

    def _require(self, key: str, default: Any) -> Any:
        value = self._data.get(key, _MISSING)
        if value is _MISSING:
            if default is None:
                raise ConfigError(f"{self.where(key)} : champ obligatoire manquant")
            return default
        return value

    def table(self, key: str) -> "_Table":
        value = self._data.get(key, {})
        if not isinstance(value, Mapping):
            raise ConfigError(f"{self.where(key)} : section attendue")
        return _Table(value, self.where(key))

    def list_of_tables(self, key: str) -> List["_Table"]:
        value = self._data.get(key, [])
        if not isinstance(value, list):
            raise ConfigError(f"{self.where(key)} : liste de sections attendue ([[{key}]])")
        return [_Table(item, f"{self.where(key)}[{i}]") for i, item in enumerate(value)]

    def string(self, key: str, default: Optional[str]) -> str:
        value = self._require(key, default)
        if not isinstance(value, str):
            raise ConfigError(f"{self.where(key)} : texte attendu (entre guillemets)")
        return value

    def boolean(self, key: str, default: bool) -> bool:
        value = self._require(key, default)
        if not isinstance(value, bool):
            raise ConfigError(f"{self.where(key)} : true ou false attendu")
        return value

    def integer(self, key: str, default: Optional[int], minimum: int, maximum: int) -> int:
        value = self._require(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{self.where(key)} : nombre entier attendu")
        if not minimum <= value <= maximum:
            raise ConfigError(f"{self.where(key)} : valeur {value} hors limites ({minimum} à {maximum})")
        return value

    def number(self, key: str, default: Optional[float], minimum: float, maximum: float) -> float:
        value = self._require(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{self.where(key)} : nombre attendu")
        if not minimum <= value <= maximum:
            raise ConfigError(f"{self.where(key)} : valeur {value} hors limites ({minimum} à {maximum})")
        return float(value)

    def clock(self, key: str, default: Optional[time]) -> time:
        value = self._require(key, default)
        if isinstance(value, time):
            return value
        parsed = parse_clock(value) if isinstance(value, str) else None
        if parsed is None:
            raise ConfigError(f"{self.where(key)} : heure invalide « {value} » (format attendu : \"HH:MM\")")
        return parsed
