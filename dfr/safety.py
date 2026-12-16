"""Garde-fous de sécurité des données (chantier C1).

Trois protections, indépendantes du transport :

1. **Racine** : fichier sentinelle `.dfr/root-id` + détection de racine vide ou
   démontée. Si la racine est suspecte, le démon passe en `root_unavailable` :
   aucune suppression, locale ou propagée.
2. **Suppression massive** : au-delà de `max_delete_count` ou
   `max_delete_percent`, les suppressions sont suspendues dans un lot
   « en attente de confirmation » ; les créations/modifications continuent.
3. **Purge des tombstones** : décidée par `tombstones_to_purge` (acquittements
   de tous les pairs actifs + rétention minimale).
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import clock

SENTINEL = ".dfr/root-id"
WINDOW_SECONDS = 120  # fenêtre de cumul des suppressions unitaires

MESSAGES = {
    "root_missing": "Le dossier partagé est introuvable. Rien n'a été supprimé sur vos autres appareils.",
    "not_mounted": "Le disque du dossier partagé n'est pas branché. Rien n'a été supprimé sur vos autres appareils.",
    "sentinel_missing": "Le dossier partagé semble avoir été remplacé ou vidé. Rien n'a été supprimé sur vos autres appareils.",
    "sentinel_mismatch": "Le dossier partagé n'est plus celui que DFR connaît. Rien n'a été supprimé sur vos autres appareils.",
    "root_empty": "Le dossier partagé est vide alors que DFR y connaissait des fichiers. Rien n'a été supprimé sur vos autres appareils.",
    "sentinel_unwritable": "DFR ne peut pas marquer le dossier partagé. Vérifiez qu'il est accessible en écriture.",
}


@dataclass(frozen=True)
class RootStatus:
    ok: bool
    reason: str = ""

    @property
    def message(self) -> str:
        return "" if self.ok else MESSAGES.get(self.reason, "Le dossier partagé est indisponible.")

    def as_dict(self) -> dict:
        return {"state": "ok" if self.ok else "unavailable", "reason": self.reason, "message": self.message}


def _has_entries(root: Path) -> bool:
    try:
        with os.scandir(root) as entries:
            return any(entry.name != ".dfr" for entry in entries)
    except OSError:
        return False


def read_sentinel(root: Path) -> str | None:
    try:
        value = (root / SENTINEL).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value or None


def write_sentinel(root: Path, value: str) -> None:
    target = root / SENTINEL
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name("root-id.tmp")
    temp.write_text(value + "\n", encoding="utf-8")
    temp.replace(target)


def check_root(config, state, *, adopt: bool = True) -> RootStatus:
    """Évalue la racine. `adopt=False` : lecture seule (opérations distantes)."""
    root = config.root
    if not root.is_dir():
        return RootStatus(False, "root_missing")
    if config.require_mount and not os.path.ismount(root):
        return RootStatus(False, "not_mounted")
    known = state.meta_get("root_id")
    present = read_sentinel(root)
    has_db_files = state.db.execute("SELECT 1 FROM files LIMIT 1").fetchone() is not None
    has_entries = _has_entries(root)
    empty_confirmed = state.meta_get("root_empty_ok") == "1"
    if has_entries and empty_confirmed and adopt:
        state.meta_set("root_empty_ok", "0")
    suspicious_empty = has_db_files and not has_entries and not empty_confirmed
    if known is None:
        if suspicious_empty:
            return RootStatus(False, "root_empty")
        if not adopt:
            return RootStatus(True)
        identifier = present or str(uuid.uuid4())
        if present is None:
            try:
                write_sentinel(root, identifier)
            except OSError:
                return RootStatus(False, "sentinel_unwritable")
        state.meta_set("root_id", identifier)
        return RootStatus(True)
    if present is None:
        return RootStatus(False, "sentinel_missing")
    if present != known:
        return RootStatus(False, "sentinel_mismatch")
    if suspicious_empty:
        return RootStatus(False, "root_empty")
    return RootStatus(True)


def accept_root(config, state) -> RootStatus:
    """Confirmation explicite de l'utilisateur : ce dossier EST le dossier partagé."""
    root = config.root
    if not root.is_dir():
        return RootStatus(False, "root_missing")
    identifier = state.meta_get("root_id") or str(uuid.uuid4())
    try:
        write_sentinel(root, identifier)
    except OSError:
        return RootStatus(False, "sentinel_unwritable")
    state.meta_set("root_id", identifier)
    state.meta_set("root_empty_ok", "1")
    # Les fichiers connus mais absents sont considérés comme réellement supprimés
    # par l'utilisateur : ils repasseront par le garde-fou de suppression massive.
    return RootStatus(True)


# --- Suppression massive ----------------------------------------------------

def over_threshold(config, count: int, total: int) -> bool:
    if count > config.max_delete_count:
        return True
    return count >= config.percent_min_files and total > 0 and count * 100 / total > config.max_delete_percent


def gate_deletions(state, config, origin: str, items: list[dict], total: int) -> bool:
    """Retourne True si ces suppressions peuvent être appliquées maintenant.

    `items` : [{"path": ..., "mtime_ns": ..., "node": ...}]. Les suppressions
    déjà autorisées dans les 120 dernières secondes pour la même origine
    comptent dans le total (une rafale de suppressions unitaires est donc
    arrêtée au seuil). Sinon le lot est mis en attente de confirmation.
    """
    now = clock.now()
    with state.db.transaction():
        state.db.execute("DELETE FROM delete_window WHERE ts<?", (now - WINDOW_SECONDS,))
        recent = {row[0] for row in state.db.execute("SELECT path FROM delete_window WHERE origin=?", (origin,))}
        combined = recent | {item["path"] for item in items}
        # `total` ne compte plus les fichiers déjà supprimés dans la fenêtre : on les remet pour que le
        # pourcentage reste calculé sur l'arborescence d'avant la rafale.
        if not over_threshold(config, len(combined), total + len(recent)):
            for item in items:
                state.db.execute("INSERT INTO delete_window(ts,origin,path) VALUES(?,?,?)", (now, origin, item["path"]))
            return True
        row = state.db.execute("SELECT id,items FROM pending_deletes WHERE origin=? AND status='pending'",
                               (origin,)).fetchone()
        if row:
            merged = {entry["path"]: entry for entry in json.loads(row["items"])}
            merged.update({item["path"]: item for item in items})
            state.db.execute("UPDATE pending_deletes SET items=?,count=?,total=? WHERE id=?",
                             (json.dumps(list(merged.values())), len(merged), total, row["id"]))
        else:
            state.db.execute("INSERT INTO pending_deletes(ts,origin,items,count,total) VALUES(?,?,?,?,?)",
                             (now, origin, json.dumps(items), len(items), total))
    return False


def pending_batches(state, status: str = "pending") -> list[dict]:
    batches = []
    for row in state.db.execute("SELECT * FROM pending_deletes WHERE status=? ORDER BY id", (status,)):
        items = json.loads(row["items"])
        batches.append({
            "id": row["id"], "created": row["ts"], "origin": row["origin"], "count": row["count"],
            "total": row["total"], "percent": round(row["count"] * 100 / row["total"], 1) if row["total"] else 100.0,
            "sample": [item["path"] for item in items[:10]], "items": items, "status": row["status"],
        })
    return batches


def pending_local_paths(state) -> set[str]:
    """Chemins dont la suppression locale attend une confirmation (les pairs ne doivent pas les renvoyer)."""
    paths: set[str] = set()
    for row in state.db.execute("SELECT items FROM pending_deletes WHERE status='pending' AND origin='local'"):
        paths.update(item["path"] for item in json.loads(row["items"]))
    return paths


def resolve_batch(state, batch_id: int, status: str, resolution: str = "") -> dict | None:
    """Marque un lot `confirmed`/`cancelled` et le retourne ; None s'il n'est plus en attente."""
    with state.db.transaction():
        row = state.db.execute("SELECT * FROM pending_deletes WHERE id=? AND status='pending'", (batch_id,)).fetchone()
        if not row:
            return None
        state.db.execute("UPDATE pending_deletes SET status=?,resolved_ts=?,resolution=? WHERE id=?",
                         (status, clock.now(), resolution, batch_id))
    return {"id": row["id"], "origin": row["origin"], "items": json.loads(row["items"])}


# --- Pairs absents et tombstones ----------------------------------------------

def peer_is_stale(config, last_success: float | None) -> bool:
    return last_success is not None and clock.now() - last_success > config.peer_stale_days * 86400


def tombstones_to_purge(state, config, retention_days: int) -> list[str]:
    """Tombstones dont la rétention est écoulée ET acquittés par tous les pairs actifs."""
    cutoff = clock.now() - retention_days * 86400
    required = set()
    for peer_id in config.peers:
        row = state.db.execute("SELECT last_success FROM peers WHERE id=?", (peer_id,)).fetchone()
        if not peer_is_stale(config, row["last_success"] if row else None):
            required.add(peer_id)
    purge = []
    for row in state.db.execute("SELECT path FROM tombstones WHERE created<?", (cutoff,)):
        if required <= state.tombstone_acks(row["path"]):
            purge.append(row["path"])
    return purge
