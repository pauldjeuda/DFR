"""SQLite state, tombstones and operation log."""
from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

from . import clock, versions

# --- Migrations de schéma -------------------------------------------------
# `PRAGMA user_version` porte la version du schéma. Toute évolution ajoute une
# entrée à MIGRATIONS (jamais de modification d'une entrée existante) ; chaque
# migration s'exécute dans une transaction et incrémente user_version.
SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL, sha256 TEXT NOT NULL, synced_sha256 TEXT,
  origin TEXT NOT NULL DEFAULT '', updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tombstones(path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL,
  node TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS operations(id INTEGER PRIMARY KEY, ts REAL NOT NULL,
  level TEXT NOT NULL, node TEXT NOT NULL, event TEXT NOT NULL, path TEXT NOT NULL DEFAULT '',
  peer TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '', duration_ms INTEGER NOT NULL DEFAULT 0,
  bytes INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS peers(id TEXT PRIMARY KEY, target TEXT NOT NULL,
  online INTEGER NOT NULL DEFAULT 0, last_success REAL, last_error TEXT NOT NULL DEFAULT '',
  clock_delta REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS conflicts(id INTEGER PRIMARY KEY, ts REAL NOT NULL, path TEXT NOT NULL,
  winner TEXT NOT NULL, loser TEXT NOT NULL, winner_mtime INTEGER NOT NULL,
  loser_mtime INTEGER NOT NULL, saved_path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Index 0 = passage de la version 0 (base vide ou base v0.1.0, qui n'avait pas
# de user_version) à la version 1. Les instructions sont idempotentes (IF NOT
# EXISTS) : une base v0.1.0 existante est donc adoptée sans perte.
# v2 (chantier C1) : cache d'empreinte (inode), répertoires, garde-fous, acquittements.
SCHEMA_V2 = """
ALTER TABLE files ADD COLUMN inode INTEGER NOT NULL DEFAULT 0;
ALTER TABLE files ADD COLUMN kind TEXT NOT NULL DEFAULT 'file';
ALTER TABLE conflicts ADD COLUMN kind TEXT NOT NULL DEFAULT 'conflict';
ALTER TABLE conflicts ADD COLUMN status TEXT NOT NULL DEFAULT 'open';
ALTER TABLE peers ADD COLUMN in_review INTEGER NOT NULL DEFAULT 0;
CREATE TABLE pending_deletes(id INTEGER PRIMARY KEY, ts REAL NOT NULL, origin TEXT NOT NULL,
  items TEXT NOT NULL, count INTEGER NOT NULL, total INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', resolved_ts REAL, resolution TEXT NOT NULL DEFAULT '');
CREATE TABLE delete_window(id INTEGER PRIMARY KEY, ts REAL NOT NULL, origin TEXT NOT NULL, path TEXT NOT NULL);
CREATE TABLE tombstone_acks(path TEXT NOT NULL, peer TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY(path, peer))
"""

# v3 (chantier C2) : vecteurs de versions. L'état existant est initialisé à {"_init":1} sur tous les nœuds :
# des versions identiques de part et d'autre restent « égales », des contenus différents deviennent « concurrents ».
SCHEMA_V3 = """
ALTER TABLE files ADD COLUMN vv TEXT NOT NULL DEFAULT '{}';
ALTER TABLE tombstones ADD COLUMN vv TEXT NOT NULL DEFAULT '{}';
UPDATE files SET vv='{"_init":1}';
UPDATE tombstones SET vv='{"_init":1}'
"""

MIGRATIONS: list[str] = [SCHEMA_V1, SCHEMA_V2, SCHEMA_V3]
SCHEMA_VERSION = len(MIGRATIONS)


class _Rows:
    """Résultat entièrement matérialisé : utilisable hors du verrou."""

    def __init__(self, rows, rowcount=-1, lastrowid=None):
        self._rows, self._pos = rows, 0
        self.rowcount, self.lastrowid = rowcount, lastrowid

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self):
        rows, self._pos = self._rows[self._pos:], len(self._rows)
        return rows

    def __iter__(self):
        return iter(self.fetchall())


class LockedConnection:
    """Connexion SQLite partagée, sérialisée par un RLock.

    Chaque `execute` lit ses lignes avant de relâcher le verrou : aucun curseur
    ne reste ouvert entre deux threads. `transaction()` regroupe plusieurs
    instructions de façon atomique et exclusive.
    """

    def __init__(self, raw: sqlite3.Connection):
        self._raw = raw
        self.lock = threading.RLock()

    def execute(self, sql, params=()):
        with self.lock:
            cursor = self._raw.execute(sql, params)
            rows = cursor.fetchall() if cursor.description else []
            return _Rows(rows, cursor.rowcount, cursor.lastrowid)

    def executescript(self, script):
        with self.lock:
            self._raw.executescript(script)

    def commit(self):
        with self.lock:
            self._raw.commit()

    def close(self):
        with self.lock:
            self._raw.close()

    @contextlib.contextmanager
    def transaction(self):
        with self.lock:
            # Imbriquable : seule la transaction la plus externe valide (un lot de fichiers = un seul fsync).
            self._depth = getattr(self, "_depth", 0) + 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                self._raw.rollback()
                raise
            else:
                self._depth -= 1
                if self._depth == 0:
                    self._raw.commit()


class State:
    def __init__(self, filename: Path):
        filename = Path(filename)
        filename.parent.mkdir(parents=True, exist_ok=True)
        raw = sqlite3.connect(filename, check_same_thread=False, timeout=30)
        raw.row_factory = sqlite3.Row
        self.db = LockedConnection(raw)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.migrate()

    def schema_version(self) -> int:
        return int(self.db.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self):
        current = self.schema_version()
        if current > SCHEMA_VERSION:
            raise RuntimeError(
                f"la base d'état est plus récente (v{current}) que ce logiciel (v{SCHEMA_VERSION}) : "
                "mettez DFR à jour sur cet ordinateur")
        with self.db.lock:
            for version in range(current, SCHEMA_VERSION):
                raw = self.db._raw
                try:
                    raw.execute("BEGIN IMMEDIATE")
                    for statement in _split_script(MIGRATIONS[version]):
                        raw.execute(statement)
                    raw.execute(f"PRAGMA user_version={version + 1}")
                    raw.commit()
                except BaseException:
                    raw.rollback()
                    raise

    @staticmethod
    def digest(path: Path, full_limit: int = 0) -> str:
        if path.is_symlink():
            return hashlib.sha256(os.fsencode(path.readlink())).hexdigest()
        h = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                h.update(chunk)
        return h.hexdigest()

    def fingerprint(self, path: Path, rel: str, _legacy_limit_mb: int = 0, force: bool = False) -> str:
        """SHA-256 complet, toujours (plus de repli `meta:` : chantier C1).

        Le cache `(taille, mtime_ns, inode)` évite de relire un fichier inchangé ;
        `force=True` le contourne. Le fichier est lu par blocs de 1 Mio.
        """
        st = path.lstat()
        if path.is_symlink():
            return self.digest(path)
        indexed = self.file(rel)
        if (not force and indexed and indexed["size"] == st.st_size and indexed["mtime_ns"] == st.st_mtime_ns
                and indexed["inode"] == st.st_ino and indexed["kind"] == "file"):
            return indexed["sha256"]
        return self.digest(path)

    def tree_digest(self) -> tuple[str, int]:
        """Empreinte de l'arbre connu (chemin, contenu, vecteur de versions de chaque fichier ou dossier), sans les
        tombstones (purgés à des moments différents selon les nœuds). Deux nœuds d'accord sur tout ont la même empreinte :
        la réconciliation peut alors se passer de l'inventaire complet (C7+)."""
        h, count = hashlib.sha256(), 0
        for row in self.db.execute("SELECT path,sha256,vv FROM files ORDER BY path"):
            h.update(f"{row['path']}\0{row['sha256']}\0{row['vv']}\n".encode("utf-8", "surrogateescape"))
            count += 1
        return h.hexdigest(), count

    def cached_fingerprint(self, path: Path, rel: str) -> str:
        """Comme `fingerprint` mais sans jamais écrire : pour les opérations en lecture seule."""
        return self.fingerprint(path, rel)

    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def meta_set(self, key: str, value: str) -> None:
        with self.db.transaction():
            self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, value))

    def ack_tombstone(self, rel: str, peer: str) -> None:
        with self.db.transaction():
            self.db.execute("INSERT INTO tombstone_acks(path,peer,ts) VALUES(?,?,?) "
                            "ON CONFLICT(path,peer) DO UPDATE SET ts=excluded.ts", (rel, peer, clock.now()))

    def tombstone_acks(self, rel: str) -> set[str]:
        return {row[0] for row in self.db.execute("SELECT peer FROM tombstone_acks WHERE path=?", (rel,))}

    def file(self, rel: str):
        return self.db.execute("SELECT * FROM files WHERE path=?", (rel,)).fetchone()

    def record_file(self, rel: str, size: int, mtime_ns: int, digest: str, *, synced: bool = True, origin: str = "",
                    inode: int = 0, kind: str = "file", vv: dict | None = None):
        with self.db.transaction():
            existing = self.db.execute("SELECT vv FROM files WHERE path=?", (rel,)).fetchone()
            vector = versions.dump(vv) if vv is not None else (existing["vv"] if existing else "{}")
            self.db.execute("""INSERT INTO files(path,size,mtime_ns,sha256,synced_sha256,origin,updated,inode,kind,vv)
              VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET size=excluded.size,
              mtime_ns=excluded.mtime_ns,sha256=excluded.sha256,
              synced_sha256=CASE WHEN ? THEN excluded.sha256 ELSE files.synced_sha256 END,
              origin=excluded.origin,updated=excluded.updated,inode=excluded.inode,kind=excluded.kind,vv=excluded.vv""",
              (rel, size, mtime_ns, digest, digest if synced else None, origin, clock.now(), inode, kind, vector, int(synced)))
            self.db.execute("DELETE FROM tombstones WHERE path=?", (rel,))

    def add_tombstone(self, rel: str, mtime_ns: int, node: str, vv: dict | None = None):
        """Enregistre une suppression. Entre deux tombstones : le vecteur qui domine gagne ; à défaut (concurrents ou
        inconnus) mtime le plus récent puis plus petit identifiant de nœud."""
        with self.db.transaction():
            current = self.db.execute("SELECT mtime_ns,node,vv FROM tombstones WHERE path=?", (rel,)).fetchone()
            new_vv = vv if vv is not None else {}
            replace = current is None
            if current is not None:
                cur_vv = versions.parse(current["vv"])
                order = versions.compare(new_vv, cur_vv) if new_vv and cur_vv else "concurrent"
                if order == "a":
                    replace = True
                elif order == "concurrent":
                    replace = (mtime_ns > current["mtime_ns"]
                               or (mtime_ns == current["mtime_ns"] and node < current["node"]))
                    if replace and new_vv and cur_vv:
                        new_vv = versions.merge(new_vv, cur_vv)
            if replace:
                self.db.execute("""INSERT INTO tombstones(path,mtime_ns,node,created,vv) VALUES(?,?,?,?,?)
                  ON CONFLICT(path) DO UPDATE SET mtime_ns=excluded.mtime_ns,node=excluded.node,
                  created=excluded.created,vv=excluded.vv""",
                  (rel, mtime_ns, node, clock.now(), versions.dump(new_vv)))
            self.db.execute("DELETE FROM files WHERE path=?", (rel,))

    def set_vv(self, rel: str, vv: dict) -> None:
        with self.db.transaction():
            self.db.execute("UPDATE files SET vv=? WHERE path=?", (versions.dump(vv), rel))

    def file_vv(self, rel: str) -> dict:
        row = self.file(rel)
        return versions.parse(row["vv"]) if row else {}

    def tombstone(self, rel: str):
        return self.db.execute("SELECT mtime_ns,node,vv FROM tombstones WHERE path=?", (rel,)).fetchone()

    def log(self, node: str, level: str, event: str, path: str = "", peer: str = "", result: str = "", duration_ms: int = 0, size: int = 0, detail: str = ""):
        self.db.execute("INSERT INTO operations(ts,level,node,event,path,peer,result,duration_ms,bytes,detail) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (clock.now(), level, node, event, path, peer, result, duration_ms, size, detail[:2000]))
        self.db.commit()

    def logs(self, limit: int = 200, offset: int = 0, filters: dict[str, Any] | None = None):
        filters = filters or {}
        where, params = [], []
        for key, col in (("node", "node"), ("type", "event"), ("level", "level"), ("peer", "peer")):
            if filters.get(key): where.append(f"{col}=?"); params.append(filters[key])
        for key, op in (("from", ">="), ("to", "<=")):
            if filters.get(key): where.append(f"ts{op}?"); params.append(float(filters[key]))
        sql = "SELECT * FROM operations" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ? OFFSET ?"
        params += [min(max(int(limit), 1), 1000), max(int(offset), 0)]
        return [dict(row) for row in self.db.execute(sql, params)]

    def peers_status(self): return [dict(row) for row in self.db.execute("SELECT * FROM peers ORDER BY id")]
    def conflicts(self, limit=100): return [dict(row) for row in self.db.execute("SELECT * FROM conflicts ORDER BY id DESC LIMIT ?", (limit,))]
    def close(self): self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()


def _split_script(script: str) -> list[str]:
    """Découpe un script SQL simple (sans trigger) en instructions."""
    return [part.strip() for part in script.split(";") if part.strip()]
