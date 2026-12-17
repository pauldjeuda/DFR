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


def test_push_is_refused_while_a_local_deletion_is_not_yet_recorded(cluster):
    """Régression C7 : un pair qui renvoie un fichier juste après sa suppression locale ne doit pas le ressusciter."""
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    a.write("keep.txt", "k" * 50)
    a.write("f.txt", "v1")
    sync_all(cluster, rounds=4)
    assert b.read("f.txt") == "v1"
    # L'utilisateur supprime sur b ; le démon de b n'a pas encore traité l'évènement (débounce).
    (b.root / "f.txt").unlink()
    # Un pair repousse le même fichier à ce moment précis.
    items = {"f.txt": (a.daemon.state.file("f.txt")["sha256"], 1, 2, 0o644)}
    with pytest.raises(Exception) as caught:
        a.daemon.transport.push_batch("node-b", items)
    assert "supprimé ici" in str(caught.value)
    assert not (b.root / "f.txt").exists(), "le fichier supprimé ne doit pas revenir"
    # Le démon de b traite ensuite la suppression : elle se propage partout, aucune résurrection.
    b.daemon.pending["f.txt"] = 0
    sync_all(cluster, rounds=4)
    assert not (a.root / "f.txt").exists() and not (b.root / "f.txt").exists() and not (c.root / "f.txt").exists()


def test_file_not_yet_recorded_by_its_owner_is_not_pulled_so_a_quick_deletion_wins(cluster):
    """Régression C7 : récupéré avant d'être enregistré chez son auteur, un fichier a un vecteur vide ; la suppression
    faite aussitôt par le destinataire était alors jugée concurrente et le fichier revenait partout."""
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    a.write("keep.txt", "k" * 50)
    sync_all(cluster, rounds=4)
    a.write("f.txt", "v1")
    a.daemon.pending.clear()  # le démon de a n'a pas encore pris le fichier en compte
    listing = b.daemon.transport.list("node-a")
    entry = next(e for e in listing["files"] if e["path"] == "f.txt")
    assert entry["dirty"] is True
    b.reconcile()
    assert not (b.root / "f.txt").exists(), "un fichier « dirty » n'est pas récupéré"
    a.daemon.pending["f.txt"] = 0
    sync_all(cluster, rounds=4)
    assert b.read("f.txt") == c.read("f.txt") == "v1"
    b.remove("f.txt")
    sync_all(cluster, rounds=4)
    assert not (a.root / "f.txt").exists() and not (b.root / "f.txt").exists() and not (c.root / "f.txt").exists()


def test_push_decided_before_a_deletion_does_not_bring_the_file_back(cluster):
    """Régression C7 : l'émetteur a regardé le pair avant la suppression ; son envoi arrive après et ne doit pas gagner."""
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    a.write("keep.txt", "k" * 50)
    a.write("f.txt", "v1")
    sync_all(cluster, rounds=4)
    stale = {"f.txt": (a.daemon.state.file("f.txt")["sha256"], 1, 2, 0o644)}
    b.remove("f.txt")
    b.tick()  # b enregistre la suppression (tombstone) et la propage
    assert b.daemon.state.tombstone("f.txt") is not None
    (a.root / "f.txt").write_text("v1")  # l'envoi décidé avant la suppression porte encore l'ancien contenu
    os.utime(a.root / "f.txt", ns=(1, 1))
    with pytest.raises(Exception) as caught:
        a.daemon.transport.push_batch("node-b", stale)  # envoi décidé avant la suppression
    assert "supprimé" in str(caught.value)
    assert not (b.root / "f.txt").exists()
    (a.root / "f.txt").unlink()
    # Une vraie nouvelle version écrite ensuite par a (qui a vu la suppression) est, elle, acceptée.
    sync_all(cluster, rounds=3)
    a.write("f.txt", "v2 recréé")
    sync_all(cluster, rounds=4)
    assert b.read("f.txt") == c.read("f.txt") == "v2 recréé"
