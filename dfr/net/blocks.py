"""Delta par blocs de taille fixe (fichiers > 16 Mio).

Limite assumée : blocs fixes, pas de fenêtre glissante. Une modification en place (même taille)
ne transfère que les blocs touchés ; une insertion/suppression au milieu décale tous les blocs
suivants et retransfère donc le reste du fichier.
"""
from __future__ import annotations

import hashlib

from . import BLOCK_SIZE


def block_hashes(path, block: int = BLOCK_SIZE) -> list[str]:
    out = []
    with open(path, "rb") as stream:
        while data := stream.read(block):
            out.append(hashlib.sha256(data).hexdigest())
    return out


def diff_ranges(local: list[str], remote: list[str], remote_size: int, block: int = BLOCK_SIZE) -> list[tuple[int, int]]:
    """Plages (offset, longueur) à récupérer pour transformer `local` en `remote`, plages contiguës fusionnées."""
    ranges: list[list[int]] = []
    for index, digest in enumerate(remote):
        if index < len(local) and local[index] == digest:
            continue
        start = index * block
        length = min(block, remote_size - start)
        if ranges and ranges[-1][0] + ranges[-1][1] == start:
            ranges[-1][1] += length
        else:
            ranges.append([start, length])
    return [(a, b) for a, b in ranges]
