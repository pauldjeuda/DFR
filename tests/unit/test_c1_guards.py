"""Chantier C1 : garde-fous de sécurité des données (simulation multi-nœuds en processus)."""
import hashlib
import json
import os
import sqlite3

import pytest

from dfr import clock, safety
from dfr.cli import remote
from dfr.config import Config
from dfr.state import State
from tests.unit.sim import Cluster, sync_all

DAY = 86400


@pytest.fixture
def fake_clock():
    now = [1_800_000_000 * 1_000_000_000]
    clock.set_source(lambda: now[0])

    def advance(days=0, seconds=0):
        now[0] += int((days * DAY + seconds) * 1_000_000_000)
    yield advance
    clock.set_source(None)


@pytest.fixture
def cluster(tmp_path):
    c = Cluster(tmp_path)
    yield c
    c.close()


def populate(node, n, prefix="f"):
    for i in range(n):
        node.write(f"{prefix}/file{i:04d}.txt", f"content {i}")


# --- 1. `list` en lecture seule ------------------------------------------------------------------

def test_remote_list_never_writes_state(tmp_path):
    cfg = Cluster(tmp_path, names=("node-a",))["node-a"].config
    (cfg.root / "keep.txt").write_text("keep")
    (cfg.root / "dir").mkdir()
    with State(cfg.state_db) as st:
        s = (cfg.root / "keep.txt").stat()
        st.record_file("keep.txt", s.st_size, s.st_mtime_ns, "stale-hash", inode=s.st_ino)
        st.record_file("ghost.txt", 1, 1, "ghost")  # connu mais absent du disque
        before = {t: [tuple(r) for r in st.db.execute(f"SELECT * FROM {t} ORDER BY 1")]
                  for t in ("files", "tombstones", "peers", "conflicts", "meta", "operations")}
    result = remote(cfg, "list", [])
    with State(cfg.state_db) as st:
        after = {t: [tuple(r) for r in st.db.execute(f"SELECT * FROM {t} ORDER BY 1")]
                 for t in before}
    assert before == after
    assert all(t["path"] != "ghost.txt" for t in result["tombstones"])
    types = {row["path"]: row["type"] for row in result["files"]}
    assert types == {"keep.txt": "file", "dir": "dir"}


# --- 2. Sentinelle de racine --------------------------------------------------------------------

def test_sentinel_is_created_and_survives_restart(cluster):
    a = cluster["node-a"]
    sentinel = a.root / ".dfr" / "root-id"
    assert sentinel.is_file()
    assert a.daemon.state.meta_get("root_id") == sentinel.read_text().strip()
    assert safety.check_root(a.config, a.daemon.state).ok


def test_unmounted_root_blocks_everything_and_propagates_nothing(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    populate(a, 20)
    sync_all(cluster)
    assert len(b.files()) == 20
    # Le disque de A disparaît : le point de montage est un dossier vide sans sentinelle.
    import shutil
    shutil.rmtree(a.root)
    a.root.mkdir()
    status = safety.check_root(a.config, a.daemon.state)
    assert not status.ok and status.reason == "sentinel_missing"
    a.daemon.root_status = status
    before_b = b.db_dump()
    a.reconcile()
    a.tick()
    assert len(b.files()) == 20
    assert b.db_dump()["tombstones"] == before_b["tombstones"] == []
    assert a.daemon.control({"command": "status"})["state"] == "root_unavailable"
    assert "Rien n'a été supprimé" in a.daemon.control({"command": "status"})["root_status"]["message"]


def test_root_emptied_by_mistake_is_detected_even_with_sentinel(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    populate(a, 15)
    sync_all(cluster)
    for rel in a.files():
        (a.root / rel).unlink()
    for d in a.dirs():
        (a.root / d).rmdir()
    status = safety.check_root(a.config, a.daemon.state)
    assert status.reason == "root_empty"
    a.daemon.root_status = status
    a.reconcile()
    assert len(b.files()) == 15


def test_remote_operations_refuse_to_answer_when_root_unavailable(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    populate(a, 5)
    sync_all(cluster)
    import shutil
    shutil.rmtree(b.root)
    b.root.mkdir()
    for op, args in (("list", []), ("stat", ["f/file0000.txt"]), ("apply-delete", ["f/file0000.txt", "1", "node-a"])):
        with pytest.raises(RuntimeError, match="racine indisponible"):
            remote(b.config, op, args)


def test_recovery_when_the_disk_comes_back(cluster):
    a = cluster["node-a"]
    populate(a, 12)
    sync_all(cluster)
    import shutil
    saved = a.root.parent / "saved-root"
    shutil.move(str(a.root), str(saved))
    a.root.mkdir()
    a.daemon.root_status = safety.check_root(a.config, a.daemon.state)
    assert not a.daemon.root_status.ok
    shutil.rmtree(a.root)
    shutil.move(str(saved), str(a.root))
    assert safety.check_root(a.config, a.daemon.state).ok


def test_confirm_root_accepts_a_new_folder_explicitly(cluster):
    a = cluster["node-a"]
    populate(a, 3)
    sync_all(cluster)
    import shutil
    shutil.rmtree(a.root)
    a.root.mkdir()
    a.daemon.root_status = safety.check_root(a.config, a.daemon.state)
    assert not a.daemon.root_status.ok
    result = a.daemon.control({"command": "confirm-root"})
    assert result["state"] == "ok" and a.daemon.root_status.ok


def test_require_mount_option(tmp_path):
    c = Cluster(tmp_path, names=("node-a",), require_mount=True)
    try:
        status = safety.check_root(c["node-a"].config, c["node-a"].daemon.state)
        assert status.reason == "not_mounted"
    finally:
        c.close()


def test_missing_root_is_never_recreated_when_files_are_known(cluster):
    a = cluster["node-a"]
    populate(a, 3)
    sync_all(cluster)
    import shutil
    shutil.rmtree(a.root)
    assert safety.check_root(a.config, a.daemon.state).reason == "root_missing"
    assert not a.root.exists()


# --- 3. Suppression massive ------------------------------------------------------------------------

def test_mass_delete_of_500_files_is_held_then_confirmed(tmp_path):
    c = Cluster(tmp_path)
    try:
        a, b = c["node-a"], c["node-b"]
        populate(a, 500, "big")
        populate(a, 500, "keep")
        sync_all(c)
        assert len(b.files()) == 1000
        for i in range(500):
            a.remove(f"big/file{i:04d}.txt")
        a.tick()
        a.reconcile()
        assert len(b.files()) == 1000, "aucune suppression ne doit avoir été propagée"
        status = a.daemon.control({"command": "status"})
        assert status["state"] == "awaiting_confirmation" and status["pending_deletions"] == 1
        snap = a.daemon.control({"command": "safety"})
        assert snap["pending"][0]["count"] == 500 and snap["pending"][0]["origin"] == "local"
        # Les créations continuent pendant l'attente.
        a.write("new/hello.txt", "hi"); sync_all(c, 1)
        assert b.read("new/hello.txt") == "hi" and len(b.files()) == 1001
        result = a.daemon.control({"command": "confirm-deletes"})
        assert result["resolved"][0]["applied"] == 500
        sync_all(c)
        assert len(b.files()) == 501
        assert not any(f.startswith("big/") for f in b.files())
        assert a.daemon.control({"command": "status"})["state"] == "ok"
    finally:
        c.close()


def test_mass_delete_cancel_restores_local_files_and_peer_untouched(tmp_path):
    c = Cluster(tmp_path)
    try:
        a, b = c["node-a"], c["node-b"]
        populate(a, 150, "big")
        sync_all(c)
        for rel in sorted(a.files()):
            a.remove(rel)
        a.tick(); a.reconcile()
        assert len(b.files()) == 150
        batch = a.daemon.control({"command": "safety"})["pending"][0]
        assert batch["count"] == 150
        result = a.daemon.control({"command": "cancel-deletes", "args": {"id": batch["id"]}})
        assert result["resolved"][0]["restored"] == 150 and result["resolved"][0]["unrecoverable"] == 0
        assert len(a.files()) == 150
        assert a.read("big/file0007.txt") == "content 7"
        sync_all(c)
        assert len(a.files()) == len(b.files()) == 150
        assert b.db_dump()["tombstones"] == []
    finally:
        c.close()


def test_percentage_threshold_blocks_even_below_count(tmp_path):
    c = Cluster(tmp_path, max_delete_count=1000, max_delete_percent=30)
    try:
        a, b = c["node-a"], c["node-b"]
        populate(a, 100)
        sync_all(c)
        for i in range(40):  # 40 % > 30 %
            a.remove(f"f/file{i:04d}.txt")
        a.tick(); a.reconcile()
        assert len(b.files()) == 100
        assert a.daemon.control({"command": "status"})["pending_deletions"] == 1
    finally:
        c.close()


def test_small_deletions_and_small_trees_are_not_blocked(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    populate(a, 4)
    sync_all(cluster)
    a.remove("f/file0000.txt")  # 25 % mais < percent_min_files : suppression normale
    a.remove("f/file0001.txt")
    sync_all(cluster)
    assert b.files() == {"f/file0002.txt", "f/file0003.txt"}
    assert a.daemon.control({"command": "status"})["state"] == "ok"


def test_remote_mass_delete_pushed_by_a_peer_is_held_on_receiver(tmp_path):
    c = Cluster(tmp_path)
    try:
        a, b = c["node-a"], c["node-b"]
        populate(a, 300)
        sync_all(c)
        # B (désormais hors garde-fou pour l'exemple) supprime 300 fichiers ; A reçoit les tombstones.
        b.daemon.transport.offline.add("node-a")  # B enregistre ses suppressions sans pouvoir les pousser
        for rel in sorted(b.files()):
            (b.root / rel).unlink()
            b.daemon._sync_path(rel, confirmed=True)
        b.daemon.transport.offline.clear()
        assert len(a.files()) == 300
        a.reconcile()
        assert len(a.files()) == 300, "la suppression distante massive doit être suspendue"
        snap = a.daemon.control({"command": "safety"})
        assert snap["pending"][0]["origin"] == "peer:node-b" and snap["pending"][0]["count"] == 300
        a.daemon.control({"command": "confirm-deletes"})
        assert len(a.files()) == 0
    finally:
        c.close()


def test_remote_mass_delete_cancel_keeps_files_and_restores_peer(tmp_path):
    c = Cluster(tmp_path)
    try:
        a, b = c["node-a"], c["node-b"]
        populate(a, 150)
        sync_all(c)
        b.daemon.transport.offline.add("node-a")
        for rel in sorted(b.files()):
            (b.root / rel).unlink()
            b.daemon._sync_path(rel, confirmed=True)
        b.daemon.transport.offline.clear()
        a.reconcile()
        a.daemon.control({"command": "cancel-deletes"})
        sync_all(c, 4)
        assert len(a.files()) == 150
        assert len(b.files()) == 150, "la modification récente de A doit l'emporter et revenir chez B"
    finally:
        c.close()


def test_pushed_apply_delete_ops_accumulate_in_the_window(tmp_path):
    """Chemin `apply-delete` (poussé par SSH) : la 101e suppression d'une rafale est suspendue."""
    c = Cluster(tmp_path, max_delete_percent=100)
    a = c["node-a"]
    cfg = a.config
    for i in range(130):
        (cfg.root / f"x{i}.txt").write_text("v")
        with State(cfg.state_db) as st:
            s = (cfg.root / f"x{i}.txt").stat()
            st.record_file(f"x{i}.txt", s.st_size, s.st_mtime_ns, "h", inode=s.st_ino)
    results = [remote(cfg, "apply-delete", [f"x{i}.txt", str(2**62), "node-b"]) for i in range(130)]
    assert sum(1 for r in results if r.get("deleted")) == 100
    assert sum(1 for r in results if r.get("held")) == 30
    assert len(a.files()) == 30
    c.close()


# --- 4. Tombstones : acquittement et pairs absents ----------------------------------------------------

def test_tombstone_survives_retention_until_every_peer_acknowledged(cluster, fake_clock):
    a, b = cluster["node-a"], cluster["node-b"]
    a.write("doc.txt", "v1")
    sync_all(cluster)
    a.daemon.transport.offline.add("node-b")
    a.remove("doc.txt")
    a.tick()
    assert a.daemon.state.db.execute("SELECT count(*) FROM tombstones").fetchone()[0] == 1
    fake_clock(days=8)  # B absent 8 jours : au-delà de la rétention (7 j), en deçà de peer_stale_days (30 j)
    a.daemon._cleanup_retained_data()
    assert a.daemon.state.db.execute("SELECT count(*) FROM tombstones").fetchone()[0] == 1, "pas d'acquittement : pas de purge"
    a.daemon.transport.offline.clear()
    a.daemon.state.db.execute("UPDATE peers SET last_success=?", (clock.now() - 8 * DAY,)); a.daemon.state.db.commit()
    sync_all(cluster)
    assert "doc.txt" not in b.files(), "B revient et reçoit la suppression : pas de résurrection"
    assert "doc.txt" not in a.files()
    fake_clock(days=8)
    a.daemon._cleanup_retained_data()
    assert a.daemon.state.db.execute("SELECT count(*) FROM tombstones").fetchone()[0] == 0, "acquittée + rétention écoulée : purgée"


def test_peer_offline_40_days_returns_files_go_to_review_not_to_the_cluster(cluster, fake_clock):
    a, b = cluster["node-a"], cluster["node-b"]
    a.write("old.txt", "old-content"); a.write("shared.txt", "shared")
    sync_all(cluster)
    # B s'éteint avec « old.txt » ; A supprime « old.txt » puis 40 jours passent.
    a.daemon.transport.offline.add("node-b")
    a.remove("old.txt"); a.tick()
    b.write("brand-new.txt", "written offline")  # B crée un fichier pendant son absence
    # Le démon de B enregistre le fichier (un fichier non enregistré est « dirty » et n'est pas récupéré par un pair) mais
    # B est supposé coupé du réseau : rien n'est poussé.
    b.daemon.pending.clear()
    b.daemon._process_due_paths(["brand-new.txt"])
    b.daemon.queued_pushes.clear()
    for _ in range(4):
        fake_clock(days=10)
        a.reconcile()  # tentatives échouées : last_success reste ancien
    assert safety.peer_is_stale(a.config, a.daemon.state.db.execute("SELECT last_success FROM peers").fetchone()[0])
    a.daemon._cleanup_retained_data()
    assert a.daemon.state.db.execute("SELECT count(*) FROM tombstones").fetchone()[0] == 0, "pair périmé : n'empêche plus la purge"
    # Retour de B.
    a.daemon.transport.offline.clear()
    a.reconcile(); b.reconcile(); a.reconcile()
    assert "old.txt" not in a.files() and "brand-new.txt" not in a.files(), "aucune résurrection silencieuse"
    reviews = a.daemon.state.db.execute("SELECT path,loser,status FROM conflicts WHERE kind='review'").fetchall()
    assert {(r["path"], r["loser"], r["status"]) for r in reviews} == {("old.txt", "node-b", "open"), ("brand-new.txt", "node-b", "open")}
    snap = a.daemon.control({"command": "safety"})
    assert {r["path"] for r in snap["reviews"]} == {"old.txt", "brand-new.txt"}
    a.reconcile()  # un 2e passage ne doit toujours rien propager
    assert "old.txt" not in a.files()
    assert a.daemon.state.db.execute("SELECT in_review FROM peers").fetchone()[0] == 0
    # L'utilisateur garde « brand-new.txt » (restauration) et écarte « old.txt ».
    keep = next(r for r in snap["reviews"] if r["path"] == "brand-new.txt")
    drop = next(r for r in snap["reviews"] if r["path"] == "old.txt")
    a.daemon.control({"command": "restore-conflict", "args": {"id": keep["id"]}})
    a.daemon.control({"command": "dismiss-review", "args": {"id": drop["id"]}})
    sync_all(cluster)
    assert a.read("brand-new.txt") == "written offline" == b.read("brand-new.txt")
    assert "old.txt" not in a.files() and "old.txt" not in b.files()


# --- 5. Intégrité des gros fichiers -------------------------------------------------------------------------

def test_300_mib_file_is_fully_hashed_without_meta_fallback(tmp_path):
    path = tmp_path / "big.bin"
    block = os.urandom(1024 * 1024)
    with path.open("wb") as f:
        for _ in range(300):
            f.write(block)
    expected = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            expected.update(chunk)
    with State(tmp_path / "s.db") as st:
        digest = st.fingerprint(path, "big.bin", 100)
        assert digest == expected.hexdigest() and not digest.startswith("meta:")
        s = path.stat()
        st.record_file("big.bin", s.st_size, s.st_mtime_ns, digest, inode=s.st_ino)
        calls = []
        original = State.digest
        State.digest = staticmethod(lambda p, limit=0: calls.append(p) or original(p))
        try:
            assert st.fingerprint(path, "big.bin") == digest and calls == [], "le cache évite de relire"
            assert st.fingerprint(path, "big.bin", force=True) == digest and len(calls) == 1
        finally:
            State.digest = staticmethod(original)


def test_hash_is_streamed_not_loaded_in_memory(tmp_path):
    import tracemalloc
    path = tmp_path / "stream.bin"
    with path.open("wb") as f:
        f.truncate(128 * 1024 * 1024)
    tracemalloc.start()
    State.digest(path)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 8 * 1024 * 1024


def test_cache_is_invalidated_by_inode_change(tmp_path):
    path = tmp_path / "f.txt"
    path.write_text("one")
    with State(tmp_path / "s.db") as st:
        s = path.stat()
        st.record_file("f.txt", s.st_size, s.st_mtime_ns, "stale", inode=s.st_ino + 1)
        assert st.fingerprint(path, "f.txt") == State.digest(path)


def test_corrupted_transfer_is_rejected_before_it_reaches_the_root(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    a.write("doc.txt", "genuine")
    sync_all(cluster)
    with pytest.raises(RuntimeError, match="empreinte"):
        b.daemon._fetch("node-a", "doc.txt", expected="0" * 64)
    assert not (b.root / ".dfr" / "tmp" / "doc.txt").exists()


# --- 6. Répertoires vides -----------------------------------------------------------------------------------

def test_empty_directories_are_created_and_deleted_on_peers(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    a.mkdir("projets/2026/vide")
    sync_all(cluster)
    assert {"projets", "projets/2026", "projets/2026/vide"} <= b.dirs()
    a.remove("projets")
    sync_all(cluster)
    assert "projets" not in b.dirs() and "projets/2026/vide" not in b.dirs()
    tombs = {r[0] for r in b.daemon.state.db.execute("SELECT path FROM tombstones")}
    assert {"projets", "projets/2026", "projets/2026/vide"} <= tombs


def test_directory_created_on_peer_arrives_locally(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    b.mkdir("depuis-b")
    sync_all(cluster)
    assert "depuis-b" in a.dirs()


def test_non_empty_directory_is_never_removed_by_a_peer_tombstone(cluster):
    a = cluster["node-a"]
    a.mkdir("d"); sync_all(cluster)
    a.write("d/new.txt", "important")  # A a un contenu récent dans « d »
    result = remote(a.config, "apply-delete", ["d", str(2**62), "node-b"])
    assert result.get("not_empty") is True and (a.root / "d" / "new.txt").exists()


# --- 7. Configuration et migration --------------------------------------------------------------------------

def test_safety_section_defaults_and_validation(tmp_path):
    base = f"""[node]
id = n1
root = {tmp_path}/r
[sync]
[peers]
[logging]
[web]
"""
    p = tmp_path / "c.conf"
    p.write_text(base)
    cfg = Config.load(p)
    assert (cfg.max_delete_count, cfg.max_delete_percent, cfg.peer_stale_days, cfg.require_mount) == (100, 30, 30, False)
    p.write_text(base.replace("[web]", "[safety]\nmax_delete_count = 7\nmax_delete_percent = 12\nrequire_mount = true\n[web]"))
    cfg = Config.load(p)
    assert (cfg.max_delete_count, cfg.max_delete_percent, cfg.require_mount) == (7, 12, True)
    p.write_text(base.replace("[web]", "[safety]\nmax_delete_percent = 0\n[web]"))
    with pytest.raises(ValueError):
        Config.load(p)


def test_migration_v1_keeps_data_and_initialises_later_columns(tmp_path):
    from tests.unit.test_state_migrations import V010_SCHEMA
    db = tmp_path / "s.db"
    raw = sqlite3.connect(db)
    raw.executescript(V010_SCHEMA)
    raw.execute("INSERT INTO files VALUES('a.txt',3,111,'abc','abc','node-b',1.0)")
    raw.execute("INSERT INTO conflicts(ts,path,winner,loser,winner_mtime,loser_mtime,saved_path) VALUES(1,'a','x','y',1,2,'p')")
    raw.execute("PRAGMA user_version=1"); raw.commit(); raw.close()
    with State(db) as st:
        from dfr.state import SCHEMA_VERSION
        assert st.schema_version() == SCHEMA_VERSION
        row = st.file("a.txt")
        assert (row["kind"], row["inode"], row["sha256"], row["vv"]) == ("file", 0, "abc", '{"_init":1}')
        assert st.db.execute("SELECT kind,status FROM conflicts").fetchone()[:] == ("conflict", "open")
        assert st.db.execute("SELECT count(*) FROM pending_deletes").fetchone()[0] == 0


def test_gate_window_resets_after_two_minutes(tmp_path, fake_clock):
    cfg = Config(node_id="n", root=tmp_path, max_delete_count=5)
    with State(tmp_path / "s.db") as st:
        items = [{"path": f"p{i}"} for i in range(5)]
        assert safety.gate_deletions(st, cfg, "local", items, 1000)
        assert not safety.gate_deletions(st, cfg, "local", [{"path": "p9"}], 1000)
        fake_clock(seconds=safety.WINDOW_SECONDS + 1)
        st.db.execute("UPDATE pending_deletes SET status='cancelled'"); st.db.commit()
        assert safety.gate_deletions(st, cfg, "local", [{"path": "q1"}], 1000)
        assert json.loads(st.db.execute("SELECT items FROM pending_deletes").fetchone()[0])[0]["path"] == "p9"


def test_upgrade_from_v010_adopts_existing_root_but_refuses_an_empty_one(tmp_path):
    """Base v0.1.0 (sans identifiant de racine) : racine peuplée = adoptée ; racine vide = refusée."""
    c = Cluster(tmp_path, names=("node-a",))
    try:
        n = c["node-a"]
        n.write("doc.txt", "x")
        n.daemon._sync_path("doc.txt", force_hash=True)
        st = n.daemon.state
        st.db.execute("DELETE FROM meta WHERE key IN ('root_id','root_empty_ok')"); st.db.commit()
        (n.root / ".dfr" / "root-id").unlink()
        assert safety.check_root(n.config, st).ok
        assert st.meta_get("root_id") == (n.root / ".dfr" / "root-id").read_text().strip()
        st.db.execute("DELETE FROM meta WHERE key='root_id'"); st.db.commit()
        (n.root / ".dfr" / "root-id").unlink()
        (n.root / "doc.txt").unlink()
        assert safety.check_root(n.config, st).reason == "root_empty"
    finally:
        c.close()
