"""Couverture des bords du démon : inotify réel, point d'entrée, socket de contrôle, notifications, pare-feu, événements.

Chaque test vérifie un comportement (pas seulement l'exécution d'une ligne) ; les cas négatifs sont inclus.
"""
from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from dfr import notify, service
from dfr.daemon import ControlServer
from dfr.net import firewall
from dfr.watcher import Watcher

from .sim import Cluster


def _drain(watcher, wait=0.3):
    time.sleep(wait)
    return watcher.read()


# --- inotify réel -----------------------------------------------------------------------------------------------------
def test_watcher_reports_create_write_rename_and_delete(tmp_path):
    watcher = Watcher(tmp_path, ["*.tmp"])
    (tmp_path / "a.txt").write_text("x")
    kinds = {(k, r) for k, r, _ in _drain(watcher)}
    assert ("write", "a.txt") in kinds
    (tmp_path / "a.txt").rename(tmp_path / "b.txt")
    events = _drain(watcher)
    assert ("move_from", "a.txt") in {(k, r) for k, r, _ in events}
    assert ("move_to", "b.txt") in {(k, r) for k, r, _ in events}
    cookies = {c for k, _, c in events if k in ("move_from", "move_to")}
    assert len(cookies) == 1, "les deux moitiés d'un renommage partagent le même cookie"
    (tmp_path / "b.txt").unlink()
    assert ("delete", "b.txt") in {(k, r) for k, r, _ in _drain(watcher)}


def test_watcher_follows_new_directories_and_ignores_excluded_and_internal_paths(tmp_path):
    watcher = Watcher(tmp_path, ["*.tmp"])
    (tmp_path / ".dfr").mkdir()
    (tmp_path / "dossier").mkdir()
    events = _drain(watcher)
    assert ("create_dir", "dossier", 0) in [(k, r, 0) for k, r, _ in events]
    assert not any(r.startswith(".dfr") for _, r, _ in events), "le dossier interne ne doit jamais être signalé"
    (tmp_path / "dossier" / "sous.txt").write_text("1")  # le nouveau dossier est surveillé
    (tmp_path / "dossier" / "brouillon.tmp").write_text("2")  # exclu
    events = _drain(watcher)
    assert ("write", "dossier/sous.txt") in {(k, r) for k, r, _ in events}
    assert not any(r.endswith(".tmp") for _, r, _ in events)
    (tmp_path / "lien").symlink_to("dossier/sous.txt")
    assert ("symlink", "lien") in {(k, r) for k, r, _ in _drain(watcher)}


def test_watcher_renamed_directory_keeps_watching_its_content(tmp_path):
    watcher = Watcher(tmp_path, [])
    (tmp_path / "ancien").mkdir()
    _drain(watcher)
    (tmp_path / "ancien" / "f.txt").write_text("a")
    _drain(watcher)
    (tmp_path / "ancien").rename(tmp_path / "nouveau")
    _drain(watcher)
    (tmp_path / "nouveau" / "g.txt").write_text("b")
    assert ("write", "nouveau/g.txt") in {(k, r) for k, r, _ in _drain(watcher)}


def test_watcher_reports_an_overflow_when_watches_run_out(tmp_path):
    watcher = Watcher(tmp_path, [])
    watcher.watch_error = True  # inotify_add_watch a répondu ENOSPC : un passage complet doit rattraper
    assert watcher.read()[0][0] == "overflow"
    assert watcher.watch_error is False


# --- point d'entrée dfrd ---------------------------------------------------------------------------------------------
def _conf(tmp_path):
    path = tmp_path / "dfr.conf"
    path.write_text(f"""[node]
id = noeud-test
root = {tmp_path / 'data'}
state_db = {tmp_path / 'state' / 'state.db'}
[sync]
[peers]
[tls]
cert = {tmp_path / 'tls' / 'node.crt'}
key = {tmp_path / 'tls' / 'node.key'}
peers_dir = {tmp_path / 'tls' / 'peers'}
[logging]
file = {tmp_path / 'dfr.log'}
[web]
bind = 127.0.0.1:8080
socket = {tmp_path / 'dfr.sock'}
""", encoding="utf-8")
    return path


def test_dfrd_check_validates_the_configuration_without_starting(tmp_path, capsys):
    assert service.main(["--config", str(_conf(tmp_path)), "--check"]) == 0
    assert "noeud-test" in capsys.readouterr().out


def test_dfrd_reports_an_unreadable_configuration_with_exit_code_1(tmp_path, capsys):
    assert service.main(["--config", str(tmp_path / "absent.conf"), "--check"]) == 1
    assert capsys.readouterr().err.startswith("dfrd:")


# --- socket de contrôle -----------------------------------------------------------------------------------------------
def test_control_socket_answers_requests_and_reports_errors_without_dying(tmp_path):
    class App:
        def control(self, request):
            if request.get("command") == "boom":
                raise RuntimeError("échec voulu")
            return {"echo": request.get("command")}

    path = tmp_path / "c.sock"
    server = ControlServer(path, App())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(str(path))
            stream = client.makefile("rw", encoding="utf-8")
            stream.write(json.dumps({"command": "ping"}) + "\n"); stream.flush()
            assert json.loads(stream.readline()) == {"ok": True, "result": {"echo": "ping"}}
            stream.write(json.dumps({"command": "boom"}) + "\n"); stream.flush()
            answer = json.loads(stream.readline())
            assert answer["ok"] is False and "échec voulu" in answer["error"]
            stream.write("pas du json\n"); stream.flush()
            assert json.loads(stream.readline())["ok"] is False
            stream.write(json.dumps({"command": "ping"}) + "\n"); stream.flush()
            assert json.loads(stream.readline())["ok"] is True, "la connexion reste utilisable après une erreur"
    finally:
        server.shutdown(); server.server_close()


# --- notifications de bureau ------------------------------------------------------------------------------------------
def test_notify_observe_never_raises_when_the_service_is_down(monkeypatch):
    def down(*_a, **_k):
        raise OSError("socket absent")
    monkeypatch.setattr(notify, "local_control", down)
    assert notify.observe(object()) == {"running": False}


def test_notify_observe_summarises_status_peers_and_conflicts(monkeypatch):
    answers = {"status": {"state": "ok", "pending_deletions": 2},
               "peers": [{"id": "b", "reachable": False}, {"id": "c", "stale": True}, {"id": "d"}],
               "conflicts": [{"status": "open"}, {"status": "restored"}]}
    monkeypatch.setattr(notify, "local_control", lambda _c, command: answers[command])
    seen = notify.observe(object())
    assert seen == {"running": True, "state": "ok", "pending": 2, "offline": ["b"], "stale": ["c"], "conflicts": 1}


def test_notify_send_falls_back_to_stdout_without_notify_send(monkeypatch, capsys):
    monkeypatch.setattr(notify.shutil, "which", lambda _name: None)
    notify.send("Titre", "Texte")
    assert "Titre — Texte" in capsys.readouterr().out


def test_notify_send_uses_notify_send_when_available(monkeypatch):
    calls = []
    monkeypatch.setattr(notify.shutil, "which", lambda _name: "/usr/bin/notify-send")
    monkeypatch.setattr(notify.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    notify.send("Titre", "Texte")
    assert calls and calls[0][:3] == ["notify-send", "-a", "DFR"] and calls[0][-2:] == ["Titre", "Texte"]


def test_notify_main_refuses_an_unreadable_configuration(tmp_path, capsys):
    assert notify.main([str(tmp_path / "absent.conf")]) == 1
    assert "configuration illisible" in capsys.readouterr().err


def test_notify_main_skips_the_first_observation_then_notifies_news(monkeypatch, tmp_path):
    states = iter([{"running": True, "state": "ok", "pending": 0, "offline": [], "stale": [], "conflicts": 0},
                   {"running": False}])
    sent = []

    class Stop(Exception):
        pass

    def fake_sleep(_seconds):
        if len(sent) >= 1:
            raise Stop

    monkeypatch.setattr(notify, "observe", lambda _c: next(states))
    monkeypatch.setattr(notify, "send", lambda title, body: sent.append(title))
    monkeypatch.setattr(notify.time, "sleep", fake_sleep)
    monkeypatch.setattr(notify.Config, "load", staticmethod(lambda _p: object()))
    with pytest.raises(Stop):
        notify.main([str(tmp_path / "x")])
    assert sent == ["DFR est arrêté"], "aucune notification à la première observation, une seule à l'arrêt"


# --- pare-feu (lecture seule) ------------------------------------------------------------------------------------------
def test_firewall_detects_ufw_and_proposes_commands_without_running_them(tmp_path, monkeypatch):
    conf = tmp_path / "ufw.conf"
    conf.write_text("ENABLED=yes\n", encoding="utf-8")
    real_path = firewall.Path
    monkeypatch.setattr(firewall, "Path", lambda p: conf if p == "/etc/ufw/ufw.conf" else real_path(p))
    assert firewall.local_firewall() == {"name": "ufw", "active": True}
    assert firewall.allow_command({"name": "ufw"}, [7420, 7421]) == "sudo ufw allow 7420/tcp && sudo ufw allow 7421/tcp"
    assert "firewall-cmd --permanent --add-port=7420/tcp" in firewall.allow_command({"name": "firewalld"}, [7420])


def test_firewall_reports_no_firewall_when_none_is_active(tmp_path, monkeypatch):
    monkeypatch.setattr(firewall, "Path", lambda _p: tmp_path / "absent")
    monkeypatch.setattr(firewall.shutil, "which", lambda _n: None)
    assert firewall.local_firewall() == {"name": "", "active": False}


def test_firewall_detects_a_running_firewalld(tmp_path, monkeypatch):
    class Done:
        stdout = "running\n"
    monkeypatch.setattr(firewall, "Path", lambda _p: tmp_path / "absent")
    monkeypatch.setattr(firewall.shutil, "which", lambda _n: "/usr/bin/firewall-cmd")
    monkeypatch.setattr(firewall.subprocess, "run", lambda *a, **k: Done())
    assert firewall.local_firewall() == {"name": "firewalld", "active": True}


def test_probe_distinguishes_open_closed_and_unreachable_ports():
    listener = socket.socket(); listener.bind(("127.0.0.1", 0)); listener.listen(1)
    port = listener.getsockname()[1]
    assert firewall.probe("127.0.0.1", port)["state"] == "open"
    listener.close()
    closed = firewall.probe("127.0.0.1", port)
    assert closed["state"] == "closed" and "n'écoute pas" in closed["message"]
    assert firewall.probe("nom-qui-n-existe-pas.invalid", 7420, timeout=1)["state"] == "unreachable"


def test_probe_reports_a_filtered_port_on_timeout(monkeypatch):
    def timeout(*_a, **_k):
        raise socket.timeout()
    monkeypatch.setattr(firewall.socket, "create_connection", timeout)
    answer = firewall.probe("192.0.2.1", 7420, timeout=0.1)
    assert answer["state"] == "filtered" and "pare-feu" in answer["message"]


# --- événements du système de fichiers dans le démon ----------------------------------------------------------------------
@pytest.fixture
def pair(tmp_path):
    cluster = Cluster(tmp_path, names=("node-a", "node-b"))
    yield cluster["node-a"], cluster["node-b"]
    cluster.close()


def test_daemon_debounces_writes_and_ignores_the_echo_of_a_remote_delete(pair):
    a, _b = pair
    d = a.daemon
    d._handle("write", "doc.txt", 0)
    assert "doc.txt" in d.pending
    # Une suppression déjà enregistrée (tombstone) sans fichier connu n'est pas ré-émise.
    d.state.add_tombstone("vieux.txt", 1, "node-b")
    d._handle("delete", "vieux.txt", 0)
    assert "vieux.txt" not in d.pending
    d._handle("delete", "autre.txt", 0)
    assert "autre.txt" in d.pending
    # Marqueur d'une suppression appliquée par un pair : l'événement local correspondant est consommé, une seule fois.
    marker_dir = a.root / ".dfr" / "applying"
    marker_dir.mkdir(parents=True)
    (marker_dir / "delete-1.json").write_text(json.dumps({"path": "venu-du-pair.txt", "expires": time.time() + 60}))
    assert d._consume_remote_delete("venu-du-pair.txt") is True
    assert d._consume_remote_delete("venu-du-pair.txt") is False


def test_daemon_discards_expired_or_corrupt_applying_markers(pair):
    a, _b = pair
    d = a.daemon
    marker_dir = a.root / ".dfr" / "applying"
    marker_dir.mkdir(parents=True)
    expired = marker_dir / "delete-old.json"
    expired.write_text(json.dumps({"path": "x.txt", "expires": time.time() - 5}))
    (marker_dir / "delete-bad.json").write_text("{pas du json")
    (marker_dir / "rename-old.json").write_text(json.dumps({"old": "a", "new": "b", "expires": time.time() - 5}))
    assert d._consume_remote_delete("x.txt") is False
    assert not expired.exists(), "un marqueur expiré est supprimé"
    assert d._consume_remote_rename("a", "b") is False
    (marker_dir / "rename-ok.json").write_text(json.dumps({"old": "a", "new": "b", "expires": time.time() + 60}))
    assert d._consume_remote_rename("a", "b") is True


def test_daemon_propagates_a_local_rename_to_peers_and_keeps_the_state(pair):
    a, b = pair
    a.write("avant.txt", "contenu")
    a.tick(); b.tick()
    d = a.daemon
    (a.root / "avant.txt").rename(a.root / "apres.txt")
    d._handle("move_from", "avant.txt", 42)
    assert 42 in d.move_from
    d._handle("move_to", "apres.txt", 42)
    assert d.state.file("avant.txt") is None and d.state.file("apres.txt") is not None
    assert (b.root / "apres.txt").read_text() == "contenu" and not (b.root / "avant.txt").exists()


def test_daemon_overflow_triggers_a_full_reconcile(pair):
    a, _b = pair
    called = []
    a.daemon.reconcile = lambda: called.append(1)
    a.daemon._handle("overflow", "", 0)
    assert called == [1]


def test_unpaired_move_to_is_treated_as_a_new_file(pair):
    a, _b = pair
    a.daemon._handle("move_to", "arrive.txt", 99)  # sans move_from : fichier venu de l'extérieur du dossier
    assert "arrive.txt" in a.daemon.pending


# --- chemins sûrs (fonction de sécurité : cas négatifs) --------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["", "../dehors.txt", "a/../../dehors", "/etc/passwd", "nul\x00.txt", ".dfr/state", "a/.dfr/b"])
def test_safe_path_rejects_escapes_absolute_and_internal_paths(pair, bad):
    with pytest.raises(ValueError):
        pair[0].daemon.safe_path(bad)


def test_safe_path_rejects_a_symlinked_parent_that_leaves_the_root(pair, tmp_path):
    a, _b = pair
    outside = tmp_path / "dehors"
    outside.mkdir()
    (a.root / "lien").symlink_to(outside)
    with pytest.raises(ValueError, match="sortant"):
        a.daemon.safe_path("lien/secret.txt")
    assert a.daemon.safe_path("ok/fichier.txt") == a.root / "ok" / "fichier.txt"
    assert a.daemon.safe_path(".dfr/tmp/x", allow_internal=True) == a.root / ".dfr" / "tmp" / "x"


# --- commandes de contrôle réseau ----------------------------------------------------------------------------------------
def test_net_control_rejects_unknown_commands_and_unpaired_revocations(pair):
    a, _b = pair
    with pytest.raises(ValueError, match="inconnue"):
        a.daemon.net_control("nimporte-quoi", {})
    a.daemon.discovery, a.daemon.reload_requested = None, False
    a.daemon.config.tls_peers_dir = a.root.parent / "tls-peers"  # jamais le /var/lib/dfr réel (échoue hors root)
    a.daemon.config.tls_peers_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="pas appairée"):
        a.daemon.net_control("revoke", {"peer": "inconnue"})
    assert a.daemon.reload_requested is False
    assert a.daemon.net_control("discover", {}) == {"nodes": []}


def test_summary_and_file_states_reflect_what_is_synced(pair):
    a, b = pair
    a.write("x.txt", "1234")
    a.tick(); b.tick(); a.reconcile(); b.reconcile()
    summary = a.daemon.summary()
    assert summary["files"] == 1 and summary["bytes"] == 4 and summary["node"] == "node-a"
    assert len(summary["hourly_bytes"]) == 24 and summary["percent"] in (0, 100)
    assert a.daemon.file_states(["x.txt", "absent.txt"])["absent.txt"] == "pending"
    assert a.daemon.net_control("file-states", {"paths": ["x.txt"]})["x.txt"] in ("synced", "pending")


# --- résolution d'un conflit -----------------------------------------------------------------------------------------------
def _conflict(a, saved_content="ancienne version"):
    a.write("doc.txt", "version actuelle")
    a.tick()
    archive = a.root / ".dfr" / "conflicts" / "doc.txt.node-b"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_text(saved_content)
    a.daemon._record_conflict("doc.txt", "node-a", "node-b", 2, 1, archive.relative_to(a.root).as_posix())
    return a.daemon.state.db.execute("SELECT id FROM conflicts ORDER BY id DESC").fetchone()[0]


def test_resolve_conflict_validates_its_input(pair):
    a, _b = pair
    cid = _conflict(a)
    with pytest.raises(ValueError, match="choix invalide"):
        a.daemon.resolve_conflict(cid, "z")
    with pytest.raises(ValueError, match="introuvable"):
        a.daemon.resolve_conflict(cid + 100, "a")
    assert a.daemon.resolve_conflict(cid, "a")["choice"] == "a"
    with pytest.raises(ValueError, match="déjà traité"):
        a.daemon.resolve_conflict(cid, "a")
    assert (a.root / "doc.txt").read_text() == "version actuelle", "garder la version actuelle ne touche à rien"


def test_resolve_conflict_keep_both_copies_the_discarded_version_next_to_the_file(pair):
    a, _b = pair
    cid = _conflict(a)
    assert a.daemon.resolve_conflict(cid, "both")["resolved"] == cid
    copies = [p.name for p in a.root.iterdir() if "copie de node-b" in p.name]
    assert len(copies) == 1 and (a.root / copies[0]).read_text() == "ancienne version"
    assert (a.root / "doc.txt").read_text() == "version actuelle"


def test_resolve_conflict_refuses_when_the_discarded_version_is_gone_or_remote(pair):
    a, _b = pair
    cid = _conflict(a)
    (a.root / ".dfr" / "conflicts" / "doc.txt.node-b").unlink()
    with pytest.raises(ValueError, match="plus disponible"):
        a.daemon.resolve_conflict(cid, "b")
    with pytest.raises(ValueError, match="autre appareil"):
        a.daemon.resolve_conflict(cid, "both")
    assert a.daemon.state.db.execute("SELECT status FROM conflicts WHERE id=?", (cid,)).fetchone()[0] == "open"
