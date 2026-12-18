"""Garde-fou au démarrage : retour à la version d'avant si une mise à jour ne démarre pas.

Une mise à jour faite depuis l'admin n'est installée que si les tests passent, mais une
erreur peut n'apparaître qu'au démarrage réel (configuration du Pi refusée par la
nouvelle version, fichier manquant…). Le service redémarrerait alors en boucle
(``Restart=always``) et seul un accès SSH permettrait de réparer.

Déroulé :

1. :meth:`quai.updater.Updater.install` met la nouvelle version **à l'essai** : il note
   dans ``.cache/update.json`` le commit d'avant (``probation``).
2. À chaque démarrage, :func:`guard_startup` compte un essai, **avant** d'importer le
   reste du programme (une erreur d'import de la nouvelle version est donc couverte).
3. Si le serveur tourne :data:`HEALTHY_AFTER_S` secondes, :func:`confirm_healthy` retire
   la mise à l'essai.
4. Au-delà de :data:`MAX_FAILED_STARTS` démarrages sans confirmation, le dossier revient
   au commit d'avant (``git reset --hard``) ; l'admin l'annonce (``rolled_back``).

Ce module n'utilise que la bibliothèque standard et n'importe rien de ``quai``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

PROJECT_DIR = Path(__file__).resolve().parent.parent
#: État des mises à jour, aussi lu par ``quai.updater`` ; ``./deploy/update.sh`` le nettoie (:func:`deploy_done`).
STATE_FILE = PROJECT_DIR / ".cache" / "update.json"
#: Démarrages tolérés sans que le serveur ait tenu :data:`HEALTHY_AFTER_S` secondes.
MAX_FAILED_STARTS = 3
#: Le serveur qui tourne depuis ce délai valide la nouvelle version.
HEALTHY_AFTER_S = 60.0
GIT_TIMEOUT_S = 30

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def read_state(path: Path) -> Dict[str, Any]:
    """Contenu de ``update.json`` ; vide s'il est absent ou illisible."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(path: Path, data: Dict[str, Any]) -> None:
    """Écrit ``update.json`` (fichier temporaire, fsync, remplacement, fsync du dossier).

    Même méthode que ``quai.fileio.atomic_write_text``, recopiée ici : ce module
    n'importe rien de ``quai`` (voir la description du module).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    try:
        fd = os.open(str(path.parent), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # certains systèmes de fichiers refusent fsync sur un dossier
    finally:
        os.close(fd)


#: Clés de ``update.json`` qui décrivent une installation en attente de ``./deploy/update.sh``.
DEPLOY_KEYS = ("deploy_pending", "files", "previous", "at")


def deploy_done(path: Path = STATE_FILE) -> None:
    """``./deploy/update.sh`` a réinstallé le service : plus rien n'attend en SSH.

    Retire l'installation en attente et l'annonce d'un retour arrière, mais **garde**
    une version à l'essai (``probation``) : si celle qui vient d'être installée ne
    démarre pas, le retour à la version d'avant doit toujours avoir lieu.
    """
    path = Path(path)
    state = read_state(path)
    for key in (*DEPLOY_KEYS, "rolled_back"):
        state.pop(key, None)
    if state:
        write_state(path, state)
    elif path.exists():
        path.unlink()


#: Options qui ne lancent pas le serveur : elles ne comptent pas comme un démarrage.
NOT_SERVER_OPTIONS = ("--find", "--check", "--version", "-h", "--help", "--demo")


def is_server_start(argv: Any) -> bool:
    """Vrai si la ligne de commande lance le vrai serveur (ni outil, ni démo)."""
    return not any(str(arg).split("=", 1)[0] in NOT_SERVER_OPTIONS for arg in argv)


def guard_startup(repo: Path = PROJECT_DIR, state_file: Path = STATE_FILE, run: Runner = subprocess.run,
                  max_starts: int = MAX_FAILED_STARTS) -> Optional[str]:
    """Compte un démarrage de la version à l'essai ; revient à la précédente au-delà de ``max_starts``.

    Ne lève jamais : un souci ici ne doit pas empêcher le service de démarrer.

    :returns: un message si le retour arrière a eu lieu, sinon ``None``.
    """
    try:
        state = read_state(state_file)
        probation = state.get("probation")
        if not isinstance(probation, dict):
            return None
        starts = int(probation.get("starts", 0)) + 1
        if starts <= max_starts:
            state["probation"] = {**probation, "starts": starts}
            write_state(state_file, state)
            return None
        previous, target = str(probation.get("previous") or ""), str(probation.get("target") or "")
        state.pop("probation", None)
        if not previous:
            write_state(state_file, state)
            return None
        done = run(["git", "-C", str(repo), "reset", "--hard", "--quiet", previous],
                   capture_output=True, text=True, timeout=GIT_TIMEOUT_S,
                   env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
        if done.returncode != 0:
            message = (f"Quai : la version {target[:7]} ne démarre pas et le retour à {previous[:7]} a échoué "
                       f"({(done.stderr or '').strip()}) : git reset --hard {previous}")
        else:
            state["rolled_back"] = {"from": target[:7], "to": previous[:7],
                                    "at": datetime.now(timezone.utc).isoformat()}
            message = (f"Quai : la version {target[:7]} n'a pas démarré après {max_starts} essais : "
                       f"retour à la version {previous[:7]}")
        write_state(state_file, state)
        print(message, file=sys.stderr, flush=True)
        return message
    except Exception as exc:  # noqa: BLE001 - jamais bloquant
        print(f"Quai : vérification de la mise à jour impossible ({exc})", file=sys.stderr, flush=True)
        return None


def confirm_healthy(state_file: Path = STATE_FILE) -> bool:
    """Le serveur tourne : la version à l'essai est validée. Vrai s'il y en avait une."""
    try:
        state = read_state(state_file)
        if "probation" not in state:
            return False
        state.pop("probation")
        write_state(state_file, state)
        return True
    except OSError:
        return False


if __name__ == "__main__":
    # ``python3 -m quai.boot deploy-done [fichier]`` : appelé par ./deploy/update.sh.
    if len(sys.argv) >= 2 and sys.argv[1] == "deploy-done":
        deploy_done(Path(sys.argv[2]) if len(sys.argv) > 2 else STATE_FILE)
    else:
        print("Usage : python3 -m quai.boot deploy-done [update.json]", file=sys.stderr)
        sys.exit(2)
