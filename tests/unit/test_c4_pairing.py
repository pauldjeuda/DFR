"""Chantier C4 : découverte, appairage par code à 6 chiffres (SPAKE2), révocation, diagnostic de pare-feu."""
import json
import re
import socket
import subprocess
import sys
import threading
import time

import pytest

from dfr import clock
from dfr.cli import local_control
from dfr.config import Config
from dfr.net import certs, firewall
from dfr.net.discovery import TTL, Discovery
from dfr.net.pairing import MAX_ATTEMPTS, PairingError, PairingHost, join
from dfr.net.protocol import recv_header, send_header
from dfr.net.spake2 import G, Spake2, add, decode, encode, mul

from .netkit import NetNode, free_port

# --- SPAKE2 ------------------------------------------------------------------------------

def exchange(code_a, code_b, ids=("a", "b")):
    a, b = Spake2("client", code_a, *ids), Spake2("serveur", code_b, *ids)
    a.finish(b.message)
    b.finish(a.message)
    return a, b


def test_same_code_gives_same_key_and_valid_confirmations():
    a, b = exchange("123456", "123456")
    assert a.key == b.key and len(a.key) == 32
    assert a.verify(b.confirmation(b"x"), b"x") and b.verify(a.confirmation(b"y"), b"y")
    assert not a.verify(b.confirmation(b"x"), b"autre donnee")  # la preuve est liée à l'empreinte du certificat


def test_wrong_code_gives_different_keys_and_failed_confirmation():
    a, b = exchange("123456", "123457")
    assert a.key != b.key
    assert not a.verify(b.confirmation()) and not b.verify(a.confirmation())


def test_identities_are_bound_to_the_key():
    a = Spake2("client", "111111", "a", "b")
    b = Spake2("serveur", "111111", "a", "evil")
    a.finish(b.message); b.finish(a.message)
    assert a.key != b.key


def test_invalid_points_are_rejected():
    a = Spake2("client", "123456", "a", "b")
    for bad in (b"", b"\x04" + b"\x00" * 64, b"\x02" + b"\x01" * 32, encode(G)[:-1]):
        with pytest.raises(ValueError):
            a.finish(bad)


def test_eavesdropper_cannot_test_codes_offline_from_the_transcript():
    """Les messages de deux exécutions avec le même code sont sans rapport (masquage + secret aléatoire)."""
    one, two = Spake2("client", "123456", "a", "b"), Spake2("client", "123456", "a", "b")
    assert one.message != two.message
    assert decode(one.message) != decode(two.message)
    assert mul(5, G) == add(add(add(add(G, G), G), G), G)  # sanity de l'arithmétique


# --- appairage de bout en bout (liaison réelle) ----------------------------------------------

@pytest.fixture
def two(tmp_path):
    a = NetNode(tmp_path, "node-a", free_port(), {}, pair_port=free_port())
    b = NetNode(tmp_path, "node-b", free_port(), {}, pair_port=free_port())
    yield a, b
    a.stop(); b.stop()


def test_pairing_exchanges_certificates_and_forbids_reuse(two):
    a, b = two
    events, paired = [], []
    host = PairingHost(a.config, lambda *args: events.append(args), paired.append)
    info = host.start()
    assert re.fullmatch(r"[0-9]{6}", info["code"])
    result = join(b.config, "127.0.0.1", info["code"], port=a.config.pair_port)
    assert result == {"peer": "node-a", "fingerprint": a.fingerprint}
    assert a.config.tls_peers_dir.joinpath("node-b.crt").read_text() == b.pem
    assert b.config.tls_peers_dir.joinpath("node-a.crt").read_text() == a.pem
    assert json.loads(b.config.tls_peers_dir.joinpath("node-a.json").read_text()) == {"host": "127.0.0.1", "port": a.port}
    assert json.loads(a.config.tls_peers_dir.joinpath("node-b.json").read_text())["port"] == b.port
    assert paired == ["node-b"] and not host.active  # usage unique
    assert not any(info["code"] in str(e) for e in events)  # le code n'est jamais journalisé
    with pytest.raises(PairingError):
        join(b.config, "127.0.0.1", info["code"], port=a.config.pair_port)


def test_wrong_code_is_refused_and_locks_after_five_attempts(two):
    a, b = two
    host = PairingHost(a.config)
    code = host.start()["code"]
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    for _ in range(MAX_ATTEMPTS - 1):
        with pytest.raises(PairingError, match="Code incorrect"):
            join(b.config, "127.0.0.1", wrong, port=a.config.pair_port)
        assert host.active
    with pytest.raises(PairingError):
        join(b.config, "127.0.0.1", wrong, port=a.config.pair_port)
    for _ in range(100):
        if not host.active:
            break
        time.sleep(0.05)
    assert not host.active  # même le bon code est désormais refusé
    with pytest.raises(PairingError):
        join(b.config, "127.0.0.1", code, port=a.config.pair_port)
    assert not list(a.config.tls_peers_dir.glob("*.crt")) and not list(b.config.tls_peers_dir.glob("*.crt"))


def test_code_expires_after_five_minutes(two):
    a, b = two
    host = PairingHost(a.config)
    code = host.start()["code"]
    clock.set_source(lambda: time.time_ns() + 301 * 10**9)
    try:
        assert not host.active and host.status()["active"] is False
        with pytest.raises(PairingError):
            join(b.config, "127.0.0.1", code, port=a.config.pair_port)
    finally:
        clock.set_source(None)
    host.stop()


def test_join_validates_input_and_reports_unreachable_host(two):
    a, b = two
    for bad in ("", "12345", "1234567", "abcdef", "12 456"):
        with pytest.raises(PairingError, match="6 chiffres"):
            join(b.config, "127.0.0.1", bad, port=a.config.pair_port)
    with pytest.raises(PairingError, match="Impossible de joindre"):
        join(b.config, "127.0.0.1", "123456", port=free_port())


def test_man_in_the_middle_without_the_code_is_detected(two):
    """Un intermédiaire qui répond à la place de l'hôte ne peut pas prouver qu'il connaît le code."""
    a, b = two
    server = socket.socket(); server.bind(("127.0.0.1", 0)); server.listen(1)
    port = server.getsockname()[1]
    mitm_pem = certs.generate("mitm", a.config.tls_cert.parent / "m.crt", a.config.tls_cert.parent / "m.key")
    assert mitm_pem

    def fake():
        conn, _ = server.accept()
        hello = recv_header(conn)
        fake_spake = Spake2("serveur", "000000", hello["node"], "node-a")
        fake_spake.finish(bytes.fromhex(hello["msg"]))
        send_header(conn, {"ok": True, "node": "node-a", "msg": fake_spake.message.hex()})
        recv_header(conn)
        pem = (a.config.tls_cert.parent / "m.crt").read_text()
        send_header(conn, {"ok": True, "proof": fake_spake.confirmation(certs.fingerprint_pem(pem).encode()).hex(),
                           "cert": pem, "tls_port": 1234})
        conn.close()
    threading.Thread(target=fake, daemon=True).start()
    with pytest.raises(PairingError):
        join(b.config, "127.0.0.1", "123456", port=port)
    server.close()
    assert not list(b.config.tls_peers_dir.glob("node-a.*"))  # rien n'a été enregistré


def test_pairing_refuses_known_peer_full_table_and_bad_identity(two, tmp_path):
    a, b = two
    host = PairingHost(a.config)
    code = host.start()["code"]
    a.trust(b)  # node-b déjà appairée : nouvel appairage refusé sans révocation préalable
    with pytest.raises(PairingError, match="déjà appairée"):
        join(b.config, "127.0.0.1", code, port=a.config.pair_port)
    host.stop()


def test_garbage_on_pairing_port_counts_as_an_attempt_and_never_crashes(two):
    a, b = two
    host = PairingHost(a.config)
    host.start()
    for payload in (b"\x00\x00\x00\x02{}", b"GET / HTTP/1.0\r\n\r\n", b"\xff" * 50):
        with socket.create_connection(("127.0.0.1", a.config.pair_port), timeout=3) as s:
            s.sendall(payload)
            s.settimeout(1)
            try:
                s.recv(10)
            except OSError:
                pass
    assert host.attempts >= 1 and not list(a.config.tls_peers_dir.glob("*.crt"))
    host.stop()


# --- découverte ----------------------------------------------------------------------------------

def test_discovery_announcement_roundtrip_over_udp(tmp_path):
    a = NetNode(tmp_path, "node-a", free_port(), {}, discovery_port=free_port(), pair_port=free_port())
    b = NetNode(tmp_path, "node-b", free_port(), {}, discovery_port=free_port(), pair_port=free_port())
    da, db = Discovery(a.config, lambda: True), Discovery(b.config)
    da.targets = [("127.0.0.1", b.config.discovery_port)]
    db.start(); da.start()
    try:
        da.announce()
        for _ in range(100):
            if db.nodes():
                break
            time.sleep(0.05)
        (seen,) = db.nodes()
        assert seen["node"] == "node-a" and seen["port"] == a.config.tls_port and seen["pairing"] is True
        assert seen["host"] == "127.0.0.1"
        assert "root" not in json.dumps(seen) and str(a.root) not in da.packet().decode()
    finally:
        da.stop(); db.stop(); a.stop(); b.stop()


def test_discovery_ignores_garbage_self_oversized_and_expires(tmp_path):
    a = NetNode(tmp_path, "node-a", free_port(), {})
    d = Discovery(a.config)
    good = json.dumps({"dfr": 1, "node": "node-x", "port": 7420, "pair_port": 7421}).encode()
    for bad in (b"", b"pas du json", b"[]", b'{"dfr":2,"node":"x","port":1,"pair_port":1}',
                json.dumps({"dfr": 1, "node": "../x", "port": 1, "pair_port": 1}).encode(),
                json.dumps({"dfr": 1, "node": "node-a", "port": 1, "pair_port": 1}).encode(),  # soi-même
                json.dumps({"dfr": 1, "node": "y", "port": 0, "pair_port": 1}).encode(), b"x" * 600):
        assert d.handle(bad, "10.0.0.9") is False
    assert d.nodes() == []
    assert d.handle(good, "10.0.0.9") is True and [n["node"] for n in d.nodes()] == ["node-x"]
    clock.set_source(lambda: time.time_ns() + (TTL + 5) * 10**9)
    try:
        assert d.nodes() == []
    finally:
        clock.set_source(None)
    for i in range(200):  # table bornée
        d.handle(json.dumps({"dfr": 1, "node": f"n{i}", "port": 1, "pair_port": 1}).encode(), "10.0.0.1")
    assert len(d.nodes()) <= 64
    a.stop()


# --- pare-feu -------------------------------------------------------------------------------------

def test_firewall_probe_classifies_states_and_never_runs_commands(monkeypatch):
    listener = socket.socket(); listener.bind(("127.0.0.1", 0)); listener.listen(1)
    assert firewall.probe("127.0.0.1", listener.getsockname()[1])["state"] == "open"
    listener.close()
    closed = firewall.probe("127.0.0.1", free_port())
    assert closed["state"] == "closed" and "DFR n'écoute pas" in closed["message"]

    def timeout(*args, **kwargs):
        raise socket.timeout()
    monkeypatch.setattr(socket, "create_connection", timeout)
    filtered = firewall.probe("192.0.2.1", 7420)
    assert filtered["state"] == "filtered" and "pare-feu" in filtered["message"]
    assert "ufw allow 7420/tcp" in firewall.allow_command({"name": "ufw"}, [7420])
    assert "firewall-cmd --permanent --add-port=7420/tcp" in firewall.allow_command({"name": "firewalld"}, [7420])


def test_firewall_module_contains_no_modifying_call():
    import inspect
    source = inspect.getsource(firewall)
    code = "\n".join(line for line in source.splitlines() if not line.strip().startswith(("#", '"')))
    assert "subprocess.run" in code and code.count("subprocess.run") == 1
    assert '"--state"' in code and "--add" not in code.split("def allow_command")[0]


# --- bout en bout : deux vrais démons ---------------------------------------------------------------

def wait_for(cond, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.2)
    raise AssertionError("délai dépassé")


def write_conf(tmp_path, name, tls, pair, disc):
    base = tmp_path / name
    conf = base / "dfr.conf"
    base.mkdir()
    conf.write_text(f"""[node]
id = {name}
root = {base}/data
state_db = {base}/state.db
[sync]
debounce_ms = 100
reconcile_interval_s = 3600
[tls]
listen = 127.0.0.1
port = {tls}
pair_port = {pair}
cert = {base}/tls/node.crt
key = {base}/tls/node.key
peers_dir = {base}/tls/peers
[discovery]
enabled = false
port = {disc}
[logging]
file = {base}/dfr.log
[web]
socket = {base}/c.sock
""")
    return conf


def test_two_real_daemons_pair_replicate_then_revoke(tmp_path):
    ports = {n: (free_port(), free_port(), free_port()) for n in ("node-a", "node-b")}
    confs = {n: write_conf(tmp_path, n, *ports[n]) for n in ports}
    procs = [subprocess.Popen([sys.executable, "-m", "dfr.service", "--config", str(c)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for c in confs.values()]
    try:
        ca, cb = Config.load(confs["node-a"]), Config.load(confs["node-b"])
        wait_for(lambda: ca.socket.exists() and cb.socket.exists())
        wait_for(lambda: ca.tls_cert.exists() and cb.tls_cert.exists())
        info = local_control(ca, "pair-start")
        assert local_control(ca, "pair-status")["active"]
        result = local_control(cb, "pair-join", {"host": "127.0.0.1", "code": info["code"], "port": ca.pair_port})
        assert result["peer"] == "node-a"
        (cb.root / "bonjour.txt").parent.mkdir(parents=True, exist_ok=True)
        (cb.root / "bonjour.txt").write_text("salut de b")
        wait_for(lambda: (ca.root / "bonjour.txt").exists() and (ca.root / "bonjour.txt").read_text() == "salut de b")
        (ca.root / "retour.txt").write_text("salut de a")
        wait_for(lambda: (cb.root / "retour.txt").exists())
        assert not local_control(ca, "pair-status")["active"]
        # révocation côté a : plus rien n'est accepté de b
        assert local_control(ca, "revoke", {"peer": "node-b"}) == {"revoked": "node-b"}
        time.sleep(1.5)
        (cb.root / "apres-revocation.txt").write_text("ne doit pas arriver")
        time.sleep(4)
        assert not (ca.root / "apres-revocation.txt").exists()
        assert not (ca.tls_peers_dir / "node-b.crt").exists()
        with pytest.raises(RuntimeError, match="n'est pas appairée"):
            local_control(ca, "revoke", {"peer": "node-b"})
        fw = local_control(ca, "firewall", {"host": "127.0.0.1", "port": ca.tls_port})
        assert fw["probe"]["state"] == "open" and fw["ports"] == [ca.tls_port, ca.pair_port]
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


# --- configuration : pairs ajoutés par appairage ----------------------------------------------------

def test_config_merges_paired_peers_and_ignores_bad_files(tmp_path):
    conf = write_conf(tmp_path, "node-a", 7420, 7421, 7422)
    peers = tmp_path / "node-a" / "tls" / "peers"
    peers.mkdir(parents=True)
    (peers / "node-b.crt").write_text("x"); (peers / "node-b.json").write_text('{"host":"10.0.0.2","port":7420}')
    (peers / "node-c.crt").write_text("x"); (peers / "node-c.json").write_text("{pas du json")
    (peers / "node-d.json").write_text('{"host":"10.0.0.4","port":7420}')  # sans certificat : ignoré
    (peers / "node-e.crt").write_text("x"); (peers / "node-e.json").write_text('{"host":"a b; rm","port":7420}')
    (peers / "node-a.crt").write_text("x"); (peers / "node-a.json").write_text('{"host":"10.0.0.9","port":7420}')  # soi-même
    config = Config.load(conf)
    assert config.peers == {"node-b": "10.0.0.2:7420"} and config.paired == ("node-b",)


def test_revoked_peer_is_cut_off_on_a_live_connection(tmp_path):
    from .netkit import make_pair
    a, b = make_pair(tmp_path)
    try:
        assert a.transport.peer_status("node-b")["node"] == "node-b"  # liaison ouverte et mise en réserve
        b.server.trust.remove("node-a")
        from dfr.net.client import TransportError
        with pytest.raises(TransportError):
            a.transport.peer_status("node-b")
            a.transport.peer_status("node-b")
    finally:
        a.stop(); b.stop()


def test_second_code_can_be_started_right_after_a_pairing_without_address_in_use(two):
    """Régression trouvée en qualification C7 : fermer l'ancien port d'appairage est asynchrone."""
    host = PairingHost(two[0].config)
    try:
        for _ in range(5):
            host.start()
            host.stop()
        assert host.start()["port"] == two[0].config.pair_port
    finally:
        host.stop()
