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


def test_steady_state_reconcile_asks_no_per_file_stat_but_still_sees_changes(cluster):
    """Perf C7+ : au repos, l'inventaire du pair suffit (0 `stat` par fichier) ; un changement de contenu ou de mode est vu."""
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    for i in range(20):
        a.write(f"d/f{i}.txt", f"contenu {i}")
    sync_all(cluster, rounds=4)
    a.reconcile(); b.reconcile(); c.reconcile()  # remet tout en état « confirmé »
    calls = []
    real = a.daemon.transport.stat
    a.daemon.transport.stat = lambda peer, rel: (calls.append(rel), real(peer, rel))[1]
    synced = []
    real_sync = a.daemon._sync_path
    a.daemon._sync_path = lambda rel, *args, **kw: (synced.append(rel), real_sync(rel, *args, **kw))[1]
    a.reconcile()
    a.daemon._sync_path = real_sync
    assert calls == [], f"{len(calls)} appels stat inutiles"
    assert not [r for r in synced if r.startswith("d/f")], "fichiers inchangés re-traités un par un"
    # Changement de contenu : détecté et propagé malgré le raccourci.
    a.daemon.transport.stat = real
    a.write("d/f3.txt", "nouveau contenu")
    a.tick(); sync_all(cluster, rounds=3)
    assert b.read("d/f3.txt") == c.read("d/f3.txt") == "nouveau contenu"
    # Changement de mode seul : propagé aussi.
    (a.root / "d" / "f4.txt").chmod(0o600)
    a.daemon.pending["d/f4.txt"] = 0
    sync_all(cluster, rounds=3)
    assert (b.root / "d" / "f4.txt").stat().st_mode & 0o777 == 0o600


def test_reconcile_skips_the_inventory_when_tree_digests_match_and_falls_back_otherwise(cluster):
    """Perf C7+ : arbres identiques = aucun inventaire demandé ; un écart ou le passage complet périodique le redemande."""
    from dfr import daemon as daemon_module
    a, b, c = cluster["node-a"], cluster["node-b"], cluster["node-c"]
    for i in range(15):
        a.write(f"d/f{i}.txt", f"contenu {i}")
    a.mkdir("vide")
    sync_all(cluster, rounds=4)
    for node in (a, b, c):
        node.reconcile()  # 1er passage de chaque démon = passage complet
    lists, real = [], a.daemon.transport.list
    a.daemon.transport.list = lambda peer: (lists.append(peer), real(peer))[1]
    a.reconcile()
    assert lists == [], "arbres identiques : aucun inventaire"
    assert a.daemon.state.tree_digest()[0] == b.daemon.state.tree_digest()[0] == c.daemon.state.tree_digest()[0]
    # Un écart (fichier créé par b, pas encore connu de a) : l'empreinte diffère, l'inventaire est redemandé et le fichier arrive.
    b.write("d/nouveau.txt", "du côté de b")
    b.daemon.pending.clear()
    b.daemon._process_due_paths(["d/nouveau.txt"])
    b.daemon.queued_pushes.clear()  # b n'a rien poussé : a doit l'apprendre par sa réconciliation
    a.reconcile()
    assert set(lists) == {"node-b"} or "node-b" in lists
    assert a.read("d/nouveau.txt") == "du côté de b"
    # Passage complet périodique.
    lists.clear()
    sync_all(cluster, rounds=2)
    a.daemon._reconcile_passes = 0
    for _ in range(daemon_module.FULL_RECONCILE_EVERY):
        a.reconcile()
    assert lists, "un passage complet est refait périodiquement"
