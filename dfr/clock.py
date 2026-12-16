"""Horloge injectable : la logique de sécurité ne lit jamais `time` directement.

Les tests remplacent la source avec `clock.set_source(fn)` (fn renvoie des
nanosecondes) pour simuler « 8 jours plus tard » sans attendre.
"""
from __future__ import annotations

import time
from collections.abc import Callable

_source: Callable[[], int] = time.time_ns


def now_ns() -> int:
    return _source()


def now() -> float:
    return _source() / 1_000_000_000


def set_source(source: Callable[[], int] | None) -> None:
    global _source
    _source = source or time.time_ns
