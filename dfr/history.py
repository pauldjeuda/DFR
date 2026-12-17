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


# --- suppressions locales pas encore traitées -----------------------------------------------------------------------
# Quand l'utilisateur supprime un fichier, le démon ne le prend en compte qu'après un court délai (regroupement des
# événements). Pendant ce délai, un autre appareil peut repousser le fichier : il le retrouverait, la suppression serait
# perdue. Le démon pose donc un marqueur, que le serveur de réception respecte (refus « occupé », l'émetteur réessaie).
LOCAL_DELETE_TTL_S = 30


def _delete_marker(root: Path, rel: str) -> Path:
    import hashlib
    key = hashlib.sha256(rel.encode("utf-8", "surrogateescape")).hexdigest()[:32]
    return root / ".dfr" / "deleting" / key


def mark_local_delete(root: Path, rel: str) -> None:
    try:
        marker = _delete_marker(root, rel)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(rel, encoding="utf-8", errors="surrogateescape")
    except OSError:
        pass  # sans marqueur on retrouve le comportement d'avant : la réconciliation corrigera


def clear_local_delete(root: Path, rel: str) -> None:
    try:
        _delete_marker(root, rel).unlink()
    except OSError:
        pass


def local_delete_pending(root: Path, rel: str) -> bool:
    import time
    try:
        return time.time() - _delete_marker(root, rel).stat().st_mtime < LOCAL_DELETE_TTL_S
    except OSError:
        return False


# --- téléchargements interrompus ---------------------------------------------------------------------------------------
# Un téléchargement coupé (arrêt brutal) laisse `.dfr/tmp/<dossier>/.fetch-<clé>.part`, conservé pour la reprise. Si le fichier
# arrive ensuite par un autre chemin (poussé par l'autre machine), ce reste ne servirait plus jamais : on le retire.
def fetch_part_path(root: Path, rel: str, expected: str | None) -> Path:
    import hashlib
    key = hashlib.sha256(f"{rel}\0{expected}".encode("utf-8", "surrogateescape")).hexdigest()[:32]
    return root / ".dfr" / "tmp" / Path(rel).parent / f".fetch-{key}.part"


def drop_partials(root: Path, rel: str, sha: str | None) -> None:
    for expected in {sha, None}:
        try:
            fetch_part_path(root, rel, expected).unlink()
        except OSError:
            pass
