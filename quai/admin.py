"""Réglages modifiables depuis l'interface d'admin, et écriture dans ``config.toml``.

Seuls quelques réglages simples sont exposés (mode nuit, secondes, thème, filtre
info trafic, plage du bouton « Voir », trains en semaine seulement, éphéméride).
Chaque changement est validé, appliqué immédiatement à la configuration en
mémoire, puis écrit dans ``config.toml`` par une modification ciblée des lignes
concernées : les commentaires et la mise en forme du fichier sont conservés.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from .config import THEME_NAMES, THEMES, Config, normalize_theme, ConfigError, parse_clock, parse_config, tomllib
from .updater import Updater

#: Réglage → (section TOML, clé TOML, type attendu).
SETTINGS: Dict[str, Tuple[str, str, type]] = {
    "night_mode.enabled": ("night_mode", "enabled", bool),
    "night_mode.start": ("night_mode", "start", str),
    "night_mode.end": ("night_mode", "end", str),
    "general.show_seconds": ("general", "show_seconds", bool),
    "general.theme": ("general", "theme", str),
    "traffic.only_delays": ("traffic", "only_delays", bool),
    "preview.slot": ("preview", "slot", str),
    "schedule.weekdays_only": ("schedule", "weekdays_only", bool),
    "ephemeris.enabled": ("ephemeris", "enabled", bool),
}


class SettingsError(ValueError):
    """Valeur refusée, avec un message destiné à l'utilisateur."""


def settings_of(config: Config) -> Dict[str, Any]:
    """Valeurs actuelles des réglages, et choix possibles pour l'interface."""
    return {
        "values": {
            "night_mode.enabled": config.night_mode.enabled,
            "night_mode.start": config.night_mode.start.strftime("%H:%M"),
            "night_mode.end": config.night_mode.end.strftime("%H:%M"),
            "general.show_seconds": config.general.show_seconds,
            "general.theme": config.general.theme,
            "traffic.only_delays": config.traffic.only_delays,
            "preview.slot": config.preview.slot,
            "schedule.weekdays_only": config.schedule.weekdays_only,
            "ephemeris.enabled": config.ephemeris.enabled,
        },
        "slots": [slot.name for slot in config.slots],
    }


def apply_settings(config: Config, changes: Mapping[str, Any]) -> Tuple[Config, Dict[str, Any]]:
    """Valide ``changes`` et renvoie la nouvelle configuration et les valeurs à écrire.

    :raises SettingsError: réglage inconnu ou valeur invalide (rien n'est appliqué).
    """
    if not isinstance(changes, Mapping) or not changes:
        raise SettingsError("Aucun réglage à modifier")
    night, general = config.night_mode, config.general
    traffic, preview, schedule = config.traffic, config.preview, config.schedule
    ephemeris = config.ephemeris
    to_write: Dict[str, Any] = {}
    for key, value in changes.items():
        if key not in SETTINGS:
            raise SettingsError(f"Réglage inconnu : {key}")
        expected = SETTINGS[key][2]
        if not isinstance(value, expected):
            raise SettingsError(f"Valeur invalide pour {key}")
        if key in ("night_mode.start", "night_mode.end"):
            clock = parse_clock(value)
            if clock is None:
                raise SettingsError(f"Heure invalide « {value} » (attendu : HH:MM)")
            value = clock.strftime("%H:%M")
            night = dataclasses.replace(night, **{key.split(".")[1]: clock})
        elif key == "night_mode.enabled":
            night = dataclasses.replace(night, enabled=value)
        elif key == "general.show_seconds":
            general = dataclasses.replace(general, show_seconds=value)
        elif key == "general.theme":
            value = normalize_theme(value)
            if value not in THEMES:
                raise SettingsError(f"Thème inconnu « {value} »")
            general = dataclasses.replace(general, theme=value)
        elif key == "traffic.only_delays":
            traffic = dataclasses.replace(traffic, only_delays=value)
        elif key == "preview.slot":
            value = _slot_name(config, value)
            preview = dataclasses.replace(preview, slot=value)
        elif key == "schedule.weekdays_only":
            schedule = dataclasses.replace(schedule, weekdays_only=value)
        elif key == "ephemeris.enabled":
            ephemeris = dataclasses.replace(ephemeris, enabled=value)
        to_write[key] = value
    if night.start == night.end:
        raise SettingsError("Le début et la fin du mode nuit doivent être différents")
    new = dataclasses.replace(config, night_mode=night, general=general, traffic=traffic, preview=preview,
                              schedule=schedule, ephemeris=ephemeris)
    return new, to_write


def describe_changes(values: Mapping[str, Any]) -> str:
    """Résumé lisible de réglages modifiés (« Mode nuit : début 23:30 »), pour l'écran."""
    def one(key: str, value: Any) -> str:
        if key == "night_mode.enabled":
            return "Mode nuit activé" if value else "Mode nuit désactivé"
        if key == "night_mode.start":
            return f"Mode nuit : début {value}"
        if key == "night_mode.end":
            return f"Mode nuit : fin {value}"
        if key == "general.show_seconds":
            return "Secondes affichées" if value else "Secondes masquées"
        if key == "general.theme":
            return f"Thème : {THEME_NAMES.get(str(value), str(value).capitalize())}"
        if key == "traffic.only_delays":
            return "Info trafic : retards et suppressions" if value else "Info trafic : tous les messages"
        if key == "preview.slot":
            return f"Bouton « Voir » : {value or 'prochaine plage'}"
        if key == "schedule.weekdays_only":
            return "Trains en semaine seulement" if value else "Trains tous les jours"
        if key == "ephemeris.enabled":
            return "Éphéméride affichée" if value else "Éphéméride masquée"
        return key
    texts = [one(k, v) for k, v in values.items()]
    return texts[0] if len(texts) == 1 else f"{len(texts)} réglages modifiés"


def _slot_name(config: Config, value: str) -> str:
    name = value.strip()
    if not name:
        return ""
    for slot in config.slots:
        if slot.name.lower() == name.lower():
            return slot.name
    raise SettingsError(f"Plage inconnue « {name} »")


# ─────────────────────────── Écriture de config.toml ───────────────────────────

_HEADER_RE = re.compile(r"^\s*\[")
_TABLE_RE = re.compile(r"^\s*\[\s*([A-Za-z0-9_.-]+)\s*\]\s*(#.*)?$")


def toml_literal(value: Any) -> str:
    """Valeur Python simple (booléen, texte) écrite en TOML."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    raise TypeError(f"Type non géré : {type(value).__name__}")


def _split_value(rest: str) -> Tuple[str, str]:
    """Sépare la valeur du commentaire de fin de ligne (``"23:00"   # …``)."""
    stripped = rest.lstrip()
    if stripped.startswith('"'):
        end = 1
        while end < len(stripped):
            if stripped[end] == "\\":
                end += 2
                continue
            if stripped[end] == '"':
                break
            end += 1
        value_end = len(rest) - len(stripped) + end + 1
    else:
        hash_at = rest.find("#")
        value_end = len(rest.rstrip()) if hash_at < 0 else len(rest[:hash_at].rstrip())
    return rest[:value_end], rest[value_end:]


def set_toml_value(text: str, section: str, key: str, value: Any) -> str:
    """Renvoie ``text`` avec ``section.key = value``, en touchant le moins de lignes possible.

    La ligne existante est remplacée (son commentaire de fin est gardé) ; sinon la
    clé est ajoutée à la fin de la section ; sinon la section est créée avant les
    lignes et les plages (``[lines.…]``, ``[[slots]]``), ou à la fin du fichier.
    """
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    literal = toml_literal(value)
    key_re = re.compile(rf"^(\s*){re.escape(key)}(\s*=\s*)(.*?)(\r?\n)?$")

    start = None
    for i, line in enumerate(lines):
        match = _TABLE_RE.match(line)
        if match and match.group(1) == section:
            start = i
            break

    if start is not None:
        end = len(lines)
        for i in range(start + 1, len(lines)):
            if _HEADER_RE.match(lines[i]):
                end = i
                break
        last_key = start
        for i in range(start + 1, end):
            stripped = lines[i].strip()
            if stripped and not stripped.startswith("#"):
                last_key = i
            match = key_re.match(lines[i])
            if match:
                indent, eq, rest, newline = match.groups()
                _, comment = _split_value(rest)
                lines[i] = f"{indent}{key}{eq}{literal}{comment}{newline or ''}"
                return "".join(lines)
        lines.insert(last_key + 1, f"{key} = {literal}\n")
        return "".join(lines)

    # Section absente : avant la première table de lignes ou de plages,
    # en remontant au-dessus des commentaires qui la précèdent.
    insert_at = len(lines)
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[[") or stripped.startswith("[lines"):
            insert_at = i
            while insert_at > 0 and lines[insert_at - 1].strip().startswith("#"):
                insert_at -= 1
            break
    block = [f"[{section}]\n", f"{key} = {literal}\n", "\n"]
    if insert_at > 0 and lines[insert_at - 1].strip():
        block.insert(0, "\n")
    if insert_at == len(lines):
        block = block[:-1]
    lines[insert_at:insert_at] = block
    return "".join(lines)


def check_written(text: str, values: Mapping[str, Any]) -> None:
    """Vérifie que le texte modifié est un ``config.toml`` valide qui contient bien ``values``.

    Protège des fichiers écrits d'une façon que la modification ciblée ne gère pas
    (table en ligne ``night_mode = { … }``, clés pointées…) : mieux vaut refuser
    que laisser un fichier qui empêcherait le service de redémarrer.

    :raises SettingsError: le fichier ne se relit pas, ou pas avec les nouvelles valeurs.
    """
    if tomllib is None:  # pragma: no cover - Python < 3.11 : pas de lecteur TOML
        return
    hint = "modifiez config.toml à la main"
    try:
        written = settings_of(parse_config(tomllib.loads(text)))["values"]
    except (tomllib.TOMLDecodeError, ConfigError) as exc:
        raise SettingsError(f"Modification automatique impossible ({exc}) : {hint}") from exc
    for name, value in values.items():
        if written.get(name) != value:
            raise SettingsError(f"Modification automatique de {name} impossible : {hint}")


def write_settings(path: Path, values: Mapping[str, Any]) -> None:
    """Écrit les réglages dans ``config.toml`` (remplacement atomique du fichier).

    :raises SettingsError: le résultat ne serait pas valide (le fichier n'est pas modifié).
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    for name, value in values.items():
        section, key, _ = SETTINGS[name]
        text = set_toml_value(text, section, key, value)
    check_written(text, values)
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".toml", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def source_labels(config: Config) -> Dict[str, str]:
    """Noms lisibles des sources de ``/api/health`` (« Départs La Verrière »…)."""
    labels: Dict[str, str] = {"weather": "Météo", "ephemeris": "Éphéméride (Wikipédia)"}
    for slot in config.slots:
        for panel in slot.panels:
            if panel.stop_area_id:
                labels.setdefault(f"departures:{panel.stop_area_id}", f"Départs {panel.station}")
    for line in config.lines.values():
        labels[f"traffic:{line.line_ref}"] = f"Info trafic {line.label}"
    return labels


@dataclasses.dataclass
class AdminService:
    """Lecture et modification des réglages ; redémarrage du serveur, fermeture de l'affichage.

    :param config_path: fichier où enregistrer les réglages ; ``None`` (mode
        démo) les applique en mémoire seulement.
    :param on_change: reçoit la nouvelle configuration après chaque modification.
    :param on_restart: demande le redémarrage du serveur.
    :param on_close_kiosk: ferme le navigateur plein écran (``kiosk.sh stop``).
    :param updater: mise à jour par git ; ``None`` (démo) la désactive.
    """

    config_path: Optional[Path]
    on_change: Callable[[Config], None]
    on_restart: Optional[Callable[[], None]] = None
    on_close_kiosk: Optional[Callable[[], None]] = None
    updater: Optional[Updater] = None
    _lock: threading.Lock = dataclasses.field(default_factory=threading.Lock, init=False, repr=False)

    def update(self, current: Callable[[], Config], changes: Mapping[str, Any]) -> Dict[str, Any]:
        """Applique ``changes`` à la configuration en cours, l'enregistre et la transmet.

        :param current: renvoie la configuration en cours ; lue sous verrou, pour que deux
            modifications simultanées (deux appareils, deux envois rapprochés) ne partent
            pas de la même version et que la seconde n'efface pas la première.
        """
        with self._lock:
            new, values = apply_settings(current(), changes)
            saved = False
            if self.config_path is not None:
                try:
                    write_settings(self.config_path, values)
                except OSError as exc:
                    raise SettingsError(f"Impossible d'écrire {self.config_path.name} : {exc.strerror or exc}") from exc
                saved = True
            self.on_change(new)
            return {**settings_of(new), "saved": saved, "changed": dict(values)}

    def restart(self) -> Dict[str, Any]:
        if self.on_restart is None:
            raise SettingsError("Redémarrage indisponible")
        self.on_restart()
        return {"ok": True}

    def update_check(self) -> Dict[str, Any]:
        if self.updater is None:
            raise SettingsError("Mise à jour indisponible")
        return self.updater.check()

    def update_install(self) -> Dict[str, Any]:
        """Installe la mise à jour trouvée ; si les tests passent, redémarre le serveur."""
        if self.updater is None or self.on_restart is None:
            raise SettingsError("Mise à jour indisponible")
        result = self.updater.install()
        self.on_restart()
        return result

    def close_kiosk(self) -> Dict[str, Any]:
        if self.on_close_kiosk is None:
            raise SettingsError("Fermeture de l'affichage indisponible")
        self.on_close_kiosk()
        return {"ok": True}
