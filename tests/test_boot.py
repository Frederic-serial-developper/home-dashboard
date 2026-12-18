"""Tests du garde-fou de démarrage : une mise à jour qui ne démarre pas est annulée."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from quai import boot
from quai.boot import confirm_healthy, deploy_done, guard_startup, is_server_start, read_state, write_state
from quai.updater import Updater

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, check=True,
                          capture_output=True, text=True).stdout.strip()


class StateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / ".cache" / "update.json"

    def write(self, data):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(data), encoding="utf-8")

    def test_nothing_on_probation(self):
        self.assertIsNone(guard_startup(Path(self._tmp.name), self.state))
        self.assertFalse(self.state.exists())

    def test_unreadable_state_is_ignored(self):
        self.state.parent.mkdir(parents=True)
        self.state.write_text("{pas du json", encoding="utf-8")
        self.assertIsNone(guard_startup(Path(self._tmp.name), self.state))
        self.assertEqual(read_state(self.state), {})

    def test_starts_are_counted(self):
        self.write({"deploy_pending": True, "probation": {"previous": "a" * 40, "target": "b" * 40, "starts": 0}})
        calls = []
        for expected in (1, 2, 3):
            self.assertIsNone(guard_startup(Path(self._tmp.name), self.state, run=lambda *a, **k: calls.append(a)))
            self.assertEqual(read_state(self.state)["probation"]["starts"], expected)
        self.assertEqual(calls, [], "pas de retour arrière avant le 4e démarrage")
        self.assertTrue(read_state(self.state)["deploy_pending"], "le reste de l'état est gardé")

    def test_confirm_healthy(self):
        self.write({"deploy_pending": True, "probation": {"previous": "a", "target": "b", "starts": 1}})
        self.assertTrue(confirm_healthy(self.state))
        self.assertEqual(read_state(self.state), {"deploy_pending": True})
        self.assertFalse(confirm_healthy(self.state))
        self.assertFalse(confirm_healthy(Path(self._tmp.name) / "absent.json"))

    def test_failed_git_is_reported_and_never_raises(self):
        self.write({"probation": {"previous": "a" * 40, "target": "b" * 40, "starts": 3}})

        def failing(*args, **kwargs):
            return subprocess.CompletedProcess(args, 1, "", "fatal: bad revision")

        with redirect_stderr(io.StringIO()) as err:
            message = guard_startup(Path(self._tmp.name), self.state, run=failing)
        self.assertIn("a échoué", message)
        self.assertIn("git reset --hard", err.getvalue())
        self.assertNotIn("probation", read_state(self.state))
        self.assertNotIn("rolled_back", read_state(self.state))

    def test_unexpected_error_never_blocks_startup(self):
        self.write({"probation": {"previous": "a", "target": "b", "starts": "pas un nombre"}})
        with redirect_stderr(io.StringIO()):
            self.assertIsNone(guard_startup(Path(self._tmp.name), self.state))

    def test_deploy_done_keeps_probation(self):
        probation = {"previous": "a", "target": "b", "starts": 1}
        self.write({"deploy_pending": True, "files": ["deploy/x"], "previous": "a", "at": "t",
                    "rolled_back": {"from": "c", "to": "a"}, "probation": probation})
        deploy_done(self.state)
        self.assertEqual(read_state(self.state), {"probation": probation})

    def test_deploy_done_removes_empty_file(self):
        self.write({"deploy_pending": True, "files": [], "previous": "a", "at": "t"})
        deploy_done(self.state)
        self.assertFalse(self.state.exists())
        deploy_done(self.state)  # absent : sans erreur
        self.assertFalse(self.state.exists())

    def test_deploy_done_command_line(self):
        self.write({"deploy_pending": True, "probation": {"previous": "a", "target": "b", "starts": 0}})
        done = subprocess.run([sys.executable, "-m", "quai.boot", "deploy-done", str(self.state)],
                              cwd=str(boot.PROJECT_DIR), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(list(read_state(self.state)), ["probation"])
        bad = subprocess.run([sys.executable, "-m", "quai.boot"], cwd=str(boot.PROJECT_DIR),
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)

    def test_write_state_is_atomic(self):
        write_state(self.state, {"a": 1})
        self.assertEqual(read_state(self.state), {"a": 1})
        self.assertEqual([p.name for p in self.state.parent.iterdir()], ["update.json"])

    def test_server_start_detection(self):
        self.assertTrue(is_server_start([]))
        self.assertTrue(is_server_start(["--config", "/x/config.toml", "--verbose"]))
        for argv in (["--check"], ["--find", "Gare"], ["--find=Gare"], ["--version"], ["-h"], ["--demo"]):
            self.assertFalse(is_server_start(argv), argv)

    def test_defaults_point_to_the_project(self):
        self.assertEqual(boot.STATE_FILE, boot.PROJECT_DIR / ".cache" / "update.json")
        from quai.__main__ import UPDATE_STATE_FILE
        self.assertEqual(boot.STATE_FILE, UPDATE_STATE_FILE)


@unittest.skipUnless(shutil.which("git"), "git absent")
class RollbackTest(unittest.TestCase):
    """De bout en bout : installation depuis l'admin, puis version qui ne démarre pas."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.remote, self.pi, self.dev = root / "remote.git", root / "pi", root / "dev"
        git(root, "init", "--bare", "-b", "main", str(self.remote))
        git(root, "clone", str(self.remote), str(self.dev))
        git(self.dev, "checkout", "-b", "main")
        self.commit("tests/test_x.py", PASSING, "début")
        git(self.dev, "push", "-u", "origin", "main")
        git(root, "clone", str(self.remote), str(self.pi))
        self.state = self.pi / ".cache" / "update.json"
        self.updater = Updater(self.pi, self.state, python=sys.executable)
        saved = {k: os.environ.get(k) for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
        os.environ.update({k: v for k, v in GIT_ENV.items() if k.startswith("GIT_CONFIG")})
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])

    def commit(self, path, text, message):
        target = self.dev / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        git(self.dev, "add", path)
        git(self.dev, "commit", "-m", message)
        git(self.dev, "push")

    def install_new_version(self):
        previous = git(self.pi, "rev-parse", "HEAD")
        self.commit("quai_new.py", "x = 1\n", "nouvelle version")
        self.updater.check()
        self.updater.install()
        return previous, git(self.pi, "rev-parse", "HEAD")

    def test_install_puts_version_on_probation(self):
        previous, target = self.install_new_version()
        probation = read_state(self.state)["probation"]
        self.assertEqual((probation["previous"], probation["target"], probation["starts"]), (previous, target, 0))

    def test_version_that_never_starts_is_rolled_back(self):
        previous, target = self.install_new_version()
        for _ in range(boot.MAX_FAILED_STARTS):  # démarre, plante avant la confirmation
            self.assertIsNone(guard_startup(self.pi, self.state))
        self.assertEqual(git(self.pi, "rev-parse", "HEAD"), target)
        with redirect_stderr(io.StringIO()):
            message = guard_startup(self.pi, self.state)
        self.assertIn("retour à la version", message)
        self.assertEqual(git(self.pi, "rev-parse", "HEAD"), previous)
        self.assertEqual(self.updater.last_rollback()["from"], target[:7])
        self.assertEqual(self.updater.last_rollback()["to"], previous[:7])
        self.assertIsNone(guard_startup(self.pi, self.state), "plus rien à l'essai")

    def test_healthy_version_is_kept(self):
        _, target = self.install_new_version()
        guard_startup(self.pi, self.state)
        confirm_healthy(self.state)
        for _ in range(boot.MAX_FAILED_STARTS + 2):
            guard_startup(self.pi, self.state)
        self.assertEqual(git(self.pi, "rev-parse", "HEAD"), target)
        self.assertIsNone(self.updater.last_rollback())

    def test_next_install_forgets_old_rollback(self):
        self.install_new_version()
        state = read_state(self.state)
        state["rolled_back"] = {"from": "x", "to": "y"}
        self.state.write_text(json.dumps(state), encoding="utf-8")
        self.commit("quai_new2.py", "y = 1\n", "encore")
        self.updater.check()
        self.updater.install()
        self.assertIsNone(self.updater.last_rollback())


if __name__ == "__main__":
    unittest.main()
