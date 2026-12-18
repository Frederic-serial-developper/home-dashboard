"""Tests de l'association des téléphones (codes, clés, fichier)."""

import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from helpers import FakeClock

from quai.phones import MAX_PHONES, NAME_MAX, PAIRING_TTL_S, PairingError, PhoneRegistry, clean_name, remote_key


class PairingTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.reg = PhoneRegistry(None, self.clock)

    def test_pair_returns_token_that_authenticates(self):
        code, _ = self.reg.start_pairing()
        phone, token = self.reg.pair(code, "Téléphone de Fred")
        self.assertEqual(phone.name, "Téléphone de Fred")
        self.assertGreater(len(token), 30)
        self.assertEqual(self.reg.authenticate(token).id, phone.id)
        self.assertIsNone(self.reg.authenticate("mauvaise-cle"))
        self.assertIsNone(self.reg.authenticate(""))
        self.assertIsNone(self.reg.authenticate(None))

    def test_code_single_use(self):
        code, _ = self.reg.start_pairing()
        self.reg.pair(code, "A")
        with self.assertRaises(PairingError):
            self.reg.pair(code, "B")
        self.assertEqual(self.reg.pairing_status(), {"active": False, "paired": "A", "expires_in": PAIRING_TTL_S})

    def test_code_expires(self):
        code, _ = self.reg.start_pairing()
        self.clock.advance(PAIRING_TTL_S + 1)
        self.assertFalse(self.reg.pairing_status()["active"])
        with self.assertRaises(PairingError):
            self.reg.pair(code, "A")

    def test_new_code_replaces_old_and_cancel(self):
        old, _ = self.reg.start_pairing()
        new, _ = self.reg.start_pairing()
        with self.assertRaises(PairingError):
            self.reg.pair(old, "A")
        self.reg.cancel_pairing()
        with self.assertRaises(PairingError):
            self.reg.pair(new, "A")
        self.assertEqual(self.reg.pairing_status(), {"active": False, "paired": None, "expires_in": 0})

    def test_wrong_code_or_type(self):
        self.reg.start_pairing()
        for code in ("faux", None, 123, ""):
            with self.assertRaises(PairingError):
                self.reg.pair(code, "A")
        with self.assertRaises(PairingError):
            self.reg.pair("x", 42)  # nom invalide

    def test_limit(self):
        for i in range(MAX_PHONES):
            code, _ = self.reg.start_pairing()
            self.reg.pair(code, f"T{i}")
        code, _ = self.reg.start_pairing()
        with self.assertRaises(PairingError):
            self.reg.pair(code, "de trop")

    def test_revoke(self):
        code, _ = self.reg.start_pairing()
        phone, token = self.reg.pair(code, "A")
        self.assertIsNone(self.reg.revoke("inconnu"))
        self.assertEqual(self.reg.revoke(phone.id), "A")
        self.assertIsNone(self.reg.authenticate(token))
        self.assertEqual(self.reg.list(), [])

    def test_list_never_exposes_digest(self):
        code, _ = self.reg.start_pairing()
        self.reg.pair(code, "A")
        (entry,) = self.reg.list()
        self.assertEqual(set(entry), {"id", "name", "created_at", "last_seen"})

    def test_clean_name(self):
        self.assertEqual(clean_name("  Téléphone   de\tFred "), "Téléphone de Fred")
        self.assertEqual(clean_name("   "), "Téléphone")
        self.assertEqual(clean_name("a\u0000b"), "ab")
        self.assertEqual(len(clean_name("x" * 100)), NAME_MAX)


class LimitedKeyTest(unittest.TestCase):
    def setUp(self):
        self.reg = PhoneRegistry(None, FakeClock())
        code, _ = self.reg.start_pairing()
        self.phone, self.token = self.reg.pair(code, "A")

    def test_remote_key_stable_and_distinct(self):
        self.assertEqual(remote_key(self.token), remote_key(self.token))
        self.assertNotEqual(remote_key(self.token), self.token)
        self.assertNotEqual(remote_key(self.token), remote_key(self.token + "x"))
        self.assertRegex(remote_key(self.token), r"^[\w-]{43}$")

    def test_access_levels(self):
        self.assertEqual(self.reg.access(self.token), (self.phone, True))
        self.assertEqual(self.reg.access(remote_key(self.token)), (self.phone, False))
        self.assertEqual(self.reg.authenticate(remote_key(self.token)), self.phone)
        self.assertEqual(self.reg.access("inconnue"), (None, False))
        self.assertEqual(self.reg.access(None), (None, False))
        # La clé limitée d'une clé limitée ne vaut rien.
        self.assertEqual(self.reg.access(remote_key(remote_key(self.token))), (None, False))

    def test_revoked_phone_loses_both_keys(self):
        self.reg.revoke(self.phone.id)
        self.assertEqual(self.reg.access(remote_key(self.token)), (None, False))


class FileTest(unittest.TestCase):
    def test_phone_paired_before_limited_keys(self):
        # Fichier d'avant les clés limitées : la clé complète marche, et la clé limitée
        # est enregistrée à sa première utilisation.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phones.json"
            token = "ancienne-cle"
            old = {"id": "abc", "name": "Ancien", "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                   "created_at": 1.0, "last_seen": 2.0}
            path.write_text(json.dumps({"phones": [old]}), encoding="utf-8")
            reg = PhoneRegistry(path)
            self.assertEqual(reg.access(remote_key(token)), (None, False))
            phone, full = reg.access(token)
            self.assertEqual((phone.name, full), ("Ancien", True))
            again = PhoneRegistry(path)
            self.assertEqual(again.access(remote_key(token))[0].name, "Ancien")
            self.assertNotIn(remote_key(token), path.read_text(encoding="utf-8"))

    def test_saved_with_digest_only_and_reloaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "phones.json"
            reg = PhoneRegistry(path)
            code, _ = reg.start_pairing()
            phone, token = reg.pair(code, "A")
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(token, text)
            self.assertIn(phone.token_sha256, text)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            again = PhoneRegistry(path)
            self.assertEqual(again.authenticate(token).name, "A")
            again.revoke(phone.id)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"phones": []})

    def test_unreadable_file_means_no_phone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phones.json"
            path.write_text("{pas du json", encoding="utf-8")
            with self.assertLogs("quai.phones", "WARNING"):
                self.assertEqual(PhoneRegistry(path).list(), [])

    def test_unreadable_file_is_kept_aside_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phones.json"
            path.write_text("{pas du json", encoding="utf-8")
            with self.assertLogs("quai.phones", "WARNING") as logs:
                reg = PhoneRegistry(path)
            self.assertIn("phones.json.illisible", logs.output[0])
            backup = Path(tmp) / "phones.json.illisible"
            self.assertEqual(backup.read_text(encoding="utf-8"), "{pas du json")
            # Une nouvelle association n'efface pas l'ancien fichier.
            code, _ = reg.start_pairing()
            reg.pair(code, "B")
            self.assertEqual(backup.read_text(encoding="utf-8"), "{pas du json")
            self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["phones"]), 1)

    def test_last_seen_saved_only_now_and_then(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phones.json"
            clock = FakeClock()
            reg = PhoneRegistry(path, clock)
            code, _ = reg.start_pairing()
            _, token = reg.pair(code, "A")
            before = path.stat().st_mtime_ns
            clock.advance(60)
            reg.authenticate(token)
            self.assertEqual(path.stat().st_mtime_ns, before)
            clock.advance(3600)
            reg.authenticate(token)
            saved = json.loads(path.read_text(encoding="utf-8"))["phones"][0]["last_seen"]
            self.assertEqual(saved, clock())


if __name__ == "__main__":
    unittest.main()
