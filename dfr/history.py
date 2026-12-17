"""Anciennes versions d'un fichier : le contenu qui va être écrasé reste restaurable (au plus HISTORY_KEEP par fichier)."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

HISTORY_KEEP = 10


def keep_previous(root: Path, rel: str, content: Path) -> None:
    """Copie `content` dans `.dfr/history/<rel>/<ns>` puis élague. Lève OSError si la copie échoue."""
    if content.is_symlink() or not content.is_file():
        return
    folder = root / ".dfr" / "history" / rel
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(content, folder / str(time.time_ns()))  # pas copy2 : la date d'archivage sert à la rétention
    for old in sorted(folder.iterdir(), key=lambda item: int(item.name) if item.name.isdigit() else 0)[:-HISTORY_KEEP]:
        old.unlink()
