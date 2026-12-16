"""Démon réel (sous-processus) : démarrage, sentinelle, racine démontée puis rétablie, arrêt propre."""
import shutil
import subprocess
import sys
import time

import pytest

from dfr.cli import local_control
from dfr.config import Config
from dfr.state import State


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(condition, timeout=15.0, step=0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(step)
    raise AssertionError("condition non satisfaite dans le délai")


@pytest.fixture
def running_daemon(tmp_path):
    root = tmp_path / "data"
    conf = tmp_path / "dfr.conf"
    conf.write_text(f"""[node]
id = solo
root = {root}
state_db = {tmp_path}/state.db
[sync]
debounce_ms = 100
reconcile_interval_s = 3600
[peers]
[tls]
port = {free_port()}
cert = {tmp_path}/tls/node.crt
key = {tmp_path}/tls/node.key
peers_dir = {tmp_path}/tls/peers
[logging]
file = {tmp_path}/dfr.log
[web]
socket = {tmp_path}/c.sock
""")
    proc = subprocess.Popen([sys.executable, "-m", "dfr.service", "--config", str(conf)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    config = Config.load(conf)
    try:
        wait_for(lambda: config.socket.exists())
        yield proc, config, root
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def status(config):
    return local_control(config, "status")


def test_daemon_creates_sentinel_and_survives_unmount_and_recovery(running_daemon):
    proc, config, root = running_daemon
    wait_for(lambda: (root / ".dfr" / "root-id").exists())
    (root / "a.txt").write_text("hello")
    wait_for(lambda: local_control(config, "safety") and status(config)["state"] == "ok")
    with State(config.state_db) as observer:
        wait_for(lambda: observer.file("a.txt") is not None)

    saved = root.parent / "saved"
    shutil.move(str(root), str(saved))
    root.mkdir()
    wait_for(lambda: status(config)["state"] == "root_unavailable")
    assert status(config)["root_status"]["reason"] == "sentinel_missing"
    assert not (root / "a.txt").exists()

    shutil.rmtree(root)
    shutil.move(str(saved), str(root))
    wait_for(lambda: status(config)["state"] == "ok")
    assert (root / "a.txt").read_text() == "hello"
    assert proc.poll() is None


def test_daemon_exits_cleanly_on_sigterm(running_daemon):
    proc, config, _ = running_daemon
    proc.terminate()
    assert proc.wait(timeout=10) == 0
    assert not config.socket.exists()
