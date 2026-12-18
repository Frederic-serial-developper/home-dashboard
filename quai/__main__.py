"""Point d'entrée : ``python3 -m quai``.

Exemples ::

    python3 -m quai                      # normal, lit config.toml
    python3 -m quai --demo               # fausses données, sans réseau ni clé
    python3 -m quai --force-slot Matin   # affiche la plage « Matin » à toute heure
    python3 -m quai --force-slot aucune  # force la disposition « Ambiance »
    python3 -m quai --config /chemin/config.toml
    python3 -m quai --find "La Défense"
    python3 -m quai --check
"""

from __future__ import annotations

if __name__ == "__main__":
    # Avant tout autre import : une mise à jour qui ne démarre pas (même une erreur
    # d'import) est annulée au bout de quelques essais. Voir quai/boot.py.
    import sys as _sys
    from .boot import guard_startup, is_server_start
    if is_server_start(_sys.argv[1:]):
        guard_startup()

import argparse  # noqa: E402 - après le garde-fou de démarrage
import dataclasses
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from . import __version__
from .admin import AdminService
from .boot import HEALTHY_AFTER_S, STATE_FILE, confirm_healthy
from .config import Config, ConfigError, load_config
from .ephemeris import EphemerisService
from .demo import DEMO_API_KEY, make_demo_fetch
from .http_client import HttpError, fetch_json, mask_secret
from .phones import PhoneRegistry
from .prefetch import Prefetcher
from .schedule import FORCE_NONE, find_active_slot
from .server import QuaiApp, create_server
from .stops import StopResolver, search_stop_areas
from .transport import TransportService, check_report
from .updater import Updater
from .weather import WeatherService

log = logging.getLogger("quai")

PROJECT_DIR = Path(__file__).resolve().parent.parent
KIOSK_SCRIPT = PROJECT_DIR / "deploy" / "kiosk.sh"
#: État des mises à jour (installation en attente, version à l'essai) : voir quai.boot.
UPDATE_STATE_FILE = STATE_FILE
#: Téléphones associés (empreintes de leurs clés), hors du dépôt git.
PHONES_FILE = PROJECT_DIR / ".cache" / "phones.json"
#: Plage de trains terminée plus tôt, gardée après un redémarrage.
TRANSPORT_STATE_FILE = PROJECT_DIR / ".cache" / "transport.json"
#: Une donnée expirée est rechargée en arrière-plan : une requête de l'écran n'attend
#: pas plus que ce délai (secondes) une source lente, elle repart avec la valeur d'avant.
REFRESH_WAIT_S = 1.5


def _parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python3 -m quai", description="Quai — tableau de bord tactile.")
    parser.add_argument("--config", type=Path, default=None,
                        help="chemin de config.toml (défaut : ./config.toml, puis celui du dossier de Quai)")
    parser.add_argument("--demo", action="store_true", help="fausses données, sans réseau ni clé API")
    parser.add_argument("--force-slot", metavar="NOM", help="affiche cette plage horaire à toute heure (« aucune » : jamais)")
    parser.add_argument("--find", metavar="GARE", help="cherche l'identifiant d'une gare et quitte")
    parser.add_argument("--check", action="store_true",
                        help="interroge chaque gare configurée et affiche les trains reçus")
    parser.add_argument("--host", help="adresse d'écoute (remplace general.host)")
    parser.add_argument("--port", type=int, help="port d'écoute (remplace general.port)")
    parser.add_argument("--verbose", action="store_true", help="journaux détaillés (DEBUG)")
    parser.add_argument("--version", action="version", version=f"quai {__version__}")
    return parser.parse_args(argv)


def _config_path(arg: Optional[Path]) -> Path:
    if arg is not None:
        return arg
    local = Path.cwd() / "config.toml"
    return local if local.is_file() else PROJECT_DIR / "config.toml"


def _load(args: argparse.Namespace) -> Tuple[Config, Path]:
    path = _config_path(args.config)
    if args.demo and not path.is_file():
        # Le mode démo doit marcher juste après le téléchargement, sans configuration.
        path = PROJECT_DIR / "config.example.toml"
    config = load_config(path)
    log.info("Configuration : %s", path)
    general = config.general
    if args.host is not None or args.port is not None:
        general = dataclasses.replace(general,
                                      host=general.host if args.host is None else args.host,
                                      port=general.port if args.port is None else args.port)
    prim = config.prim
    if args.demo:
        prim = dataclasses.replace(prim, api_key=DEMO_API_KEY)
    return dataclasses.replace(config, general=general, prim=prim), path


def main(argv: Optional[List[str]] = None) -> int:
    """Lance le serveur ou une commande d'aide ; renvoie le code de sortie."""
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    if args.find:
        return _find(args.find)

    try:
        config, config_path = _load(args)
    except ConfigError as exc:
        print(f"Erreur de configuration : {exc}", file=sys.stderr)
        return 2

    def now() -> datetime:
        return datetime.now(config.tz)

    fetch = make_demo_fetch(now) if args.demo else fetch_json
    cache_file = None if args.demo else PROJECT_DIR / ".cache" / "stops.json"
    resolver = StopResolver(cache_file, fetch)

    if args.check:
        print(check_report(config, fetch, resolver, now()))
        return 0

    if (args.force_slot and args.force_slot.lower() != FORCE_NONE
            and find_active_slot(config.slots, now(), args.force_slot) is None):
        names = ", ".join(s.name for s in config.slots)
        print(f"Plage inconnue « {args.force_slot} » (plages : {names})", file=sys.stderr)
        return 2

    app = QuaiApp(
        config=config,
        weather=WeatherService(config, fetch, now, refresh_wait_s=REFRESH_WAIT_S),
        transport=TransportService(config, fetch, now, resolver, forced_slot=args.force_slot,
                                   refresh_wait_s=REFRESH_WAIT_S,
                                   state_file=None if args.demo else TRANSPORT_STATE_FILE),
        demo=args.demo,
        ephemeris=EphemerisService(config, fetch, now, refresh_wait_s=REFRESH_WAIT_S),
        # En démo, les téléphones associés ne sont gardés qu'en mémoire.
        phones=PhoneRegistry(None if args.demo else PHONES_FILE),
    )
    try:
        server = create_server(app, config.general.host, config.general.port)
    except OSError as exc:
        print(f"Impossible d'écouter sur {config.general.host}:{config.general.port} : {exc}", file=sys.stderr)
        return 1

    # Les sources sont rechargées en arrière-plan, un peu avant d'expirer : les requêtes de
    # l'écran trouvent des données fraîches sans attendre le réseau.
    tasks = [lambda ahead: app.weather.snapshot(ahead), lambda ahead: app.transport.snapshot(ahead_s=ahead)]
    if app.ephemeris is not None:
        tasks.append(lambda ahead: app.ephemeris.snapshot(ahead))
    app.prefetcher = Prefetcher(tasks)

    restart = threading.Event()

    def request_restart() -> None:
        # La réponse HTTP part d'abord ; le serveur s'arrête une demi-seconde plus tard.
        def stop() -> None:
            time.sleep(0.5)
            restart.set()
            server.shutdown()
        threading.Thread(target=stop, daemon=True).start()

    # En démo, les réglages ne sont appliqués qu'en mémoire (config.toml n'est pas modifié),
    # et l'affichage plein écran n'existe pas.
    app.admin = AdminService(None if args.demo else config_path, app.reconfigure, request_restart,
                             None if args.demo or not KIOSK_SCRIPT.is_file() else _close_kiosk,
                             None if args.demo else Updater(PROJECT_DIR, UPDATE_STATE_FILE))

    # systemd arrête le service par SIGTERM : on sort proprement.
    signal.signal(signal.SIGTERM, _stop_on_signal)
    log.info("Quai %s%s sur http://%s:%d — clé PRIM : %s",
             __version__, " (démo)" if args.demo else "", config.general.host, config.general.port,
             mask_secret(config.prim.api_key))
    if args.force_slot:
        log.info("Plage forcée : %s", args.force_slot)
    if not args.demo:
        _confirm_update_later(UPDATE_STATE_FILE)
    app.prefetcher.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Arrêt demandé")
    finally:
        app.prefetcher.stop(timeout=1.0)
        server.server_close()
    if restart.is_set():
        _restart_process(argv)
    return 0


def _confirm_update_later(state_file: Path, delay_s: float = HEALTHY_AFTER_S) -> threading.Timer:
    """Après ``delay_s`` secondes de fonctionnement, valide une mise à jour à l'essai (quai.boot)."""
    def confirm() -> None:
        if confirm_healthy(state_file):
            log.info("Mise à jour validée : le serveur fonctionne")
    timer = threading.Timer(delay_s, confirm)
    timer.daemon = True
    timer.start()
    return timer


def _close_kiosk() -> None:
    """Lance ``kiosk.sh stop`` une demi-seconde plus tard, après l'envoi de la réponse HTTP.

    Le script ne ferme que le Chromium de Quai (profil dédié) et sa boucle de relance :
    l'écran revient au bureau. ``kiosk.sh start`` (ou une nouvelle session) le relance.
    """
    def stop() -> None:
        time.sleep(0.5)
        try:
            subprocess.run(["bash", str(KIOSK_SCRIPT), "stop"], timeout=15, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Fermeture de l'affichage impossible : %s", exc)
    threading.Thread(target=stop, daemon=True).start()


def _restart_process(argv: Optional[List[str]]) -> None:
    """Relance ``python3 -m quai`` avec les mêmes options, dans le même processus."""
    args = list(sys.argv[1:] if argv is None else argv)
    log.info("Redémarrage…")
    logging.shutdown()
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(PROJECT_DIR), env.get("PYTHONPATH", "")]))
    os.execve(sys.executable, [sys.executable, "-m", "quai", *args], env)


def _stop_on_signal(signum: int, frame: object) -> None:
    """Transforme SIGTERM en KeyboardInterrupt pour sortir de ``serve_forever``."""
    raise KeyboardInterrupt


def _find(name: str) -> int:
    try:
        areas = search_stop_areas(name, fetch_json)
        if not areas:
            areas = search_stop_areas(name, fetch_json, rail_only=False)
    except (HttpError, ValueError) as exc:
        print(f"Recherche impossible : {exc}", file=sys.stderr)
        return 1
    if not areas:
        print(f"Aucune gare trouvée pour « {name} ».")
        return 1
    print(f"{'Identifiant':>12}  {'Type':12}  Nom (commune)")
    for area in areas[:15]:
        print(f"{area.id:>12}  {area.type:12}  {area.name} ({area.town})")
    print("\nRecopiez l'identifiant dans stop_area_id de config.toml.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
