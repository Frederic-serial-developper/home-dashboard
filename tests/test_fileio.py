"""Tests de l'écriture durable des fichiers (config.toml, téléphones, cache des gares)."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from quai import fileio
from quai.fileio import atomic_write_text, fsync_dir


class AtomicWriteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "config.toml"

    def tearDown(self) -> None:
        for child in self.dir.iterdir():
            child.unlink()
        self.dir.rmdir()

    def test_creates_file_with_content(self) -> None:
        atomic_write_text(self.path, "a = 1\n")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "a = 1\n")

    def test_replaces_existing_content(self) -> None:
        self.path.write_text("old", encoding="utf-8")
        atomic_write_text(self.path, "nouveau é")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "nouveau é")

    def test_keeps_mode_of_existing_file(self) -> None:
        self.path.write_text("old", encoding="utf-8")
        os.chmod(self.path, 0o600)
        atomic_write_text(self.path, "new")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_explicit_mode(self) -> None:
        atomic_write_text(self.path, "x", mode=0o640)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

    def test_data_and_directory_are_synced_before_and_after_replace(self) -> None:
        events = []
        real_fsync, real_replace = os.fsync, os.replace
        with mock.patch.object(fileio.os, "fsync", side_effect=lambda fd: (events.append("fsync"), real_fsync(fd))), \
                mock.patch.object(fileio.os, "replace",
                                  side_effect=lambda a, b: (events.append("replace"), real_replace(a, b))):
            atomic_write_text(self.path, "x")
        # Le contenu est sur le disque avant le renommage, le dossier après.
        self.assertEqual(events[:2], ["fsync", "replace"])
        self.assertIn("fsync", events[2:])

    def test_failure_leaves_old_file_and_no_temporary(self) -> None:
        self.path.write_text("intact", encoding="utf-8")
        with mock.patch.object(fileio.os, "replace", side_effect=OSError("disque plein")):
            with self.assertRaises(OSError):
                atomic_write_text(self.path, "jamais écrit")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "intact")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["config.toml"])

    def test_fsync_dir_ignores_missing_directory(self) -> None:
        fsync_dir(self.dir / "absent")  # ne lève rien


if __name__ == "__main__":
    unittest.main()
