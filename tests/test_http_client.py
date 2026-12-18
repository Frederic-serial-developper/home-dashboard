"""Client HTTP : toute erreur réseau, HTTP ou de décodage devient une HttpError."""

from __future__ import annotations

import gzip
import http.client
import io
import socket
import unittest
import urllib.error
from unittest import mock

from quai.http_client import HttpError, RateLimited, describe_error, fetch_json, mask_secret


class _Response(io.BytesIO):
    """Réponse minimale de ``urlopen`` : corps, en-têtes, gestionnaire de contexte."""

    def __init__(self, body: bytes, headers=None) -> None:
        super().__init__(body)
        self.headers = headers or {}


def _urlopen(result):
    """Remplace ``urlopen`` : renvoie ``result``, ou le lève si c'est une exception."""
    def fake(request, timeout):
        if isinstance(result, BaseException):
            raise result
        return result
    return mock.patch("urllib.request.urlopen", fake)


class FetchJsonTest(unittest.TestCase):
    def test_plain_json(self):
        with _urlopen(_Response(b'{"a": 1}')):
            self.assertEqual(fetch_json("http://x"), {"a": 1})

    def test_gzip_json(self):
        body = gzip.compress(b'{"a": 2}')
        with _urlopen(_Response(body, {"Content-Encoding": "gzip"})):
            self.assertEqual(fetch_json("http://x"), {"a": 2})

    def test_http_429_is_rate_limited(self):
        error = urllib.error.HTTPError("http://x", 429, "Too Many", {}, None)
        with _urlopen(error), self.assertRaises(RateLimited) as ctx:
            fetch_json("http://x")
        self.assertEqual(ctx.exception.status, 429)

    def test_http_error_keeps_status(self):
        error = urllib.error.HTTPError("http://x", 503, "Unavailable", {}, None)
        with _urlopen(error), self.assertRaises(HttpError) as ctx:
            fetch_json("http://x")
        self.assertEqual(ctx.exception.status, 503)

    def test_network_errors_have_no_status(self):
        errors = [
            urllib.error.URLError("dns"),
            socket.timeout("timed out"),
            ConnectionResetError("reset"),
            # Pas des OSError : elles échappaient au client avant la correction.
            http.client.IncompleteRead(b"abc", 10),
            http.client.BadStatusLine("garbage"),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__), _urlopen(error), \
                    self.assertRaises(HttpError) as ctx:
                fetch_json("http://x")
            self.assertIsNone(ctx.exception.status)
            self.assertIn("Connexion impossible", str(ctx.exception))

    def test_timeout_message_is_readable(self):
        with _urlopen(socket.timeout("timed out")), self.assertRaises(HttpError) as ctx:
            fetch_json("http://x")
        self.assertIn("timed out", str(ctx.exception))

    def test_corrupt_or_truncated_gzip(self):
        truncated = gzip.compress(b'{"a": 1}')[:-6]
        for body in (b"not gzip at all", truncated):
            with self.subTest(body=body), _urlopen(_Response(body, {"Content-Encoding": "gzip"})), \
                    self.assertRaises(HttpError) as ctx:
                fetch_json("http://x")
            self.assertIn("compressée illisible", str(ctx.exception))

    def test_invalid_json(self):
        with _urlopen(_Response(b"<html>")), self.assertRaises(HttpError) as ctx:
            fetch_json("http://x")
        self.assertIn("JSON invalide", str(ctx.exception))

    def test_read_error_during_body(self):
        class Broken(_Response):
            def read(self, *args):
                raise http.client.IncompleteRead(b"", 5)
        with _urlopen(Broken(b"")), self.assertRaises(HttpError):
            fetch_json("http://x")


class MaskSecretTest(unittest.TestCase):
    def test_mask(self):
        self.assertEqual(mask_secret(""), "(vide)")
        self.assertEqual(mask_secret("short"), "****")
        self.assertEqual(mask_secret("abcdefghijkl"), "…ijkl")


class DescribeErrorTest(unittest.TestCase):
    def describe(self, error, bad_key=None):
        return describe_error(error, service="X", busy="saturé", unreadable="illisible", bad_key=bad_key)

    def test_messages(self):
        self.assertEqual(self.describe(None), "Connexion indisponible")
        self.assertEqual(self.describe(RateLimited("429", status=429)), "saturé")
        self.assertEqual(self.describe(HttpError("dns")), "Connexion indisponible")
        self.assertEqual(self.describe(HttpError("503", status=503)), "Service X indisponible (HTTP 503)")
        self.assertEqual(self.describe(ValueError("?")), "illisible")

    def test_bad_key_only_when_given(self):
        self.assertEqual(self.describe(HttpError("401", status=401)), "Service X indisponible (HTTP 401)")
        self.assertEqual(self.describe(HttpError("403", status=403), bad_key="clé"), "clé")


if __name__ == "__main__":
    unittest.main()
