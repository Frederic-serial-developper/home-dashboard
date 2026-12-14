"""Mise à jour depuis l'admin : ``git fetch``, avance rapide, tests, retour arrière si échec.

Tout se fait sous l'utilisateur du service, sans ``sudo`` : seul le code du
dossier change. Le redémarrage est ensuite demandé par l'appelant (même
mécanisme que le bouton « Redémarrer le service »). Une mise à jour qui touche
``deploy/`` (service systemd, installation, kiosque) est signalée : il reste
alors à lancer ``./deploy/update.sh`` en SSH.

Étapes :

1. :meth:`Updater.check` — vérifie le dépôt (pas de modification locale,
   branche suivie), ``git fetch``, liste les nouveaux commits. Rien n'est modifié.
2. :meth:`Updater.install` — avance rapide sur le commit vu à l'étape 1 et
   rien d'autre, lance les tests ; s'ils échouent, revient au commit d'avant.
   Sinon, la nouvelle version est mise **à l'essai** : si elle ne démarre pas,
   :mod:`quai.boot` revient au commit d'avant (voir ce module).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .fileio import atomic_write_text

log = logging.getLogger(__name__)

FETCH_TIMEOUT_S = 30
GIT_TIMEOUT_S = 15
TESTS_TIMEOUT_S = 120
#: Variable qui fait sauter les tests des scripts de déploiement (lents, et qui
#: relancent eux-mêmes la suite) quand la suite vérifie une mise à jour.
SKIP_DEPLOY_TESTS_ENV = "QUAI_SKIP_DEPLOY_TESTS"
#: Dossiers dont la modification demande ``./deploy/update.sh`` (droits administrateur).
DEPLOY_PATHS = ("deploy/",)
#: Lignes de sortie des tests renvoyées à l'admin en cas d'échec.
TAIL_LINES = 12

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class UpdateError(ValueError):
    """Mise à jour impossible ; le message est affiché tel quel dans l'admin."""

    def __init__(self, message: str, details: str = "") -> None:
        super().__init__(message)
        self.details = details


class Updater:
    """Mise à jour du dossier ``repo`` (un clone git).

    :param repo: racine du dépôt.
    :param state_file: petit fichier JSON qui retient qu'une mise à jour a
        touché ``deploy/`` (``./deploy/update.sh`` l'efface).
    :param run: exécute une commande (``subprocess.run`` ; remplaçable en test).
    """

    def __init__(self, repo: Path, state_file: Path, run: Runner = subprocess.run,
                 python: str = sys.executable) -> None:
        self.repo = Path(repo)
        self.state_file = Path(state_file)
        self._run = run
        self._python = python
        self._lock = threading.Lock()
        self._target: Optional[str] = None  # commit vu par la dernière recherche
        #: Commit en place, lu une fois : l'admin le demande toutes les quelques secondes,
        #: et il ne change qu'avec une mise à jour (suivie d'un redémarrage).
        self._current: Optional[str] = None

    # ───────────── Lecture ─────────────

    def current(self) -> Optional[str]:
        """Commit court en place, ou ``None`` hors dépôt git (``git`` n'est lancé qu'une fois)."""
        if self._current is None:
            try:
                self._current = self._git("rev-parse", "--short", "HEAD", quiet=True)
            except UpdateError:
                return None
        return self._current

    def last_rollback(self) -> Optional[Dict[str, str]]:
        """Dernier retour arrière fait au démarrage (version qui ne démarrait pas), ou ``None``."""
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8")).get("rolled_back")
        except (OSError, ValueError, AttributeError):
            return None
        return data if isinstance(data, dict) else None

    def deploy_pending(self) -> bool:
        """Une mise à jour installée depuis l'admin attend ``./deploy/update.sh``."""
        try:
            return bool(json.loads(self.state_file.read_text(encoding="utf-8")).get("deploy_pending"))
        except (OSError, ValueError, AttributeError):
            return False

    # ───────────── Étape 1 : recherche ─────────────

    def check(self) -> Dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            raise UpdateError("Une mise à jour est déjà en cours")
        try:
            self._preflight()
            self._git("fetch", "--quiet", timeout=FETCH_TIMEOUT_S,
                      error="Impossible de joindre le dépôt (réseau ou accès git)")
            target = self._git("rev-parse", "@{u}")
            ahead = int(self._git("rev-list", "--count", "@{u}..HEAD"))
            commits = self._commits("HEAD..@{u}")
            if commits and ahead:
                raise UpdateError("Le code local et le dépôt ont divergé : mise à jour à faire en SSH")
            self._target = target if commits else None
            return {
                "current": self._git("rev-parse", "--short", "HEAD"),
                "available": len(commits),
                "commits": commits,
                "deploy_changed": bool(commits) and bool(self._deploy_files("HEAD", target)),
            }
        finally:
            self._lock.release()

    # ───────────── Étape 2 : installation ─────────────

    def install(self) -> Dict[str, Any]:
        """Installe le commit trouvé par :meth:`check`. Ne redémarre pas."""
        if not self._lock.acquire(blocking=False):
            raise UpdateError("Une mise à jour est déjà en cours")
        try:
            target = self._target
            if target is None:
                raise UpdateError("Recherchez d'abord une mise à jour")
            self._preflight()
            previous = self._git("rev-parse", "HEAD")
            deploy = self._deploy_files(previous, target)
            self._current = None  # le commit en place va changer
            self._git("merge", "--ff-only", "--quiet", target,
                      error="Avance rapide impossible : mise à jour à faire en SSH")
            log.info("Mise à jour : %s → %s (retour arrière : git reset --hard %s)",
                     previous[:7], target[:7], previous)
            ok, output = self._run_tests()
            if not ok:
                self._git("reset", "--hard", "--quiet", previous,
                          error=f"Retour arrière impossible : git reset --hard {previous}")
                log.warning("Mise à jour annulée, des tests échouent :\n%s", output)
                raise UpdateError("Mise à jour annulée : des tests échouent", _tail(output))
            self._target = None
            now = datetime.now(timezone.utc).isoformat()
            state = self._read_state()
            state.pop("rolled_back", None)
            if deploy:
                state.update({"deploy_pending": True, "files": deploy, "previous": previous, "at": now})
            # À l'essai jusqu'à ce que le serveur redémarré ait tenu une minute (quai.boot).
            state["probation"] = {"previous": previous, "target": target, "starts": 0, "at": now}
            self._write_state(state)
            return {"previous": previous[:7], "current": target[:7], "deploy_changed": bool(deploy)}
        finally:
            self._lock.release()

    # ───────────── Interne ─────────────

    def _preflight(self) -> None:
        if not (self.repo / ".git").exists():
            raise UpdateError("Ce dossier n'est pas un dépôt git : mise à jour à faire à la main")
        dirty = self._git("status", "--porcelain", "--untracked-files=no")
        if dirty:
            files = ", ".join(line[3:] for line in dirty.splitlines()[:3])
            raise UpdateError(f"Fichiers modifiés sur le Pi ({files}) : mise à jour à faire en SSH")
        self._git("rev-parse", "--abbrev-ref", "@{u}",
                  error="La branche ne suit aucune branche distante (git branch -u)")

    def _commits(self, revs: str) -> List[Dict[str, str]]:
        out = self._git("log", "--format=%h%x1f%s%x1f%cI", revs)
        commits = []
        for line in out.splitlines():
            sha, title, date = (line.split("\x1f") + ["", ""])[:3]
            commits.append({"sha": sha, "title": title, "date": date})
        return commits

    def _deploy_files(self, old: str, new: str) -> List[str]:
        out = self._git("diff", "--name-only", f"{old}...{new}", "--", *DEPLOY_PATHS)
        return out.splitlines()

    def _run_tests(self) -> Tuple[bool, str]:
        try:
            done = self._run([self._python, "-m", "unittest", "discover", "-s", "tests"],
                             cwd=str(self.repo), capture_output=True, text=True, timeout=TESTS_TIMEOUT_S,
                             env={**os.environ, SKIP_DEPLOY_TESTS_ENV: "1"})
        except subprocess.TimeoutExpired:
            return False, f"Tests interrompus après {TESTS_TIMEOUT_S} s"
        except OSError as exc:
            return False, f"Tests impossibles à lancer : {exc}"
        return done.returncode == 0, (done.stdout or "") + (done.stderr or "")

    def _git(self, *args: str, timeout: float = GIT_TIMEOUT_S, error: str = "", quiet: bool = False) -> str:
        cmd: Sequence[str] = ["git", "-C", str(self.repo), *args]
        try:
            done = self._run(list(cmd), capture_output=True, text=True, timeout=timeout,
                             env=_git_env())
        except subprocess.TimeoutExpired as exc:
            raise UpdateError(error or "git ne répond pas") from exc
        except OSError as exc:
            raise UpdateError("git est introuvable") from exc
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip()
            if not quiet:
                log.warning("git %s : %s", " ".join(args), detail)
            raise UpdateError(error or f"git {args[0]} a échoué", detail)
        return (done.stdout or "").strip()

    def _read_state(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_state(self, data: Dict[str, Any]) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.state_file, json.dumps(data))
        except OSError as exc:
            log.warning("Impossible d'écrire %s : %s", self.state_file, exc)


def _git_env() -> Dict[str, str]:
    env = dict(os.environ)
    # Jamais de question interactive (mot de passe, hôte inconnu) : échec immédiat à la place.
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    env["LC_ALL"] = "C"
    return env


def _tail(text: str) -> str:
    return "\n".join(text.strip().splitlines()[-TAIL_LINES:])
