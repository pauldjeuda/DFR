"""Chantier C3 : transport TLS 1.3 à authentification mutuelle (vraies liaisons sur boucle locale)."""
import datetime
import hashlib
import json
import os
import socket
import ssl
import struct
import threading

import pytest

from dfr.net import PROTOCOL_VERSION, certs
from dfr.net.client import Connection, TransportError, VersionError
from dfr.net.protocol import MAX_HEADER, ProtocolError, recv_header, send_header
from dfr.net.trust import TrustStore
from dfr.state import State

from .netkit import NetNode, free_port, make_pair


@pytest.fixture
def pair(tmp_path):
    a, b = make_pair(tmp_path)
    yield a, b
    a.stop()
    b.stop()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put_file(node, rel, data: bytes, mtime_ns=1_700_000_000_000_000_000):
    p = node.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    os.utime(p, ns=(mtime_ns, mtime_ns))
    st = p.stat()
    return {rel: (sha(data), st.st_mtime_ns, st.st_size, st.st_mode & 0o7777)}


# --- identité ---------------------------------------------------------------------------

def test_certificate_identity_is_sha256_of_der_and_never_replaced(tmp_path):
    cert, key = tmp_path / "n.crt", tmp_path / "n.key"
    fp = certs.generate("node-a", cert, key)
    assert fp == certs.fingerprint_pem(cert.read_text()) and len(fp) == 64
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert certs.ensure("node-a", cert, key) == fp  # une identité existante n'est jamais remplacée
    assert certs.generate("node-a", tmp_path / "x.crt", tmp_path / "x.key") != fp


def test_trust_store_ignores_garbage_and_unsafe_names(tmp_path):
    store = TrustStore(tmp_path / "peers")
    (tmp_path / "peers").mkdir()
    (tmp_path / "peers" / "bad.crt").write_text("pas un certificat")
    (tmp_path / "peers" / "..evil name.crt").write_text("x")
    assert store.snapshot() == ({}, "")
    with pytest.raises(ValueError):
        store.add("../x", "x")
    with pytest.raises(ValueError):
        store.add("ok", "pas un certificat")


# --- trames -----------------------------------------------------------------------------

def test_framing_roundtrip_and_limits():
    a, b = socket.socketpair()
    try:
        send_header(a, {"op": "x", "n": 1, "é": "ü"})
        assert recv_header(b) == {"op": "x", "n": 1, "é": "ü"}
        a.sendall(struct.pack(">I", MAX_HEADER + 1))
        with pytest.raises(ProtocolError):
            recv_header(b)
        a.sendall(struct.pack(">I", 0))
        with pytest.raises(ProtocolError):
            recv_header(b)
        a.sendall(struct.pack(">I", 5) + b"[1,2]")
        with pytest.raises(ProtocolError):  # JSON valide mais pas un objet
            recv_header(b)
        a.sendall(struct.pack(">I", 3) + b"\xff\xfe\xfd")
        with pytest.raises(ProtocolError):
            recv_header(b)
        a.sendall(struct.pack(">I", 10) + b"abc")
        a.close()
        with pytest.raises(ProtocolError):  # liaison coupée au milieu d'une trame
            recv_header(b)
    finally:
        b.close()


def test_oversized_header_is_refused_by_sender():
    a, b = socket.socketpair()
    try:
        with pytest.raises(ProtocolError):
            send_header(a, {"x": "a" * (MAX_HEADER + 10)})
    finally:
        a.close(); b.close()


# --- opérations de base ---------------------------------------------------------------------

def test_rpc_and_peer_status_over_tls(pair):
    a, b = pair
    put_file(b, "docs/a.txt", b"bonjour")
    status = a.transport.peer_status("node-b")
    assert status["node"] == "node-b" and status["type"] == "directory"
    listing = a.transport.list("node-b")
    assert [f["path"] for f in listing["files"]] == ["docs", "docs/a.txt"]
    assert a.transport.hello("node-b")["protocol"] == PROTOCOL_VERSION


def test_push_small_and_large_files_preserve_content_mode_mtime(pair):
    a, b = pair
    items = put_file(a, "small.txt", b"petit")
    items.update(put_file(a, "dir/big.bin", os.urandom(3 * 1024 * 1024 + 17), 1_650_000_000_123_456_789))
    os.chmod(a.root / "dir/big.bin", 0o640)
    items["dir/big.bin"] = (items["dir/big.bin"][0], items["dir/big.bin"][1], items["dir/big.bin"][2], 0o640)
    a.transport.push_batch("node-b", items)
    assert (b.root / "small.txt").read_bytes() == b"petit"
    big = b.root / "dir/big.bin"
    assert big.read_bytes() == (a.root / "dir/big.bin").read_bytes()
    assert big.stat().st_mtime_ns == 1_650_000_000_123_456_789
    assert big.stat().st_mode & 0o777 == 0o640
    row = b.state.file("dir/big.bin")
    assert row["sha256"] == items["dir/big.bin"][0]
    assert not list((b.root / ".dfr" / "tmp").glob(".*part"))  # aucun fichier partiel résiduel


def test_symlink_transfers_as_symlink(pair):
    a, b = pair
    (a.root / "lien").symlink_to("cible.txt")
    digest = State.digest(a.root / "lien")
    a.transport.push_batch("node-b", {"lien": (digest, (a.root / "lien").lstat().st_mtime_ns, 9, 0o777)})
    assert (b.root / "lien").is_symlink() and os.readlink(b.root / "lien") == "cible.txt"
    temp = b.transport.fetch("node-a", "lien", digest)
    assert temp.is_symlink() and os.readlink(temp) == "cible.txt"


def test_fetch_downloads_and_verifies(pair):
    a, b = pair
    data = os.urandom(2 * 1024 * 1024 + 5)
    put_file(b, "x/y.bin", data)
    temp = a.transport.fetch("node-b", "x/y.bin", sha(data))
    assert temp == a.root / ".dfr" / "tmp" / "x/y.bin" and temp.read_bytes() == data


def test_fetch_wrong_expected_hash_is_refused_and_leaves_nothing(pair):
    a, b = pair
    put_file(b, "f.bin", b"contenu")
    with pytest.raises(TransportError) as err:
        a.transport.fetch("node-b", "f.bin", sha(b"autre chose"))
    assert err.value.code == "corrupt"
    assert not (a.root / ".dfr" / "tmp" / "f.bin").exists()
    assert not list((a.root / ".dfr" / "tmp").rglob(".fetch-*"))


# --- reprise ---------------------------------------------------------------------------------

def test_fetch_resumes_from_partial_file(pair):
    a, b = pair
    data = os.urandom(4 * 1024 * 1024)
    put_file(b, "gros.bin", data)
    part = a.transport.fetch_part("gros.bin", sha(data))
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(data[: 3 * 1024 * 1024])
    before = a.transport.bytes_received
    temp = a.transport.fetch("node-b", "gros.bin", sha(data))
    assert temp.read_bytes() == data
    assert a.transport.bytes_received - before < 1024 * 1024 + 4096  # seul le dernier Mio a circulé


def test_push_resumes_after_interrupted_upload(pair):
    a, b = pair
    data = os.urandom(5 * 1024 * 1024)
    items = put_file(a, "up.bin", data)
    entry = a.transport._entry("up.bin", *items["up.bin"][:1], items["up.bin"][1], items["up.bin"][2], items["up.bin"][3])
    base = {k: entry[k] for k in ("path", "sha256", "size", "mtime_ns", "mode", "type", "vv")}
    # envoi interrompu volontairement après 3 Mio
    pem = a.transport.trust.peer_pem("node-b")
    conn = Connection("node-b", "127.0.0.1", b.port, a.config, pem)

    def cut():
        yield data[: 3 * 1024 * 1024]
        raise RuntimeError("coupure")
    with pytest.raises((TransportError, RuntimeError)):
        conn.request("put", {**base, "offset": 0}, cut(), len(data))
    conn.close()
    wait_part = lambda: any(b.root.joinpath(".dfr/tmp").glob(".recv-*"))  # noqa: E731
    for _ in range(100):
        if wait_part():
            break
        threading.Event().wait(0.05)
    assert a.transport.request("node-b", "put-status", {"path": "up.bin", "sha256": base["sha256"]})["partial"] > 0
    before = a.transport.bytes_sent
    a.transport.push_batch("node-b", items)
    assert (b.root / "up.bin").read_bytes() == data
    assert a.transport.bytes_sent - before < len(data)  # la reprise n'a pas renvoyé tout le fichier


# --- corruption en transit ---------------------------------------------------------------------

def test_corruption_on_download_is_detected_and_retransmitted(pair):
    a, b = pair
    data = os.urandom(2 * 1024 * 1024)
    put_file(b, "c.bin", data)
    calls = {"n": 0}

    def hook(rel, chunks):
        calls["n"] += 1
        for i, chunk in enumerate(chunks):
            if calls["n"] == 1 and i == 0:
                chunk = bytes([chunk[0] ^ 0xFF]) + chunk[1:]
            yield chunk
    b.server.corrupt_hook = hook
    temp = a.transport.fetch("node-b", "c.bin", sha(data))
    assert temp.read_bytes() == data and calls["n"] == 2


def test_corruption_on_upload_is_detected_by_receiver_and_retransmitted(pair, monkeypatch):
    import dfr.transport as transport_module
    a, b = pair
    data = os.urandom(2 * 1024 * 1024)
    items = put_file(a, "u.bin", data)
    real, calls = transport_module.file_chunks, {"n": 0}

    def corrupting(path, offset, length):
        calls["n"] += 1
        for i, chunk in enumerate(real(path, offset, length)):
            yield bytes([chunk[0] ^ 0xFF]) + chunk[1:] if calls["n"] == 1 and i == 0 else chunk
    monkeypatch.setattr(transport_module, "file_chunks", corrupting)
    a.transport.push_batch("node-b", items)
    assert (b.root / "u.bin").read_bytes() == data and calls["n"] == 2
    assert not (b.root / ".dfr" / "tmp").exists() or not list((b.root / ".dfr" / "tmp").glob(".recv-*"))


def test_small_file_changing_during_send_is_reported_not_corrupted(pair):
    a, b = pair
    items = put_file(a, "s.txt", b"v1")
    (a.root / "s.txt").write_bytes(b"v2 modifie entre temps")
    with pytest.raises(TransportError) as err:
        a.transport.push_batch("node-b", items)
    assert err.value.code == "changed"
    assert not (b.root / "s.txt").exists()


# --- sécurité : pairs inconnus, certificats ---------------------------------------------------------

def _raw_tls(port, cert=None, key=None, max_tls=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if max_tls:
        ctx.maximum_version = max_tls
    if cert:
        ctx.load_cert_chain(str(cert), str(key))
    return ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5))


def _speak(sock, payload=None):
    """Tente d'obtenir une réponse ; retourne les octets reçus (vide si le serveur ferme sans rien dire)."""
    try:
        send_header(sock, payload or {"v": PROTOCOL_VERSION, "op": "rpc", "args": {"op": "list", "values": []}, "body": 0})
        return sock.recv(65536)
    except (ssl.SSLError, OSError, ProtocolError):
        return b""


def test_client_without_certificate_gets_nothing(pair):
    a, b = pair
    put_file(b, "secret/plan.txt", b"confidentiel")
    try:
        sock = _raw_tls(b.port)
    except (ssl.SSLError, OSError):
        return  # refus dès la poignée de main : cas attendu
    assert _speak(sock) == b""
    sock.close()


def test_refusals_are_logged_without_telling_the_client(pair, tmp_path):
    a, b = pair
    cert, key = tmp_path / "x.crt", tmp_path / "x.key"
    certs.generate("intrus", cert, key)
    for _ in range(3):  # répété : un seul message par minute et par adresse
        try:
            sock = _raw_tls(b.port, cert, key)
            _speak(sock)
            sock.close()
        except (ssl.SSLError, OSError):
            pass
    for _ in range(100):
        if any(e[1] == "peer_refused" for e in b.events):
            break
        threading.Event().wait(0.05)
    refusals = [e for e in b.events if e[1] == "peer_refused"]
    assert len(refusals) == 1 and refusals[0][0] == "warning" and "127.0.0.1" in refusals[0][5]


def test_unpaired_client_with_valid_certificate_gets_nothing_and_no_tree_hint(pair, tmp_path):
    a, b = pair
    put_file(b, "secret/plan.txt", b"confidentiel")
    cert, key = tmp_path / "x.crt", tmp_path / "x.key"
    certs.generate("intrus", cert, key)
    try:
        sock = _raw_tls(b.port, cert, key)
    except (ssl.SSLError, OSError):
        return
    reply = _speak(sock)
    sock.close()
    assert reply == b"" and b"secret" not in reply and b"plan.txt" not in reply


def test_unpaired_node_cannot_use_transport_client(tmp_path):
    a, b = make_pair(tmp_path)
    c = NetNode(tmp_path, "node-c", free_port(), {"node-b": f"127.0.0.1:{b.port}"})
    try:
        with pytest.raises(TransportError) as err:  # c n'a pas le certificat de b : appairage absent
            c.transport.peer_status("node-b")
        assert err.value.code == "unpaired"
        c.trust(b)  # c fait confiance à b, mais b ne connaît pas c
        with pytest.raises(TransportError) as err:
            c.transport.peer_status("node-b")
        assert err.value.code == "refused" and "appairée" in str(err.value)
    finally:
        for n in (a, b, c):
            n.stop()


def test_peer_known_to_trust_dir_but_not_in_config_is_refused(tmp_path):
    a, b = make_pair(tmp_path)
    c = NetNode(tmp_path, "node-c", free_port(), {"node-b": f"127.0.0.1:{b.port}"})
    try:
        b.trust(c)  # certificat présent mais « node-c » absent des pairs déclarés de b
        c.trust(b)
        with pytest.raises(TransportError):
            c.transport.peer_status("node-b")
    finally:
        for n in (a, b, c):
            n.stop()


def test_expired_server_certificate_is_refused_with_clear_message(tmp_path):
    a, b = make_pair(tmp_path)
    try:
        past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)
        certs.generate("node-b", b.config.tls_cert, b.config.tls_key, days=1, not_before=past)
        a.trust(b)  # a fait confiance à ce certificat... expiré
        b.server.stop(); b.server.start()
        with pytest.raises(TransportError) as err:
            a.transport.peer_status("node-b")
        assert err.value.code == "cert" and "expiré" in str(err.value)
    finally:
        a.stop(); b.stop()


def test_expired_client_certificate_is_refused(tmp_path):
    a, b = make_pair(tmp_path)
    try:
        past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10)
        certs.generate("node-a", a.config.tls_cert, a.config.tls_key, days=1, not_before=past)
        b.trust(a)
        a.transport.close()
        with pytest.raises(TransportError):
            a.transport.peer_status("node-b")
        assert b.state.db.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
    finally:
        a.stop(); b.stop()


def test_changed_peer_fingerprint_is_detected(pair):
    a, b = pair
    a.transport.peer_status("node-b")
    a.transport.close()
    certs.generate("node-b", b.config.tls_cert, b.config.tls_key)  # b « réinstallée » : nouvelle identité
    b.server.stop(); b.server.start()
    with pytest.raises(TransportError) as err:
        a.transport.peer_status("node-b")
    assert err.value.code == "identity" and "ne correspond plus" in str(err.value)


def test_tls_below_1_3_is_refused(pair):
    a, b = pair
    try:
        sock = _raw_tls(b.port, a.config.tls_cert, a.config.tls_key, max_tls=ssl.TLSVersion.TLSv1_2)
    except (ssl.SSLError, OSError):
        return
    assert _speak(sock) == b""


def test_garbage_bytes_do_not_crash_server(pair):
    a, b = pair
    for payload in (b"GET / HTTP/1.1\r\n\r\n", b"\x00" * 100, os.urandom(300)):
        with socket.create_connection(("127.0.0.1", b.port), timeout=3) as s:
            s.sendall(payload)
            s.settimeout(1)
            try:
                s.recv(100)
            except OSError:
                pass
    assert a.transport.peer_status("node-b")["node"] == "node-b"  # le serveur répond toujours aux pairs


def test_authenticated_garbage_frames_are_rejected_cleanly(pair):
    a, b = pair
    conn = Connection("node-b", "127.0.0.1", b.port, a.config, a.transport.trust.peer_pem("node-b"))
    try:
        for op, args in (("inconnu", {}), ("rpc", {"op": "rm -rf", "values": []}), ("rpc", {"op": "stat", "values": [1]}),
                         ("put", {}), ("get", {}), ("get", {"path": 5})):
            with pytest.raises(TransportError):
                conn.call(op, args)
        assert conn.call("hello")["node"] == "node-b"  # la liaison reste utilisable
    finally:
        conn.close()


def test_protocol_version_mismatch_gives_clear_error(pair):
    a, b = pair
    conn = Connection("node-b", "127.0.0.1", b.port, a.config, a.transport.trust.peer_pem("node-b"))
    try:
        send_header(conn.sock, {"v": 99, "op": "hello", "args": {}, "body": 0})
        reply = recv_header(conn.sock)
        assert reply["code"] == "version" and reply["supported"] == [PROTOCOL_VERSION]
    finally:
        conn.close()
    import dfr.net.client as client_module
    original = client_module.PROTOCOL_VERSION
    client_module.PROTOCOL_VERSION = 99
    try:
        with pytest.raises(VersionError) as err:
            a.transport.hello("node-b")
        assert "Mettez à jour toutes les machines ensemble" in str(err.value)
    finally:
        client_module.PROTOCOL_VERSION = original


# --- sécurité : chemins ----------------------------------------------------------------------------

BAD_PATHS = ["../etc/passwd", "a/../../x", "/etc/passwd", ".dfr/state.db", ".dfr/root-id", "x/.dfr/y", "a\x00b", ""]


@pytest.mark.parametrize("rel", BAD_PATHS)
def test_paths_outside_root_or_internal_are_refused_everywhere(pair, rel):
    a, b = pair
    (b.root.parent / "secret.txt").write_text("hors racine")
    for op, args in (("get", {"path": rel}), ("blocks", {"path": rel}), ("put-status", {"path": rel, "sha256": "0"}),
                     ("rpc", {"op": "stat", "values": [rel]}), ("rpc", {"op": "hash", "values": [rel]}),
                     ("rpc", {"op": "mkdir", "values": [rel]}),
                     ("rpc", {"op": "apply-delete", "values": [rel, "1", "node-a", "0"]}),
                     ("rpc", {"op": "apply-rename", "values": [rel, "ok.txt", "node-a"]}),
                     ("rpc", {"op": "apply-rename", "values": ["ok.txt", rel, "node-a"]})):
        with pytest.raises(TransportError):
            a.transport.request("node-b", op, args)
    entry = {"path": rel, "sha256": sha(b"x"), "size": 1, "mtime_ns": 1, "mode": 0o644, "type": "file", "vv": {}}
    conn = Connection("node-b", "127.0.0.1", b.port, a.config, a.transport.trust.peer_pem("node-b"))
    try:
        with pytest.raises(TransportError):
            conn.request("put", entry, iter([b"x"]), 1)[1].drain()
    finally:
        conn.close()
    assert (b.root.parent / "secret.txt").read_text() == "hors racine"
    assert not (b.root / ".dfr" / "evil").exists()


def test_symlink_pointing_outside_root_cannot_be_read_through(pair, tmp_path):
    a, b = pair
    (tmp_path / "outside.txt").write_text("secret")
    (b.root / "evil").symlink_to(tmp_path)
    for rel in ("evil/outside.txt",):
        with pytest.raises(TransportError):
            a.transport.request("node-b", "get", {"path": rel})
        with pytest.raises(TransportError):
            a.transport.request("node-b", "rpc", {"op": "stat", "values": [rel]})


def test_list_never_exposes_internal_directory(pair):
    a, b = pair
    put_file(b, "visible.txt", b"x")
    (b.root / ".dfr").mkdir(exist_ok=True)
    (b.root / ".dfr" / "cache.db").write_text("interne")
    names = [f["path"] for f in a.transport.list("node-b")["files"]]
    assert names == ["visible.txt"]  # ni le dossier .dfr ni son contenu


# --- protection contre l'écrasement d'une édition locale non vue ---------------------------------------

def test_push_never_overwrites_unrecorded_local_edit(pair):
    a, b = pair
    (b.root / "doc.txt").write_text("édition locale pas encore vue du démon")
    items = put_file(a, "doc.txt", b"version de a")
    with pytest.raises(TransportError) as err:
        a.transport.push_batch("node-b", items)
    assert err.value.code == "busy"
    assert (b.root / "doc.txt").read_text() == "édition locale pas encore vue du démon"


def test_push_over_recorded_unmodified_file_is_accepted(pair):
    a, b = pair
    put_file(b, "doc.txt", b"ancienne")
    st = (b.root / "doc.txt").stat()
    b.state.record_file("doc.txt", st.st_size, st.st_mtime_ns, sha(b"ancienne"), inode=st.st_ino)
    a.transport.push_batch("node-b", put_file(a, "doc.txt", b"nouvelle"))
    assert (b.root / "doc.txt").read_bytes() == b"nouvelle"


def test_push_over_directory_is_refused(pair):
    a, b = pair
    (b.root / "d").mkdir()
    with pytest.raises(TransportError):
        a.transport.push_batch("node-b", put_file(a, "d", b"fichier"))
    assert (b.root / "d").is_dir()


# --- delta par blocs ---------------------------------------------------------------------------------

BIG = 20 * 1024 * 1024


def test_large_file_push_sends_only_changed_blocks(pair):
    a, b = pair
    data = bytearray(os.urandom(BIG))
    items = put_file(a, "big.bin", bytes(data))
    a.transport.push_batch("node-b", items)
    st = (b.root / "big.bin").stat()
    b.state.record_file("big.bin", st.st_size, st.st_mtime_ns, sha(bytes(data)), inode=st.st_ino)
    data[5 * 1024 * 1024 + 10: 5 * 1024 * 1024 + 20] = b"MODIFIED!!"
    items = put_file(a, "big.bin", bytes(data), 1_700_000_001_000_000_000)
    a.transport.push_batch("node-b", items)
    assert (b.root / "big.bin").read_bytes() == bytes(data)
    assert a.transport.last_transfer_bytes < 2 * 1024 * 1024  # un bloc de 1 Mio + en-têtes, pas 20 Mio


def test_large_file_fetch_pulls_only_changed_blocks(pair):
    a, b = pair
    data = bytearray(os.urandom(BIG))
    put_file(a, "big.bin", bytes(data))
    data[0:4] = b"HEAD"
    data.extend(b"queue ajoutee")
    put_file(b, "big.bin", bytes(data))
    before = a.transport.bytes_received
    temp = a.transport.fetch("node-b", "big.bin", sha(bytes(data)))
    assert temp.read_bytes() == bytes(data)
    assert a.transport.bytes_received - before < 2 * 1024 * 1024 + 4096


def test_delta_falls_back_to_full_when_base_changed(pair):
    a, b = pair
    data = os.urandom(BIG)
    put_file(b, "big.bin", data)  # version distante inconnue de la base enregistrée
    other = bytearray(data); other[100] ^= 1
    items = put_file(a, "big.bin", bytes(other))
    st = (b.root / "big.bin").stat()
    b.state.record_file("big.bin", st.st_size, st.st_mtime_ns, sha(data), inode=st.st_ino)
    plan = a.transport._delta_plan("node-b", "big.bin", a.root / "big.bin", BIG)
    assert plan is not None
    (b.root / "big.bin").write_bytes(os.urandom(BIG))  # la base change avant l'envoi : le delta doit être refusé
    st = (b.root / "big.bin").stat()
    b.state.record_file("big.bin", st.st_size, st.st_mtime_ns, sha((b.root / "big.bin").read_bytes()), inode=st.st_ino)
    a.transport.push_batch("node-b", items)
    assert (b.root / "big.bin").read_bytes() == bytes(other)


# --- parallélisme et lots ---------------------------------------------------------------------------------

def test_many_small_files_use_few_round_trips(pair):
    a, b = pair
    items = {}
    for i in range(300):
        items.update(put_file(a, f"d{i % 10}/f{i}.txt", f"contenu {i}".encode() * 5))
    calls = {"n": 0}
    original = a.transport._send_batch
    a.transport._send_batch = lambda *args: (calls.__setitem__("n", calls["n"] + 1), original(*args))[1]
    a.transport.push_batch("node-b", items)
    assert calls["n"] == 2  # 300 fichiers, lots de 200 au plus
    assert sum(1 for _ in b.root.rglob("*.txt")) == 300


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_parallel_transfers_are_bounded_by_config(tmp_path, limit):
    a, b = make_pair(tmp_path, max_parallel_transfers=limit)
    try:
        items = {}
        for i in range(6):
            items.update(put_file(a, f"g{i}.bin", os.urandom(300 * 1024)))
        lock, state = threading.Lock(), {"now": 0, "max": 0}
        original = a.transport._send_file

        def slow(peer, entry):
            with lock:
                state["now"] += 1; state["max"] = max(state["max"], state["now"])
            threading.Event().wait(0.15)
            try:
                return original(peer, entry)
            finally:
                with lock:
                    state["now"] -= 1
        a.transport._send_file = slow
        a.transport.push_batch("node-b", items)
        assert 1 <= state["max"] <= limit
        assert state["max"] == min(limit, 6)
        assert sum(1 for _ in b.root.glob("g*.bin")) == 6
    finally:
        a.stop(); b.stop()


# --- DoD : plus aucun appel ssh / rsync ---------------------------------------------------------------------

def test_code_contains_no_ssh_or_rsync_invocation():
    import pathlib
    import re
    base = pathlib.Path(__file__).resolve().parents[2]
    pattern = re.compile(r"""["'](ssh|rsync|ssh-keygen|scp)["']""")
    offenders = [str(p) for p in list((base / "dfr").rglob("*.py")) + list((base / "scripts").glob("*"))
                 if p.is_file() and pattern.search(p.read_text(errors="ignore"))]
    assert offenders == []
    for name in ("ssh-gate", "setup-ssh.sh", "dfr-shell"):
        assert not (base / "scripts" / name).exists()
    control = (base / "packaging" / "debian" / "control").read_text()
    assert not re.search(r"\b(rsync|openssh-(client|server))\b", control) and "python3-cryptography" in control


# --- configuration et commandes locales -----------------------------------------------------------------

def _conf(tmp_path, extra=""):
    path = tmp_path / "dfr.conf"
    path.write_text(f"""[node]
id = node-a
root = {tmp_path}/data
state_db = {tmp_path}/state.db
[sync]
debounce_ms = 1000
[peers]
node-b = 10.0.0.2
node-c = alice@10.0.0.3:9000
[logging]
file = {tmp_path}/dfr.log
[web]
socket = {tmp_path}/c.sock
{extra}""")
    return path


def test_config_tls_defaults_and_overrides(tmp_path):
    from dfr.config import Config
    config = Config.load(_conf(tmp_path))
    assert config.tls_port == 7420 and config.max_parallel_transfers == 4
    from dfr.transport import Transport
    t = Transport(config, None, None)
    assert t._address("node-b") == ("10.0.0.2", 7420) and t._address("node-c") == ("10.0.0.3", 9000)
    path = _conf(tmp_path, "[tls]\nport = 9100\n")
    path.write_text(path.read_text().replace("debounce_ms = 1000", "debounce_ms = 1000\nmax_parallel_transfers = 7"))
    config = Config.load(path)
    assert config.tls_port == 9100 and config.max_parallel_transfers == 7


@pytest.mark.parametrize("extra", ["[tls]\nport = 0\n", "[tls]\nport = 70000\n", "[tls]\ncert = relatif.crt\n",
                                   "[sync]\nmax_parallel_transfers = 0\n"])
def test_config_tls_invalid_values_are_refused(tmp_path, extra):
    from dfr.config import Config
    path = _conf(tmp_path, extra.replace("[sync]\n", ""))
    if extra.startswith("[sync]"):
        path.write_text(path.read_text().replace("debounce_ms = 1000", "debounce_ms = 1000\nmax_parallel_transfers = 0"))
    with pytest.raises(ValueError):
        Config.load(path)


def test_dfr_ctl_identity_and_trust(tmp_path, capsys):
    from dfr import cli
    conf = _conf(tmp_path, f"[tls]\ncert = {tmp_path}/t/n.crt\nkey = {tmp_path}/t/n.key\npeers_dir = {tmp_path}/t/peers\n")
    assert cli.main(["--config", str(conf), "identity"]) == 0
    out = capsys.readouterr().out
    fp = certs.fingerprint_pem((tmp_path / "t" / "n.crt").read_text())
    assert fp in out
    other = tmp_path / "other.crt"
    other_fp = certs.generate("node-b", other, tmp_path / "other.key")
    assert cli.main(["--config", str(conf), "trust", "node-b", str(other)]) == 0
    assert other_fp in capsys.readouterr().out
    assert (tmp_path / "t" / "peers" / "node-b.crt").exists()
    assert cli.main(["--config", str(conf), "trust", "inconnu", str(other)]) == 1  # pair non déclaré
    assert cli.main(["--config", str(conf), "trust", "node-b"]) == 1


def test_inventory_larger_than_one_frame_is_paginated_over_tls(pair):
    """Régression trouvée en qualification C7 : 10 000 fichiers dépassaient la trame maximale (1 Mio) et la réconciliation échouait."""
    a, b = pair
    for i in range(9000):
        p = b.root / f"d{i % 30:02d}" / f"un-nom-de-fichier-assez-long-pour-peser-dans-l-inventaire-{i:05d}.bin"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    result = a.transport.list(b.config.node_id)
    paths = [row["path"] for row in result["files"]]
    files = [r for r in result["files"] if r["type"] == "file"]
    assert len(files) == 9000 and len(set(paths)) == len(paths)
    assert paths == sorted(paths)
    assert len(json.dumps(result)) > 1024 * 1024  # preuve que l'inventaire complet ne tient pas dans une trame


def test_inventory_pages_resume_after_cursor_and_include_tombstones(pair):
    a, b = pair
    for i in range(7):
        put_file(b, f"f{i}.txt", b"x")
    first = a.transport.call(b.config.node_id, ["list", "", "3", "files"])
    assert [r["path"] for r in first["files"]] == ["f0.txt", "f1.txt", "f2.txt"] and first["next"] == "f2.txt"
    second = a.transport.call(b.config.node_id, ["list", first["next"], "3", "files"])
    assert [r["path"] for r in second["files"]] == ["f3.txt", "f4.txt", "f5.txt"]
    last = a.transport.call(b.config.node_id, ["list", second["next"], "3", "files"])
    assert [r["path"] for r in last["files"]] == ["f6.txt"] and last["next"] is None
    assert a.transport.call(b.config.node_id, ["list", "", "10", "tombs"])["tombstones"] == []


def test_full_disk_on_receiver_answers_clearly_and_leaves_no_visible_file(pair, monkeypatch):
    import errno

    from dfr.net import server as server_module
    a, b = pair
    data = os.urandom(300_000)
    items = put_file(a, "gros.bin", data)

    def full(self, *args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(server_module.Session, "_receive_file", full, raising=False)
    with pytest.raises(Exception) as caught:
        a.transport.push_batch("node-b", items)
    assert "espace disque insuffisant" in str(caught.value) or "disk_full" in str(caught.value)
    assert not (b.root / "gros.bin").exists()


def test_transport_drops_every_idle_link_when_a_reused_one_is_dead():
    """Perf C7+ : après un redémarrage du pair, toutes les liaisons au repos sont mortes ; la 2e tentative doit repartir
    d'une liaison neuve et non d'une autre liaison morte (sinon la réconciliation retombe sur l'inventaire complet)."""
    import threading

    from dfr.net.client import TransportError
    from dfr.transport import Transport

    class FakeConn:
        def __init__(self, dead):
            self.dead, self.broken, self.sent, self.received, self.closed = dead, False, 0, 0, False

        def close(self):
            self.closed = True

    transport = object.__new__(Transport)
    transport._lock = threading.Lock()
    transport.bytes_sent = transport.bytes_received = 0
    stale = [FakeConn(True), FakeConn(True), FakeConn(True)]
    fresh = FakeConn(False)
    transport._idle = {"p": list(stale)}
    transport._acquire = lambda peer: (transport._idle["p"].pop(), True) if transport._idle.get("p") else (fresh, False)

    def action(conn):
        if conn.dead:
            conn.broken = True
            raise TransportError("liaison interrompue", "link")
        return "ok"

    assert transport._with_conn("p", action) == "ok"
    assert all(conn.closed for conn in stale[:2]), "les liaisons au repos restantes doivent être fermées"
