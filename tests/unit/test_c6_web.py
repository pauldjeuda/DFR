"""Chantier C6 : interface web — pages, API, protections (Host, Origin, CSRF), validation, absence de jargon."""
import json
import re
from pathlib import Path

import pytest

from dfr import web, webapi
from tests.unit.webkit import csrf_client

ROOT = Path(__file__).resolve().parents[2]
PAGES = ["/", "/appareils", "/fichiers", "/activite", "/conflits", "/securite", "/ajouter", "/suppression",
         "/bienvenue", "/assistant/dossier", "/assistant/appareils", "/profil", "/parametres", "/etats"]
JARGON = ["rsync", "tombstone", "sha-256", "sha256", "daemon", "fingerprint", "ssh", "sudo"]


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.data = tmp_path / "data"
        self.data.mkdir()
        self.conf = tmp_path / "dfr.conf"
        self.conf.write_text(f"""[node]
id = node-a
root = {self.data}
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
        self.calls = []
        self.results = {"status": {"node": "node-a", "state": "ok", "paused": False, "queue": 0, "pending_deletions": 0},
                        "summary": {"files": 0, "bytes": 0, "percent": 100, "queue": 0, "transfers": [], "hourly_bytes": [0] * 24},
                        "peers": [], "audit": {}, "safety": {"root": {"state": "ok"}, "pending": [], "reviews": [], "trash_count": 0,
                                                              "thresholds": {}, "paused": False},
                        "discover": {"nodes": []}, "firewall": {}, "reload": {"reloaded": True}, "restart": {}}
        monkeypatch.setattr(web, "control", self.control)
        (tmp_path / "state").mkdir()
        (tmp_path / "tls" / "peers").mkdir(parents=True)

    def control(self, config, command, args=None):
        self.calls.append((command, args or {}))
        value = self.results.get(command, {})
        if isinstance(value, Exception):
            raise value
        return value

    def client(self):
        return csrf_client(web.create_app(str(self.conf)))

    def profiled(self):
        client = self.client()
        assert client.put("/api/profile", json={"name": "Marie N.", "color": "#2F6F54"}).status_code == 200
        return client


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


# --- pages --------------------------------------------------------------------------------------------------
def test_first_launch_redirects_to_wizard_but_not_the_wizard_itself(env):
    client = env.client()
    assert client.get("/").headers["Location"].endswith("/bienvenue")
    assert client.get("/fichiers").status_code == 302
    for path in ("/bienvenue", "/assistant/dossier", "/assistant/appareils", "/etats"):
        assert client.get(path).status_code == 200


@pytest.mark.parametrize("path", PAGES)
def test_every_screen_renders_in_french_without_external_resources(env, path):
    client = env.profiled()
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '<html lang="fr">' in html
    assert re.search(r'(?:src|href)="(?:https?:)?//', html) is None, "aucune ressource externe"
    assert 'name="csrf-token"' in html
    assert "<h1" in html
    lowered = html.lower()
    for word in JARGON:
        assert word not in lowered, f"jargon « {word} » dans {path}"
    assert "empreinte" not in lowered or path in {"/profil", "/ajouter"}


def test_navigation_marks_current_page_and_has_skip_link(env):
    html = env.profiled().get("/conflits").get_data(as_text=True)
    assert 'aria-current="page"' in html and 'href="#contenu"' in html


def test_wizard_steps_use_ordered_list_with_aria_current(env):
    html = env.client().get("/assistant/dossier").get_data(as_text=True)
    assert "<ol" in html and html.count('aria-current="step"') == 1


def test_static_assets_have_no_jargon_no_innerhtml_and_only_local_fonts():
    js = (ROOT / "dfr/static/app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "outerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    ui_text = " ".join(re.findall(r'"([^"\n]{12,})"', js)).lower()
    for word in ("rsync", "tombstone", "sha-256", "daemon", "fingerprint"):
        assert word not in ui_text
    css = (ROOT / "dfr/static/dfr.css").read_text(encoding="utf-8") + (ROOT / "dfr/static/fonts/fonts.css").read_text(encoding="utf-8")
    assert "http://" not in css and "https://" not in css
    assert "@import" not in css


def test_security_headers_on_pages_and_api(env):
    response = env.profiled().get("/")
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


# --- protections (tests négatifs) --------------------------------------------------------------------------
@pytest.mark.parametrize("host", ["evil.example", "attacker.test:8080", "192.168.1.9:8080", "127.0.0.1.evil.test"])
def test_unknown_host_header_is_refused(env, host):
    client = env.client()
    assert client.get("/api/status", headers={"Host": host}).status_code == 403
    assert client.get("/", headers={"Host": host}).status_code == 403


def test_loopback_hosts_are_accepted(env):
    client = env.client()
    for host in ("127.0.0.1:8080", "localhost:8080", "localhost", "[::1]:8080"):
        assert client.get("/api/session", headers={"Host": host}).status_code == 200


def test_network_access_allows_ip_hosts_only_when_enabled(env):
    client = env.client()
    assert client.get("/api/session", headers={"Host": "192.168.1.9:8080"}).status_code == 403
    env.conf.write_text(env.conf.read_text().replace("[web]\n", "[web]\nnetwork_access = true\n"))
    assert client.get("/api/session", headers={"Host": "192.168.1.9:8080"}).status_code == 200
    assert client.get("/api/session", headers={"Host": "evil.example"}).status_code == 403


@pytest.mark.parametrize("method,path", [("post", "/api/sync/pause"), ("put", "/api/profile"), ("post", "/api/trash/restore"),
                                         ("put", "/api/settings"), ("post", "/api/profile/reset"), ("post", "/api/pairing/start")])
def test_mutations_without_csrf_token_are_refused(env, method, path):
    client = env.client()
    client.environ_base.pop("HTTP_X_CSRF_TOKEN")
    assert getattr(client, method)(path, json={}).status_code == 403
    client.environ_base["HTTP_X_CSRF_TOKEN"] = "0" * 64
    assert getattr(client, method)(path, json={}).status_code == 403
    assert env.calls == [] or all(c[0] != "pause" for c in env.calls)


def test_cross_origin_and_cross_site_mutations_are_refused(env):
    client = env.client()
    assert client.post("/api/sync/pause", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post("/api/sync/pause", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/api/sync/pause", headers={"Origin": "http://localhost"}).status_code == 200


def test_csrf_token_is_stable_across_workers_and_secret_is_private(env):
    first = env.client().get("/api/session").get_json()["csrf"]
    second = env.client().get("/api/session").get_json()["csrf"]  # nouvelle application = autre processus
    assert first == second and len(first) == 64
    secret = env.tmp / "state" / "web-secret"
    assert secret.exists() and (secret.stat().st_mode & 0o077) == 0
    assert first not in secret.read_text()


def test_sse_refuses_extra_connections(env):
    client = env.client()
    taken = [webapi.SSE_SLOTS.acquire(blocking=False) for _ in range(3)]
    try:
        assert client.get("/api/events").status_code == 429
    finally:
        for ok in taken:
            if ok:
                webapi.SSE_SLOTS.release()


def test_sse_streams_a_status_event_and_releases_its_slot(env, monkeypatch):
    monkeypatch.setattr(webapi, "SSE_MAX_SECONDS", 0.5)
    monkeypatch.setattr(webapi.time, "sleep", lambda _: None)
    response = env.client().get("/api/events")
    body = response.get_data(as_text=True)
    assert response.mimetype == "text/event-stream" and "event: status" in body and '"state": "ok"' in body
    assert webapi.SSE_SLOTS.acquire(blocking=False) and webapi.SSE_SLOTS.acquire(blocking=False) and webapi.SSE_SLOTS.acquire(blocking=False)
    for _ in range(3):
        webapi.SSE_SLOTS.release()


# --- profil --------------------------------------------------------------------------------------------------------
def test_profile_roundtrip_and_validation(env):
    client = env.client()
    assert client.get("/api/profile").get_json()["configured"] is False
    ok = client.put("/api/profile", json={"name": "  Marie   N. ", "color": "#3D6B8C", "notifications": False}).get_json()
    assert ok["name"] == "Marie N." and ok["color"] == "#3D6B8C" and ok["notifications"] is False and ok["configured"] is True
    for bad in ({"name": ""}, {"name": "x" * 41}, {"name": "a\x00b"}, {"name": 12}, {"color": "red"}, {"color": "#000000"},
                {"notifications": "oui"}, {"autostart": 1}, {"computer_name": ""}):
        assert client.put("/api/profile", json=bad).status_code == 400, bad
    assert client.get("/api/profile").get_json()["name"] == "Marie N."


def test_profile_text_is_never_rendered_into_html_by_the_server(env):
    client = env.client()
    client.put("/api/profile", json={"name": "<script>alert(1)</script>"})
    for path in PAGES:
        assert "<script>alert(1)" not in client.get(path).get_data(as_text=True)
    assert client.get("/api/profile").mimetype == "application/json"


def test_profile_reset_keeps_device_names_and_shared_files(env):
    client = env.profiled()
    (env.data / "important.txt").write_text("à garder")
    store = webapi.Store(web.Config.load(env.conf))
    data = store.load(); data["device_names"] = {"node-b": "Bureau"}; store.save(data)
    assert client.post("/api/profile/reset").get_json()["configured"] is False
    assert store.load() == {"device_names": {"node-b": "Bureau"}}
    assert (env.data / "important.txt").read_text() == "à garder"


# --- état, appareils, appairage -----------------------------------------------------------------------------------------
def test_status_merges_summary_and_survives_missing_summary(env):
    client = env.profiled()
    body = client.get("/api/status").get_json()
    assert body["summary"]["percent"] == 100 and body["profile"]["name"] == "Marie N."
    env.results["summary"] = RuntimeError("indisponible")
    assert client.get("/api/status").get_json()["summary"] == {}


def test_sync_actions_whitelist(env):
    client = env.client()
    assert client.post("/api/sync/pause").status_code == 200
    assert client.post("/api/sync/format-disk").status_code == 404
    assert ("pause", {}) in env.calls


def test_devices_state_names_and_actions(env):
    client = env.client()
    env.results["peers"] = [{"id": "node-b", "reachable": True, "last_success": 5},
                            {"id": "node-c", "reachable": False, "probe_error": "refusé"},
                            {"id": "node-d", "reachable": True, "stale": True}]
    trust = webapi.TrustStore(env.tmp / "tls" / "peers")
    (env.tmp / "tls" / "peers" / "node-b.json").write_text("{}")
    states = {d["id"]: d["state"] for d in client.get("/api/devices").get_json()["items"]}
    assert states == {"node-b": "online", "node-c": "offline", "node-d": "review"}
    (env.tmp / "tls" / "peers" / "node-b.crt").write_text("x")
    env.conf.write_text(env.conf.read_text().replace("[peers]\n", "[peers]\nnode-b = host\n"))
    web_client = env.client()
    assert web_client.post("/api/devices/node-b/pause").get_json() == {"id": "node-b", "paused": True}
    assert trust.is_paused("node-b")
    assert {d["id"]: d["state"] for d in web_client.get("/api/devices").get_json()["items"]}["node-b"] == "paused"
    assert web_client.post("/api/devices/node-b/resume").get_json()["paused"] is False
    assert not trust.is_paused("node-b")
    assert web_client.put("/api/devices/node-b", json={"name": "Bureau 2"}).get_json()["name"] == "Bureau 2"
    assert web_client.get("/api/devices").get_json()["items"][0]["name"] == "Bureau 2"
    web_client.post("/api/devices/node-b/revoke")
    assert ("revoke", {"peer": "node-b"}) in env.calls


def test_device_endpoints_reject_unknown_ids_actions_and_names(env):
    client = env.client()
    assert client.post("/api/devices/ghost/revoke").status_code == 404
    assert client.put("/api/devices/ghost", json={"name": "x"}).status_code == 404
    assert client.post("/api/devices/ghost/explode").status_code == 404
    assert client.post("/api/devices/..%2Fetc/pause").status_code == 404


def test_pairing_join_validates_host_and_reports_errors_in_french(env):
    client = env.client()
    for host in ("", "a b", "evil.com/../x", "x" * 300, "a;rm -rf"):
        assert client.post("/api/pairing/join", json={"host": host, "code": "123456"}).status_code == 400, host
    env.results["pair-join"] = RuntimeError("Code incorrect")
    response = client.post("/api/pairing/join", json={"host": "192.168.1.5", "code": "123 456"})
    assert response.status_code == 400 and response.get_json()["error"] == "Code incorrect"
    env.results["pair-join"] = {"paired": True}
    assert client.post("/api/pairing/join", json={"host": "192.168.1.5", "code": "123 456"}).get_json() == {"paired": True}
    assert ("pair-join", {"host": "192.168.1.5", "code": "123456", "port": None}) in env.calls


# --- versions, corbeille : chemins -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["../secret", "/etc/passwd", ".dfr/state", "a/../../b", "", "a\x00b", "x/.dfr/y"])
def test_versions_and_restore_refuse_dangerous_paths(env, path):
    client = env.client()
    assert client.get("/api/files/versions", query_string={"path": path}).status_code == 400
    assert client.post("/api/files/restore", json={"path": path, "version": "versions/x"}).status_code == 400


def test_restore_cannot_read_outside_dfr_folder_or_overwrite_symlink(env):
    client = env.client()
    outside = env.tmp / "outside.txt"; outside.write_text("secret")
    for version in ("../../outside.txt", "versions/../../outside.txt", str(outside), "nope"):
        assert client.post("/api/files/restore", json={"path": "a.txt", "version": version}).status_code == 400
    (env.data / "a.txt").write_text("x")
    assert not (env.data / "a.txt").read_text() == "secret"
    (env.data / ".dfr" / "versions").mkdir(parents=True)
    (env.data / ".dfr" / "versions" / "link.txt").write_text("old")
    victim = env.tmp / "victim.txt"; victim.write_text("keep")
    (env.data / "link.txt").symlink_to(victim)
    assert client.post("/api/files/restore", json={"path": "link.txt", "version": "versions/link.txt"}).status_code == 400
    assert victim.read_text() == "keep"


def test_version_listing_and_restore_roundtrip(env):
    client = env.client()
    (env.data / "doc.txt").write_text("nouveau")
    (env.data / ".dfr" / "versions").mkdir(parents=True)
    (env.data / ".dfr" / "versions" / "doc.txt").write_text("ancien")
    items = client.get("/api/files/versions", query_string={"path": "doc.txt"}).get_json()["items"]
    assert [i["kind"] for i in items] == ["ancienne"]
    assert client.post("/api/files/restore", json={"path": "doc.txt", "version": items[0]["id"]}).get_json() == {"restored": "doc.txt"}
    assert (env.data / "doc.txt").read_text() == "ancien"


def test_trash_listing_and_restore_never_overwrites(env):
    client = env.client()
    trash = env.data / ".dfr" / "trash"; trash.mkdir(parents=True)
    (trash / "123-notes.txt").write_text("supprimé")
    items = client.get("/api/trash").get_json()
    assert items["total"] == 1 and items["items"][0]["path"] == "notes.txt"
    (env.data / "notes.txt").write_text("présent")
    result = client.post("/api/trash/restore", json={"id": "123-notes.txt"}).get_json()
    assert result["restored"] == "notes (restauré).txt"
    assert (env.data / "notes.txt").read_text() == "présent" and (env.data / "notes (restauré).txt").read_text() == "supprimé"
    assert client.post("/api/trash/restore", json={"id": "../../etc/passwd"}).status_code == 404


def test_conflict_resolution_passes_choice_and_reports_errors(env):
    client = env.client()
    env.results["resolve-conflict"] = {"resolved": 4}
    assert client.post("/api/conflicts/4/resolve", json={"choice": "both"}).get_json() == {"resolved": 4}
    assert ("resolve-conflict", {"id": 4, "choice": "both"}) in env.calls
    env.results["resolve-conflict"] = ValueError("choix invalide")
    response = client.post("/api/conflicts/4/resolve", json={"choice": "z"})
    assert response.status_code == 400 and "choix invalide" in response.get_json()["error"]


def test_pending_deletions_actions(env):
    client = env.client()
    env.results["cancel-deletes"] = {"resolved": []}
    assert client.post("/api/safety/pending/3/cancel").status_code == 200
    assert ("cancel-deletes", {"id": 3}) in env.calls
    assert client.post("/api/safety/pending/3/nuke").status_code == 404
    assert client.post("/api/safety/pending/abc/cancel").status_code == 404


# --- paramètres ---------------------------------------------------------------------------------------------------------------
def test_settings_read_and_safety_update_persist_in_config(env):
    client = env.client()
    assert client.get("/api/settings").get_json()["network_access"] is False
    response = client.put("/api/settings", json={"safety": {"max_delete_count": 77, "peer_stale_days": 10}, "computer_name": "Portable"})
    assert response.status_code == 200 and response.get_json()["safety"]["max_delete_count"] == 77
    assert web.Config.load(env.conf).max_delete_count == 77 and web.Config.load(env.conf).peer_stale_days == 10
    assert ("reload", {}) in env.calls


@pytest.mark.parametrize("body", [{"safety": {"max_delete_count": 0}}, {"safety": {"max_delete_count": True}}, {"safety": {"max_delete_percent": 101}},
                                  {"safety": {"peer_stale_days": "9"}}, {"network_access": "oui"}, {"computer_name": ""},
                                  {"root": "relatif"}, {"root": "/etc/dfr"}, {"root": "/srv/../etc"}, {"root": "/proc/1"}])
def test_settings_reject_invalid_values_and_leave_config_untouched(env, body):
    client = env.client()
    before = env.conf.read_text()
    assert client.put("/api/settings", json=body).status_code == 400
    assert env.conf.read_text() == before


def test_changing_shared_folder_is_refused_when_files_are_already_tracked(env):
    client = env.client()
    env.results["summary"] = {"files": 12}
    before = env.conf.read_text()
    response = client.put("/api/settings", json={"root": str(env.tmp / "autre")})
    assert response.status_code == 400 and "déjà des fichiers" in response.get_json()["error"]
    assert env.conf.read_text() == before and not (env.tmp / "autre").exists()


def test_changing_shared_folder_when_empty_restarts_service(env):
    client = env.client()
    new = env.tmp / "nouveau"
    response = client.put("/api/settings", json={"root": str(new)})
    assert response.status_code == 200 and response.get_json()["restart_required"] is True
    assert new.is_dir() and web.Config.load(env.conf).root == new
    assert ("restart", {}) in env.calls


def test_network_access_is_off_by_default_and_toggle_changes_bind(env):
    client = env.client()
    assert client.get("/api/settings").get_json()["web_bind"].startswith("127.0.0.1")
    on = client.put("/api/settings", json={"network_access": True}).get_json()
    assert on["network_access"] is True and on["web_bind"].startswith("0.0.0.0") and on["restart_required"] is True
    off = client.put("/api/settings", json={"network_access": False}).get_json()
    assert off["network_access"] is False and off["web_bind"].startswith("127.0.0.1")


def test_fs_dirs_lists_only_directories_and_blocks_system_areas(env):
    client = env.client()
    (env.tmp / "sub").mkdir(); (env.tmp / ".caché").mkdir(); (env.tmp / "f.txt").write_text("x")
    names = client.get("/api/fs/dirs", query_string={"path": str(env.tmp)}).get_json()["dirs"]
    assert "sub" in names and ".caché" not in names and "f.txt" not in names
    for bad in ("/etc", "/proc/1", "/sys", "relatif", "/var/lib/dfr/tls", "/etc/../etc"):
        assert client.get("/api/fs/dirs", query_string={"path": bad}).status_code == 400, bad


def test_diagnostics_reports_service_and_ports(env):
    body = env.client().get("/api/diagnostics").get_json()
    assert body["service"] == "ok" and body["node"] == "node-a" and body["ports"]["sync"] == 7420
    assert "key" not in json.dumps(body).lower().replace("keys", "")  # aucune clé privée dans le diagnostic


def test_file_states_ignores_internal_folder_and_caps_paths(env):
    client = env.client()
    env.results["file-states"] = {"a.txt": "synced"}
    query = "&".join(["path=a.txt", "path=.dfr/state.db", "path=x/.dfr/y"] + [f"path=f{i}" for i in range(600)])
    assert client.get("/api/files/states?" + query).get_json() == {"a.txt": "synced"}
    args = [a for c, a in env.calls if c == "file-states"][0]
    assert ".dfr/state.db" not in args["paths"] and len(args["paths"]) == 500
