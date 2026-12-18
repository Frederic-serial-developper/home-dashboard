"""Lecture prudente des réponses JSON des services (PRIM, Navitia).

Un nœud attendu peut manquer ou changer de type : on le remplace par un objet ou une
liste vide plutôt que de laisser une exception remonter.
"""

from __future__ import annotations

from typing import Any, Dict, List


def as_dict(node: Any) -> Dict[str, Any]:
    """``node`` s'il s'agit d'un objet JSON, sinon un objet vide."""
    return node if isinstance(node, dict) else {}


def dict_list(node: Any) -> List[Dict[str, Any]]:
    """Les objets d'une liste JSON (les autres éléments sont ignorés), vide si ce n'est pas une liste."""
    return [item for item in node if isinstance(item, dict)] if isinstance(node, list) else []
