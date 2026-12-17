"""DFR background service: watch, queue, reconcile, replicate and control socket."""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import shutil
import signal
import socketserver
import stat as statmod
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from logging.handlers import WatchedFileHandler
from pathlib import Path

from . import clock, history, safety, versions
from .config import Config
from .net import firewall, pairing
from .net.discovery import Discovery
from .net.server import NetServer
from .net.trust import TrustStore
from .state import State
from .transport import Transport
from .watcher import Watcher


class JSONFormatter(logging.Formatter):
    def format(self, record):
        return json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "level": record.levelname.lower(), "node": getattr(record, "node", ""),
            "event": getattr(record, "event", record.getMessage()), "path": getattr(record, "path", ""),
            "peer": getattr(record, "peer", ""), "result": getattr(record, "result", ""),
            "duration_ms": getattr(record, "duration_ms", 0), "bytes": getattr(record, "size", 0),
            "detail": record.getMessage()}, ensure_ascii=False)


def make_logger(config):
    logger = logging.getLogger("dfr")
    logger.setLevel(getattr(logging, config.log_level.upper()))
    formatter = JSONFormatter()
    stream = logging.StreamHandler(); stream.setFormatter(formatter); logger.addHandler(stream)
    try:
        config.log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = WatchedFileHandler(config.log_file, encoding="utf-8")
        file_handler.setFormatter(formatter); logger.addHandler(file_handler)
    except OSError:
        logger.warning("journal fichier indisponible ; journald reste actif")
    return logger


_UnixStreamServer = getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)


class ControlServer(socketserver.ThreadingMixIn, _UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, path, app): self.app = app; super().__init__(str(path), ControlHandler)


class ControlHandler(socketserver.StreamRequestHandler):
    def handle(self):
        for raw in self.rfile:
            try:
                request = json.loads(raw)
                result = self.server.app.control(request)
                self.wfile.write((json.dumps({"ok": True, "result": result}) + "\n").encode())
            except Exception as exc:
                self.wfile.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())


NET_COMMANDS = {"summary", "file-states", "resolve-conflict", "discover", "pair-start", "pair-cancel", "pair-status", "pair-join", "revoke", "firewall"}


HISTORY_KEEP = history.HISTORY_KEEP  # versions précédentes conservées par fichier (`.dfr/history/<chemin>/<horodatage>`)
FULL_RECONCILE_EVERY = 12  # un passage sur 12 compare tout l'inventaire (≈ 1 h avec l'intervalle par défaut de 300 s)


class DFRDaemon:
    root_status = safety.RootStatus(True)
    _root_checked = 0.0
    _remote_hint: dict = {}  # inventaires des pairs pendant une réconciliation (vide sinon)
    held_paths: frozenset = frozenset()  # suppressions distantes suspendues pendant la réconciliation en cours
    batch_gate_done = False
    user_confirmed = False  # vrai pendant l'application d'un lot de suppressions confirmé par l'utilisateur

    def __init__(self, config: Config, config_path="/etc/dfr/dfr.conf"):
        self.config = config
        self.config_path = config_path
        self.state = State(config.state_db)
        # Ne jamais créer la racine si DFR y connaît déjà des fichiers : un point de
        # montage absent serait recréé sur le disque système, vide.
        if not self.state.db.execute("SELECT 1 FROM files LIMIT 1").fetchone():
            self.config.root.mkdir(parents=True, exist_ok=True)
        self.root_status = safety.check_root(config, self.state)
        self.logger = make_logger(config)
        self.transport = Transport(config, self.state, self.log)
        self.discovery = None
        self.pairing = pairing.PairingHost(config, self.log, lambda peer: setattr(self, "reload_requested", True))
        self.pending = {}
        self.queued_pushes = {}
        self.confirmed_peers = {}
        self.last_sync = 0.0
        self.running = True
        self.paused = False
        self.started = time.time()
        self.watcher = Watcher(config.root, config.excludes)
        for peer_id, target in config.peers.items():
            self.state.db.execute("INSERT OR IGNORE INTO peers(id,target) VALUES(?,?)", (peer_id, target))
            self.state.db.execute("UPDATE peers SET target=? WHERE id=?", (target, peer_id))
        self.state.db.commit()
        self.move_from = {}
        self.retries = {}
        self.initial_reconcile = True
        self.reload_requested = False
        self.reconcile_requested = False

    def log(self, level, event, path="", peer="", result="", duration_ms=0, size=0, detail=""):
        self.state.log(self.config.node_id, level, event, path, peer, result, duration_ms, size, detail)
        method = getattr(self.logger, level if level in ("debug", "info", "warning", "error") else "info")
        method(detail or event, extra={"node": self.config.node_id, "event": event, "path": path,
            "peer": peer, "result": result, "duration_ms": duration_ms, "size": size})

    def safe_path(self, rel: str, allow_internal: bool = False) -> Path:
        if not rel or "\x00" in rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise ValueError("chemin relatif invalide")
        if not allow_internal and ".dfr" in Path(rel).parts:
            raise ValueError("chemin réservé au service DFR")
        target = self.config.root / rel
        resolved_parent = target.parent.resolve()
        if resolved_parent != self.config.root.resolve() and self.config.root.resolve() not in resolved_parent.parents:
            raise ValueError("chemin sortant de la racine")
        return target

    def net_control(self, action, args):
        """Découverte, appairage, révocation, pare-feu (chantier C4)."""
        if action == "summary": return self.summary()
        if action == "file-states":
            return self.file_states([str(p) for p in args.get("paths", [])][:500])
        if action == "resolve-conflict": return self.resolve_conflict(int(args["id"]), str(args.get("choice", "")))
        if action == "discover":
            known = set(self.config.peers)
            return {"nodes": [{**n, "paired": n["node"] in known} for n in self.discovery.nodes()] if self.discovery else []}
        if action == "pair-start": return self.pairing.start()
        if action == "pair-cancel": self.pairing.stop(); return {"active": False}
        if action == "pair-status": return self.pairing.status()
        if action == "pair-join":
            result = pairing.join(self.config, str(args.get("host", "")), str(args.get("code", "")),
                                  int(args["port"]) if args.get("port") else None, self.log)
            self.reload_requested = True
            return result
        if action == "revoke":
            peer = str(args.get("peer", ""))
            if not TrustStore(self.config.tls_peers_dir).remove(peer):
                raise ValueError(f"« {peer} » n'est pas appairée")
            self.transport.close()
            self.reload_requested = True
            self.log("warning", "peer_revoked", "", peer, "ok", 0, 0, f"« {peer} » a été retirée des machines de confiance")
            return {"revoked": peer}
        if action == "firewall":
            host, port = args.get("host"), int(args.get("port") or self.config.tls_port)
            local = firewall.local_firewall()
            ports = [self.config.tls_port, self.config.pair_port]
            return {"local": local, "ports": ports, "suggested_command": firewall.allow_command(local, ports) if local["active"] else "",
                    "probe": firewall.probe(str(host), port) if host else None}
        raise ValueError("commande inconnue")

    def summary(self):
        """Chiffres de l'accueil : fichiers, taille, avancement, transferts récents, activité des 24 dernières heures."""
        db = self.state.db
        files, size = db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE kind='file'").fetchone()
        synced = db.execute("SELECT COUNT(*) FROM files WHERE kind='file' AND synced_sha256=sha256").fetchone()[0]
        transfers = [dict(r) for r in db.execute(
            "SELECT ts,event,path,peer,bytes,result FROM operations WHERE event IN "
            "('sync_push','sync_pull','bootstrap_receive','apply_delete','delete','rename') ORDER BY id DESC LIMIT 12")]
        now = clock.now()
        buckets = [0] * 24
        for ts, nbytes in db.execute("SELECT ts,bytes FROM operations WHERE ts>=? AND event IN "
                                     "('sync_push','sync_pull','bootstrap_receive')", (now - 86400,)):
            buckets[min(23, int((ts - (now - 86400)) // 3600))] += int(nbytes or 0)
        queue = len(self.pending) + sum(len(b) for b in self.queued_pushes.values())
        return {"files": files, "bytes": size, "synced": synced, "percent": 100 if not files else int(100 * synced / files),
                "queue": queue, "transfers": transfers, "hourly_bytes": buckets, "node": self.config.node_id,
                "paused": self.paused, "last_success": self.last_sync}

    def file_states(self, paths):
        out = {}
        for rel in paths:
            row = self.state.file(rel)
            if row is None:
                out[rel] = "pending"
            else:
                out[rel] = "synced" if row["synced_sha256"] == row["sha256"] else "pending"
        return out

    def resolve_conflict(self, conflict_id: int, choice: str):
        """a = garder la version actuelle ; b = reprendre la version écartée ; both = garder les deux."""
        if choice not in ("a", "b", "both"):
            raise ValueError("choix invalide")
        row = self.state.db.execute("SELECT * FROM conflicts WHERE id=?", (conflict_id,)).fetchone()
        if row is None or row["status"] != "open":
            raise ValueError("conflit introuvable ou déjà traité")
        rel, saved = row["path"], row["saved_path"]
        archive = None
        if saved and not saved.startswith("remote:"):
            archive = self.config.root / saved
        remote_copy = bool(saved) and saved.startswith("remote:")
        if choice == "both" and (archive is None or not (archive.exists() or archive.is_symlink())):
            raise ValueError("l'autre version est sur un autre appareil : choisissez A ou B")
        if choice == "b":
            if not remote_copy and (archive is None or not (archive.exists() or archive.is_symlink())):
                raise ValueError("la version écartée n'est plus disponible")
            self.control({"command": "restore-conflict", "args": {"id": conflict_id}})
        elif choice == "both":
            target = self.safe_path(rel)
            stem, dot, ext = target.name.rpartition(".")
            name = f"{stem or target.name} (copie de {row['loser']}){dot}{ext}" if stem else f"{target.name} (copie de {row['loser']})"
            copy = target.with_name(name)
            n = 1
            while copy.exists():
                n += 1
                copy = target.with_name(name.replace(")", f" {n})", 1))
            shutil.copy2(archive, copy, follow_symlinks=False)
        self.state.db.execute("UPDATE conflicts SET status='resolved' WHERE id=?", (conflict_id,))
        self.state.db.commit()
        self.log("info", "conflict_resolved", rel, "", choice, 0, 0, f"conflit résolu ({choice})")
        return {"resolved": conflict_id, "choice": choice}

    def control(self, request):
        action = request.get("command")
        if action == "status":
            pending = len(safety.pending_batches(self.state))
            state = ("root_unavailable" if not self.root_status.ok else "paused" if self.paused
                     else "awaiting_confirmation" if pending else "ok")
            return {"node": self.config.node_id, "running": self.running, "paused": self.paused,
                "queue": len(self.pending) + sum(len(batch) for batch in self.queued_pushes.values()),
                "uptime_s": int(time.time()-self.started),
                "last_success": self.last_sync, "root": str(self.config.root),
                "state": state, "root_status": self.root_status.as_dict(), "pending_deletions": pending}
        if action == "safety": return self.safety_snapshot()
        if action in NET_COMMANDS: return self.net_control(action, request.get("args") or {})
        if action == "confirm-deletes": return self.resolve_deletions(request.get("args") or {}, confirm=True)
        if action == "cancel-deletes": return self.resolve_deletions(request.get("args") or {}, confirm=False)
        if action == "confirm-root":
            self.root_status = safety.accept_root(self.config, self.state)
            self.log("warning", "root_confirmed", result="ok" if self.root_status.ok else self.root_status.reason,
                     detail="dossier partagé confirmé par l'utilisateur")
            self.reconcile_requested = True
            return self.root_status.as_dict()
        if action == "dismiss-review":
            return self.dismiss_review(int((request.get("args") or {}).get("id", 0)))
        if action == "peers": return self.peer_status()
        if action == "logs":
            args = dict(request.get("args", {}))
            limit = args.pop("limit", 200); offset = args.pop("offset", 0)
            return self.state.logs(limit=limit, offset=offset, filters=args)
        if action == "conflicts": return self.state.conflicts()
        if action == "audit":
            self.log("info", "web_access", path=request.get("path", ""), result=str(request.get("status", "")),
                     detail="requête interface web")
            return {"logged": True}
        if action == "restart": self.running = False; return {"restarting": True}
        if action == "pause": self.paused = True; self.log("warning", "pause", detail="Réplication mise en pause"); return {"paused": True}
        if action == "resume": self.paused = False; self.log("info", "resume"); return {"paused": False}
        if action == "resync": self.reconcile_requested = True; return {"queued": True}
        if action == "reload": self.reload_requested = True; return {"queued": True}
        if action == "restore-conflict":
            args = request.get("args") or {}
            conflict_id = int(args.get("id", request.get("id", 0)))
            row = self.state.db.execute("SELECT * FROM conflicts WHERE id=?", (conflict_id,)).fetchone()
            if not row: raise ValueError("conflit introuvable")
            saved_path = row["saved_path"]
            if saved_path.startswith("remote:"):
                _, peer_id, archived_rel = saved_path.split(":", 2)
                self.transport.call(peer_id, ["restore-conflict", row["path"], archived_rel])
            else:
                archived = self.safe_path(saved_path, allow_internal=True)
                dest = self.safe_path(row["path"])
                if not archived.exists() and not archived.is_symlink(): raise FileNotFoundError("version conservée introuvable")
                dest.parent.mkdir(parents=True, exist_ok=True)
                temp = self.config.root / ".dfr" / "tmp" / row["path"]
                temp.parent.mkdir(parents=True, exist_ok=True)
                if temp.exists() or temp.is_symlink(): temp.unlink()
                if archived.is_symlink(): temp.symlink_to(archived.readlink())
                else: shutil.copy2(archived, temp)
                temp.replace(dest)
                os.utime(dest, None, follow_symlinks=not dest.is_symlink())
                self.pending[row["path"]] = time.monotonic()
            if row["kind"] == "review":
                self.state.db.execute("UPDATE conflicts SET status='restored' WHERE id=?", (conflict_id,))
                self.state.db.commit()
            self.log("warning", "conflict_restore", row["path"], result="requested")
            return {"restored": True}
        raise ValueError("commande de contrôle inconnue")

    def peer_status(self):
        """Combine persisted sync history with a fresh, bounded SSH probe per peer."""
        peers = self.state.peers_status()
        if not peers:
            return []
        checked_at = time.time()
        with ThreadPoolExecutor(max_workers=len(peers)) as pool:
            pending = {pool.submit(self.transport.peer_status, peer["id"]): peer for peer in peers}
            for future in as_completed(pending):
                peer = pending[future]
                peer["checked_at"] = checked_at
                peer["stale"] = bool(getattr(self, "config", None)) and safety.peer_is_stale(self.config, peer.get("last_success"))
                try:
                    remote = future.result()
                    peer["reachable"] = True
                    peer["reported_node"] = remote.get("node")
                    peer["identity_matches"] = remote.get("node") == peer["id"]
                    peer["clock_delta_live"] = (int(remote["server_time_ns"]) - time.time_ns()) / 1_000_000_000
                    peer["root_available"] = True
                    peer["probe_error"] = ""
                except Exception as exc:
                    peer["reachable"] = False
                    peer["reported_node"] = None
                    peer["clock_delta_live"] = None
                    peer["root_available"] = False
                    peer["probe_error"] = str(exc)[:500]
        return peers

    def reload_config(self):
        updated = Config.load(self.config_path)
        restart_only = ("node_id", "root", "state_db", "socket", "bind", "tls_listen", "tls_port", "tls_cert", "tls_key", "tls_peers_dir")
        changed = [name for name in restart_only if getattr(updated, name) != getattr(self.config, name)]
        if changed:
            raise ValueError(f"modification de {', '.join(changed)} nécessite un redémarrage")
        self.flush_transfers()
        updated.root.mkdir(parents=True, exist_ok=True)
        old_watcher = self.watcher
        for handler in list(self.logger.handlers):
            self.logger.removeHandler(handler)
            handler.close()
        self.config = updated
        self.logger = make_logger(updated)
        self.transport.close()
        self.transport = Transport(updated, self.state, self.log)
        if getattr(self, "net", None): self.net.config = updated
        self.watcher = Watcher(updated.root, updated.excludes)
        self.confirmed_peers.clear()
        self.reconcile_requested = True
        old_watcher.close()
        peer_ids = tuple(updated.peers)
        if peer_ids:
            placeholders = ",".join("?" for _ in peer_ids)
            self.state.db.execute(f"DELETE FROM peers WHERE id NOT IN ({placeholders})", peer_ids)
        else:
            self.state.db.execute("DELETE FROM peers")
        for peer_id, target in updated.peers.items():
            self.state.db.execute("INSERT OR IGNORE INTO peers(id,target) VALUES(?,?)", (peer_id, target))
            self.state.db.execute("UPDATE peers SET target=? WHERE id=?", (target, peer_id))
        self.state.db.commit()
        self.log("info", "reload", result="ok")

    def _copy_conflict(self, source: Path, rel: str, node: str):
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + f"-{time.time_ns() % 1_000_000_000:09d}"
        destination = self.config.conflicts_dir / f"{stamp}-{node}" / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination, follow_symlinks=False)
        return destination

    def _archive_and_trash(self, rel: str):
        old = self.state.file(rel)
        if not old: return
        backup = self.config.root / ".dfr" / "versions" / rel
        if backup.is_dir() and not backup.is_symlink():
            shutil.rmtree(backup, ignore_errors=True)  # dossier : ses fichiers ont été archivés un par un (enfants d'abord)
        elif backup.exists() or backup.is_symlink():
            target = self.config.trash_dir / f"{time.time_ns()}-{rel}"
            target.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(backup, target, follow_symlinks=False)
            backup.unlink()
        self.state.add_tombstone(rel, clock.now_ns(), self.config.node_id,
                                 vv=versions.bump(versions.parse(old["vv"]), self.config.node_id))

    def _tomb_kwargs(self, tomb) -> dict:
        kwargs = self._confirm_kwargs()
        vv = versions.parse(tomb["vv"]) if tomb is not None else {}
        if vv: kwargs["vv"] = vv
        return kwargs

    def _keep_previous(self, rel: str, content: Path):
        """Garde le contenu qui va être écrasé : sans cela « Restaurer » n'aurait rien d'utile à proposer (le dossier
        `versions/` ne contient que le dernier état synchronisé). Purgé avec la corbeille ; au plus HISTORY_KEEP par fichier."""
        try:
            history.keep_previous(self.config.root, rel, content)
        except OSError as exc:
            self.log("warning", "history_failed", rel, detail=str(exc))

    def _snapshot(self, source: Path, rel: str):
        target = self.config.root / ".dfr" / "versions" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink(): target.unlink()
        if source.is_symlink():
            target.symlink_to(source.readlink())
        else:
            shutil.copy2(source, target)

    def _inventory_from_state(self) -> dict:
        """Inventaire d'un pair d'empreinte identique à la nôtre : ce que nous savons déjà, marqué `assumed`."""
        files = []
        for row in self.state.db.execute("SELECT path,sha256,vv,kind FROM files"):
            files.append({"path": row["path"], "sha256": row["sha256"], "vv": versions.parse(row["vv"]),
                          "type": "dir" if row["kind"] == "dir" else "file", "assumed": True})
        return {"files": files, "tombstones": []}

    def _matches_peer_inventory(self, peer_id, rel, digest, stat, old) -> bool:
        """Vrai si l'inventaire du pair (réconciliation en cours) décrit déjà ce fichier à l'identique."""
        entry = self._remote_hint.get(peer_id, {}).get(rel)
        if not entry or entry.get("dirty") or entry.get("sha256") != digest or entry.get("type") not in ("file", "symlink"):
            return False
        if not entry.get("assumed") and (entry.get("mode") is None or int(entry["mode"]) != statmod.S_IMODE(stat.st_mode)):
            return False
        local_vv = versions.parse(old["vv"]) if old else {}
        return bool(local_vv) and versions.parse(entry.get("vv")) == local_vv

    def _unchanged_everywhere(self, rel: str, path: Path, row, quiet: set) -> bool:
        """Réconciliation : vrai si ce fichier est déjà identique localement (taille, mtime, inode = ligne en base) ET chez
        chaque pair (inventaire reçu ou supposé identique), sans rien à confirmer : `_sync_path` n'apprendrait rien (C7+)."""
        if row is None or row["kind"] != "file" or rel in quiet or row["synced_sha256"] != row["sha256"]:
            return False
        try:
            st = path.lstat()
        except OSError:
            return False
        if not statmod.S_ISREG(st.st_mode) or (row["size"], row["mtime_ns"], row["inode"]) != (st.st_size, st.st_mtime_ns, st.st_ino):
            return False
        if not self.config.peers or rel in self.confirmed_peers:
            return False
        for peer_id in self.config.peers:
            if not self._matches_peer_inventory(peer_id, rel, row["sha256"], st, row):
                return False
        for peer_id in self.config.peers:
            self.retries.pop((peer_id, rel), None)
        return True

    def _sync_path(self, rel: str, force_hash: bool = False, confirmed: bool = False):
        source = self.safe_path(rel)
        net = getattr(self, "net", None)
        if net is not None and net.in_flight(rel):
            # Fichier en cours de réception (posé sur le disque, enregistrement pas encore validé) : pas une modification
            # locale. On y revient juste après, quand la base le décrit.
            self.pending[rel] = time.monotonic() + self.config.debounce_ms / 1000
            return
        if not source.exists() and not source.is_symlink():
            if not confirmed and not self._gate_local_deletions([rel]): return
            for batch in self.queued_pushes.values(): batch.pop(rel, None)
            self.confirmed_peers.pop(rel, None)
            descendants = self.state.db.execute(
                "SELECT path FROM files WHERE substr(path,1,?)=? ORDER BY path DESC",
                (len(rel) + 1, rel + "/"),
            ).fetchall()
            # les enfants d'abord : un pair refuse de supprimer un dossier tant qu'il n'est pas vide
            for row in descendants:
                self._sync_path(row["path"], confirmed=True)
            self._archive_and_trash(rel)
            tomb = self.state.tombstone(rel)
            if not tomb:
                self.state.add_tombstone(rel, clock.now_ns(), self.config.node_id)
                tomb = self.state.tombstone(rel)
            for peer_id in self.config.peers:
                try:
                    result = self.transport.delete(peer_id, rel, tomb["mtime_ns"] if tomb else clock.now_ns(),
                                                   **self._tomb_kwargs(tomb))
                    self.retries.pop((peer_id, rel), None)
                    if result.get("deleted") or (not result.get("held") and not result.get("newer") and not result.get("not_empty")):
                        self.state.ack_tombstone(rel, peer_id)
                    if result.get("newer"):
                        self._pull(peer_id, rel)
                        self.pending[rel] = time.monotonic()
                        self.log("warning", "delete_conflict", rel, peer_id, "modification retained")
                        return
                except Exception as exc: self._peer_error(peer_id, rel, exc)
            self.log("info", "delete", rel, result="tombstone")
            history.clear_local_delete(self.config.root, rel)
            return
        history.clear_local_delete(self.config.root, rel)  # le fichier existe (recréé ou jamais supprimé)
        if source.is_dir() and not source.is_symlink():
            self._sync_dir(rel)
            return
        if not source.exists() and not source.is_symlink(): return
        mode = source.lstat().st_mode
        if not (statmod.S_ISREG(mode) or statmod.S_ISLNK(mode)):
            self.log("warning", "special_file_ignored", rel, result="ignored")
            return
        previous = self.state.file(rel)
        current_digest = self.state.fingerprint(source, rel, force=force_hash)
        if previous and previous["sha256"] != current_digest:
            self.confirmed_peers.pop(rel, None)
        if previous is None or previous["sha256"] != current_digest:
            # Modification locale : ce nœud incrémente SON compteur (aucune horloge n'intervient).
            st0 = source.lstat()
            if previous:
                base_vv = versions.parse(previous["vv"])
            else:
                # Fichier recréé après une suppression : il a « vu » cette suppression, sinon elle l'emporterait (C7).
                tomb0 = self.state.tombstone(rel)
                base_vv = versions.parse(tomb0["vv"]) if tomb0 is not None else {}
            if previous and previous["kind"] == "file":
                # Le dernier état synchronisé (`versions/`) est exactement le contenu qui vient d'être modifié : on le garde.
                snap = self.config.root / ".dfr" / "versions" / rel
                if snap.is_file() and not snap.is_symlink() and self.state.digest(snap) == previous["sha256"]:
                    self._keep_previous(rel, snap)
            self.state.record_file(rel, st0.st_size, st0.st_mtime_ns, current_digest, synced=False, inode=st0.st_ino,
                                   vv=versions.bump(base_vv, self.config.node_id))
        for peer_id in self.config.peers:
            try:
                stat = source.lstat(); digest = current_digest
                old = self.state.file(rel)
                local_changed = old is None or old["synced_sha256"] != digest
                if self._matches_peer_inventory(peer_id, rel, digest, stat, old):
                    # Réconciliation : l'inventaire que ce pair vient d'envoyer décrit exactement ce fichier (même contenu,
                    # mode et vecteur). L'interroger une 2e fois n'apprendrait rien : on économise un aller-retour par fichier.
                    self.retries.pop((peer_id, rel), None)
                    self._close_reviews(peer_id, rel)
                    self._confirm_peer(rel, peer_id, digest)
                    continue
                remote = self.transport.stat(peer_id, rel)
                self.retries.pop((peer_id, rel), None)
                remote_hash = remote.get("sha256") if remote.get("exists") else None
                remote_mtime = int(remote.get("mtime_ns", 0))
                remote_tomb = remote.get("tombstone")
                local_vv = self.state.file_vv(rel)
                remote_vv = versions.parse(remote.get("vv"))
                tomb_vv = versions.parse(remote_tomb.get("vv")) if remote_tomb else {}
                if remote_tomb and tomb_vv and local_vv:
                    tomb_wins = versions.covers(tomb_vv, local_vv)
                else:
                    tomb_wins = bool(remote_tomb) and int(remote_tomb["mtime_ns"]) >= stat.st_mtime_ns
                if remote.get("dirty"):
                    continue  # le pair n'a pas encore enregistré sa propre modification : on réessaiera (réconciliation)
                if remote.get("pending_delete"):
                    continue  # le pair a une suppression de ce fichier en attente de confirmation : on n'y touche pas
                if remote_tomb and tomb_wins:
                    if not self._remote_deletion_allowed(peer_id, rel, remote_tomb):
                        continue
                    saved = self._copy_conflict(source, rel, self.config.node_id)
                    self._record_conflict(rel, remote_tomb["node"], self.config.node_id,
                                          int(remote_tomb["mtime_ns"]), stat.st_mtime_ns,
                                          saved.relative_to(self.config.root).as_posix())
                    trash = self.config.trash_dir / f"{time.time_ns()}-{rel}"
                    trash.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(source), str(trash))
                    self.state.add_tombstone(rel, int(remote_tomb["mtime_ns"]), remote_tomb["node"], vv=tomb_vv or None)
                    for batch in self.queued_pushes.values(): batch.pop(rel, None)
                    for other_peer in self.config.peers:
                        if other_peer == peer_id: continue
                        try: self.transport.delete(other_peer, rel, int(remote_tomb["mtime_ns"]), remote_tomb["node"],
                                                   **({"vv": tomb_vv} if tomb_vv else {}))
                        except Exception as exc: self._peer_error(other_peer, rel, exc)
                    self.log("info", "delete", rel, peer_id, "remote tombstone won")
                    return
                local_mode = statmod.S_IMODE(stat.st_mode)
                if remote_hash == digest:
                    self._close_reviews(peer_id, rel)
                    if remote_vv and local_vv and remote_vv != local_vv:
                        merged = versions.merge(local_vv, remote_vv)  # même contenu : on s'accorde sur l'histoire commune
                        if merged != local_vv: self.state.set_vv(rel, merged)
                        if merged != remote_vv:
                            self.transport.call(peer_id, ["record", rel, digest, str(remote_mtime),
                                                         str(remote.get("size", stat.st_size)), versions.dump(merged)])
                if not remote_hash and not remote_tomb and self._withhold_unknown(peer_id, rel, source):
                    continue
                if remote_hash == digest and int(remote.get("mode", local_mode)) == local_mode:
                    self._confirm_peer(rel, peer_id, digest)
                    continue
                if remote_hash and remote_hash != digest and remote_vv and local_vv:
                    order = versions.compare(local_vv, remote_vv)
                    if order == "b":  # le pair a vu notre version et l'a modifiée : on reprend la sienne
                        self._pull(peer_id, rel, remote_hash, vv=remote_vv)
                        self._confirm_peer(rel, peer_id, self.state.file(rel)["sha256"])
                        continue
                    if order in ("concurrent", "equal"):
                        resolved = versions.bump(versions.merge(local_vv, remote_vv), self.config.node_id)
                        local_wins = versions.concurrent_winner(stat.st_mtime_ns, self.config.node_id,
                                                                remote_mtime, peer_id) == "a"
                        if local_wins:
                            saved = self.transport.call(peer_id, ["save-conflict", rel, self.config.node_id])
                            self._record_conflict(rel, self.config.node_id, peer_id, stat.st_mtime_ns, remote_mtime,
                                                  f"remote:{peer_id}:{saved['saved']}")
                            self.state.set_vv(rel, resolved)
                        else:
                            saved = self._copy_conflict(source, rel, self.config.node_id)
                            self._record_conflict(rel, peer_id, self.config.node_id, remote_mtime, stat.st_mtime_ns,
                                                  saved.relative_to(self.config.root).as_posix())
                            self._pull(peer_id, rel, remote_hash, vv=resolved)
                            continue
                elif remote_hash and old and remote_hash != old["synced_sha256"] and not local_changed and not self.initial_reconcile:
                    self._pull(peer_id, rel, remote_hash)
                    self._confirm_peer(rel, peer_id, self.state.file(rel)["sha256"])
                    continue
                if not (remote_vv and local_vv) and remote_hash and remote_hash != digest and (
                        old is None or remote_hash != old["synced_sha256"]):
                    local_wins = stat.st_mtime_ns > remote_mtime or (stat.st_mtime_ns == remote_mtime and self.config.node_id < peer_id)
                    if local_wins:
                        saved = self.transport.call(peer_id, ["save-conflict", rel, self.config.node_id])
                        self._record_conflict(rel, self.config.node_id, peer_id, stat.st_mtime_ns, remote_mtime,
                                              f"remote:{peer_id}:{saved['saved']}")
                    else:
                        saved = self._copy_conflict(source, rel, self.config.node_id)
                        self._record_conflict(rel, peer_id, self.config.node_id, remote_mtime, stat.st_mtime_ns,
                                              saved.relative_to(self.config.root).as_posix())
                        self._pull(peer_id, rel, remote_hash)
                        continue
                self._snapshot(source, rel)
                self.queued_pushes.setdefault(peer_id, {})[rel] = (digest, stat.st_mtime_ns, stat.st_size,
                                                                   statmod.S_IMODE(stat.st_mode))
            except Exception as exc: self._peer_error(peer_id, rel, exc)
        stat = source.lstat(); digest = self.state.fingerprint(source, rel, force=force_hash)
        for batch in self.queued_pushes.values():
            if rel in batch: batch[rel] = (digest, stat.st_mtime_ns, stat.st_size, statmod.S_IMODE(stat.st_mode))
        row = self.state.file(rel)
        unchanged = (row is not None and row["sha256"] == digest and row["size"] == stat.st_size
                     and row["mtime_ns"] == stat.st_mtime_ns and row["inode"] == stat.st_ino and row["kind"] == "file")
        if not unchanged or self.state.tombstone(rel) is not None:  # réécrire une ligne identique coûte un commit par fichier
            self.state.record_file(rel, stat.st_size, stat.st_mtime_ns, digest, synced=False, inode=stat.st_ino)
        for peer_id in tuple(self.confirmed_peers.get(rel, ())): self._confirm_peer(rel, peer_id, digest)
        if not self.config.peers:
            self.state.db.execute("UPDATE files SET synced_sha256=? WHERE path=?", (digest, rel)); self.state.db.commit()
        self.last_sync = time.time()

    # ---- Garde-fous (C1) -------------------------------------------------
    def _expand_deletions(self, rels):
        out = {}
        for rel in rels:
            out[rel] = True
            for row in self.state.db.execute("SELECT path FROM files WHERE substr(path,1,?)=?", (len(rel) + 1, rel + "/")):
                out[row["path"]] = True
        return list(out)

    def _gate_local_deletions(self, rels) -> bool:
        """True si ces suppressions locales peuvent être propagées ; sinon mises en attente de confirmation."""
        paths = [p for p in self._expand_deletions(rels) if self.state.file(p) is not None]
        if not paths:
            return True
        total = self.state.db.execute("SELECT count(*) FROM files").fetchone()[0]
        if safety.gate_deletions(self.state, self.config, "local", [{"path": p} for p in paths], total):
            return True
        self.log("warning", "safety_pending", paths[0], result="held",
                 detail=f"{len(paths)} suppression(s) locale(s) en attente de confirmation")
        return False

    def _gate_remote_deletions(self, peer_id, tombstones) -> set:
        """Retourne l'ensemble des chemins de `tombstones` dont l'application est suspendue."""
        items, owners = [], {}
        for tomb in tombstones:
            rel = str(tomb["path"])
            path = self.safe_path(rel)
            if not (path.exists() or path.is_symlink()):
                continue
            if not (path.is_dir() and not path.is_symlink()) and path.lstat().st_mtime_ns > int(tomb["mtime_ns"]):
                continue  # la modification locale l'emporte : rien ne sera supprimé
            for sub in self._expand_deletions([rel]):
                items.append({"path": sub, "mtime_ns": int(tomb["mtime_ns"]), "node": str(tomb["node"]),
                              "vv": tomb.get("vv") if sub == rel else None})
                owners[sub] = rel
        if not items:
            return set()
        total = self.state.db.execute("SELECT count(*) FROM files").fetchone()[0]
        if safety.gate_deletions(self.state, self.config, f"peer:{peer_id}", items, total):
            return set()
        self.log("warning", "safety_pending", items[0]["path"], peer_id, "held",
                 detail=f"{len(items)} suppression(s) demandée(s) par {peer_id} en attente de confirmation")
        return set(owners.values())

    def _confirm_kwargs(self):
        return {"confirmed": True} if self.user_confirmed else {}

    def _is_held(self, rel) -> bool:
        return any(rel == held or rel.startswith(held + "/") for held in self.held_paths)

    def _remote_deletion_allowed(self, peer_id, rel, tombstone) -> bool:
        """Un tombstone distant va supprimer `rel` ici : à vérifier auprès du garde-fou (lot ou unitaire)."""
        if self.batch_gate_done:
            return not self._is_held(rel)
        return not self._gate_remote_deletions(peer_id, [{"path": rel, **tombstone}])

    def safety_snapshot(self):
        batches = safety.pending_batches(self.state)
        trash = self.config.trash_dir
        trash_count = sum(len(files) for _, _, files in os.walk(trash)) if trash and trash.exists() else 0
        reviews = [dict(r) for r in self.state.db.execute(
            "SELECT id,ts,path,loser AS peer,saved_path FROM conflicts WHERE kind='review' AND status='open' ORDER BY id")]
        return {"root": self.root_status.as_dict(), "paused": self.paused, "pending": batches,
                "reviews": reviews, "trash_count": trash_count,
                "thresholds": {"max_delete_count": self.config.max_delete_count,
                               "max_delete_percent": self.config.max_delete_percent,
                               "peer_stale_days": self.config.peer_stale_days}}

    def resolve_deletions(self, args, confirm: bool):
        ids = [int(args["id"])] if args.get("id") else [b["id"] for b in safety.pending_batches(self.state)]
        done = []
        for batch_id in ids:
            batch = safety.resolve_batch(self.state, batch_id, "confirmed" if confirm else "cancelled")
            if not batch:
                continue
            if confirm:
                result = self._apply_confirmed(batch)
            else:
                result = self._restore_cancelled(batch)
            self.log("warning", "safety_confirm" if confirm else "safety_cancel", result=str(result),
                     detail=f"lot {batch_id} : {result}")
            done.append({"id": batch_id, **result})
        self.reconcile_requested = True
        return {"resolved": done}

    def _apply_confirmed(self, batch):
        applied = 0
        items = sorted(batch["items"], key=lambda item: item["path"].count("/"), reverse=True)
        self.user_confirmed = True
        try:
            applied = self._apply_items(batch, items)
        finally:
            self.user_confirmed = False
        return {"applied": applied}

    def _apply_items(self, batch, items):
        applied = 0
        for item in items:
            try:
                if batch["origin"] == "local":
                    self._sync_path(item["path"], confirmed=True)
                else:
                    peer = batch["origin"].split(":", 1)[1]
                    self._apply_remote_tombstone(peer, item["path"], item, confirmed=True)
                applied += 1
            except Exception as exc:
                self.log("error", "safety_apply_error", item["path"], detail=str(exc))
        return applied

    def _restore_cancelled(self, batch):
        restored = missing = 0
        origin = batch["origin"]
        for item in sorted(batch["items"], key=lambda item: item["path"].count("/")):
            rel = item["path"]
            try:
                target = self.safe_path(rel)
                if origin == "local":
                    if target.exists() or target.is_symlink():
                        restored += 1
                        continue
                    row = self.state.file(rel)
                    if row is not None and row["kind"] == "dir":
                        target.mkdir(parents=True, exist_ok=True); restored += 1; continue
                    backup = self.config.root / ".dfr" / "versions" / rel
                    if backup.exists() or backup.is_symlink():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        temp = self.config.root / ".dfr" / "tmp" / rel
                        temp.parent.mkdir(parents=True, exist_ok=True)
                        if temp.exists() or temp.is_symlink(): temp.unlink()
                        if backup.is_symlink(): temp.symlink_to(backup.readlink())
                        else: shutil.copy2(backup, temp)
                        temp.replace(target); restored += 1; continue
                    if self._restore_from_peers(rel): restored += 1
                    else: missing += 1
                else:
                    peer = origin.split(":", 1)[1]
                    row = self.state.file(rel)
                    if row is not None and row["kind"] == "dir":
                        self.transport.mkdir(peer, rel)
                    elif target.exists() or target.is_symlink():
                        os.utime(target, None, follow_symlinks=False)
                        # « Annuler » = nouvelle modification de notre part : elle l'emporte sur la suppression du pair.
                        self.state.set_vv(rel, versions.bump(self.state.file_vv(rel), self.config.node_id))
                        self.pending[rel] = time.monotonic()
                    restored += 1
            except Exception as exc:
                missing += 1
                self.log("error", "safety_restore_error", rel, detail=str(exc))
        return {"restored": restored, "unrecoverable": missing}

    def _restore_from_peers(self, rel) -> bool:
        for peer_id in self.config.peers:
            try:
                remote = self.transport.stat(peer_id, rel)
                if remote.get("exists") and remote.get("sha256"):
                    self._pull(peer_id, rel, remote["sha256"])
                    return True
            except Exception:  # noqa: BLE001 - on essaie le pair suivant
                continue
        return False

    def _peer_in_review(self, peer_id) -> bool:
        row = self.state.db.execute("SELECT in_review FROM peers WHERE id=?", (peer_id,)).fetchone()
        return bool(row and row["in_review"])

    def _review_open(self, peer_id, rel) -> bool:
        return self.state.db.execute(
            "SELECT 1 FROM conflicts WHERE kind='review' AND status='open' AND path=? AND loser=?", (rel, peer_id)).fetchone() is not None

    def _review_file(self, peer_id, rel, metadata):
        """Fichier inconnu d'un pair resté absent trop longtemps : jamais propagé automatiquement."""
        if self._review_open(peer_id, rel):
            return
        temp = self._fetch(peer_id, rel, metadata.get("sha256"))
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(clock.now())) + f"-{peer_id}-a-revoir"
        destination = self.config.conflicts_dir / stamp / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(temp), str(destination))
        saved = destination.relative_to(self.config.root).as_posix()
        self.state.db.execute(
            "INSERT INTO conflicts(ts,path,winner,loser,winner_mtime,loser_mtime,saved_path,kind) VALUES(?,?,?,?,?,?,?,'review')",
            (clock.now(), rel, "", peer_id, 0, int(metadata.get("mtime_ns", 0)), saved))
        self.state.db.commit()
        self.log("warning", "review_needed", rel, peer_id, "held",
                 detail=f"fichier de {peer_id} (absent depuis longtemps) placé « à revoir »")

    def _withhold_unknown(self, peer_id, rel, source) -> bool:
        """Fichier local inconnu du pair alors que ce pair est « à revoir » : on ne le pousse pas (pas de résurrection)."""
        released = self.state.db.execute(
            "SELECT 1 FROM conflicts WHERE kind='review' AND status='restored' AND path=? AND loser=?", (rel, peer_id)).fetchone()
        if released:
            return False
        if not (self._peer_in_review(peer_id) or self._review_open(peer_id, rel)):
            return False
        if not self._review_open(peer_id, rel):
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(clock.now())) + f"-{peer_id}-a-revoir"
            destination = self.config.conflicts_dir / stamp / rel
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination, follow_symlinks=False)
            self.state.db.execute(
                "INSERT INTO conflicts(ts,path,winner,loser,winner_mtime,loser_mtime,saved_path,kind) VALUES(?,?,?,?,?,?,?,'review')",
                (clock.now(), rel, self.config.node_id, peer_id, int(source.lstat().st_mtime_ns), 0,
                 destination.relative_to(self.config.root).as_posix()))
            self.state.db.commit()
            self.log("warning", "review_needed", rel, peer_id, "held",
                     detail=f"fichier local inconnu de {peer_id} (absent depuis longtemps) : non envoyé, à revoir")
        return True

    def _close_reviews(self, peer_id, rel):
        if not self.state.db.execute("SELECT 1 FROM conflicts WHERE kind='review' AND status='open' AND path=? AND loser=? LIMIT 1",
                                     (rel, peer_id)).fetchone():
            return  # rien à clore : évite un commit par fichier et par pair
        self.state.db.execute("UPDATE conflicts SET status='restored' WHERE kind='review' AND status='open' AND path=? AND loser=?",
                              (rel, peer_id))
        self.state.db.commit()

    def dismiss_review(self, review_id: int):
        row = self.state.db.execute("SELECT * FROM conflicts WHERE id=? AND kind='review' AND status='open'", (review_id,)).fetchone()
        if not row:
            raise ValueError("élément à revoir introuvable")
        rel = row["path"]
        self.state.db.execute("UPDATE conflicts SET status='dismissed' WHERE id=?", (review_id,))
        self.state.db.commit()
        local = self.config.root / rel
        if row["winner"] == self.config.node_id and (local.exists() or local.is_symlink()):
            trash = self.config.trash_dir / f"{time.time_ns()}-{rel}"
            trash.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(local), str(trash))
        self.state.add_tombstone(rel, clock.now_ns(), self.config.node_id)
        try:
            self.transport.delete(row["loser"], rel, clock.now_ns(), self.config.node_id, confirmed=True)
        except Exception as exc:
            self._peer_error(row["loser"], rel, exc)
        self.log("info", "review_dismissed", rel, row["loser"], "ok")
        return {"dismissed": True}

    # ---- Répertoires (C1) ------------------------------------------------
    def _sync_dir(self, rel: str, peer_state=None):
        """Réplique un répertoire (y compris vide). `peer_state` : {pair: "has"|"tomb"|"none"} issu de la réconciliation."""
        source = self.config.root / rel
        st = source.lstat()
        row = self.state.file(rel)
        if peer_state is None and row is not None and row["kind"] == "dir" and row["synced_sha256"]:
            return  # déjà répliqué (anti-écho des événements inotify causés par DFR lui-même)
        known = row is not None and row["kind"] == "dir"
        self.state.record_file(rel, 0, st.st_mtime_ns, "dir", synced=False, inode=st.st_ino, kind="dir")
        for peer_id in self.config.peers:
            try:
                where = (peer_state or {}).get(peer_id)
                if where is None:
                    where = "has" if self.transport.stat(peer_id, rel).get("exists") else "none"
                if where == "has":
                    self._confirm_peer(rel, peer_id, "dir")
                elif where == "tomb" and known and not any(os.scandir(source)):
                    # le pair a supprimé ce répertoire (vide) : on suit
                    self._apply_remote_tombstone(peer_id, rel, {"mtime_ns": clock.now_ns(), "node": peer_id})
                    return
                else:
                    self.transport.mkdir(peer_id, rel)
                    self.retries.pop((peer_id, rel), None)
                    self._confirm_peer(rel, peer_id, "dir")
                    self.log("info", "mkdir", rel, peer_id, "ok")
            except Exception as exc:
                self._peer_error(peer_id, rel, exc)

    def _pull_dir(self, peer_id, rel):
        target = self.safe_path(rel)
        target.mkdir(parents=True, exist_ok=True)
        st = target.lstat()
        self.state.record_file(rel, 0, st.st_mtime_ns, "dir", synced=False, inode=st.st_ino, kind="dir")
        self._confirm_peer(rel, peer_id, "dir")
        self.log("info", "mkdir", rel, peer_id, "received")

    def _process_due_paths(self, rels):
        """Traite un lot de chemins échus ; les suppressions sont évaluées ensemble par le garde-fou."""
        missing = []
        for rel in rels:
            try:
                source = self.safe_path(rel)
                if not source.exists() and not source.is_symlink() and self.state.file(rel) is not None:
                    missing.append(rel)
            except ValueError:
                continue
        held = set(missing) if missing and not self._gate_local_deletions(missing) else set()
        for rel in rels:
            if rel in held: continue
            try: self._sync_path(rel, force_hash=True, confirmed=rel in missing)
            except Exception as exc: self.log("error", "sync_error", rel, detail=str(exc))

    def _check_root(self):
        """Surveille la racine (1 fois par seconde) ; journalise les transitions et relance la surveillance au retour."""
        now = time.monotonic()
        if now - self._root_checked < 1.0: return
        self._root_checked = now
        status = safety.check_root(self.config, self.state)
        if status.ok != self.root_status.ok or status.reason != self.root_status.reason:
            if status.ok:
                self.log("warning", "root_recovered", result="ok", detail="le dossier partagé est de nouveau disponible")
                self.watcher.close()
                self.watcher = Watcher(self.config.root, self.config.excludes)
                self.reconcile_requested = True
            else:
                self.log("error", "root_unavailable", result=status.reason, detail=status.message)
        self.root_status = status

    def _record_conflict(self, rel, winner, loser, win_mtime, lose_mtime, saved_path):
        self.state.db.execute("INSERT INTO conflicts(ts,path,winner,loser,winner_mtime,loser_mtime,saved_path) VALUES(?,?,?,?,?,?,?)",
            (time.time(), rel, winner, loser, win_mtime, lose_mtime, saved_path)); self.state.db.commit()
        self.log("warning", "conflict", rel, result=winner, detail=f"conflit avec {loser}; version perdante conservée")

    def _fetch(self, peer_id, rel, expected=None):
        """Télécharge `rel` depuis un pair dans `.dfr/tmp` (reprise, delta, SHA-256 vérifié avant mise en place)."""
        return self.transport.fetch(peer_id, rel, expected if expected != "dir" else None)

    def _pull(self, peer_id, rel, expected=None, vv=None):
        source = self.safe_path(rel)
        old_digest = self.state.fingerprint(source, rel) if source.exists() or source.is_symlink() else None
        temp = self._fetch(peer_id, rel, expected)
        source.parent.mkdir(parents=True, exist_ok=True)
        if old_digest and old_digest != expected:
            self._keep_previous(rel, source)  # la version qu'on remplace reste restaurable
        temp.replace(source)
        history.drop_partials(self.config.root, rel, expected)
        stat = source.lstat(); digest = self.state.fingerprint(source, rel, force=True)
        self._snapshot(source, rel)
        self.state.record_file(rel, stat.st_size, stat.st_mtime_ns, digest, synced=False, inode=stat.st_ino, vv=vv)
        previous_confirmed = self.confirmed_peers.pop(rel, set()) if old_digest != digest else set()
        for other_peer, batch in self.queued_pushes.items():
            if rel in batch: batch[rel] = (digest, stat.st_mtime_ns, stat.st_size, statmod.S_IMODE(stat.st_mode))
        for other_peer in previous_confirmed - {peer_id}:
            self.queued_pushes.setdefault(other_peer, {})[rel] = (digest, stat.st_mtime_ns, stat.st_size,
                                                                   statmod.S_IMODE(stat.st_mode))
        self._confirm_peer(rel, peer_id, digest)
        self.log("info", "sync_pull", rel, peer_id, "ok", 0, stat.st_size)

    def _peer_error(self, peer, rel, exc):
        self.state.db.execute("UPDATE peers SET online=0,last_error=? WHERE id=?", (str(exc)[:500], peer)); self.state.db.commit()
        count = self.retries.get((peer, rel), 0) + 1; self.retries[(peer, rel)] = count
        delay = min((5, 15, 60, 300)[min(count-1, 3)], 300)
        self.pending[rel] = time.monotonic() + delay
        self.log("error", "sync_error", rel, peer, "retry", detail=str(exc))

    def flush_transfers(self):
        batches, self.queued_pushes = self.queued_pushes, {}
        for peer_id, items in batches.items():
            try:
                self.transport.push_batch(peer_id, items)
                for rel, (digest, _mtime, _size, _mode) in items.items():
                    self.retries.pop((peer_id, rel), None)
                    self._confirm_peer(rel, peer_id, digest)
            except Exception as exc:
                for rel in items: self._peer_error(peer_id, rel, exc)

    def _confirm_peer(self, rel: str, peer_id: str, digest: str):
        confirmed = self.confirmed_peers.setdefault(rel, set())
        confirmed.add(peer_id)
        if set(self.config.peers).issubset(confirmed):
            row = self.state.file(rel)
            if row is not None:
                if row["synced_sha256"] != digest:  # inutile (et coûteux : un commit) si c'est déjà noté
                    self.state.db.execute("UPDATE files SET synced_sha256=? WHERE path=?", (digest, rel))
                    self.state.db.commit()
                self.confirmed_peers.pop(rel, None)

    def _handle(self, kind, rel, cookie):
        if kind == "overflow": self.log("error", "inotify_overflow", result="reconcile"); self.reconcile(); return
        if kind == "move_from":
            if self._consume_remote_delete(rel): return
            self.move_from[cookie] = (rel, time.monotonic()); return
        if kind == "move_to":
            previous = self.move_from.pop(cookie, None)
            if previous:
                old = previous[0]
                if self._consume_remote_rename(old, rel):
                    self.log("debug", "rename_applied", rel, result="remote")
                    return
                self._rename_state(old, rel)
                for peer in self.config.peers:
                    try:
                        self.transport.rename(peer, old, rel)
                        self.retries.pop((peer, rel), None)
                        row = self.state.file(rel)
                        if row: self._confirm_peer(rel, peer, row["sha256"])
                    except Exception as exc: self._peer_error(peer, rel, exc)
                self.pending[rel] = time.monotonic() + self.config.debounce_ms / 1000
                self.log("info", "rename", rel, result=old)
                return
        if kind == "delete":
            if self._consume_remote_delete(rel): return
            if self.state.db.execute("SELECT 1 FROM tombstones WHERE path=?", (rel,)).fetchone() and not self.state.file(rel):
                return
            history.mark_local_delete(self.config.root, rel)  # le serveur refuse qu'on nous repousse ce fichier d'ici là
            self.pending[rel] = time.monotonic() + self.config.debounce_ms / 1000
            return
        if kind in ("write", "attrib", "move_to", "symlink", "create_dir"):
            self.pending[rel] = time.monotonic() + self.config.debounce_ms / 1000

    def _consume_remote_rename(self, old: str, new: str) -> bool:
        marker_dir = self.config.root / ".dfr" / "applying"
        if not marker_dir.exists(): return False
        for marker in marker_dir.glob("rename-*"):
            try:
                data = json.loads(marker.read_text(encoding="utf-8"))
                if data.get("expires", 0) < time.time():
                    marker.unlink(); continue
                if data.get("old") == old and data.get("new") == new:
                    marker.unlink()
                    return True
            except (OSError, ValueError):
                continue
        return False

    def _consume_remote_delete(self, rel: str) -> bool:
        marker_dir = self.config.root / ".dfr" / "applying"
        if not marker_dir.exists(): return False
        for marker in marker_dir.glob("delete-*"):
            try:
                data = json.loads(marker.read_text(encoding="utf-8"))
                if data.get("expires", 0) < time.time():
                    marker.unlink(); continue
                if data.get("path") == rel:
                    marker.unlink(); return True
            except (OSError, ValueError):
                continue
        return False

    def _rename_state(self, old: str, new: str):
        for table in ("files", "tombstones"):
            self.state.db.execute(
                f"UPDATE {table} SET path=? || substr(path, ?) WHERE path=? OR substr(path,1,?)=?",
                (new, len(old) + 1, old, len(old) + 1, old + "/"),
            )
        self.state.db.commit()
        source = self.config.root / ".dfr" / "versions" / old
        destination = self.config.root / ".dfr" / "versions" / new
        if source.exists() or source.is_symlink():
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists() or destination.is_symlink():
                if destination.is_dir() and not destination.is_symlink(): shutil.rmtree(destination)
                else: destination.unlink()
            source.rename(destination)
            return

    def _apply_remote_tombstone(self, peer_id: str, rel: str, tombstone: dict, confirmed: bool = False):
        path = self.safe_path(rel)
        mtime_ns = int(tombstone["mtime_ns"])
        node = str(tombstone["node"])
        t_vv = versions.parse(tombstone.get("vv"))
        current = self.state.db.execute(
            "SELECT mtime_ns,node FROM tombstones WHERE path=?", (rel,)
        ).fetchone()
        current_wins = bool(current and (
            int(current["mtime_ns"]) > mtime_ns
            or (int(current["mtime_ns"]) == mtime_ns and current["node"] <= node)
        ))
        if current_wins:
            mtime_ns = int(current["mtime_ns"])
            node = current["node"]

        if path.exists() or path.is_symlink():
            st = path.lstat()
            if statmod.S_ISDIR(st.st_mode) and not path.is_symlink():
                # Un répertoire n'est supprimé que s'il est vide (ses fichiers ont leurs propres tombstones).
                if any(os.scandir(path)):
                    return
                path.rmdir()
            elif ((not versions.covers(t_vv, self.state.file_vv(rel))) if (t_vv and self.state.file_vv(rel))
                  else st.st_mtime_ns > mtime_ns):
                self.pending[rel] = time.monotonic()  # modification plus récente que la suppression : elle est conservée
                return
            else:
                trash = self.config.trash_dir / f"{time.time_ns()}-{rel}"
                trash.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(trash))

        if current_wins:
            self.state.db.execute("DELETE FROM files WHERE path=?", (rel,))
            self.state.db.commit()
        else:
            self.state.add_tombstone(rel, mtime_ns, node, vv=t_vv or None)

        for batch in self.queued_pushes.values():
            batch.pop(rel, None)
        self.confirmed_peers.pop(rel, None)
        for other_peer in self.config.peers:
            if other_peer == peer_id:
                continue
            try:
                result = self.transport.delete(other_peer, rel, mtime_ns, node, **self._confirm_kwargs(),
                                               **({"vv": t_vv} if t_vv else {}))
                if result.get("newer"):
                    self.pending[rel] = time.monotonic()
                elif not result.get("held") and not result.get("not_empty"):
                    self.state.ack_tombstone(rel, other_peer)
            except Exception as exc:
                self._peer_error(other_peer, rel, exc)
        self.state.ack_tombstone(rel, peer_id)
        self.log("info", "apply_delete", rel, peer_id, "ok", detail=f"tombstone de {node}")

    def reconcile(self):
        if self.paused or not self.root_status.ok: return
        remote_indexes = {}
        remote_tombstones = {}
        fast_peers, full_reasons = [], {}
        # Passage « rapide » (C7+) : un pair dont l'empreinte d'arbre est identique à la nôtre n'a rien de différent à nous
        # apprendre ; on évite de lui demander (et de lui faire calculer) tout l'inventaire. Un passage complet est refait
        # périodiquement par sécurité, et dès que l'empreinte diffère ou que le pair ne connaît pas l'opération.
        self._reconcile_passes = getattr(self, "_reconcile_passes", 0) + 1
        full_pass = (self._reconcile_passes - 1) % FULL_RECONCILE_EVERY == 0
        local_digest = None if full_pass else self.state.tree_digest()[0]
        for peer_id in self.config.peers:
            try:
                snapshot = None
                full_reasons[peer_id] = "periodic"
                if local_digest is not None:
                    try:
                        if self.transport.digest(peer_id).get("digest") == local_digest:
                            snapshot = self._inventory_from_state()
                            fast_peers.append(peer_id)
                        else:
                            full_reasons[peer_id] = "digest differs"
                    except Exception as exc:  # noqa: BLE001 - pair injoignable ou ancien : le passage complet le dira
                        snapshot = None
                        full_reasons[peer_id] = f"digest failed: {type(exc).__name__}"
                if snapshot is None:
                    snapshot = self.transport.list(peer_id)
                self.retries.pop((peer_id, ""), None)
                previous = self.state.db.execute("SELECT last_success FROM peers WHERE id=?", (peer_id,)).fetchone()
                if safety.peer_is_stale(self.config, previous["last_success"] if previous else None):
                    # Retour d'un pair absent depuis trop longtemps : ses fichiers inconnus iront « à revoir ».
                    self.state.db.execute("UPDATE peers SET in_review=1 WHERE id=?", (peer_id,))
                    self.log("warning", "peer_returned_stale", "", peer_id, "review",
                             detail=f"{peer_id} revient après plus de {self.config.peer_stale_days} jours")
                remote_indexes[peer_id] = {entry["path"]: entry for entry in snapshot.get("files", [])}
                remote_tombstones[peer_id] = snapshot.get("tombstones", [])
                self.state.db.execute("UPDATE peers SET online=1,last_error='',last_success=? WHERE id=?", (clock.now(), peer_id))
                self.state.db.commit()
            except Exception as exc:
                self._peer_error(peer_id, "", exc)
        tomb_paths = {peer_id: {str(t["path"]) for t in tombs} for peer_id, tombs in remote_tombstones.items()}
        # Suppressions demandées par les pairs : évaluées en un seul lot AVANT toute application.
        held_by_peer = {}
        for peer_id, tombstones in remote_tombstones.items():
            try: held_by_peer[peer_id] = self._gate_remote_deletions(peer_id, tombstones)
            except Exception as exc:
                held_by_peer[peer_id] = {str(t["path"]) for t in tombstones}
                self._peer_error(peer_id, "", exc)
        self.held_paths = frozenset().union(*held_by_peer.values()) if held_by_peer else frozenset()
        self.batch_gate_done = True
        self._remote_hint = remote_indexes
        started, cpu0 = time.monotonic(), time.process_time()
        try:
            self._reconcile_apply(remote_indexes, remote_tombstones, tomb_paths, held_by_peer)
        finally:
            self.held_paths, self.batch_gate_done = frozenset(), False
            self._remote_hint = {}
            self.log("info", "reconcile_pass", detail=f"pass {self._reconcile_passes}, {time.monotonic() - started:.1f} s, "
                     f"{time.process_time() - cpu0:.1f} s CPU, fast with: {','.join(sorted(fast_peers)) or '-'}; "
                     f"full list: {', '.join(f'{p} ({r})' for p, r in sorted(full_reasons.items()) if p not in fast_peers) or '-'}")

    def _reconcile_apply(self, remote_indexes, remote_tombstones, tomb_paths, held_by_peer):
        local_paths = set()
        rows = {r["path"]: r for r in self.state.db.execute(
            "SELECT path,size,mtime_ns,inode,kind,sha256,synced_sha256,vv FROM files")}
        quiet = {r[0] for r in self.state.db.execute("SELECT path FROM tombstones")}
        quiet.update(r[0] for r in self.state.db.execute("SELECT path FROM conflicts WHERE kind='review' AND status='open'"))
        for base, dirs, files in os.walk(self.config.root, followlinks=False):
            link_dirs = [d for d in dirs if (Path(base) / d).is_symlink()]
            dirs[:] = [d for d in dirs if d != ".dfr" and d not in link_dirs]
            files.extend(link_dirs)
            for name in dirs:
                path = Path(base) / name
                try:
                    if any(fnmatch.fnmatch(name, pattern) for pattern in self.config.excludes): continue
                    rel = path.relative_to(self.config.root).as_posix()
                    local_paths.add(rel)
                    peer_state = {pid: ("has" if rel in index else "tomb" if rel in tomb_paths.get(pid, ()) else "none")
                                  for pid, index in remote_indexes.items()}
                    self._sync_dir(rel, peer_state)
                except Exception as exc: self.log("error", "reconcile_error", str(path), detail=str(exc))
            for name in files:
                path = Path(base) / name
                try:
                    rel = path.relative_to(self.config.root).as_posix()
                    if any(fnmatch.fnmatch(path.name, pattern) for pattern in self.config.excludes): continue
                    local_paths.add(rel)
                    if self._unchanged_everywhere(rel, path, rows.get(rel), quiet): continue
                    self._sync_path(rel)
                except Exception as exc: self.log("error", "reconcile_error", str(path), detail=str(exc))
        # Fichiers connus mais disparus du disque : suppression locale, soumise au garde-fou.
        missing = []
        for row in self.state.db.execute("SELECT path FROM files").fetchall():
            rel = row["path"]
            if rel not in local_paths:
                existing = self.config.root / rel
                if existing.exists() or existing.is_symlink(): continue
                missing.append(rel)
        missing.sort(key=lambda r: r.count("/"), reverse=True)
        if missing and self._gate_local_deletions(missing):
            for rel in missing:
                try: self._sync_path(rel, confirmed=True)
                except Exception as exc: self.log("error", "reconcile_delete_error", rel, detail=str(exc))
        awaiting = {item["path"] for batch in safety.pending_batches(self.state) if batch["origin"] == "local"
                    for item in batch["items"]}
        for peer_id, index in remote_indexes.items():
            review = self._peer_in_review(peer_id)
            for rel, metadata in sorted(index.items()):
                if rel in local_paths: continue
                if rel in awaiting: continue  # suppression locale en attente : on ne retélécharge pas en douce
                if metadata.get("dirty"): continue  # le pair n'a pas encore enregistré ce fichier : prochaine passe (C7)
                try:
                    self.safe_path(rel)
                    tomb = self.state.tombstone(rel)
                    is_dir = metadata.get("type") == "dir"
                    t_vv = versions.parse(tomb["vv"]) if tomb else {}
                    m_vv = versions.parse(metadata.get("vv"))
                    tomb_wins = bool(tomb) and (is_dir or (versions.covers(t_vv, m_vv) if t_vv and m_vv
                                                           else int(tomb["mtime_ns"]) >= int(metadata.get("mtime_ns", 0))))
                    if tomb_wins:
                        self.transport.delete(peer_id, rel, int(tomb["mtime_ns"]), tomb["node"], **self._tomb_kwargs(tomb))
                    elif is_dir:
                        if not review: self._pull_dir(peer_id, rel); local_paths.add(rel)
                    elif review or self._review_open(peer_id, rel):
                        self._review_file(peer_id, rel, metadata)
                    else:
                        self._pull(peer_id, rel, metadata.get("sha256"), vv=m_vv or None)
                        local_paths.add(rel)
                        self._sync_path(rel)
                        self.log("info", "bootstrap_receive", rel, peer_id, "ok")
                except Exception as exc:
                    self._peer_error(peer_id, rel, exc)
            if review:
                self.state.db.execute("UPDATE peers SET in_review=0 WHERE id=?", (peer_id,)); self.state.db.commit()
        for peer_id, tombstones in remote_tombstones.items():
            held = held_by_peer.get(peer_id, set())
            for tombstone in sorted(tombstones, key=lambda t: str(t["path"]).count("/"), reverse=True):
                try:
                    rel = str(tombstone["path"])
                    self.safe_path(rel)
                    if rel in held: continue
                    if self.state.db.execute("SELECT 1 FROM tombstones WHERE path=?", (rel,)).fetchone():
                        self.state.ack_tombstone(rel, peer_id)
                    self._apply_remote_tombstone(peer_id, rel, tombstone)
                except Exception as exc:
                    self._peer_error(peer_id, str(tombstone.get("path", "")), exc)
        self._cleanup_retained_data()
        self.flush_transfers()
        self.initial_reconcile = False
        self.log("info", "reconcile", result="completed")

    def _cleanup_retained_data(self):
        now = clock.now()
        cutoff = now - self.config.trash_retention_days * 86400
        log_cutoff = now - self.config.log_retention_days * 86400
        # Un tombstone n'est purgé que si la rétention est écoulée ET si tous les pairs actifs l'ont acquitté.
        for rel in safety.tombstones_to_purge(self.state, self.config, self.config.trash_retention_days):
            self.state.db.execute("DELETE FROM tombstones WHERE path=?", (rel,))
            self.state.db.execute("DELETE FROM tombstone_acks WHERE path=?", (rel,))
        self.state.db.execute("DELETE FROM operations WHERE ts<?", (log_cutoff,))
        self.state.db.commit()
        history = self.config.root / ".dfr" / "history"
        for base, _dirs, files in os.walk(history, topdown=False):
            for name in files:
                item = Path(base) / name
                try:
                    if item.lstat().st_mtime < cutoff: item.unlink()
                except FileNotFoundError: pass
            if Path(base) != history:
                try: Path(base).rmdir()
                except OSError: pass
        if self.config.trash_dir.exists():
            for base, dirs, files in os.walk(self.config.trash_dir, topdown=False):
                for name in files:
                    item = Path(base) / name
                    try:
                        if item.lstat().st_mtime < cutoff: item.unlink()
                    except FileNotFoundError: pass
                for name in dirs:
                    item = Path(base) / name
                    try: item.rmdir()
                    except OSError: pass

    def run(self):
        # Gestionnaires d'abord : un arrêt demandé dès l'apparition de la socket (systemd, tests) doit rester propre.
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "running", False))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "running", False))
        signal.signal(signal.SIGHUP, lambda *_: setattr(self, "reload_requested", True))
        self.config.socket.parent.mkdir(parents=True, exist_ok=True)
        try: self.config.socket.unlink()
        except FileNotFoundError: pass
        server = ControlServer(self.config.socket, self)
        os.chmod(self.config.socket, 0o660)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.net = NetServer(self.config, self.log)
        self.net.start()
        self.discovery = Discovery(self.config, lambda: self.pairing.active) if self.config.discovery else None
        if self.discovery:
            try: self.discovery.start()
            except RuntimeError as exc: self.log("warning", "discovery_unavailable", detail=str(exc)); self.discovery = None
        self.log("info", "startup", result="ok")
        if not self.root_status.ok:
            self.log("error", "root_unavailable", result=self.root_status.reason, detail=self.root_status.message)
        self.reconcile()
        next_reconcile = time.monotonic() + self.config.reconcile_interval_s
        while self.running:
            self._check_root()
            if self.reload_requested:
                self.reload_requested = False
                try: self.reload_config()
                except Exception as exc: self.log("error", "reload_error", detail=str(exc))
            for kind, rel, cookie in self.watcher.read():
                if self.root_status.ok: self._handle(kind, rel, cookie)
            now = time.monotonic()
            for cookie, (old_rel, moved_at) in list(self.move_from.items()):
                if now - moved_at >= 0.5:
                    self.move_from.pop(cookie, None)
                    self.pending[old_rel] = now + self.config.debounce_ms / 1000
            if not self.paused and self.root_status.ok:
                due_paths = []
                for rel, due in list(self.pending.items()):
                    if now >= due:
                        self.pending.pop(rel, None)
                        if not rel:
                            self.reconcile_requested = True
                            continue
                        due_paths.append(rel)
                self._process_due_paths(due_paths)
                self.flush_transfers()
                if now >= next_reconcile:
                    self.reconcile(); next_reconcile = now + self.config.reconcile_interval_s
            if self.reconcile_requested and not self.paused and self.root_status.ok:
                self.reconcile_requested = False
                self.reconcile(); next_reconcile = now + self.config.reconcile_interval_s
            time.sleep(0.05)
        server.shutdown(); server.server_close(); self.net.stop(); self.pairing.stop(); (self.discovery.stop() if self.discovery else None); self.transport.close(); self.watcher.close(); self.state.close()
        try: self.config.socket.unlink()
        except FileNotFoundError: pass
