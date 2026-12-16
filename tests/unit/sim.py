"""Banc de simulation multi-nœuds en processus (sans SSH, sans rsync, sans Docker).

Chaque nœud a sa racine, sa base d'état et son démon réel (`DFRDaemon`). Le
transport est remplacé par `SimTransport` : les opérations distantes appellent
directement `dfr.cli.remote` sur la configuration du pair (exactement le code
exécuté via SSH en production) et les fichiers sont copiés avec `shutil`.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from dfr import safety, versions
from dfr.cli import remote
from dfr.config import Config
from dfr.daemon import DFRDaemon
from dfr.state import State


class Cluster:
    def __init__(self, tmp_path: Path, names=("node-a", "node-b"), **config_overrides):
        self.nodes: dict[str, Node] = {}
        for name in names:
            self.nodes[name] = Node(self, tmp_path, name, [n for n in names if n != name], config_overrides)
        for node in self.nodes.values():
            node.start()

    def __getitem__(self, name) -> Node:
        return self.nodes[name]

    def close(self):
        for node in self.nodes.values():
            node.daemon.state.close()


class SimTransport:
    def __init__(self, node):
        self.node = node
        self.offline: set[str] = set()
        self.bytes_sent = 0

    def _peer(self, peer_id):
        if peer_id in self.offline:
            raise RuntimeError(f"{peer_id} injoignable")
        return self.node.cluster[peer_id]

    def ssh(self, peer_id, command, timeout=30):
        return remote(self._peer(peer_id).config, command[0], command[1:])

    def stat(self, peer_id, rel): return self.ssh(peer_id, ["stat", rel])
    def list(self, peer_id): return self.ssh(peer_id, ["list"])
    def mkdir(self, peer_id, rel): return self.ssh(peer_id, ["mkdir", rel])
    def rename(self, peer_id, old, new): return self.ssh(peer_id, ["apply-rename", old, new, self.node.name])

    def delete(self, peer_id, rel, mtime_ns, origin_node=None, confirmed=False, vv=None):
        args = ["apply-delete", rel, str(mtime_ns), origin_node or self.node.name, "1" if confirmed else "0"]
        if vv: args.append(versions.dump(vv))
        return self.ssh(peer_id, args)

    def peer_status(self, peer_id):
        return self.ssh(peer_id, ["stat", "."])

    def push_batch(self, peer_id, items):
        peer = self._peer(peer_id)
        for rel, (digest, mtime_ns, size, _mode) in items.items():
            src = self.node.config.root / rel
            if not (src.exists() or src.is_symlink()):
                continue
            dst = peer.config.root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = peer.config.root / ".dfr" / "tmp" / rel
            tmp.parent.mkdir(parents=True, exist_ok=True)
            if tmp.exists() or tmp.is_symlink(): tmp.unlink()
            shutil.copy2(src, tmp, follow_symlinks=False)
            self.bytes_sent += size
            tmp.replace(dst)
            remote(peer.config, "record", [rel, digest, str(mtime_ns), str(size),
                                           versions.dump(self.node.daemon.state.file_vv(rel))])


class Node:
    def __init__(self, cluster, tmp_path, name, peers, overrides):
        self.cluster, self.name = cluster, name
        base = tmp_path / name
        root = base / "data"
        root.mkdir(parents=True)
        self.config = Config(
            node_id=name, root=root, peers={p: f"dfr@{p}" for p in peers},
            state_db=base / "state.db", log_file=base / "dfr.log", socket=base / "dfr.sock",
            trash_dir=root / ".dfr" / "trash", conflicts_dir=root / ".dfr" / "conflicts", **overrides)
        self.events: list[tuple] = []

    def start(self):
        d = object.__new__(DFRDaemon)
        d.config = self.config
        d.config_path = ""
        d.state = State(self.config.state_db)
        d.transport = SimTransport(self)
        d.queued_pushes, d.confirmed_peers, d.pending, d.retries = {}, {}, {}, {}
        d.move_from = {}
        d.initial_reconcile = False
        d.last_sync = 0
        d.paused = False
        d.running = True
        d.user_confirmed = False
        d.started = 0.0
        d.reconcile_requested = False
        d.log = lambda level, event, path="", peer="", result="", duration_ms=0, size=0, detail="": (
            self.events.append((level, event, path, peer, result)))
        for peer_id, target in self.config.peers.items():
            d.state.db.execute("INSERT OR IGNORE INTO peers(id,target) VALUES(?,?)", (peer_id, target))
        d.state.db.commit()
        d.root_status = safety.check_root(self.config, d.state)
        d._fetch = self._fetch
        self.daemon = d

    # --- accès disque -------------------------------------------------------
    @property
    def root(self) -> Path:
        return self.config.root

    def write(self, rel, content="x", mtime_ns=None):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        if mtime_ns is not None:
            os.utime(p, ns=(mtime_ns, mtime_ns))
        self.daemon.pending[rel] = 0
        return p

    def remove(self, rel):
        p = self.root / rel
        if p.is_dir() and not p.is_symlink(): shutil.rmtree(p)
        else: p.unlink()
        self.daemon.pending[rel] = 0

    def mkdir(self, rel):
        (self.root / rel).mkdir(parents=True, exist_ok=True)
        self.daemon.pending[rel] = 0

    def files(self) -> set[str]:
        out = set()
        for base, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d != ".dfr"]
            for n in names:
                out.add((Path(base) / n).relative_to(self.root).as_posix())
        return out

    def dirs(self) -> set[str]:
        out = set()
        for base, dirs, _ in os.walk(self.root):
            dirs[:] = [d for d in dirs if d != ".dfr"]
            for n in dirs:
                out.add((Path(base) / n).relative_to(self.root).as_posix())
        return out

    def read(self, rel) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    # --- moteur -------------------------------------------------------------
    def tick(self):
        """Équivalent d'un tour de la boucle principale : traite les événements échus puis envoie."""
        due = list(self.daemon.pending)
        self.daemon.pending.clear()
        self.daemon._process_due_paths(due)
        self.daemon.flush_transfers()

    def reconcile(self):
        self.daemon.reconcile()

    def _fetch(self, peer_id, rel, expected=None):
        src = self.cluster[peer_id].root / rel
        temp = self.root / ".dfr" / "tmp" / rel
        temp.parent.mkdir(parents=True, exist_ok=True)
        if temp.exists() or temp.is_symlink(): temp.unlink()
        shutil.copy2(src, temp, follow_symlinks=False)
        if expected and expected != "dir" and State.digest(temp) != expected:
            temp.unlink()
            raise RuntimeError("empreinte différente après transfert")
        return temp

    def db_dump(self):
        """Contenu complet des tables d'état, pour comparer avant/après."""
        db = self.daemon.state.db
        return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY 1,2")] for t in
                ("files", "tombstones", "peers", "conflicts", "pending_deletes", "tombstone_acks")}


def sync_all(cluster: Cluster, rounds: int = 3):
    for _ in range(rounds):
        for node in cluster.nodes.values():
            node.tick()
        for node in cluster.nodes.values():
            node.reconcile()
