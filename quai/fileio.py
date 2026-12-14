"""Écriture de fichiers qui résiste à une coupure de courant.

Sur une carte SD, ``os.replace`` seul ne suffit pas : après une coupure juste après
l'écriture, le fichier peut se retrouver vide ou tronqué (le contenu n'était pas
encore sur le disque). On écrit donc dans un fichier temporaire du même dossier,
on force son écriture sur le disque (``fsync``), on le met à la place de l'ancien,
puis on force aussi l'écriture du dossier (qui enregistre le changement de nom).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Optional, Union


def atomic_write_text(path: Union[str, Path], text: str, mode: Optional[int] = None) -> None:
    """Remplace le contenu de ``path`` par ``text``, d'un seul coup et durablement.

    :param mode: droits du fichier (ex. ``0o600``) ; par défaut, ceux du fichier
        existant, sinon ``0o644``.
    :raises OSError: écriture impossible (l'ancien fichier reste intact).
    """
    path = Path(path)
    if mode is None:
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=path.suffix, dir=str(path.parent))
    try:
        os.chmod(tmp, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    fsync_dir(path.parent)


def fsync_dir(directory: Union[str, Path]) -> None:
    """Force l'écriture d'un dossier (création, renommage) ; sans effet là où c'est impossible."""
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # certains systèmes de fichiers refusent fsync sur un dossier
    finally:
        os.close(fd)
