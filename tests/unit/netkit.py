"""Outils de test du transport TLS : vrais serveurs TLS sur boucle locale, vraies identités, aucun mock réseau."""
from __future__ import annotations

import socket
from pathlib import Path

from dfr.config import Config
from dfr.net import certs
from dfr.net.server import NetServer
from dfr.net.trust import TrustStore
from dfr.state import State
from dfr.transport import Transport


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_config(base: Path, name: str, port: int, peers: dict[str, str], **overrides) -> Config:
    root = base / name / "data"
    root.mkdir(parents=True, exist_ok=True)
    tls = base / name / "tls"
    return Config(
        node_id=name, root=root, peers=peers, state_db=base / name / "state.db", log_file=base / name / "dfr.log",
        socket=base / name / "dfr.sock", trash_dir=root / ".dfr" / "trash", conflicts_dir=root / ".dfr" / "conflicts",
        tls_listen="127.0.0.1", tls_port=port, tls_cert=tls / "node.crt", tls_key=tls / "node.key",
        tls_peers_dir=tls / "peers", **overrides)


class NetNode:
    """Un nœud : configuration, base d'état, serveur TLS et transport client."""

    def __init__(self, base: Path, name: str, port: int, peers: dict[str, str], **overrides):
        self.name, self.port = name, port
        self.config = make_config(base, name, port, peers, **overrides)
        self.fingerprint = certs.ensure(name, self.config.tls_cert, self.config.tls_key)
        self.events: list[tuple] = []
        self.state = State(self.config.state_db)
        self.server = NetServer(self.config, self.log)
        self.transport = Transport(self.config, self.state, self.log)

    def log(self, level, event, path="", peer="", result="", duration_ms=0, size=0, detail=""):
        self.events.append((level, event, path, peer, result, detail))

    @property
    def root(self) -> Path:
        return self.config.root

    @property
    def pem(self) -> str:
        return self.config.tls_cert.read_text()

    def trust(self, other: "NetNode"):
        TrustStore(self.config.tls_peers_dir).add(other.name, other.pem)

    def start(self):
        self.server.start()
        return self

    def stop(self):
        self.transport.close()
        self.server.stop()
        self.state.close()


def pair_all(nodes: list[NetNode]):
    for a in nodes:
        for b in nodes:
            if a is not b:
                a.trust(b)


def make_pair(tmp_path, **overrides) -> tuple[NetNode, NetNode]:
    pa, pb = free_port(), free_port()
    a = NetNode(tmp_path, "node-a", pa, {"node-b": f"127.0.0.1:{pb}"}, **overrides)
    b = NetNode(tmp_path, "node-b", pb, {"node-a": f"127.0.0.1:{pa}"}, **overrides)
    pair_all([a, b])
    return a.start(), b.start()
