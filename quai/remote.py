"""Télécommande : relais des commandes du téléphone vers l'écran du Pi.

Le téléphone envoie une commande (« Voir les trains », « Direction »…) au serveur,
qui la publie ici. L'écran du Pi attend les nouveaux événements par une requête
longue (« long polling ») : il reçoit la commande en quelques millisecondes, sans
interroger le serveur en boucle.

Chaque requête de l'écran décrit aussi son état (disposition, assombri, aperçu) :
le téléphone peut ainsi l'afficher (« Écran d'accueil · trains à 17:00 »).
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional

#: Commandes que l'écran sait exécuter.
ACTIONS = ("peek", "unpeek", "switch", "dim", "refresh", "reload", "end_slot", "resume_slot")
#: Durée maximale d'attente d'une requête de l'écran.
WAIT_S = 25.0
#: L'écran est considéré comme déconnecté s'il ne s'est pas manifesté depuis ce délai.
SCREEN_TIMEOUT_S = WAIT_S + 15
#: Événements gardés pour un écran qui se reconnecte juste après une coupure.
HISTORY = 50
#: Champs d'état que l'écran peut transmettre, et leur longueur maximale.
SCREEN_FIELDS = {"layout": 16, "dimmed": 1, "peek": 40, "slot": 40, "hint": 80, "ended": 40}
#: Longueur maximale de l'identifiant d'une page d'écran, et nombre de pages retenues.
CLIENT_MAX, CLIENTS_KEPT = 40, 8


class RemoteError(ValueError):
    """Commande refusée, avec un message destiné à l'utilisateur."""


class RemoteHub:
    """File d'événements pour l'écran, et dernier état connu de l'écran."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._cond = threading.Condition()
        self._events: Deque[Dict[str, Any]] = deque(maxlen=HISTORY)
        self._last_id = 0
        self._screen: Dict[str, Any] = {}
        self._screen_seen: Optional[float] = None
        self._waiting = 0
        #: Dernière requête de chaque page d'écran (identifiant tiré au chargement de la page).
        self._latest: "OrderedDict[str, int]" = OrderedDict()
        self._requests = 0

    @property
    def last_id(self) -> int:
        with self._cond:
            return self._last_id

    def publish(self, kind: str, **data: Any) -> Dict[str, Any]:
        """Ajoute un événement et réveille les écrans en attente."""
        with self._cond:
            self._last_id += 1
            event = {"id": self._last_id, "type": kind, **data}
            self._events.append(event)
            self._cond.notify_all()
            return event

    def command(self, action: Any, value: Any = None, by: Optional[str] = None) -> Dict[str, Any]:
        """Publie une commande de télécommande, après validation.

        :raises RemoteError: commande inconnue ou valeur invalide.
        """
        if action not in ACTIONS:
            raise RemoteError("Commande inconnue")
        if action == "dim" and not isinstance(value, bool):
            raise RemoteError("Valeur invalide pour la luminosité")
        return self.publish("command", action=action, value=value if action == "dim" else None, by=by)

    def wait(self, after: int, timeout: float = WAIT_S, screen: Optional[Mapping[str, str]] = None,
             client: str = "") -> Dict[str, Any]:
        """Événements publiés après ``after`` ; attend jusqu'à ``timeout`` s'il n'y en a pas.

        ``after`` négatif (premier appel de l'écran) : aucun événement ancien n'est rejoué,
        seul le numéro du dernier est renvoyé. Un ``after`` plus grand que le dernier
        numéro (le serveur a redémarré) est traité de même.

        :param client: identifiant de la page d'écran. Quand elle relance sa requête (son
            état a changé), elle abandonne la précédente ; le serveur ne le voit pas, mais
            une nouvelle requête du même ``client`` libère aussitôt l'ancienne : elle ne
            garde pas un thread pendant ``timeout`` et l'écran n'est pas compté deux fois.
        """
        deadline = self.clock() + max(0.0, timeout)
        with self._cond:
            if screen is not None:
                self._update_screen(screen)
            ticket = self._register(client)
            self._waiting += 1
            try:
                while True:
                    if after < 0 or after > self._last_id:
                        return {"events": [], "last": self._last_id}
                    events = [e for e in self._events if e["id"] > after]
                    left = deadline - self.clock()
                    superseded = bool(client) and self._latest.get(client) != ticket
                    if events or left <= 0 or superseded:
                        return {"events": events, "last": self._last_id}
                    self._cond.wait(left)
            finally:
                self._waiting -= 1
                self._screen_seen = self.clock()

    def _register(self, client: str) -> int:
        """Note la nouvelle requête de ``client`` et réveille la précédente (sous verrou)."""
        self._requests += 1
        if client:
            self._latest[client] = self._requests
            self._latest.move_to_end(client)
            while len(self._latest) > CLIENTS_KEPT:
                self._latest.popitem(last=False)
            self._cond.notify_all()
        return self._requests

    def _update_screen(self, screen: Mapping[str, str]) -> None:
        state: Dict[str, Any] = {}
        for key, size in SCREEN_FIELDS.items():
            value = str(screen.get(key) or "")[:size]
            state[key] = value == "1" if key == "dimmed" else value
        self._screen = state
        self._screen_seen = self.clock()

    def screen(self) -> Dict[str, Any]:
        """Dernier état connu de l'écran et s'il est joignable."""
        with self._cond:
            connected = self._waiting > 0 or (
                self._screen_seen is not None and self.clock() - self._screen_seen < SCREEN_TIMEOUT_S)
            return {"connected": connected, **self._screen}


def events_after(hub: RemoteHub, query: Mapping[str, List[str]], timeout: float = WAIT_S) -> Dict[str, Any]:
    """Traite ``GET /api/screen/events?after=…&layout=…`` (paramètres déjà découpés)."""
    first = lambda name: (query.get(name) or [""])[0]  # noqa: E731
    try:
        after = int(first("after") or "-1")
    except ValueError:
        after = -1
    try:
        wait_s = min(timeout, max(0.0, float(first("wait") or timeout)))
    except ValueError:
        wait_s = timeout
    screen = {key: first(key) for key in SCREEN_FIELDS}
    return hub.wait(after, wait_s, screen, client=first("client")[:CLIENT_MAX])
