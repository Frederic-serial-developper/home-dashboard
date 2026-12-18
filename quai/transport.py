"""Service transports : départs et info trafic pour les cartes de la plage active.

- Hors plage horaire, aucun appel à l'API PRIM n'est fait (économie du quota).
- Les départs sont mis en cache par gare : deux cartes sur la même gare
  (ex. U et N à La Verrière) ne coûtent qu'un appel.
- Le filtrage (ligne, destination, départs passés) est refait à chaque
  requête, à partir des données en cache : les trains partis disparaissent
  même entre deux rafraîchissements.
- « Prochains passages » ne publie pas les trains qui partent de leur terminus
  (U à La Défense, N à Montparnasse). Quand une carte a moins de
  :data:`MIN_DEPARTURES` départs, les départs Navitia (horaires prévus corrigés
  du temps réel) sont demandés en complément : ils comblent les trains absents
  de « Prochains passages », qui garde la priorité (voie, retard, suppression).
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .cache import CacheResult, TtlCache
from .config import Config, LineConfig, PanelConfig
from .fileio import atomic_write_text
from .http_client import FetchJson, HttpError, RateLimited, build_url
from .navitia import departures_url as navitia_departures_url
from .navitia import parse_departures as parse_navitia_departures
from .schedule import ActiveSlot, find_active_slot, find_next_slot
from .siri import Departure, SiriError, all_departures, filter_departures, merge_departures, summarize
from .stops import StopNotFound, StopResolver
from .traffic import TrafficReport, parse_line_reports

log = logging.getLogger(__name__)

MSG_NO_KEY = "Clé API PRIM manquante — voir config.toml"
MSG_BAD_KEY = "Clé API PRIM refusée — voir config.toml"
MSG_OFFLINE = "Connexion indisponible"
MSG_QUOTA = "Quota API dépassé — rafraîchissements espacés"
DETAIL_LIMIT = 8
#: Cartes construites en même temps (chacune attend ses propres sources).
PANEL_WORKERS = 4
#: Départs montrés sur une carte : en dessous, Navitia est demandé en complément.
MIN_DEPARTURES = 3


def stop_monitoring_url(base_url: str, stop_area_id: str) -> str:
    """URL « Prochains passages » pour une zone d'arrêt.

    Depuis le 13/03/2025, IDFM impose l'interrogation par zone d'arrêt
    (``STIF:StopArea:SP:<ZdAId>:``) pour les données SNCF.
    """
    return build_url(f"{base_url}/stop-monitoring", {"MonitoringRef": f"STIF:StopArea:SP:{stop_area_id}:"})


def line_reports_url(base_url: str, line_code: str) -> str:
    """URL « Messages info trafic v2 » pour une ligne (``line:IDFM:Cxxxxx``)."""
    return f"{base_url}/v2/navitia/line_reports/lines/line%3AIDFM%3A{line_code}/line_reports"


def describe_error(error: Optional[Exception]) -> str:
    """Message court, compréhensible, pour une erreur d'appel."""
    if isinstance(error, RateLimited):
        return MSG_QUOTA
    if isinstance(error, HttpError):
        if error.status in (401, 403):
            return MSG_BAD_KEY
        if error.status is None:
            return MSG_OFFLINE
        return f"Service PRIM indisponible (HTTP {error.status})"
    if isinstance(error, SiriError):
        return str(error)
    return "Données de passage illisibles" if error else MSG_OFFLINE


class TransportService:
    """Construit la réponse de ``GET /api/transport``.

    :param fetch: fonction de téléchargement (remplaçable dans les tests).
    :param now: horloge renvoyant l'heure courante avec fuseau.
    :param resolver: recherche des identifiants de gare.
    :param forced_slot: nom d'une plage à afficher quelle que soit l'heure.
    :param cache_clock: horloge des caches (epoch), pour les tests.
    :param refresh_wait_s: rechargement en arrière-plan des données expirées, avec ce
        délai d'attente maximal (voir :class:`~quai.cache.TtlCache`) ; ``None`` : sur place.
    :param state_file: fichier où retenir une plage terminée plus tôt, pour qu'elle le reste
        après un redémarrage du service ; ``None`` : en mémoire seulement (démo, tests).
    """

    def __init__(
        self,
        config: Config,
        fetch: FetchJson,
        now: Callable[[], datetime],
        resolver: StopResolver,
        forced_slot: Optional[str] = None,
        cache_clock: Optional[Callable[[], float]] = None,
        refresh_wait_s: Optional[float] = None,
        state_file: Optional[Path] = None,
    ) -> None:
        self._config = config
        self._fetch = fetch
        self._now = now
        self._resolver = resolver
        self._forced = forced_slot
        self._cache_kwargs: Dict[str, Any] = {"clock": cache_clock} if cache_clock else {}
        if refresh_wait_s is not None:
            self._cache_kwargs["wait_s"] = refresh_wait_s
        self._departures: Dict[str, TtlCache[List[Departure]]] = {}
        self._traffic: Dict[str, TtlCache[Any]] = {}
        #: Départs Navitia par (gare, ligne), demandés seulement quand « Prochains passages » n'en a pas assez.
        self._navitia: Dict[Tuple[str, str], TtlCache[List[Departure]]] = {}
        self._warned: Set[Tuple[str, str]] = set()
        #: Dernier état du trafic calculé par ligne : (réponse, minute, filtre, résultat). La réponse
        #: ne change qu'au rechargement (2 min) : inutile de relire tout son HTML à chaque requête.
        self._traffic_reports: Dict[str, Tuple[Any, datetime, bool, TrafficReport]] = {}
        self._state_file = state_file
        #: Plage terminée plus tôt (« tout le monde est rentré ») : nom et heure de fin prévue.
        self._ended: Optional[Tuple[str, datetime]] = self._read_ended()
        #: Protège ``_ended``, ``_warned`` et la création des caches : les requêtes arrivent de
        #: plusieurs threads, et les cartes d'une même réponse sont construites en parallèle.
        self._lock = threading.Lock()
        self._pool: Optional[ThreadPoolExecutor] = None

    # ───────────── Fin anticipée de la plage ─────────────

    def _current_slot(self, now: datetime) -> Optional[ActiveSlot]:
        """Plage en cours d'après l'horaire, sans tenir compte d'une fin anticipée."""
        return find_active_slot(self._config.slots, now, self._forced, self._config.schedule.weekdays_only)

    def _ended_slot(self, now: datetime) -> Optional[Tuple[str, datetime]]:
        """Fin anticipée encore valable : elle tombe d'elle-même à l'heure de fin prévue."""
        with self._lock:
            ended = self._ended
            if ended is not None and now >= ended[1]:
                self._ended = ended = None
            return ended

    def _read_ended(self) -> Optional[Tuple[str, datetime]]:
        """Fin anticipée enregistrée avant un redémarrage, si elle vaut encore."""
        if self._state_file is None or not self._state_file.is_file():
            return None
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            ended = data.get("ended")
            if not ended:
                return None
            name, ends_at = str(ended["name"]), datetime.fromisoformat(ended["ends_at"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            log.warning("État des plages illisible (%s) : ignoré", exc)
            return None
        if ends_at.tzinfo is None or ends_at <= self._now():
            return None
        return name, ends_at

    def _save_ended(self, ended: Optional[Tuple[str, datetime]]) -> None:
        if self._state_file is None:
            return
        data = {"ended": None if ended is None else {"name": ended[0], "ends_at": ended[1].isoformat()}}
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self._state_file, json.dumps(data, ensure_ascii=False))
        except OSError as exc:
            log.warning("Impossible d'enregistrer la fin anticipée de la plage : %s", exc)

    def end_slot(self) -> Optional[Dict[str, str]]:
        """Termine la plage en cours plus tôt : l'écran revient à l'accueil jusqu'à sa fin prévue.

        Renvoie la plage terminée (``name``, ``ends_at``), ou ``None`` s'il n'y en a pas
        (hors plage, plage déjà terminée, ou plage forcée par ``--force-slot``).
        """
        now = self._now()
        active = self._current_slot(now)
        if active is None or active.forced:
            return None
        wanted = (active.slot.name, active.ends_at)
        self._ended_slot(now)  # oublie une fin anticipée périmée
        with self._lock:
            if self._ended == wanted:
                return None
            self._ended = wanted
            self._save_ended(wanted)
        log.info("Plage « %s » terminée plus tôt (fin prévue %s)", active.slot.name, active.ends_at.strftime("%H:%M"))
        return {"name": active.slot.name, "ends_at": active.ends_at.strftime("%H:%M")}

    def resume_slot(self) -> Optional[Dict[str, str]]:
        """Annule la fin anticipée ; renvoie la plage reprise, ou ``None`` s'il n'y en avait pas."""
        ended = self._ended_slot(self._now())
        with self._lock:
            self._ended = None
        if ended is None:
            return None
        self._save_ended(None)
        log.info("Plage « %s » reprise", ended[0])
        return {"name": ended[0], "ends_at": ended[1].strftime("%H:%M")}

    # ───────────── Réponse principale ─────────────

    def snapshot(self, preview: Optional[str] = None, ahead_s: float = 0.0) -> Dict[str, Any]:
        """Données pour ``GET /api/transport``.

        :param preview: nom d'une plage à afficher à la place de la plage
            active, ou hors plage (aperçu ou changement de direction demandé
            depuis l'écran, ``?slot=Soir``). Un nom inconnu est ignoré.
        :param ahead_s: rechargement anticipé des sources (préchargement, voir
            :class:`~quai.cache.TtlCache`). Hors plage, aucun appel n'est fait.
        """
        now = self._now()
        weekdays_only = self._config.schedule.weekdays_only
        active = self._current_slot(now)
        ended = self._ended_slot(now)
        ended_info = None
        if active is not None and ended is not None and not active.forced \
                and (active.slot.name, active.ends_at) == ended:
            ended_info = {"name": ended[0], "ends_at": ended[1].strftime("%H:%M"),
                          "ends_at_iso": ended[1].isoformat()}
            active = None
        is_preview = False
        if preview:
            wanted = find_active_slot(self._config.slots, now, preview)
            if wanted is not None and (active is None or wanted.slot.name != active.slot.name):
                active, is_preview = wanted, True
        if active is None:
            upcoming = find_next_slot(self._config.slots, now, weekdays_only=weekdays_only)
            return {
                "updated_at": now.isoformat(),
                "active": False,
                "slot": None,
                "next_slot": None if upcoming is None else {
                    "name": upcoming.slot.name,
                    "starts_at": upcoming.starts_at.strftime("%H:%M"),
                    "starts_at_iso": upcoming.starts_at.isoformat(),
                },
                "panels": [],
                "ended": ended_info,
            }
        return {
            "updated_at": now.isoformat(),
            "active": True,
            "slot": {"name": active.slot.name, "ends_at": active.ends_at.strftime("%H:%M"),
                     "ends_at_iso": active.ends_at.isoformat(), "forced": active.forced and not is_preview,
                     "preview": is_preview},
            "next_slot": None,
            "panels": self._panels(active.slot.panels, now, ahead_s),
            "ended": ended_info,
        }

    def _panels(self, panels: Tuple[PanelConfig, ...], now: datetime, ahead_s: float) -> List[Dict[str, Any]]:
        """Construit les cartes en parallèle : la réponse attend la carte la plus lente, pas leur somme."""
        if len(panels) < 2:
            return [self._panel(panel, now, ahead_s) for panel in panels]
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(PANEL_WORKERS, thread_name_prefix="quai-panel")
            pool = self._pool
        return list(pool.map(lambda panel: self._panel(panel, now, ahead_s), panels))

    def refresh(self) -> None:
        """Force le rechargement de toutes les sources au prochain accès."""
        with self._lock:
            caches = (list(self._departures.values()) + list(self._traffic.values())
                      + list(self._navitia.values()))
        for cache in caches:
            cache.invalidate()

    def reconfigure(self, config: Config) -> None:
        """Remplace la configuration (réglages modifiés depuis l'admin)."""
        self._config = config

    def health(self) -> Dict[str, Any]:
        """État de chaque source pour ``/api/health``."""
        tz = self._config.tz

        def describe(cache: TtlCache) -> Dict[str, Any]:
            state = cache.peek()
            return {
                "last_success": datetime.fromtimestamp(state.updated_at, tz).isoformat()
                if state.updated_at else None,
                "last_error": str(state.error) if state.error else None,
            }

        # Copies : une requête d'un autre thread peut ajouter une gare pendant le parcours.
        with self._lock:
            departures, traffic = list(self._departures.items()), list(self._traffic.items())
            navitia = list(self._navitia.items())
        sources = {f"departures:{k}": describe(c) for k, c in departures}
        sources.update({f"traffic:{k}": describe(c) for k, c in traffic})
        sources.update({f"navitia:{stop}:{line}": describe(c) for (stop, line), c in navitia})
        return sources

    # ───────────── Construction d'une carte ─────────────

    def _panel(self, panel: PanelConfig, now: datetime, ahead_s: float = 0.0) -> Dict[str, Any]:
        line = self._config.lines[panel.line]
        data: Dict[str, Any] = {
            "line": line.id,
            "label": line.label,
            "color": line.color,
            "station": panel.station,
            "direction": panel.direction,
            "walk_minutes": panel.walk_minutes,
            "traffic": None,
            "departures": [],
            "error": None,
            "notice": None,
            "stale": False,
            "updated_at": None,
        }
        if not self._config.prim.has_key:
            data["error"] = MSG_NO_KEY
            return data

        data["traffic"] = self._traffic_report(line, now, ahead_s)

        try:
            stop_id = self._resolver.resolve(panel.station, panel.stop_area_id)
        except StopNotFound as exc:
            data["error"] = str(exc)
            return data
        except (HttpError, ValueError):
            # Journalisé par le résolveur, une fois par essai (et non à chaque requête).
            data["error"] = f"{MSG_OFFLINE} (recherche de la gare « {panel.station} »)"
            return data

        cache = self._departures_cache(stop_id, f"Départs {panel.station} ({stop_id})")
        result = cache.get(lambda: self._load_departures(stop_id), ahead_s)
        if result.rate_limited:
            data["notice"] = MSG_QUOTA
        # Quota dépassé : Navitia passe par la même clé PRIM, l'appeler aggraverait le dépassement ;
        # seuls ses départs déjà en cache servent.
        offline = result.rate_limited
        if result.value is None:
            fallback = self._navitia_fallback(panel, line, stop_id, now, cached_only=offline, ahead_s=ahead_s)
            if fallback is None or not fallback[0]:
                data["error"] = describe_error(result.error)
                return data
            data.update(departures=[d.to_dict(self._config.tz) for d in fallback[0]],
                        stale=fallback[1].stale, updated_at=self._iso(fallback[1].updated_at))
            return data

        parsed = filter_departures(
            result.value,
            line_code=line.line_ref,
            destination_match=panel.destination_match,
            now=now,
            limit=DETAIL_LIMIT,
        )
        warn_key = (stop_id, line.line_ref)
        with self._lock:
            if parsed.line_filter_applied and parsed.line_seen:
                # Problème résolu : s'il revient, le journal le signalera de nouveau.
                self._warned.discard(warn_key)
                warn = False
            else:
                warn = warn_key not in self._warned
                self._warned.add(warn_key)
        if warn:
            if not parsed.line_filter_applied:
                log.warning("Aucun code de ligne dans la réponse pour %s : filtre par destination seul.",
                            panel.station)
            else:
                log.warning(
                    "Aucun train de la ligne %s (%s) à %s pour l'instant (ligne interrompue, ou line_ref "
                    "erroné : vérifiez avec « python3 -m quai --check »).",
                    line.id, line.line_ref, panel.station,
                )
        departures, sources = parsed.departures, [result]
        if len(departures) < MIN_DEPARTURES:
            fallback = self._navitia_fallback(panel, line, stop_id, now, cached_only=offline, ahead_s=ahead_s)
            if fallback is not None:
                merged = merge_departures(departures, fallback[0], DETAIL_LIMIT)
                if len(merged) > len(departures):
                    departures = merged
                    sources.append(fallback[1])
        # Données de plusieurs sources : la plus ancienne date l'ensemble.
        data.update(
            departures=[d.to_dict(self._config.tz) for d in departures],
            stale=any(source.stale for source in sources),
            updated_at=self._iso(min((s.updated_at for s in sources if s.updated_at), default=None)),
        )
        return data

    def _iso(self, epoch: Optional[float]) -> Optional[str]:
        return datetime.fromtimestamp(epoch, self._config.tz).isoformat() if epoch else None

    def _navitia_fallback(self, panel: PanelConfig, line: LineConfig, stop_id: str, now: datetime,
                          cached_only: bool = False, ahead_s: float = 0.0,
                          ) -> Optional[Tuple[List[Departure], CacheResult[List[Departure]]]]:
        """Départs Navitia de la carte, filtrés comme les autres ; ``None`` si Navitia n'a rien donné.

        :param cached_only: aucun appel, seulement les départs déjà en cache (quota PRIM dépassé).
        """
        key = (stop_id, line.line_ref)
        with self._lock:
            cache = self._navitia.get(key)
            if cache is None:
                if cached_only:
                    return None
                cache = self._navitia[key] = TtlCache(
                    self._config.refresh.transport_s, label=f"Départs Navitia {panel.station} ligne {line.id}",
                    logger=log, **self._cache_kwargs)
        if cached_only:
            result = cache.peek()
        else:
            result = cache.get(lambda: self._load_navitia(stop_id, line.line_ref), ahead_s)
        if result.value is None:
            return None
        parsed = filter_departures(result.value, line_code=line.line_ref,
                                   destination_match=panel.destination_match, now=now, limit=DETAIL_LIMIT)
        return parsed.departures, result

    def _traffic_report(self, line: LineConfig, now: datetime, ahead_s: float = 0.0) -> Optional[Dict[str, Any]]:
        with self._lock:
            cache = self._traffic.get(line.line_ref)
            if cache is None:
                cache = self._traffic[line.line_ref] = TtlCache(
                    self._config.refresh.traffic_s, label=f"Info trafic {line.id}", logger=log,
                    **self._cache_kwargs)

        def load() -> Any:
            payload = self._fetch(line_reports_url(self._config.prim.base_url, line.line_ref),
                                  self._headers(), 8.0)
            parse_line_reports(payload, now)  # valide la réponse avant de la garder
            return payload

        result: CacheResult[Any] = cache.get(load, ahead_s)
        if result.value is None:
            return None
        payload, only_delays = result.value, self._config.traffic.only_delays
        # À la minute près : les débuts et fins de perturbation sont donnés à la minute.
        minute = now.replace(second=0, microsecond=0)
        known = self._traffic_reports.get(line.line_ref)
        if known is not None and known[0] is payload and known[1] == minute and known[2] == only_delays:
            return known[3].to_dict()
        report = parse_line_reports(payload, now, only_delays)
        self._traffic_reports[line.line_ref] = (payload, minute, only_delays, report)
        return report.to_dict()

    # ───────────── Appels réseau ─────────────

    def _headers(self) -> Dict[str, str]:
        return {"apikey": self._config.prim.api_key}

    def _departures_cache(self, stop_id: str, label: str = "") -> TtlCache[List[Departure]]:
        with self._lock:
            cache = self._departures.get(stop_id)
            if cache is None:
                cache = self._departures[stop_id] = TtlCache(self._config.refresh.transport_s, label=label,
                                                             logger=log, **self._cache_kwargs)
            return cache

    def _load_departures(self, stop_id: str) -> List[Departure]:
        payload = self._fetch(stop_monitoring_url(self._config.prim.base_url, stop_id), self._headers(), 8.0)
        return all_departures(payload)

    def _load_navitia(self, stop_id: str, line_code: str) -> List[Departure]:
        url = navitia_departures_url(self._config.prim.base_url, stop_id, line_code)
        return parse_navitia_departures(self._fetch(url, self._headers(), 8.0), line_code)


def check_report(config: Config, fetch: FetchJson, resolver: StopResolver, now: datetime) -> str:
    """Texte de diagnostic pour ``python3 -m quai --check``.

    Pour chaque gare configurée : identifiant, lignes et destinations reçues,
    et nombre de départs retenus par chaque carte avec les filtres actuels.
    """
    out: List[str] = []
    if not config.prim.has_key:
        return MSG_NO_KEY
    by_station: Dict[Tuple[str, str], List[Tuple[str, PanelConfig]]] = {}
    for slot in config.slots:
        for panel in slot.panels:
            by_station.setdefault((panel.station, panel.stop_area_id), []).append((slot.name, panel))
    for (station, configured), panels in by_station.items():
        out.append(f"\n━━ {station} ━━")
        try:
            stop_id = resolver.resolve(station, configured)
        except (StopNotFound, HttpError, ValueError) as exc:
            out.append(f"  ✗ {exc}")
            continue
        out.append(f"  Zone d'arrêt : {stop_id}{' (configurée)' if configured else ' (trouvée automatiquement)'}")
        try:
            payload = fetch(stop_monitoring_url(config.prim.base_url, stop_id),
                            {"apikey": config.prim.api_key}, 8.0)
            departures = all_departures(payload)
        except (HttpError, SiriError, ValueError) as exc:
            out.append(f"  ✗ {describe_error(exc)} ({exc})")
            continue
        out.append(f"  {len(departures)} passage(s) reçu(s) :")
        for code, destination, count in summarize(payload):
            names = [l.id for l in config.lines.values() if l.line_ref == code]
            label = f"ligne {'/'.join(names)}" if names else "autre ligne"
            out.append(f"    {code or '?':8} {label:12} → {destination}  ×{count}")
        for slot_name, panel in panels:
            line = config.lines[panel.line]
            parsed = filter_departures(departures, line_code=line.line_ref,
                                       destination_match=panel.destination_match, now=now, limit=99)
            if not parsed.line_filter_applied:
                flag = "  ⚠ aucun code de ligne dans la réponse : filtre par destination seul"
            elif not parsed.line_seen:
                flag = "  ⚠ aucun train de cette ligne dans la réponse : line_ref à vérifier"
            else:
                flag = ""
            out.append(f"  [{slot_name}] ligne {line.id} vers {panel.direction} : "
                       f"{len(parsed.departures)} départ(s) retenu(s){flag}")
            if len(parsed.departures) < MIN_DEPARTURES:
                try:
                    url = navitia_departures_url(config.prim.base_url, stop_id, line.line_ref)
                    extra = filter_departures(
                        parse_navitia_departures(fetch(url, {"apikey": config.prim.api_key}, 8.0), line.line_ref),
                        line_code=line.line_ref, destination_match=panel.destination_match, now=now, limit=99)
                    out.append(f"      complément Navitia : {len(extra.departures)} départ(s)"
                               + (f", premier à {extra.departures[0].expected.astimezone(config.tz):%H:%M}"
                                  if extra.departures else ""))
                except (HttpError, ValueError) as exc:
                    out.append(f"      complément Navitia indisponible ({exc})")
    return "\n".join(out)
