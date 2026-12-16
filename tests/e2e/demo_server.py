"""Serveur de démonstration pour les tests de bout en bout de l'interface (chantier C6).

Données d'exemple tirées de design/ (Bureau-DGI-01…). Le démon est remplacé par un double : aucun vrai fichier utilisateur
n'est touché, tout vit dans le dossier temporaire donné en argument.
Usage : python tests/e2e/demo_server.py PORT DOSSIER [vide]
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dfr import web  # noqa: E402


def build(tmp: Path, empty: bool = False):
    data, state, tls = tmp / "data", tmp / "state", tmp / "tls"
    for d in (data, state, tls / "peers"):
        d.mkdir(parents=True, exist_ok=True)
    conf = tmp / "dfr.conf"
    conf.write_text(f"""[node]
id = bureau-dgi-01
root = {data}
state_db = {state / 'state.db'}
[sync]
[peers]
[tls]
cert = {tls / 'node.crt'}
key = {tls / 'node.key'}
peers_dir = {tls / 'peers'}
[logging]
file = {tmp / 'dfr.log'}
[web]
bind = 127.0.0.1:8080
socket = {tmp / 'dfr.sock'}
""", encoding="utf-8")
    if not empty:
        folder = data / "Projets" / "2026"
        folder.mkdir(parents=True)
        for name, size in (("Budget-2026.xlsx", 1_200_000), ("Rapport-audit-T3.docx", 3_800_000), ("Contrat-fournisseur.pdf", 860_000),
                           ("Presentation-direction.pptx", 24_000_000), ("Archive-2025.zip", 1_400_000), ("notes-reunion.txt", 4_000)):
            (folder / name).write_bytes(b"x" * min(size, 4096))
        (folder / "Scans").mkdir()
        (data / ".dfr" / "versions" / "Projets" / "2026").mkdir(parents=True)
        for name in ("Rapport-audit-T3.docx",):
            (data / ".dfr" / "versions" / "Projets" / "2026" / name).write_bytes(b"ancien")
        (data / ".dfr" / "trash").mkdir(parents=True, exist_ok=True)
        for i, name in enumerate(("Devis-imprimante.pdf", "Photos-chantier.zip", "brouillon-lettre.docx", "Releve-2025-11.xlsx")):
            (data / ".dfr" / "trash" / f"17000000{i:02d}-{name}").write_bytes(b"x" * 100)
    return conf


def make_control(empty: bool):
    now = time.time()
    summary = {"files": 12480, "bytes": 218_000_000_000, "synced": 11980, "percent": 96, "queue": 12, "node": "bureau-dgi-01", "paused": False,
               "last_success": now - 4, "hourly_bytes": [int(1e8 * (4 + 3 * __import__("math").sin(i / 3.0) + 2 * __import__("math").cos(i / 1.7))) for i in range(24)],
               "transfers": [{"ts": now - 60, "event": "sync_push", "path": "Rapport-audit-T3.docx", "peer": "bureau-dgi-02", "bytes": 3_800_000, "result": "ok"},
                             {"ts": now - 120, "event": "sync_pull", "path": "Budget-2026.xlsx", "peer": "bureau-dgi-02", "bytes": 1_200_000, "result": "ok"},
                             {"ts": now - 300, "event": "sync_push", "path": "Archive-2025.zip", "peer": "bureau-dgi-02", "bytes": 1_400_000_000, "result": "ok"}]}
    if empty:
        summary.update(files=0, bytes=0, synced=0, percent=100, queue=0, transfers=[], hourly_bytes=[0] * 24, last_success=None)
    peers = [] if empty else [
        {"id": "bureau-dgi-02", "reachable": True, "last_success": now - 2, "stale": False},
        {"id": "portable-direction", "reachable": False, "last_success": now - 9 * 86400, "stale": False, "probe_error": "injoignable"}]
    conflicts = [] if empty else [
        {"id": 1, "ts": now - 600, "path": "Contrat-fournisseur.pdf", "winner": "bureau-dgi-01", "loser": "bureau-dgi-02", "winner_mtime": 1, "loser_mtime": 2,
         "saved_path": "x", "kind": "conflict", "status": "open"},
        {"id": 2, "ts": now - 86400, "path": "Planning-equipe.xlsx", "winner": "bureau-dgi-02", "loser": "portable-direction", "winner_mtime": 1, "loser_mtime": 2,
         "saved_path": "y", "kind": "conflict", "status": "open"}]
    logs = [] if empty else [
        {"ts": now - 60 * i, "level": "info" if i % 5 else "warning", "node": "bureau-dgi-01", "event": ("sync_push", "sync_pull", "delete")[i % 3],
         "path": f"Projets/2026/fichier-{i}.docx", "peer": "bureau-dgi-02", "result": "ok", "duration_ms": 3, "bytes": 1000 * i, "detail": ""} for i in range(1, 9)]
    pending = [] if empty else [{"id": 7, "created": now, "origin": "bureau-dgi-02", "count": 214, "total": 690, "percent": 31.0, "status": "pending", "items": [],
                                 "sample": ["Scans/2026/facture-0412.pdf", "Scans/2026/facture-0413.pdf", "Projets/Audit/preuves-T3.zip", "Projets/Audit/entretien-03.docx"]}]
    safety = {"root": {"state": "ok", "reason": "", "message": ""}, "paused": False, "pending": pending, "reviews": [], "trash_count": 0 if empty else 1238,
              "thresholds": {"max_delete_count": 100, "max_delete_percent": 30, "peer_stale_days": 30}}

    def control(config, command, args=None):
        table = {"status": {"node": "bureau-dgi-01", "running": True, "paused": False, "queue": summary["queue"], "uptime_s": 99, "state": "ok", "root": str(config.root),
                            "root_status": {"state": "ok", "reason": "", "message": ""}, "pending_deletions": 0, "last_success": summary["last_success"]},
                 "summary": summary, "peers": peers, "conflicts": conflicts, "logs": logs, "safety": safety,
                 "discover": {"nodes": [] if empty else [{"node": "poste-comptabilite", "name": "Poste-Comptabilité", "address": "192.168.1.21", "paired": False}]},
                 "firewall": {"blocked": False} if empty else {"blocked": True, "message": "Le pare-feu de cet appareil est actif. Autorisez le port 7420 pour que Poste-Comptabilité puisse se connecter."},
                 "pair-status": {"active": False}, "pair-start": {"active": True, "code": "482913", "expires_in": 300}, "file-states": {}}
        if command == "file-states":
            return {p: ("synced" if "Budget" in p or "notes" in p else "pending") for p in (args or {}).get("paths", [])}
        return table.get(command, {"ok": True})
    return control


if __name__ == "__main__":
    port, tmp = int(sys.argv[1]), Path(sys.argv[2])
    empty = len(sys.argv) > 3 and sys.argv[3] == "vide"
    conf = build(tmp, empty)
    web.control = make_control(empty)
    app = web.create_app(str(conf))
    if "--sans-profil" not in sys.argv:
        import json
        (tmp / "state").mkdir(exist_ok=True)
        (tmp / "state" / "profile.json").write_text(json.dumps({"name": "Marie N.", "color": "#14201A", "computer_name": "Bureau-DGI-01", "device_names": {"bureau-dgi-02": "Bureau-DGI-02", "portable-direction": "Portable-Direction"}}))
    app.run(host="127.0.0.1", port=port, threaded=True)
