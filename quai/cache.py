"""Cache à durée de vie limitée, qui conserve la dernière valeur en cas d'erreur.

Une seule instance par source de données. Un seul appel réseau à la fois par
source, même si plusieurs requêtes de l'interface arrivent ensemble.

Rafraîchissement en arrière-plan (``wait_s``) : quand une valeur déjà connue a
expiré, le rechargement part dans un thread et la requête n'attend que ``wait_s``
secondes. Si le réseau est lent, elle repart avec l'ancienne valeur au lieu de
bloquer (jusqu'à 8 s par source, plus la résolution DNS, que rien ne borne) ;
la nouvelle valeur servira aux requêtes suivantes.

Journal : une erreur est signalée quand elle apparaît ou change, puis le retour de
la source ; pas à chaque requête (l'écran et les téléphones interrogent souvent, et
le journal est écrit sur la carte SD).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any, Callable, Dict, Generic, Optional, Tuple, TypeVar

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

    def health(self, tz: tzinfo) -> Dict[str, Any]:
        """État de la source pour ``/api/health`` : dernier succès (heure locale) et dernière erreur."""
        return {
            "last_success": datetime.fromtimestamp(self.updated_at, tz).isoformat() if self.updated_at else None,
            "last_error": str(self.error) if self.error else None,
        }


class TtlCache(Generic[T]):
    """Garde une valeur ``ttl_s`` secondes, puis la recharge au prochain accès.

    - En cas d'échec, la dernière valeur est conservée et une nouvelle tentative
      a lieu après ``retry_s`` secondes.
    - En cas de quota dépassé (HTTP 429), l'intervalle double à chaque échec,
      jusqu'à ``max_backoff_s``.
    - Avec ``wait_s`` (secondes), une valeur expirée est rechargée en arrière-plan :
      :meth:`get` attend au plus ``wait_s`` puis renvoie l'ancienne valeur. Le tout
      premier chargement (aucune valeur à montrer) reste fait sur place. ``None`` :
      tout est chargé sur place.
    - Avec ``logger``, une erreur est journalisée (avertissement, précédé de ``label``)
      quand elle apparaît ou que son message change, et le retour de la source aussi.
    """

    def __init__(
        self,
        ttl_s: float,
        retry_s: Optional[float] = None,
        max_backoff_s: float = 300.0,
        clock: Callable[[], float] = time.time,
        wait_s: Optional[float] = None,
        label: str = "",
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.ttl_s = ttl_s
        self.label = label
        self._log = logger
        #: Message de la dernière erreur journalisée, ``None`` si la source va bien.
        self._logged_error: Optional[str] = None
        self.retry_s = min(ttl_s, 30.0) if retry_s is None else retry_s
        self.max_backoff_s = max_backoff_s
        self.wait_s = wait_s
        self._clock = clock
        self._lock = threading.Lock()
        self._value: Optional[T] = None
        self._updated_at: Optional[float] = None
        self._error: Optional[Exception] = None
        self._next_attempt = 0.0
        self._backoff_s = 0.0
        #: Rechargement en arrière-plan en cours : signalé quand il est fini.
        self._refreshing: Optional[threading.Event] = None

    def peek(self) -> CacheResult[T]:
        """État courant, sans aucun appel."""
        return CacheResult(self._value, self._updated_at, self._error, self._backoff_s > 0)

    def get(self, loader: Callable[[], T], ahead_s: float = 0.0) -> CacheResult[T]:
        """Renvoie la valeur en cache, en appelant ``loader`` si elle a expiré.

        :param ahead_s: recharge dès ``ahead_s`` secondes avant l'expiration (préchargement :
            les requêtes suivantes trouvent une valeur fraîche sans attendre). Sans effet
            après un échec : l'attente avant un nouvel essai (ou un espacement 429) est gardée.
        """
        with self._lock:
            now = self._clock()
            early = ahead_s if self._error is None else 0.0
            if now < self._next_attempt - early:
                return self.peek()
            if self.wait_s is None or self._value is None:
                self._store(now, *self._call(loader))
                return self.peek()
            done = self._refreshing
            if done is None:
                done = self._refreshing = threading.Event()
                threading.Thread(target=self._refresh, args=(loader, done), daemon=True,
                                 name="quai-cache-refresh").start()
        done.wait(self.wait_s)
        return self.peek()

    def wait_refresh(self, timeout: Optional[float] = None) -> bool:
        """Attend la fin du rechargement en arrière-plan en cours (tests, arrêt) ; vrai s'il est fini."""
        done = self._refreshing
        return done is None or done.wait(timeout)

    def invalidate(self) -> None:
        """Force un rechargement au prochain accès, sauf pendant un espacement 429."""
        with self._lock:
            if self._backoff_s == 0:
                self._next_attempt = 0.0

    def _refresh(self, loader: Callable[[], T], done: threading.Event) -> None:
        try:
            value, error = self._call(loader)
            with self._lock:
                self._store(self._clock(), value, error)
        finally:
            with self._lock:
                self._refreshing = None
            done.set()

    @staticmethod
    def _call(loader: Callable[[], T]) -> Tuple[Optional[T], Optional[Exception]]:
        try:
            return loader(), None
        except Exception as exc:  # noqa: BLE001 - toute erreur garde l'ancienne valeur
            return None, exc

    def _store(self, now: float, value: Optional[T], error: Optional[Exception]) -> None:
        self._report(error)
        if isinstance(error, RateLimited):
            self._error = error
            self._backoff_s = min(max(self._backoff_s * 2, self.ttl_s * 2), self.max_backoff_s)
            self._next_attempt = now + self._backoff_s
        elif error is not None:
            self._error = error
            self._next_attempt = now + self.retry_s
        else:
            self._value = value
            self._updated_at = now
            self._error = None
            self._backoff_s = 0.0
            self._next_attempt = now + self.ttl_s

    def _report(self, error: Optional[Exception]) -> None:
        """Journalise une erreur nouvelle (ou différente), et le retour de la source."""
        if self._log is None:
            return
        if error is None:
            if self._logged_error is not None:
                self._log.info("%s : de nouveau disponible", self.label or "Source")
                self._logged_error = None
            return
        message = str(error) or type(error).__name__
        if message != self._logged_error:
            self._log.warning("%s : %s", self.label or "Source", message)
            self._logged_error = message
