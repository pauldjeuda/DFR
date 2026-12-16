"""Vecteurs de versions par fichier (chantier C2).

Un vecteur `{node_id: compteur}` décrit l'histoire d'un fichier : chaque nœud
incrémente SON compteur quand il modifie le fichier. L'ordre entre deux
versions ne dépend d'AUCUNE horloge :

* `a` domine `b`  : `a` a vu toutes les modifications de `b` et plus → `a` l'emporte ;
* ni l'un ni l'autre : modifications concurrentes → conflit ; la version perdante est
  TOUJOURS conservée (choix du gagnant : mtime puis identifiant de nœud, déterministe).

Le vecteur vide `{}` signifie « inconnu » (pair d'ancienne version) : l'appelant
retombe alors sur la règle historique.
"""
from __future__ import annotations

import json

Vector = dict


def parse(raw) -> Vector:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return {str(k): int(v) for k, v in raw.items()}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {str(k): int(v) for k, v in data.items()} if isinstance(data, dict) else {}


def dump(vector: Vector) -> str:
    return json.dumps({k: vector[k] for k in sorted(vector)}, separators=(",", ":"))


def bump(vector: Vector, node: str) -> Vector:
    out = dict(vector)
    out[node] = out.get(node, 0) + 1
    return out


def merge(a: Vector, b: Vector) -> Vector:
    return {k: max(a.get(k, 0), b.get(k, 0)) for k in set(a) | set(b)}


def compare(a: Vector, b: Vector) -> str:
    """'equal', 'a' (a domine), 'b' (b domine) ou 'concurrent'."""
    keys = set(a) | set(b)
    a_ahead = any(a.get(k, 0) > b.get(k, 0) for k in keys)
    b_ahead = any(b.get(k, 0) > a.get(k, 0) for k in keys)
    if a_ahead and b_ahead:
        return "concurrent"
    if a_ahead:
        return "a"
    if b_ahead:
        return "b"
    return "equal"


def covers(a: Vector, b: Vector) -> bool:
    """`a` a vu tout ce que `b` a vu (a ≥ b)."""
    return compare(a, b) in ("a", "equal")


def concurrent_winner(a_mtime: int, a_node: str, b_mtime: int, b_node: str) -> str:
    """Départage déterministe de deux versions concurrentes : 'a' ou 'b'. mtime le plus récent, puis plus petit id."""
    if a_mtime != b_mtime:
        return "a" if a_mtime > b_mtime else "b"
    return "a" if a_node <= b_node else "b"
