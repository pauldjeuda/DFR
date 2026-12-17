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
