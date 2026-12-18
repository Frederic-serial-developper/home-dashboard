"""Tests des scripts de déploiement (deploy/*.sh), lancés pour de vrai dans des dossiers temporaires.

``sudo`` est remplacé par un faux qui note ses appels (et ce que reçoit ``sudo tee``) :
rien n'est installé sur la machine. Ces tests sont sautés quand la suite est lancée par
``update.sh`` ou par la mise à jour de l'admin (variable ``QUAI_SKIP_DEPLOY_TESTS``) :
ils relancent eux-mêmes la suite de tests et prendraient trop de temps sur le Pi.
"""

import getpass
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from helpers import PROJECT

SKIP = bool(os.environ.get("QUAI_SKIP_DEPLOY_TESTS"))
HAS_GIT = bool(shutil.which("git")) and (PROJECT / ".git").exists()
FAKE_SUDO = """#!/bin/sh
echo "$*" >> "$SUDO_LOG"
if [ "$1" = tee ]; then cat > "$SUDO_LOG.tee"; fi
exit 0
"""


#: Réglages git de l'utilisateur ignorés (signature des commits, branche par défaut…).
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={**os.environ, **GIT_ENV})


def head(cwd):
    return subprocess.run(["git", "-C", str(cwd), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipIf(SKIP, "lancé par update.sh ou par l'admin")
@unittest.skipUnless(HAS_GIT and sys.version_info >= (3, 11), "git et Python 3.11+ nécessaires")
class UpdateScriptTest(unittest.TestCase):
    """update.sh : retour à la version d'avant si les tests échouent, rien n'est installé."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        remote = self.tmp / "remote.git"
        git(self.tmp, "init", "--bare", "-q", "-b", "main", str(remote))
        # Chemin avec un espace : le service et l'autostart doivent le supporter.
        self.work = self.tmp / "mon dossier" / "quai"
        self.work.mkdir(parents=True)
        files = subprocess.run(["git", "-C", str(PROJECT), "ls-files"], check=True,
                               capture_output=True, text=True).stdout.splitlines()
        for name in files:
            source = PROJECT / name
            if source.is_file():  # version du dossier de travail, même non validée
                (self.work / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, self.work / name)
        git(self.work, "init", "-q", "-b", "main")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", "version 1")
        git(self.work, "remote", "add", "origin", str(remote))
        git(self.work, "push", "-q", "-u", "origin", "main")
        self.before = head(self.work)

        other = self.tmp / "autre"
        git(self.tmp, "clone", "-q", str(remote), str(other))
        (other / "tests" / "test_casse.py").write_text(
            "import unittest\n\nclass Casse(unittest.TestCase):\n"
            "    def test_echec(self):\n        self.fail('régression')\n", encoding="utf-8")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "version 2 cassée")
        git(other, "push", "-q")
        self.broken = head(other)

        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "sudo").write_text(FAKE_SUDO, encoding="utf-8")
        (bin_dir / "python3").symlink_to(sys.executable)
        (bin_dir / "sudo").chmod(0o755)
        (self.tmp / "home").mkdir()
        self.sudo_log = self.tmp / "sudo.log"
        self.env = {**os.environ, **GIT_ENV, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "HOME": str(self.tmp / "home"), "SUDO_LOG": str(self.sudo_log),
                    "QUAI_SKIP_DEPLOY_TESTS": "1"}

    def run_update(self, *args):
        return subprocess.run(["bash", str(self.work / "deploy" / "update.sh"), *args], cwd=str(self.tmp),
                              env=self.env, capture_output=True, text=True, timeout=300)

    def test_failing_tests_roll_back(self):
        done = self.run_update()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("retour à la version précédente", done.stderr)
        self.assertEqual(head(self.work), self.before)
        self.assertFalse((self.work / "tests" / "test_casse.py").exists())
        self.assertFalse(self.sudo_log.exists(), "rien ne doit être installé")

    def test_force_installs_with_quoted_paths(self):
        # Une installation depuis l'admin attendait update.sh ; sa version est encore à l'essai.
        cache = self.work / ".cache"
        cache.mkdir()
        probation = {"previous": self.before, "target": self.before, "starts": 1}
        (cache / "update.json").write_text(json.dumps({
            "deploy_pending": True, "files": ["deploy/kiosk.sh"], "previous": self.before, "at": "t",
            "rolled_back": {"from": "x", "to": "y"}, "probation": probation}), encoding="utf-8")
        done = self.run_update("--force")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # Le bandeau « lancez update.sh » disparaît ; le garde-fou de démarrage reste armé.
        state = json.loads((cache / "update.json").read_text(encoding="utf-8"))
        self.assertEqual(state, {"probation": probation})
        self.assertEqual(head(self.work), self.broken)
        self.assertIn("systemctl restart quai", self.sudo_log.read_text(encoding="utf-8"))
        unit = Path(f"{self.sudo_log}.tee").read_text(encoding="utf-8")
        python = (self.tmp / "bin").resolve() / "python3"
        work = self.work  # chemin tel que l'écrit install.sh (pwd), liens symboliques non résolus
        self.assertIn(f'ExecStart="{python}" -m quai --config "{work}/config.toml"\n', unit)
        self.assertIn(f"WorkingDirectory={work}\n", unit)
        self.assertIn(f"User={getpass.getuser()}\n", unit)
        for marker in ("@USER@", "@DIR@", "@PYTHON@"):
            self.assertNotIn(marker, unit)


@unittest.skipIf(sys.platform == "win32", "bash nécessaire")
class SedEscapeTest(unittest.TestCase):
    """install.sh : les chemins sont recopiés tels quels dans le service, même avec | & ou \\."""

    def test_sed_escape(self):
        line = next(l for l in (PROJECT / "deploy" / "install.sh").read_text(encoding="utf-8").splitlines()
                    if l.startswith("sed_escape()"))
        for value in ("/home/pi/quai", "/home/pi/mon dossier", "/a|b&c\\d"):
            script = f'{line}\nprintf "X=@DIR@" | sed -e "s|@DIR@|$(sed_escape "$1")|g"'
            out = subprocess.run(["bash", "-c", script, "bash", value], check=True,
                                 capture_output=True, text=True).stdout
            self.assertEqual(out, f"X={value}", value)


@unittest.skipIf(sys.platform == "win32", "bash nécessaire")
class KioskPidfileTest(unittest.TestCase):
    """kiosk.sh stop : un fichier PID périmé ne doit jamais tuer un autre programme."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = {**os.environ, "XDG_RUNTIME_DIR": str(self.tmp), "HOME": str(self.tmp)}

    def spawn(self, *args):
        proc = subprocess.Popen(list(args), start_new_session=True)
        self.addCleanup(self._kill, proc)
        (self.tmp / "quai-kiosk.pid").write_text(str(proc.pid))
        time.sleep(0.2)
        return proc

    @staticmethod
    def _kill(proc):
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

    def stop(self):
        subprocess.run(["bash", str(PROJECT / "deploy" / "kiosk.sh"), "stop"], env=self.env,
                       check=True, capture_output=True, timeout=15)

    def test_stale_pid_of_other_program_is_spared(self):
        other = self.spawn("sleep", "30")
        self.stop()
        time.sleep(0.2)
        self.assertIsNone(other.poll(), "kiosk.sh stop a tué un programme qui n'était pas le sien")
        self.assertFalse((self.tmp / "quai-kiosk.pid").exists())

    def test_own_loop_is_stopped(self):
        # « ; true » : bash reste le processus (sinon il serait remplacé par sleep).
        loop = self.spawn("bash", "-c", "sleep 30; true", "deploy/kiosk.sh", "_loop")
        self.stop()
        loop.wait(timeout=5)
        self.assertIsNotNone(loop.returncode)


if __name__ == "__main__":
    unittest.main()
