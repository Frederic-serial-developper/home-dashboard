"""Téléphones associés : association par QR code, clés d'accès, liste et retrait.

Déroulé :

1. Sur l'écran du Pi, l'admin demande un **code d'association** (:meth:`PhoneRegistry.start_pairing`).
   Il est affiché dans un QR code, vaut 2 minutes et ne sert qu'une fois.
2. Le téléphone scanne le QR code, choisit un nom et envoie le code (:meth:`PhoneRegistry.pair`).
   Il reçoit en échange une **clé** secrète, qu'il garde et joint à chaque requête.
3. Le serveur ne conserve que l'empreinte SHA-256 de chaque clé : lire le fichier ne
   permet pas de se faire passer pour un téléphone. Un téléphone retiré perd l'accès aussitôt.

Deux clés par téléphone :

- la **clé complète**, gardée dans le stockage du navigateur, donne tous les droits d'un
  téléphone (réglages, télécommande, redémarrage, mise à jour) ;
- la **clé limitée** (:func:`remote_key`, déduite de la clé complète) ne permet que la
  télécommande et les réglages. C'est elle que la page met dans son adresse (``#cle=…``),
  pour qu'un raccourci sur l'écran d'accueil la retrouve : une adresse partagée ou
  restée dans l'historique ne permet ni de redémarrer le service ni d'installer une mise à jour.

Les téléphones sont enregistrés dans un petit fichier JSON (``.cache/phones.json``,
lisible par le seul compte du service) ; en mode démo, en mémoire seulement.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .fileio import atomic_write_text

log = logging.getLogger(__name__)

#: Durée de validité d'un code d'association.
PAIRING_TTL_S = 120
#: Nombre maximal de téléphones associés.
MAX_PHONES = 12
#: Longueur maximale d'un nom de téléphone.
NAME_MAX = 40
#: La date de dernière activité n'est réécrite dans le fichier qu'à cet intervalle.
LAST_SEEN_SAVE_S = 600


class PairingError(ValueError):
    """Association refusée, avec un message destiné à l'utilisateur."""


@dataclass
class Phone:
    id: str
    name: str
    token_sha256: str
    created_at: float
    last_seen: float
    #: Empreinte de la clé limitée ; vide pour un téléphone associé avant son existence
    #: (elle est ajoutée à sa première requête avec la clé complète).
    remote_sha256: str = ""

    def public(self) -> Dict[str, Any]:
        """Ce que l'admin peut afficher (jamais l'empreinte de la clé)."""
        return {"id": self.id, "name": self.name, "created_at": _iso(self.created_at),
                "last_seen": _iso(self.last_seen)}


@dataclass
class _Pairing:
    code: str
    expires_at: float
    #: Nom du téléphone associé avec ce code (le code est alors épuisé).
    paired: Optional[str] = None


def clean_name(name: Any) -> str:
    """Nom saisi sur le téléphone : espaces superflus retirés, longueur bornée."""
    if not isinstance(name, str):
        raise PairingError("Nom invalide")
    text = " ".join(name.split())
    text = "".join(ch for ch in text if ch.isprintable())[:NAME_MAX].strip()
    return text or "Téléphone"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def remote_key(token: str) -> str:
    """Clé limitée (télécommande et réglages) correspondant à une clé complète.

    Toujours la même pour une clé donnée : la redemander ne rend pas caduque celle déjà
    gardée dans un raccourci. Elle ne permet pas de retrouver la clé complète.
    """
    digest = hashlib.sha256(b"quai-telecommande\0" + token.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


class PhoneRegistry:
    """Téléphones autorisés à piloter l'écran.

    :param path: fichier d'enregistrement ; ``None`` garde tout en mémoire (démo, tests).
    :param clock: horloge en secondes (``time.time`` ; remplaçable dans les tests).
    """

    def __init__(self, path: Optional[Path], clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path) if path is not None else None
        self.clock = clock
        self._lock = threading.Lock()
        self._phones: List[Phone] = self._load()
        self._pairing: Optional[_Pairing] = None
        self._saved_seen: Dict[str, float] = {p.id: p.last_seen for p in self._phones}

    # ───────────── Association ─────────────

    def start_pairing(self) -> Tuple[str, float]:
        """Crée un nouveau code d'association (l'ancien ne vaut plus) ; renvoie le code et son expiration."""
        with self._lock:
            code = secrets.token_urlsafe(18)
            self._pairing = _Pairing(code, self.clock() + PAIRING_TTL_S)
            return code, self._pairing.expires_at

    def cancel_pairing(self) -> None:
        with self._lock:
            self._pairing = None

    def pairing_status(self) -> Dict[str, Any]:
        """État du code en cours, pour l'écran qui affiche le QR code."""
        with self._lock:
            p = self._pairing
            if p is None:
                return {"active": False, "paired": None, "expires_in": 0}
            left = max(0, int(round(p.expires_at - self.clock())))
            return {"active": p.paired is None and left > 0, "paired": p.paired, "expires_in": left}

    def pair(self, code: Any, name: Any) -> Tuple[Phone, str]:
        """Échange un code d'association valable contre une clé d'accès.

        :returns: le téléphone créé et sa clé complète (à transmettre une seule fois au
            téléphone ; sa clé limitée s'en déduit avec :func:`remote_key`).
        :raises PairingError: code inconnu, expiré ou déjà utilisé ; trop de téléphones.
        """
        label = clean_name(name)
        with self._lock:
            p = self._pairing
            valid = (isinstance(code, str) and p is not None and p.paired is None
                     and self.clock() < p.expires_at
                     and hmac.compare_digest(code.encode("utf-8"), p.code.encode("utf-8")))
            if not valid:
                raise PairingError("Code expiré ou déjà utilisé : affichez un nouveau QR code sur l'écran")
            if len(self._phones) >= MAX_PHONES:
                raise PairingError(f"{MAX_PHONES} téléphones déjà associés : retirez-en un depuis l'écran")
            token = secrets.token_urlsafe(32)
            now = self.clock()
            phone = Phone(secrets.token_hex(6), label, _digest(token), now, now, _digest(remote_key(token)))
            self._phones.append(phone)
            self._saved_seen[phone.id] = now
            p.paired = label
            self._save()
        log.info("Téléphone associé : %s", label)
        return phone, token

    # ───────────── Accès ─────────────

    def authenticate(self, token: Optional[str]) -> Optional[Phone]:
        """Téléphone correspondant à la clé (complète ou limitée), ou ``None`` (absente, inconnue ou retirée)."""
        return self.access(token)[0]

    def access(self, token: Optional[str]) -> Tuple[Optional[Phone], bool]:
        """Téléphone correspondant à la clé, et vrai si c'est sa clé complète (pas la clé limitée).

        :returns: ``(None, False)`` pour une clé absente, inconnue ou retirée.
        """
        if not token or len(token) > 200:
            return None, False
        digest = _digest(token)
        with self._lock:
            for phone in self._phones:
                full = hmac.compare_digest(phone.token_sha256, digest)
                if not full and not (phone.remote_sha256 and hmac.compare_digest(phone.remote_sha256, digest)):
                    continue
                phone.last_seen = self.clock()
                # Le fichier n'est pas réécrit à chaque requête : seulement de temps en temps.
                save = phone.last_seen - self._saved_seen.get(phone.id, 0) > LAST_SEEN_SAVE_S
                if full and not phone.remote_sha256:
                    # Téléphone associé avant les clés limitées : la sienne est enregistrée maintenant.
                    phone.remote_sha256 = _digest(remote_key(token))
                    save = True
                if save:
                    self._saved_seen[phone.id] = phone.last_seen
                    self._save()
                return phone, full
        return None, False

    def list(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [p.public() for p in sorted(self._phones, key=lambda p: p.created_at)]

    def revoke(self, phone_id: Any) -> Optional[str]:
        """Retire un téléphone ; renvoie son nom, ou ``None`` s'il n'existe pas."""
        with self._lock:
            for phone in self._phones:
                if phone.id == phone_id:
                    self._phones.remove(phone)
                    self._save()
                    log.info("Téléphone retiré : %s", phone.name)
                    return phone.name
        return None

    # ───────────── Fichier ─────────────

    def _load(self) -> List[Phone]:
        if self.path is None or not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [Phone(str(d["id"]), clean_name(d["name"]), str(d["token_sha256"]),
                          float(d["created_at"]), float(d["last_seen"]), str(d.get("remote_sha256") or ""))
                    for d in data.get("phones", [])]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # Mis de côté plutôt qu'écrasé au prochain enregistrement : il reste récupérable.
            backup = self.path.with_name(f"{self.path.name}.illisible")
            try:
                self.path.replace(backup)
                kept = f", fichier gardé sous {backup.name}"
            except OSError:
                kept = ""
            log.warning("Liste des téléphones illisible (%s) : aucun téléphone associé%s", exc, kept)
            return []

    def _save(self) -> None:
        """Écrit la liste (remplacement atomique, fichier lisible par le seul propriétaire)."""
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps({"phones": [asdict(p) for p in self._phones]}, ensure_ascii=False, indent=1)
            atomic_write_text(self.path, text, mode=0o600)
        except OSError as exc:
            log.warning("Impossible d'enregistrer les téléphones : %s", exc)
