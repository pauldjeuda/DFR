"""Migrations de schéma de state.db et accès concurrent (chantier C0)."""
import sqlite3
import threading

import pytest

from dfr.state import MIGRATIONS, SCHEMA_VERSION, State

# Schéma exact de la v0.1.0 : aucune valeur user_version (0).
V010_SCHEMA = """
CREATE TABLE files(path TEXT PRIMARY KEY, size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL, sha256 TEXT NOT NULL, synced_sha256 TEXT,
  origin TEXT NOT NULL DEFAULT '', updated REAL NOT NULL);
CREATE TABLE tombstones(path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL,
  node TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE operations(id INTEGER PRIMARY KEY, ts REAL NOT NULL,
  level TEXT NOT NULL, node TEXT NOT NULL, event TEXT NOT NULL, path TEXT NOT NULL DEFAULT '',
  peer TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '', duration_ms INTEGER NOT NULL DEFAULT 0,
  bytes INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '');
CREATE TABLE peers(id TEXT PRIMARY KEY, target TEXT NOT NULL,
  online INTEGER NOT NULL DEFAULT 0, last_success REAL, last_error TEXT NOT NULL DEFAULT '',
  clock_delta REAL NOT NULL DEFAULT 0);
CREATE TABLE conflicts(id INTEGER PRIMARY KEY, ts REAL NOT NULL, path TEXT NOT NULL,
  winner TEXT NOT NULL, loser TEXT NOT NULL, winner_mtime INTEGER NOT NULL,
  loser_mtime INTEGER NOT NULL, saved_path TEXT NOT NULL);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def make_v010_db(path):
    raw = sqlite3.connect(path)
    raw.executescript(V010_SCHEMA)
    raw.execute("INSERT INTO files VALUES('a.txt',3,111,'abc','abc','node-b',1.0)")
    raw.execute("INSERT INTO tombstones VALUES('old.txt',222,'node-b',2.0)")
    raw.execute("INSERT INTO peers(id,target) VALUES('node-b','dfr@10.0.0.2')")
    raw.execute("INSERT INTO meta VALUES('k','v')")
    raw.commit()
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    raw.close()


def test_new_database_gets_current_version(tmp_path):
    with State(tmp_path / "s.db") as state:
        assert state.schema_version() == SCHEMA_VERSION == len(MIGRATIONS)


def test_v0_database_is_migrated_without_data_loss(tmp_path):
    db = tmp_path / "s.db"
    make_v010_db(db)
    with State(db) as state:
        assert state.schema_version() == SCHEMA_VERSION
        assert state.file("a.txt")["sha256"] == "abc"
        assert state.db.execute("SELECT node FROM tombstones WHERE path='old.txt'").fetchone()[0] == "node-b"
        assert state.peers_status()[0]["target"] == "dfr@10.0.0.2"
        assert state.db.execute("SELECT value FROM meta WHERE key='k'").fetchone()[0] == "v"


def test_migration_is_idempotent_across_restarts(tmp_path):
    db = tmp_path / "s.db"
    make_v010_db(db)
    for _ in range(3):
        with State(db) as state:
            assert state.schema_version() == SCHEMA_VERSION
            assert state.file("a.txt") is not None


def test_database_from_the_future_is_refused_untouched(tmp_path):
    db = tmp_path / "s.db"
    make_v010_db(db)
    raw = sqlite3.connect(db)
    raw.execute(f"PRAGMA user_version={SCHEMA_VERSION + 5}")
    raw.commit()
    raw.close()
    with pytest.raises(RuntimeError, match="plus récente"):
        State(db)
    raw = sqlite3.connect(db)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION + 5
    assert raw.execute("SELECT count(*) FROM files").fetchone()[0] == 1


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    db = tmp_path / "s.db"
    make_v010_db(db)
    monkeypatch.setattr("dfr.state.MIGRATIONS", ["CREATE TABLE extra(x); THIS IS NOT SQL"])
    monkeypatch.setattr("dfr.state.SCHEMA_VERSION", 1)
    with pytest.raises(sqlite3.Error):
        State(db)
    raw = sqlite3.connect(db)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    assert raw.execute("SELECT name FROM sqlite_master WHERE name='extra'").fetchone() is None


def test_concurrent_readers_and_writers_do_not_corrupt_state(tmp_path):
    """N threads écrivent et lisent pendant qu'un « thread principal » écrit aussi."""
    errors: list[BaseException] = []
    with State(tmp_path / "s.db") as state:
        def writer(n):
            try:
                for i in range(60):
                    state.record_file(f"w{n}/f{i}.txt", i, i, f"h{n}-{i}", synced=bool(i % 2))
                    state.log("node-a", "info", "ev", f"w{n}/f{i}.txt")
                    if i % 7 == 0:
                        state.add_tombstone(f"w{n}/f{i}.txt", i, "node-a")
            except BaseException as exc:  # noqa: BLE001 - on collecte tout pour l'assertion
                errors.append(exc)

        def reader():
            try:
                for _ in range(120):
                    state.logs(limit=50)
                    state.peers_status()
                    state.conflicts()
                    state.db.execute("SELECT count(*) FROM files").fetchone()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
        threads += [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        for i in range(60):  # écritures du « thread principal » en parallèle
            state.record_file(f"main/f{i}.txt", i, i, f"m{i}")
        for t in threads:
            t.join(timeout=60)
        assert not any(t.is_alive() for t in threads)
        assert errors == []
        total = state.db.execute("SELECT count(*) FROM files").fetchone()[0]
        tombs = state.db.execute("SELECT count(*) FROM tombstones").fetchone()[0]
        assert total + tombs == 6 * 60 + 60
        assert state.db.execute("SELECT count(*) FROM operations").fetchone()[0] == 6 * 60


def test_transaction_rolls_back_on_error(tmp_path):
    with State(tmp_path / "s.db") as state:
        with pytest.raises(ValueError):
            with state.db.transaction():
                state.db.execute("INSERT INTO meta VALUES('x','1')")
                raise ValueError("boom")
        assert state.db.execute("SELECT count(*) FROM meta WHERE key='x'").fetchone()[0] == 0
