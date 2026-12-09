"""Cache à durée de vie limitée, qui conserve la dernière valeur en cas d'erreur.

Une seule instance par source de données. Le verrou garantit que plusieurs
requêtes simultanées de l'interface ne déclenchent qu'un seul appel réseau.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Generic, Optional, TypeVar

from .http_client import RateLimited

T = TypeVar("T")


@dataclass(frozen=True)
class CacheResult(Generic[T]):
    """Ce que le cache sait d'une source à un instant donné."""

    value: Optional[T]
    #: Instant (epoch) du dernier chargement réussi, ``None`` s'il n'y en a jamais eu.
    updated_at: Optional[float]
    #: Dernière erreur, ``None`` si le dernier appel a réussi.
    error: Optional[Exception]
    #: Vrai si le service a renvoyé HTTP 429 et que les appels sont espacés.
    rate_limited: bool = False

    @property
    def stale(self) -> bool:
        """Vrai si on montre une ancienne valeur parce que le dernier appel a échoué."""
        return self.value is not None and self.error is not None


class TtlCache(Generic[T]):
    """Garde une valeur ``ttl_s`` secondes, puis la recharge au prochain accès.

    - En cas d'échec, la dernière valeur est conservée et une nouvelle tentative
      a lieu après ``retry_s`` secondes.
    - En cas de quota dépassé (HTTP 429), l'intervalle double à chaque échec,
      jusqu'à ``max_backoff_s``.
    """

    def __init__(
        self,
        ttl_s: float,
        retry_s: Optional[float] = None,
        max_backoff_s: float = 300.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.ttl_s = ttl_s
        self.retry_s = min(ttl_s, 30.0) if retry_s is None else retry_s
        self.max_backoff_s = max_backoff_s
        self._clock = clock
        self._lock = threading.Lock()
        self._value: Optional[T] = None
        self._updated_at: Optional[float] = None
        self._error: Optional[Exception] = None
        self._next_attempt = 0.0
        self._backoff_s = 0.0

    def peek(self) -> CacheResult[T]:
        """État courant, sans aucun appel."""
        return CacheResult(self._value, self._updated_at, self._error, self._backoff_s > 0)

    def get(self, loader: Callable[[], T]) -> CacheResult[T]:
        """Renvoie la valeur en cache, en appelant ``loader`` si elle a expiré."""
        with self._lock:
            now = self._clock()
            if now >= self._next_attempt:
                self._load(loader, now)
            return self.peek()

    def invalidate(self) -> None:
        """Force un rechargement au prochain accès, sauf pendant un espacement 429."""
        with self._lock:
            if self._backoff_s == 0:
                self._next_attempt = 0.0

    def _load(self, loader: Callable[[], T], now: float) -> None:
        try:
            value = loader()
        except RateLimited as exc:
            self._error = exc
            self._backoff_s = min(max(self._backoff_s * 2, self.ttl_s * 2), self.max_backoff_s)
            self._next_attempt = now + self._backoff_s
        except Exception as exc:  # noqa: BLE001 - toute erreur garde l'ancienne valeur
            self._error = exc
            self._next_attempt = now + self.retry_s
        else:
            self._value = value
            self._updated_at = now
            self._error = None
            self._backoff_s = 0.0
            self._next_attempt = now + self.ttl_s
