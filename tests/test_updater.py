"""Tests de quai.updater sur de vrais dépôts git temporaires (distant, Pi, poste de développement)."""

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from quai.updater import Updater, UpdateError

PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
FAILING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ko(self):\n        self.fail('cassé')\n"

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(shutil.which("git"), "git absent")
class UpdaterTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)  # échecs git attendus
        self.addCleanup(logging.disable, logging.NOTSET)
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.remote, self.pi, self.dev = root / "remote.git", root / "pi", root / "dev"
        git(root, "init", "--bare", "-b", "main", str(self.remote))
        git(root, "clone", str(self.remote), str(self.dev))
        git(self.dev, "checkout", "-b", "main")
        self.commit("tests/test_x.py", PASSING, "début")
        git(self.dev, "push", "-u", "origin", "main")
        git(root, "clone", str(self.remote), str(self.pi))
        self.updater = Updater(self.pi, self.pi / ".cache" / "update.json", python=sys.executable)
        os.environ.update({k: v for k, v in GIT_ENV.items() if k.startswith("GIT_CONFIG")})

    def tearDown(self):
        for key in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"):
            os.environ.pop(key, None)
        self._tmp.cleanup()

    def commit(self, path, text, message, push=False):
        target = self.dev / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        git(self.dev, "add", path)
        git(self.dev, "commit", "-m", message)
        if push:
            git(self.dev, "push")

    def test_install_skips_deploy_script_tests(self):
        # Les tests de deploy/*.sh relancent la suite : sautés pendant une mise à jour (délai de 120 s).
        self.commit("tests/test_env.py", "import os, unittest\n\nclass T(unittest.TestCase):\n"
                    "    def test_env(self):\n"
                    "        self.assertEqual(os.environ.get('QUAI_SKIP_DEPLOY_TESTS'), '1')\n",
                    "test de l'environnement", push=True)
        self.updater.check()
        self.updater.install()
        self.assertEqual(self.head(), git(self.dev, "rev-parse", "HEAD"))

    def head(self):
        return git(self.pi, "rev-parse", "HEAD")

    def test_current_is_read_once(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.run(cmd, **kwargs)

        updater = Updater(self.pi, self.pi / ".cache" / "update.json", run=run, python=sys.executable)
        expected = git(self.pi, "rev-parse", "--short", "HEAD")
        self.assertEqual(updater.current(), expected)
        self.assertEqual(updater.current(), expected)
        self.assertEqual(len(calls), 1, "git n'est lancé qu'une fois (l'admin interroge toutes les 3 s)")

    def test_current_follows_install(self):
        before = self.updater.current()
        self.commit("README", "doc\n", "nouveauté", push=True)
        self.updater.check()
        self.updater.install()
        self.assertNotEqual(self.updater.current(), before)
        self.assertEqual(self.updater.current(), git(self.pi, "rev-parse", "--short", "HEAD"))

    def test_current_outside_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(Updater(Path(tmp), Path(tmp) / "u.json").current())

    def test_up_to_date(self):
        result = self.updater.check()
        self.assertEqual(result["available"], 0)
        self.assertEqual(result["current"], git(self.pi, "rev-parse", "--short", "HEAD"))
        with self.assertRaisesRegex(UpdateError, "Recherchez d'abord"):
            self.updater.install()

    def test_install(self):
        self.commit("quai_new.py", "x = 1\n", "nouveauté A", push=True)
        self.commit("README", "doc\n", "nouveauté B", push=True)
        result = self.updater.check()
        self.assertEqual(result["available"], 2)
        self.assertEqual([c["title"] for c in result["commits"]], ["nouveauté B", "nouveauté A"])
        self.assertFalse(result["deploy_changed"])
        self.assertEqual(self.head(), git(self.dev, "rev-parse", "HEAD~2"), "la recherche ne modifie rien")

        done = self.updater.install()
        self.assertEqual(self.head(), git(self.dev, "rev-parse", "HEAD"))
        self.assertFalse(done["deploy_changed"])
        self.assertFalse(self.updater.deploy_pending())
        with self.assertRaisesRegex(UpdateError, "Recherchez d'abord"):
            self.updater.install()

    def test_installs_only_what_was_checked(self):
        self.commit("a", "1\n", "vue", push=True)
        self.updater.check()
        self.commit("b", "2\n", "arrivée après la recherche", push=True)
        git(self.pi, "fetch")
        self.updater.install()
        self.assertEqual(git(self.pi, "log", "-1", "--format=%s"), "vue")

    def test_failing_tests_roll_back(self):
        before = self.head()
        self.commit("tests/test_x.py", FAILING, "casse les tests", push=True)
        self.updater.check()
        with self.assertRaises(UpdateError) as ctx:
            self.updater.install()
        self.assertIn("des tests échouent", str(ctx.exception))
        self.assertIn("cassé", ctx.exception.details)
        self.assertEqual(self.head(), before)
        self.assertEqual(git(self.pi, "status", "--porcelain", "--untracked-files=no"), "")

    def test_deploy_change_is_remembered(self):
        self.commit("deploy/quai.service", "[Service]\n", "service", push=True)
        self.assertTrue(self.updater.check()["deploy_changed"])
        self.assertTrue(self.updater.install()["deploy_changed"])
        self.assertTrue(self.updater.deploy_pending())
        state = json.loads((self.pi / ".cache" / "update.json").read_text())
        self.assertEqual(state["files"], ["deploy/quai.service"])

    def test_local_changes_refused(self):
        (self.pi / "tests" / "test_x.py").write_text("# modifié sur le Pi\n", encoding="utf-8")
        with self.assertRaisesRegex(UpdateError, "Fichiers modifiés sur le Pi"):
            self.updater.check()
        # Les fichiers non suivis (config.toml, .cache/) ne gênent pas.
        git(self.pi, "checkout", "--", ".")
        (self.pi / "config.toml").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(self.updater.check()["available"], 0)

    def test_diverged_refused(self):
        self.commit("a", "1\n", "distant", push=True)
        (self.pi / "b").write_text("2\n", encoding="utf-8")
        git(self.pi, "add", "b")
        git(self.pi, "commit", "-m", "local")
        with self.assertRaisesRegex(UpdateError, "divergé"):
            self.updater.check()

    def test_no_upstream(self):
        git(self.pi, "branch", "--unset-upstream")
        with self.assertRaisesRegex(UpdateError, "branche distante"):
            self.updater.check()

    def test_unreachable_remote(self):
        git(self.pi, "remote", "set-url", "origin", str(self.remote) + "-absent")
        with self.assertRaisesRegex(UpdateError, "Impossible de joindre"):
            self.updater.check()

    def test_not_a_repo(self):
        updater = Updater(Path(self._tmp.name), Path(self._tmp.name) / "u.json")
        with self.assertRaisesRegex(UpdateError, "pas un dépôt git"):
            updater.check()
        self.assertIsNone(updater.current())


if __name__ == "__main__":
    unittest.main()
