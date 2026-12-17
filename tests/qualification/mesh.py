"""Banc de qualification (chantier C7) : vrais processus `dfr.service`, vrai TLS 1.3 sur boucle locale, vrai appairage par code.

Aucun conteneur : Docker n'est pas disponible dans l'environnement de travail (voir docs/qualification.md).
"""
import hashlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from dfr.cli import local_control
from dfr.config import Config
from tests.unit.netkit import free_port


def wait_for(cond, timeout=60.0, step=0.2, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = cond()
        if value:
            return value
        time.sleep(step)
    raise AssertionError(f"délai dépassé ({timeout:.0f} s) : {what}")


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


_USED: set[int] = set()


def unique_port() -> int:
    while True:
        port = free_port()
        if port not in _USED:
            _USED.add(port)
            return port


class Node:
    def __init__(self, base: Path, name: str, extra_sync="", reconcile=60):
        self.name, self.base = name, base / name
        self.base.mkdir(parents=True)
        self.ports = (unique_port(), unique_port(), unique_port())
        self.conf = self.base / "dfr.conf"
        self.conf.write_text(f"""[node]
id = {name}
root = {self.base}/data
state_db = {self.base}/state.db
[sync]
debounce_ms = 100
reconcile_interval_s = {reconcile}
{extra_sync}
[tls]
listen = 127.0.0.1
port = {self.ports[0]}
pair_port = {self.ports[1]}
cert = {self.base}/tls/node.crt
key = {self.base}/tls/node.key
peers_dir = {self.base}/tls/peers
[discovery]
enabled = false
port = {self.ports[2]}
[logging]
file = {self.base}/dfr.log
[web]
socket = {self.base}/c.sock
""")
        self.config = Config.load(self.conf)
        self.proc = None

    @property
    def root(self) -> Path:
        return self.config.root

    def start(self):
        self.proc = subprocess.Popen([sys.executable, "-m", "dfr.service", "--config", str(self.conf)],
                                     stdout=subprocess.DEVNULL, stderr=open(self.base / "stderr.log", "ab"))
        wait_for(lambda: self.config.socket.exists() and self.config.tls_cert.exists(), 30, what=f"démarrage de {self.name}")
        self.config = Config.load(self.conf)  # relit les pairs appairés
        self.root.mkdir(parents=True, exist_ok=True)

    def control(self, command, args=None):
        return local_control(Config.load(self.conf), command, args)

    def kill9(self):
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(timeout=10)
        self.config.socket.unlink(missing_ok=True)

    def stop_signal(self, sig):
        self.proc.send_signal(sig)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def rss_mib(self) -> float:
        for line in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
        return 0.0

    def private_mib(self) -> float:
        """Mémoire privée du processus (Private_Clean + Private_Dirty de smaps_rollup) : sans les bibliothèques partagées
        avec le reste du système. Mesure retenue par le propriétaire pour le seuil « < 50 Mo par démon »."""
        total = 0
        for line in Path(f"/proc/{self.proc.pid}/smaps_rollup").read_text().splitlines():
            if line.startswith(("Private_Clean:", "Private_Dirty:")):
                total += int(line.split()[1])
        return total / 1024

    def cpu_seconds(self) -> float:
        fields = Path(f"/proc/{self.proc.pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")

    def log_text(self) -> str:
        path = self.base / "dfr.log"
        return path.read_text(errors="replace") if path.exists() else ""


class Mesh:
    """N démons réels, tous appairés deux à deux par code à 6 chiffres."""

    def __init__(self, tmp_path: Path, names=("node-a", "node-b", "node-c"), extra_sync="", reconcile=60):
        self.nodes = {n: Node(tmp_path, n, extra_sync, reconcile) for n in names}
        for node in self.nodes.values():
            node.start()
        ordered = list(self.nodes.values())
        for i, host in enumerate(ordered):
            for guest in ordered[i + 1:]:
                info = host.control("pair-start")
                guest.control("pair-join", {"host": "127.0.0.1", "code": info["code"], "port": host.ports[1]})
                wait_for(lambda: not host.control("pair-status")["active"], 15, what="fermeture du port d'appairage")
        for node in ordered:
            node.config = Config.load(node.conf)

    def __getitem__(self, name):
        return self.nodes[name]

    def __iter__(self):
        return iter(self.nodes.values())

    def close(self):
        for node in self.nodes.values():
            node.stop()
