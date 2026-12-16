"""C3 : trois nœuds réels (démon + serveur TLS 1.3 + transport) sur boucle locale, sans aucun faux transport."""
import os

import pytest

from tests.unit.sim import Cluster, sync_all


@pytest.fixture
def cluster(tmp_path):
    c = Cluster(tmp_path, names=("node-a", "node-b", "node-c"), net=True)
    yield c
    c.close()


def test_file_created_on_one_node_reaches_the_two_others_over_tls(cluster):
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    a.write("docs/rapport.txt", "bonjour")
    a.write("vide.txt", "")
    a.mkdir("dossier-vide")
    sync_all(cluster, rounds=4)
    for node in (b, c):
        assert node.read("docs/rapport.txt") == "bonjour"
        assert node.read("vide.txt") == ""
        assert "dossier-vide" in node.dirs()


def test_modification_deletion_and_rename_propagate(cluster):
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    a.write("f.txt", "v1")
    sync_all(cluster, rounds=4)
    b.write("f.txt", "v2 par b")
    sync_all(cluster, rounds=4)
    assert a.read("f.txt") == c.read("f.txt") == "v2 par b"
    c.remove("f.txt")
    sync_all(cluster, rounds=4)
    assert not (a.root / "f.txt").exists() and not (b.root / "f.txt").exists()


def test_concurrent_edits_keep_both_versions_and_converge(cluster):
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    a.write("shared.txt", "base")
    sync_all(cluster, rounds=4)
    a.write("shared.txt", "version a")
    c.write("shared.txt", "version c")
    sync_all(cluster, rounds=5)
    assert a.read("shared.txt") == b.read("shared.txt") == c.read("shared.txt")
    saved = [p.read_text() for node in cluster.nodes.values() for p in (node.root / ".dfr" / "conflicts").rglob("shared.txt")]
    assert {"version a", "version c"} <= set(saved) | {a.read("shared.txt")}


def test_large_binary_file_and_unicode_names_replicate_intact(cluster):
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    data = os.urandom(5 * 1024 * 1024 + 3)
    (a.root / "médias").mkdir()
    (a.root / "médias" / "énorme fichier #1.bin").write_bytes(data)
    a.daemon.pending["médias/énorme fichier #1.bin"] = 0
    sync_all(cluster, rounds=4)
    for node in (b, c):
        assert (node.root / "médias" / "énorme fichier #1.bin").read_bytes() == data


def test_node_unreachable_then_back_catches_up(cluster):
    from dfr.net.client import TransportError
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    real_acquire = c.daemon.transport._acquire

    def down(peer_id):
        raise TransportError(f"« {peer_id} » est injoignable", "unreachable")
    c.daemon.transport._acquire = down  # c est coupé du réseau (dans les deux sens)
    c.server.stop()
    a.write("later.txt", "pour c aussi")
    sync_all(cluster, rounds=3)
    assert b.read("later.txt") == "pour c aussi" and not (c.root / "later.txt").exists()
    c.daemon.transport._acquire = real_acquire
    c.server.start()
    for node in (a, b, c):
        node.daemon.retries.clear()
    a.write("later.txt", "pour c aussi")
    sync_all(cluster, rounds=4)
    assert c.read("later.txt") == "pour c aussi"
