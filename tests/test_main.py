"""Tests du point d'entrée (options de la ligne de commande)."""

import unittest

from helpers import PROJECT

from quai.__main__ import _load, _parse_args
from quai.config import tomllib


def load(*argv):
    config, _ = _load(_parse_args(["--demo", "--config", str(PROJECT / "absent.toml"), *argv]))
    return config.general


@unittest.skipIf(tomllib is None, "tomllib indisponible (Python < 3.11)")
class OptionsTest(unittest.TestCase):
    def test_defaults_from_file(self):
        general = load()
        self.assertEqual((general.host, general.port), ("127.0.0.1", 8080))

    def test_host_and_port_override(self):
        general = load("--host", "0.0.0.0", "--port", "9000")
        self.assertEqual((general.host, general.port), ("0.0.0.0", 9000))

    def test_port_zero_is_kept(self):
        # Avant : « --port 0 » (port libre choisi par le système) était ignoré.
        self.assertEqual(load("--port", "0").port, 0)


if __name__ == "__main__":
    unittest.main()
