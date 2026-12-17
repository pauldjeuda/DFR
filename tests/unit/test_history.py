"""Historique des versions écrasées (`.dfr/history`) : « Restaurer » doit proposer le contenu d'AVANT, pas une copie de l'actuel.

Régression trouvée par le workflow CRUD : `.dfr/versions/<fichier>` est le dernier état synchronisé, donc identique au fichier
actuel après une modification ; l'interface affichait « 1 version conservée » dont la restauration ne changeait rien."""
import json

import pytest

from dfr import web
from dfr.daemon import HISTORY_KEEP
from tests.unit.sim import Cluster
from tests.unit.test_web import write_config
from tests.unit.webkit import csrf_client


@pytest.fixture
def pair(tmp_path):
    cluster = Cluster(tmp_path, names=("node-a", "node-b"))
    yield cluster["node-a"], cluster["node-b"]
    cluster.close()


def _history(node, rel):
    folder = node.root / ".dfr" / "history" / rel
    return [p.read_text() for p in sorted(folder.iterdir(), key=lambda p: int(p.name))] if folder.is_dir() else []


def test_a_local_edit_keeps_the_previous_content_on_both_machines(pair):
    a, b = pair
    a.write("doc.txt", "version 1")
    a.tick(); b.tick(); a.reconcile(); b.reconcile()
    assert (b.root / "doc.txt").read_text() == "version 1" and _history(a, "doc.txt") == []
    a.write("doc.txt", "version 2")
    a.tick(); b.tick(); a.reconcile(); b.reconcile()
    assert (b.root / "doc.txt").read_text() == "version 2"
    assert _history(a, "doc.txt") == ["version 1"], "l'auteur de la modification garde l'ancien contenu"
    assert _history(b, "doc.txt") == ["version 1"], "la machine qui reçoit garde ce qu'elle remplace"


def test_history_is_bounded_per_file(pair):
    a, b = pair
    a.write("doc.txt", "v0")
    a.tick(); b.tick(); a.reconcile(); b.reconcile()
    for i in range(1, HISTORY_KEEP + 4):
        a.write("doc.txt", f"v{i}")
        a.tick(); b.tick(); a.reconcile(); b.reconcile()
    kept = _history(a, "doc.txt")
    assert len(kept) == HISTORY_KEEP and kept[-1] == f"v{HISTORY_KEEP + 2}" and "v0" not in kept


def test_web_lists_only_real_previous_versions_and_restores_one(tmp_path, monkeypatch):
    root = tmp_path / "data"
    (root / ".dfr" / "versions").mkdir(parents=True)
    monkeypatch.setattr(web, "control", lambda config, command, args=None: {})
    (root / "doc.txt").write_text("actuel")
    (root / ".dfr" / "versions" / "doc.txt").write_text("actuel")  # dernier état synchronisé = identique : pas une version
    client = csrf_client(web.create_app(str(write_config(tmp_path))))
    assert client.get("/api/files/versions?path=doc.txt").json["items"] == []
    old = root / ".dfr" / "history" / "doc.txt" / "1700000000000000000"
    old.parent.mkdir(parents=True)
    old.write_text("avant")
    items = client.get("/api/files/versions?path=doc.txt").json["items"]
    assert [(i["kind"], i["size"]) for i in items] == [("ancienne", 5)]
    done = client.post("/api/files/restore", json={"path": "doc.txt", "version": items[0]["id"]})
    assert done.status_code == 200 and (root / "doc.txt").read_text() == "avant"
    # Cas négatif : une version qui n'existe pas, ou hors de .dfr, est refusée.
    assert client.post("/api/files/restore", json={"path": "doc.txt", "version": "history/doc.txt/1"}).status_code == 400
    assert client.post("/api/files/restore", json={"path": "doc.txt", "version": "../../etc/passwd"}).status_code == 400
    assert json.loads(client.get("/api/files/versions?path=doc.txt").data)["items"]


def test_deleting_a_whole_folder_removes_it_on_the_other_machine(pair):
    """Régression du workflow CRUD : `DELETE /api/files?path=Projets` laissait le dossier (vide) sur l'autre machine, car
    l'archivage plantait sur le dossier `.dfr/versions/<dossier>` et les parents étaient notifiés avant leurs enfants."""
    from tests.unit.sim import sync_all
    a, b = pair
    a.write("racine.txt", "r")
    a.mkdir("Projets"); a.mkdir("Projets/2026"); a.write("Projets/2026/rapport.txt", "x")
    sync_all(a.cluster, 4)
    assert (b.root / "Projets/2026/rapport.txt").exists()
    a.remove("Projets")
    sync_all(a.cluster, 6)
    assert not (b.root / "Projets").exists() and (b.root / "racine.txt").exists()


def test_a_file_deleted_by_the_user_is_not_pushed_back_before_the_daemon_notices(pair):
    """Régression qualification 01e (≈ 1 essai sur 8) : suppression juste après l'arrivée, un autre pair repousse le fichier
    avant que le démon ait traité l'événement → le fichier ressuscitait. Le marqueur pris à l'événement doit le refuser."""
    from dfr import history
    a, b = pair
    a.write("f.txt", "v1")
    a.tick(); b.tick(); a.reconcile(); b.reconcile()
    assert (b.root / "f.txt").exists()
    (b.root / "f.txt").unlink()
    assert not history.local_delete_pending(b.root, "f.txt")
    b.daemon._handle("delete", "f.txt", 0)
    assert history.local_delete_pending(b.root, "f.txt")
    # le démon traite la suppression : le marqueur disparaît, le tombstone prend le relais
    b.daemon._sync_path("f.txt")
    assert not history.local_delete_pending(b.root, "f.txt")
    assert b.daemon.state.tombstone("f.txt") is not None


def test_delete_marker_expires_and_is_cleared_when_the_file_exists_again(pair, monkeypatch):
    import time as time_module

    from dfr import history
    _a, b = pair
    history.mark_local_delete(b.root, "x.txt")
    assert history.local_delete_pending(b.root, "x.txt")
    real = time_module.time
    monkeypatch.setattr(time_module, "time", lambda: real() + history.LOCAL_DELETE_TTL_S + 1)
    assert not history.local_delete_pending(b.root, "x.txt")
    monkeypatch.undo()
    (b.root / "x.txt").write_text("recréé")
    b.daemon._sync_path("x.txt")
    assert not history.local_delete_pending(b.root, "x.txt")


def test_a_file_being_received_is_not_taken_for_a_local_modification(pair):
    """Régression qualification 01e : pendant la réception d'un lot (une transaction), le fichier est déjà sur le disque mais
    sa ligne n'est pas encore visible ; le démon l'enregistrait comme écrit ici ({node-b: 1}) et la suppression suivante
    était refusée par l'émetteur ({node-a: 1} non couvert)."""
    a, b = pair

    class Flight:
        busy = True
        def in_flight(self, rel):
            return self.busy

    b.daemon.net = Flight()
    b.write("arrive.txt", "contenu")  # tel que posé par le serveur, avant validation de la base
    b.daemon._sync_path("arrive.txt")
    assert b.daemon.state.file("arrive.txt") is None, "pas d'enregistrement tant que la réception n'est pas validée"
    assert "arrive.txt" in b.daemon.pending, "à retraiter juste après"
    b.daemon.net.busy = False
    b.daemon._sync_path("arrive.txt")
    assert b.daemon.state.file("arrive.txt") is not None


def test_an_interrupted_download_leftover_is_removed_once_the_file_has_arrived(pair):
    from dfr import history
    a, b = pair
    left = history.fetch_part_path(b.root, "lot/d25/f.bin", "abc")
    left.parent.mkdir(parents=True, exist_ok=True)
    left.write_bytes(b"debut")
    history.drop_partials(b.root, "lot/d25/f.bin", "abc")
    assert not left.exists()
    history.drop_partials(b.root, "lot/d25/f.bin", "abc")  # idempotent
