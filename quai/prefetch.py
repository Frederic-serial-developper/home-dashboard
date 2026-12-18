"""Préchargement : les sources sont rechargées en arrière-plan, avant que l'écran les demande.

Sans lui, la requête de l'écran qui tombe juste après l'expiration d'une donnée attend
le réseau (jusqu'à :data:`quai.__main__.REFRESH_WAIT_S` par source, plusieurs secondes
au tout premier chargement). Un thread appelle donc régulièrement les ``snapshot`` des
services avec un rechargement anticipé (``ahead_s``) : chaque source est rechargée un peu
avant d'expirer, et les requêtes trouvent toujours une valeur fraîche en mémoire.

- Mêmes règles que les requêtes : hors plage horaire, aucun appel aux trains ; même
  cache, donc jamais plus d'un appel à la fois par source.
- Seulement si quelqu'un regarde : sans requête de données depuis :data:`IDLE_S`
  (affichage fermé, écran débranché), le préchargement s'arrête de lui-même et ne
  consomme pas le quota PRIM. Il tourne aussi au démarrage, avant la première requête.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional, Sequence

log = logging.getLogger(__name__)

#: Intervalle entre deux passages ; c'est aussi l'avance du rechargement sur l'expiration.
INTERVAL_S = 5.0
#: Sans requête de données depuis ce délai, plus de préchargement.
IDLE_S = 180.0

#: Une tâche reçoit l'avance de rechargement (secondes) ; son résultat est ignoré.
Task = Callable[[float], Any]


class Prefetcher:
    """Appelle périodiquement des tâches de préchargement dans un thread.

    :param tasks: fonctions ``tâche(ahead_s)``, typiquement les ``snapshot`` des services.
    :param clock: horloge monotone (remplaçable dans les tests).
    """

    def __init__(self, tasks: Sequence[Task], interval_s: float = INTERVAL_S, idle_s: float = IDLE_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.tasks = list(tasks)
        self.interval_s = interval_s
        self.idle_s = idle_s
        self._clock = clock
        # Le démarrage compte comme une activité : les données sont prêtes pour la première requête.
        self._last_activity = clock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        #: Dernière erreur journalisée par tâche (une erreur qui dure n'est signalée qu'une fois).
        self._errors: dict = {}

    def touch(self) -> None:
        """Quelqu'un vient de demander des données : le préchargement continue (ou reprend)."""
        self._last_activity = self._clock()

    @property
    def active(self) -> bool:
        return self._clock() - self._last_activity < self.idle_s

    def run_once(self) -> bool:
        """Un passage : appelle chaque tâche si quelqu'un regarde ; vrai si elles ont été appelées."""
        if not self.active:
            return False
        for index, task in enumerate(self.tasks):
            try:
                task(self.interval_s)
            except Exception as exc:  # noqa: BLE001 - une tâche en échec ne doit pas arrêter les autres
                message = f"{type(exc).__name__}: {exc}"
                if self._errors.get(index) != message:
                    log.exception("Préchargement en échec : %s", message)
                    self._errors[index] = message
            else:
                self._errors.pop(index, None)
        return True

    def start(self) -> None:
        """Lance le thread (sans effet s'il tourne déjà)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="quai-prefetch", daemon=True)
        self._thread.start()

    def stop(self, timeout: Optional[float] = None) -> None:
        """Arrête le thread (attend la fin du passage en cours, au plus ``timeout``)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.interval_s)
