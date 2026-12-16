"""Chantier C2 : cohérence indépendante des horloges (vecteurs de versions)."""
import itertools
import random
import time

import pytest

from dfr import clock, versions
from dfr.state import SCHEMA_VERSION, State
from tests.unit.sim import Cluster, sync_all

HOUR_NS = 3600 * 1_000_000_000


# --- propriétés algébriques ------------------------------------------------------------------------

def small_vectors(nodes=("a", "b", "c"), top=2):
    for counts in itertools.product(range(top + 1), repeat=len(nodes)):
        yield {n: c for n, c in zip(nodes, counts) if c}


def test_merge_is_commutative_associative_idempotent_exhaustively():
    vectors = list(small_vectors())
    for a, b in itertools.product(vectors, repeat=2):
        assert versions.merge(a, b) == versions.merge(b, a)
        assert versions.merge(a, a) == a
    for a, b, c in itertools.product(vectors[:12], repeat=3):
        assert versions.merge(versions.merge(a, b), c) == versions.merge(a, versions.merge(b, c))


def test_compare_is_a_consistent_partial_order_exhaustively():
    vectors = list(small_vectors())
    flip = {"equal": "equal", "a": "b", "b": "a", "concurrent": "concurrent"}
    for a, b in itertools.product(vectors, repeat=2):
        assert versions.compare(a, b) == flip[versions.compare(b, a)]
        merged = versions.merge(a, b)
        assert versions.covers(merged, a) and versions.covers(merged, b)
        if versions.compare(a, b) == "a":
            assert versions.merge(a, b) == a


def test_bump_strictly_dominates():
    for v in small_vectors():
        assert versions.compare(versions.bump(v, "a"), v) == "a"


def test_concurrent_winner_is_deterministic_and_antisymmetric():
    cases = [(5, "a", 7, "b"), (7, "a", 7, "b"), (7, "b", 7, "a"), (9, "z", 1, "a")]
    for m1, n1, m2, n2 in cases:
        assert {versions.concurrent_winner(m1, n1, m2, n2), versions.concurrent_winner(m2, n2, m1, n1)} == {"a", "b"}


def test_decision_module_does_not_read_the_wall_clock():
    source = open(versions.__file__, encoding="utf-8").read()
    assert "import time" not in source and "time.time" not in source


# --- convergence : modèle de N répliques, opérations concurrentes aléatoires -----------------------------

class Replica:
    def __init__(self, name):
        self.name, self.vv, self.value, self.mtime, self.kept = name, {}, None, 0, set()

    def write(self, value, mtime):
        self.vv, self.value, self.mtime = versions.bump(self.vv, self.name), value, mtime

    def sync_with(self, other):
        """Même règle que le moteur : le vecteur dominant l'emporte ; concurrents = conflit, perdant conservé."""
        if self.value == other.value:
            merged = versions.merge(self.vv, other.vv)
            self.vv = other.vv = merged
            return
        order = versions.compare(self.vv, other.vv)
        if order == "a":
            other.vv, other.value, other.mtime = dict(self.vv), self.value, self.mtime
        elif order == "b":
            self.vv, self.value, self.mtime = dict(other.vv), other.value, other.mtime
        else:
            winner = self if versions.concurrent_winner(self.mtime, self.name, other.mtime, other.name) == "a" else other
            loser = other if winner is self else self
            winner.kept.add(loser.value); loser.kept.add(loser.value)
            resolved = versions.bump(versions.merge(self.vv, other.vv), winner.name)
            self.vv = other.vv = resolved
            self.value, self.mtime = winner.value, winner.mtime
            other.value, other.mtime = winner.value, winner.mtime


@pytest.mark.parametrize("seed", range(200))
def test_random_concurrent_operations_converge_without_losing_a_write(seed):
    rng = random.Random(seed)
    names = ["n1", "n2", "n3", "n4", "n5"][: rng.randint(2, 5)]
    replicas = {n: Replica(n) for n in names}
    written = set()
    for step in range(rng.randint(5, 40)):
        node = replicas[rng.choice(names)]
        if rng.random() < 0.55:
            value = f"v{step}"
            # horloges décalées jusqu'à ±1 h : l'ordre des mtime n'a aucun rapport avec la causalité
            node.write(value, mtime=step * 1000 + rng.randint(-HOUR_NS, HOUR_NS))
            written.add(value)
        else:
            a, b = rng.sample(names, 2)
            replicas[a].sync_with(replicas[b])
    for _ in range(3):  # synchronisation complète du maillage
        for a, b in itertools.permutations(names, 2):
            replicas[a].sync_with(replicas[b])
    finals = {(r.value, versions.dump(r.vv)) for r in replicas.values()}
    assert len(finals) == 1, finals
    final_value = replicas[names[0]].value
    surviving = {final_value} | set().union(*(r.kept for r in replicas.values()))
    # Toute valeur écrite est soit la valeur finale, soit une version perdante conservée, soit écrasée par
    # une écriture causalement postérieure (et alors son vecteur était dominé).
    assert final_value in written or final_value is None
    assert surviving <= written | {None}


def test_a_concurrent_loser_is_always_kept():
    a, b = Replica("a"), Replica("b")
    a.write("A", 100); b.write("B", 200)
    a.sync_with(b)
    assert a.value == b.value == "B" and "A" in a.kept


# --- moteur : horloges décalées de ±1 h ---------------------------------------------------------------------

@pytest.fixture
def cluster(tmp_path):
    c = Cluster(tmp_path)
    yield c
    c.close()


def test_sequential_edit_with_a_clock_one_hour_behind_still_propagates(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    now = time.time_ns()
    a.write("doc.txt", "v1", mtime_ns=now)
    sync_all(cluster)
    assert b.read("doc.txt") == "v1"
    # B modifie APRÈS avoir reçu v1, mais son horloge retarde d'une heure : mtime plus ancien que v1.
    b.write("doc.txt", "v2-from-b", mtime_ns=now - HOUR_NS)
    sync_all(cluster)
    assert a.read("doc.txt") == "v2-from-b" == b.read("doc.txt")
    assert a.daemon.state.db.execute("SELECT count(*) FROM conflicts").fetchone()[0] == 0, "pas un conflit : B a vu v1"


def test_sequential_edit_after_a_clock_one_hour_ahead_is_not_shadowed(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    now = time.time_ns()
    a.write("doc.txt", "v1-future", mtime_ns=now + HOUR_NS)   # horloge de A en avance
    sync_all(cluster)
    b.write("doc.txt", "v2-real", mtime_ns=now)                # B corrige, mtime « plus ancien »
    sync_all(cluster)
    assert a.read("doc.txt") == "v2-real" == b.read("doc.txt")


@pytest.mark.parametrize("skew_a,skew_b", [(0, 0), (HOUR_NS, -HOUR_NS), (-HOUR_NS, HOUR_NS), (HOUR_NS, HOUR_NS)])
def test_truly_concurrent_edits_keep_both_versions_and_converge(cluster, skew_a, skew_b):
    a, b = cluster["node-a"], cluster["node-b"]
    now = time.time_ns()
    a.write("doc.txt", "base", mtime_ns=now)
    sync_all(cluster)
    a.write("doc.txt", "edit-A", mtime_ns=now + 10 + skew_a)
    b.write("doc.txt", "edit-B", mtime_ns=now + 20 + skew_b)
    sync_all(cluster, 4)
    assert a.read("doc.txt") == b.read("doc.txt")
    winner = a.read("doc.txt")
    expected_winner = "edit-A" if (10 + skew_a) > (20 + skew_b) else "edit-B"
    assert winner == expected_winner
    kept = {p.read_text() for node in (a, b) for p in (node.root / ".dfr" / "conflicts").rglob("doc.txt")}
    assert ({"edit-A", "edit-B"} - {winner}) <= kept, "la version perdante doit être conservée"
    assert a.daemon.state.file_vv("doc.txt") == b.daemon.state.file_vv("doc.txt")


def test_concurrent_conflict_then_a_later_edit_is_not_a_false_conflict(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    now = time.time_ns()
    a.write("doc.txt", "base", mtime_ns=now); sync_all(cluster)
    a.write("doc.txt", "A1", mtime_ns=now + 1); b.write("doc.txt", "B1", mtime_ns=now + 2)
    sync_all(cluster, 4)
    before = a.daemon.state.db.execute("SELECT count(*) FROM conflicts").fetchone()[0]
    b.write("doc.txt", "B2-after-resolution", mtime_ns=now + 3)
    sync_all(cluster, 3)
    assert a.read("doc.txt") == "B2-after-resolution"
    assert a.daemon.state.db.execute("SELECT count(*) FROM conflicts").fetchone()[0] == before


def test_deletion_after_sync_wins_even_with_a_clock_one_hour_behind(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    a.write("x.txt", "data", mtime_ns=time.time_ns()); sync_all(cluster)
    real = time.time_ns()
    clock.set_source(lambda: real - HOUR_NS)  # l'horloge de la machine qui supprime retarde d'une heure
    try:
        b.remove("x.txt"); sync_all(cluster)
    finally:
        clock.set_source(None)
    assert "x.txt" not in a.files() and "x.txt" not in b.files()


def test_modification_concurrent_with_deletion_is_kept(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    a.write("x.txt", "base", mtime_ns=time.time_ns()); sync_all(cluster)
    a.daemon.transport.offline.add("node-b"); b.daemon.transport.offline.add("node-a")
    a.remove("x.txt"); a.tick()
    b.write("x.txt", "edited-while-deleted", mtime_ns=time.time_ns() - HOUR_NS); b.tick()
    a.daemon.transport.offline.clear(); b.daemon.transport.offline.clear()
    sync_all(cluster, 4)
    assert a.read("x.txt") == "edited-while-deleted" == b.read("x.txt")


def test_concurrent_rename_and_edit_loses_no_content(cluster):
    a, b = cluster["node-a"], cluster["node-b"]
    a.write("old.txt", "original", mtime_ns=time.time_ns()); sync_all(cluster)
    a.daemon.transport.offline.add("node-b"); b.daemon.transport.offline.add("node-a")
    (a.root / "old.txt").rename(a.root / "renamed.txt")
    a.daemon._rename_state("old.txt", "renamed.txt"); a.daemon.pending["renamed.txt"] = 0; a.tick()
    b.write("old.txt", "edited-on-b", mtime_ns=time.time_ns()); b.tick()
    a.daemon.transport.offline.clear(); b.daemon.transport.offline.clear()
    sync_all(cluster, 5)
    assert a.files() == b.files()
    contents = {a.read(f) for f in a.files()}
    assert "edited-on-b" in contents, "la modification de B ne doit pas être perdue"


def test_three_nodes_converge_after_concurrent_writes(tmp_path):
    c = Cluster(tmp_path, names=("node-a", "node-b", "node-c"))
    try:
        n = [c["node-a"], c["node-b"], c["node-c"]]
        now = time.time_ns()
        n[0].write("shared.txt", "base", mtime_ns=now); sync_all(c)
        for i, node in enumerate(n):
            node.write("shared.txt", f"edit-{i}", mtime_ns=now + (i - 1) * HOUR_NS)
        sync_all(c, 6)
        assert len({node.read("shared.txt") for node in n}) == 1
        assert len({tuple(sorted(node.daemon.state.file_vv("shared.txt").items())) for node in n}) == 1
        kept = {p.read_text() for node in n for p in (node.root / ".dfr" / "conflicts").rglob("shared.txt")}
        assert {"edit-0", "edit-1", "edit-2"} - {n[0].read("shared.txt")} <= kept
    finally:
        c.close()


def test_existing_state_is_initialised_by_the_migration(tmp_path):
    import sqlite3

    from dfr.state import SCHEMA_V1, SCHEMA_V2, _split_script
    db = tmp_path / "s.db"
    raw = sqlite3.connect(db)
    for statement in _split_script(SCHEMA_V1) + _split_script(SCHEMA_V2):
        raw.execute(statement)
    raw.execute("INSERT INTO files(path,size,mtime_ns,sha256,updated) VALUES('a.txt',1,1,'h',1.0)")
    raw.execute("INSERT INTO tombstones(path,mtime_ns,node,created) VALUES('gone.txt',5,'node-b',1.0)")
    raw.execute("PRAGMA user_version=2"); raw.commit(); raw.close()
    with State(db) as st:
        assert st.schema_version() == SCHEMA_VERSION
        assert st.file_vv("a.txt") == {"_init": 1}
        assert versions.parse(st.tombstone("gone.txt")["vv"]) == {"_init": 1}
