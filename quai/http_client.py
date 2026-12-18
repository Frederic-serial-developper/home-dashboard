"""Client HTTP minimal pour des API JSON : délai max, gzip, erreurs claires.

Toutes les erreurs réseau ou HTTP sont converties en :class:`HttpError`
pour que les services n'aient qu'un seul type d'exception à gérer.
"""

from __future__ import annotations

import gzip
import http.client
import json
import socket
import zlib
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping, Optional

from . import __version__

#: Signature d'une fonction de téléchargement : (url, en-têtes, délai max) → JSON décodé.
#: Les services la reçoivent en paramètre, ce qui permet de la remplacer dans les tests.
FetchJson = Callable[[str, Mapping[str, str], float], Any]

USER_AGENT = f"quai/{__version__} (tableau de bord Raspberry Pi)"


class HttpError(Exception):
    """Échec d'un appel : réseau indisponible, délai dépassé, code HTTP ou JSON invalide."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class RateLimited(HttpError):
    """Le service a répondu HTTP 429 : quota dépassé, il faut espacer les appels."""


MSG_OFFLINE = "Connexion indisponible"


def describe_error(error: Optional[Exception], *, service: str, busy: str, unreadable: str,
                   bad_key: Optional[str] = None) -> str:
    """Message court pour l'écran, selon l'échec d'un appel à un service.

    :param service: nom du service dans « Service … indisponible (HTTP 503) ».
    :param busy: message pour un quota dépassé (HTTP 429).
    :param unreadable: message pour une réponse reçue mais inexploitable.
    :param bad_key: message pour une clé refusée (HTTP 401 ou 403), si le service en demande une.
    """
    if isinstance(error, RateLimited):
        return busy
    if isinstance(error, HttpError):
        if error.status is None:
            return MSG_OFFLINE
        if bad_key and error.status in (401, 403):
            return bad_key
        return f"Service {service} indisponible (HTTP {error.status})"
    return unreadable if error is not None else MSG_OFFLINE


def build_url(base: str, params: Optional[Mapping[str, Any]] = None) -> str:
    """Ajoute des paramètres encodés à une URL."""
    if not params:
        return base
    return f"{base}?{urllib.parse.urlencode(params)}"


def fetch_json(url: str, headers: Optional[Mapping[str, str]] = None, timeout: float = 10.0) -> Any:
    """Télécharge et décode une réponse JSON.

    :raises RateLimited: réponse HTTP 429.
    :raises HttpError: toute autre erreur (réseau, HTTP, JSON).
    """
    request_headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": USER_AGENT,
    }
    request_headers.update(headers or {})
    request = urllib.request.Request(url, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            compressed = response.headers.get("Content-Encoding", "").lower() == "gzip"
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimited("Quota dépassé (HTTP 429)", status=429) from exc
        raise HttpError(f"HTTP {exc.code}", status=exc.code) from exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        # http.client.HTTPException (réponse tronquée, ligne d'état illisible…) n'est pas une
        # OSError : sans elle, une coupure en pleine réponse échapperait aux services.
        reason = getattr(exc, "reason", None) or str(exc) or exc.__class__.__name__
        raise HttpError(f"Connexion impossible : {reason}") from exc
    if compressed:
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError, zlib.error) as exc:  # gzip corrompu ou tronqué
            raise HttpError("Réponse compressée illisible") from exc
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HttpError("Réponse JSON invalide") from exc


def mask_secret(secret: str) -> str:
    """Masque une clé pour les journaux : seuls les 4 derniers caractères restent."""
    if not secret:
        return "(vide)"
    return "…" + secret[-4:] if len(secret) > 8 else "****"
