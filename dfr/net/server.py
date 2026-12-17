"""Serveur TLS 1.3 de DFR (authentification mutuelle obligatoire, identité = empreinte du certificat)."""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import socketserver
import ssl
import stat as statmod
import threading
import time
from pathlib import Path

from .. import cli, history, versions
from ..state import State
from . import BLOCK_SIZE, CHUNK, PROTOCOL_VERSION, certs
from .blocks import block_hashes
from .protocol import Body, ProtocolError, file_chunks, recv_header, send_body, send_header
from .trust import TrustStore

SUPPORTED = (PROTOCOL_VERSION,)
RPC_OPS = {"list", "digest", "stat", "hash", "record", "apply-delete", "mkdir", "apply-rename", "save-conflict", "restore-conflict"}
MAX_CONNECTIONS = 64
IDLE_TIMEOUT = 120


class OpError(Exception):
    def __init__(self, message, code="error", **extra):
        super().__init__(message)
        self.code, self.extra = code, extra


def server_context(config, trust: TrustStore) -> ssl.SSLContext | None:
    by_fp, pems = trust.snapshot()
    if not pems:
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(str(config.tls_cert), str(config.tls_key))
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=pems)
    return ctx


class Session:
    """Opérations d'un pair authentifié sur la racine partagée."""

    def __init__(self, server: "NetServer", peer_id: str):
        self.server, self.peer_id = server, peer_id
        self._flight: list[str] = []

    @property
    def config(self):
        return self.server.config

    # --- aide ---------------------------------------------------------------
    def _path(self, rel) -> Path:
        if not isinstance(rel, str):
            raise OpError("chemin invalide")
        try:
            return cli.safe_path(self.config, rel)
        except ValueError as exc:
            raise OpError(str(exc), "path") from None

    def _part(self, kind, rel, sha) -> Path:
        key = hashlib.sha256(f"{rel}\0{sha}".encode("utf-8", "surrogateescape")).hexdigest()[:32]
        directory = self.config.root / ".dfr" / "tmp"
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f".{kind}-{key}.part"

    # --- opérations ---------------------------------------------------------
    def op_hello(self, args, body):
        return {"node": self.config.node_id, "protocol": PROTOCOL_VERSION, "supported": list(SUPPORTED)}, None

    def op_rpc(self, args, body):
        op, values = args.get("op"), args.get("values", [])
        if op not in RPC_OPS or not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise OpError("opération refusée", "refused")
        try:
            return cli.remote(self.config, op, values), None
        except OpError:
            raise
        except ValueError as exc:
            raise OpError(str(exc), "path") from None

    def op_get(self, args, body):
        rel = args.get("path")
        p = self._path(rel)
        offset, length = int(args.get("offset", 0)), args.get("length")
        state = State(self.config.state_db)
        try:
            try:
                st = p.lstat()
            except OSError:
                raise OpError("fichier introuvable", "missing") from None
            if p.is_symlink():
                data = os.fsencode(p.readlink())
                head = {"type": "symlink", "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                        "mtime_ns": st.st_mtime_ns, "mode": 0, "offset": 0}
                return head, [data]
            if not statmod.S_ISREG(st.st_mode):
                raise OpError("ce n'est pas un fichier", "missing")
            sha = state.fingerprint(p, rel)
        finally:
            state.close()
        hook = self.server.corrupt_hook
        size = st.st_size
        if offset < 0 or offset > size:
            raise OpError("position invalide", "range")
        count = size - offset if length is None else min(int(length), size - offset)
        head = {"type": "file", "size": size, "sha256": sha, "mtime_ns": st.st_mtime_ns,
                "mode": statmod.S_IMODE(st.st_mode), "offset": offset}
        chunks = file_chunks(p, offset, count)
        if hook:
            chunks = hook(rel, chunks)
        return head, chunks, count

    def op_blocks(self, args, body):
        rel = args.get("path")
        p = self._path(rel)
        block = int(args.get("block", BLOCK_SIZE))
        if block != BLOCK_SIZE:
            raise OpError("taille de bloc non prise en charge", "refused")
        if not p.is_file() or p.is_symlink():
            raise OpError("fichier introuvable", "missing")
        state = State(self.config.state_db)
        try:
            sha = state.fingerprint(p, rel)
        finally:
            state.close()
        return {"size": p.stat().st_size, "sha256": sha, "block": block, "blocks": block_hashes(p, block)}, None

    def op_put_status(self, args, body):
        rel, sha = args.get("path"), args.get("sha256")
        self._path(rel)
        part = self._part("recv", rel, sha)
        return {"partial": part.stat().st_size if part.exists() else 0}, None

    def _check_replaceable(self, state, rel, p, incoming_sha, entry=None):
        """Refuse d'écraser une modification locale que le démon n'a pas encore enregistrée."""
        if p.is_dir() and not p.is_symlink():
            raise OpError("un dossier existe déjà à cet emplacement", "conflict")
        if not (p.exists() or p.is_symlink()):
            if state.file(rel) is not None:
                # Fichier connu mais absent du disque : l'utilisateur vient de le supprimer et le démon n'a pas encore
                # enregistré la suppression. L'accepter ressusciterait le fichier (C7) ; l'émetteur réessaiera ensuite.
                raise OpError("ce fichier vient d'être supprimé ici et la suppression n'est pas encore prise en compte", "busy")
            if history.local_delete_pending(self.config.root, rel):
                # Supprimé à l'instant par l'utilisateur, avant même que le démon ait enregistré ce fichier : on ne le ressuscite pas.
                raise OpError("ce fichier vient d'être supprimé ici et la suppression n'est pas encore prise en compte", "busy")
            tomb = state.tombstone(rel)
            if tomb is not None and entry is not None:
                # L'émetteur a décidé avant que cette suppression existe : si elle couvre la version envoyée, elle l'emporte.
                tomb_vv, entry_vv = versions.parse(tomb["vv"]), versions.parse(entry.get("vv"))
                covered = (versions.covers(tomb_vv, entry_vv) if tomb_vv and entry_vv
                           else int(tomb["mtime_ns"]) >= int(entry.get("mtime_ns", 0)))
                if covered:
                    raise OpError("ce fichier a été supprimé ici entre-temps ; la suppression l'emporte", "busy")
            return
        disk = state.fingerprint(p, rel)
        if disk == incoming_sha:
            return
        row = state.file(rel)
        if row is None or row["sha256"] != disk:
            raise OpError("ce fichier vient d'être modifié ici et n'est pas encore pris en compte", "busy")

    def _finalize(self, rel, part: Path, entry: dict, symlink=False, state=None):
        sha = entry["sha256"]
        if State.digest(part) != sha:
            part.unlink(missing_ok=True)
            raise OpError("empreinte différente à l'arrivée", "corrupt")
        mtime_ns = int(entry["mtime_ns"])
        if not symlink:
            os.chmod(part, int(entry.get("mode", 0o644)) & 0o7777)
        os.utime(part, ns=(mtime_ns, mtime_ns), follow_symlinks=not symlink)
        p = self._path(rel)
        own = state is None
        if own:
            state = State(self.config.state_db)
        try:
            self._check_replaceable(state, rel, p, sha, entry)
            cli.remote(self.config, "begin-apply", [rel, sha, str(mtime_ns)], state)
            p.parent.mkdir(parents=True, exist_ok=True)
            self.server.flight_begin(rel)
            self._flight.append(rel)
            try:
                if State.digest(p) != sha:
                    history.keep_previous(self.config.root, rel, p)  # le contenu remplacé reste restaurable
            except OSError:
                pass
            os.replace(part, p)
            history.drop_partials(self.config.root, rel, sha)
            cli.remote(self.config, "record", [rel, sha, str(mtime_ns), str(int(entry["size"])),
                                               versions.dump(entry.get("vv") or {})], state)
        finally:
            if own:
                state.close()

    def _receive_file(self, entry: dict, body: Body, delta=None, state=None):
        rel, sha, size = entry["path"], entry["sha256"], int(entry["size"])
        p = self._path(rel)
        if entry.get("type") == "symlink":
            data = b"".join(body.chunks())
            part = self._part("recv", rel, sha)
            part.unlink(missing_ok=True)
            os.symlink(os.fsdecode(data), part)
            self._finalize(rel, part, entry, symlink=True, state=state)
            return
        part = self._part("recv", rel, sha)
        if delta:
            self._receive_delta(entry, body, delta, part, p, state)
            return
        offset = int(entry.get("offset", 0))
        have = part.stat().st_size if part.exists() else 0
        if offset != have and not (offset == 0):
            body.drain()
            raise OpError("reprise impossible", "offset", have=have)
        mode = "ab" if offset else "wb"
        if offset == 0 and have:
            part.unlink()
        with open(part, mode) as out:
            for chunk in body.chunks():
                out.write(chunk)
        if part.stat().st_size != size:
            raise OpError("transfert incomplet", "incomplete")
        self._finalize(rel, part, entry, state=state)

    def _receive_delta(self, entry, body, delta, part, p, state=None):
        rel, size = entry["path"], int(entry["size"])
        check = state or State(self.config.state_db)
        try:
            if not p.is_file() or p.is_symlink() or check.fingerprint(p, rel) != delta["base_sha256"]:
                body.drain()
                raise OpError("la version locale a changé", "base")
        finally:
            if state is None:
                check.close()
        shutil.copyfile(p, part)
        with open(part, "r+b") as out:
            for offset, length in delta["ranges"]:
                out.seek(int(offset))
                left = int(length)
                while left:
                    data = body.read(min(CHUNK, left))
                    out.write(data)
                    left -= len(data)
            out.truncate(size)
        self._finalize(rel, part, entry, state=state)

    def _release_flight(self):
        rels, self._flight = self._flight, []
        self.server.flight_end(rels)

    def op_put(self, args, body):
        for key in ("path", "sha256", "size", "mtime_ns"):
            if key not in args:
                body.drain()
                raise OpError("requête incomplète", "protocol")
        try:
            self._receive_file(args, body, args.get("delta"))
        except OpError:
            if body.remaining:
                body.drain()
            raise
        finally:
            self._release_flight()
        return {"stored": True}, None

    def op_put_batch(self, args, body):
        """Plusieurs petits fichiers dans un seul aller-retour. Chaque fichier est vérifié séparément."""
        results = []
        state = State(self.config.state_db)
        try:
            with state.db.transaction():  # un seul fsync pour tout le lot
                self._put_batch(args, body, state, results)
        finally:
            state.close()
            self._release_flight()  # après la validation de la transaction : les lignes sont visibles du démon
        return {"results": results}, None

    def _put_batch(self, args, body, state, results):
        for entry in args.get("files", []):
            try:
                size = int(entry["size"])
            except (KeyError, TypeError, ValueError):
                body.drain()
                raise OpError("requête incomplète", "protocol") from None
            limited = _SubBody(body, size)
            try:
                self._receive_file(entry, limited, state=state)
                limited.drain()
                results.append({"path": entry["path"], "ok": True})
            except OpError as exc:
                limited.drain()
                results.append({"path": entry.get("path"), "ok": False, "error": str(exc), "code": exc.code})


class _SubBody:
    """Portion de `size` octets d'un corps plus grand."""

    def __init__(self, body: Body, size: int):
        self.body, self.remaining = body, size

    def read(self, limit: int = CHUNK) -> bytes:
        if not self.remaining:
            return b""
        chunk = self.body.read(min(limit, self.remaining))
        self.remaining -= len(chunk)
        return chunk

    def chunks(self):
        while self.remaining:
            yield self.read()

    def drain(self):
        for _ in self.chunks():
            pass


OPS = {"hello": "op_hello", "rpc": "op_rpc", "get": "op_get", "blocks": "op_blocks",
       "put-status": "op_put_status", "put": "op_put", "put-batch": "op_put_batch"}


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        server: NetServer = self.server.owner
        if not server.slots.acquire(blocking=False):
            return
        try:
            self._serve(server)
        except (ProtocolError, ssl.SSLError, OSError, ValueError, TimeoutError):
            pass  # client invalide ou coupé : rien n'est renvoyé qui révèle quoi que ce soit
        finally:
            server.slots.release()

    def _serve(self, server):
        ctx = server.context()
        if ctx is None:
            server.refused(self.client_address[0], "aucune machine appairée")
            return
        raw = self.request
        raw.settimeout(10)
        address = self.client_address[0]
        try:
            conn = ctx.wrap_socket(raw, server_side=True)
        except (ssl.SSLError, OSError) as exc:
            server.refused(address, f"poignée de main TLS refusée ({exc.__class__.__name__})")
            return  # pair inconnu, certificat expiré, TLS < 1.3… : on referme sans un mot
        try:
            der = conn.getpeercert(binary_form=True)
            peer_id = server.trust.snapshot()[0].get(certs.fingerprint_der(der)) if der else None
            if peer_id is None or peer_id not in server.config.peers:
                server.refused(address, "certificat valide mais machine non appairée")
                return
            conn.settimeout(IDLE_TIMEOUT)
            session = Session(server, peer_id)
            while True:
                header = recv_header(conn, eof_ok=True)
                if header is None:
                    return
                if certs.fingerprint_der(der) not in server.trust.snapshot()[0] or server.trust.is_paused(peer_id):
                    return  # pair révoqué pendant la session : coupé immédiatement
                if not self._dispatch(conn, session, header):
                    return
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _dispatch(self, conn, session, header) -> bool:
        """Retourne False s'il faut fermer la liaison."""
        body = Body(conn, int(header.get("body", 0) or 0))
        version = header.get("v")
        op = header.get("op")
        if version not in SUPPORTED:
            body.drain()
            send_header(conn, {"ok": False, "code": "version", "error": "version du protocole non prise en charge",
                               "supported": list(SUPPORTED), "node": session.config.node_id})
            return False
        method = OPS.get(op)
        if method is None:
            body.drain()
            send_header(conn, {"ok": False, "code": "refused", "error": "opération inconnue"})
            return True
        try:
            out = getattr(session, method)(header.get("args") or {}, body)
        except OpError as exc:
            keep = not body.remaining
            if body.remaining:
                try:
                    body.drain()
                    keep = True
                except ProtocolError:
                    keep = False
            send_header(conn, {"ok": False, "code": exc.code, "error": str(exc), **exc.extra})
            return keep
        except ProtocolError:
            raise
        except OSError as exc:
            if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise
            # Disque plein côté récepteur : réponse claire plutôt qu'une connexion coupée.
            if body.remaining:
                try:
                    body.drain()
                except ProtocolError:
                    return False
            send_header(conn, {"ok": False, "code": "disk_full",
                               "error": "espace disque insuffisant sur ce poste"})
            return True
        except Exception as exc:  # noqa: BLE001 - toute autre erreur est renvoyée au pair authentifié
            if body.remaining:
                return False
            send_header(conn, {"ok": False, "code": "error", "error": str(exc) or exc.__class__.__name__})
            return True
        result, chunks = out[0], out[1]
        count = out[2] if len(out) > 2 else (sum(len(c) for c in chunks) if chunks else 0)
        send_header(conn, {"ok": True, "result": result, "body": count})
        if chunks:
            send_body(conn, chunks)
        return True


class _TCP(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


class NetServer:
    """Écoute TLS 1.3 ; relit la liste des pairs appairés à chaque connexion."""

    def __init__(self, config, log=None):
        self.config = config
        self.log = log
        self._refused_at: dict[str, float] = {}
        self.trust = TrustStore(config.tls_peers_dir)
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.corrupt_hook = None  # point d'injection des tests (corruption en transit)
        self._flight: dict[str, int] = {}
        self._flight_lock = threading.Lock()
        self._tcp = None
        self._thread = None

    # Fichiers posés sur le disque dont l'enregistrement en base n'est pas encore validé (un lot = une transaction) : le démon
    # local ne doit pas les prendre pour une modification de l'utilisateur (vecteur de versions faux, suppression refusée).
    def flight_begin(self, rel: str):
        with self._flight_lock:
            self._flight[rel] = self._flight.get(rel, 0) + 1

    def flight_end(self, rels):
        with self._flight_lock:
            for rel in rels:
                left = self._flight.get(rel, 0) - 1
                if left > 0:
                    self._flight[rel] = left
                else:
                    self._flight.pop(rel, None)

    def in_flight(self, rel: str) -> bool:
        return rel in self._flight

    def refused(self, address: str, reason: str):
        """Journalise un refus (au plus une fois par minute et par adresse) ; rien n'est dit au client."""
        now = time.monotonic()
        if self.log is None or now - self._refused_at.get(address, -1e9) < 60:
            return
        self._refused_at[address] = now
        if len(self._refused_at) > 1000:
            self._refused_at.clear()
        self.log("warning", "peer_refused", "", "", "refused", 0, 0, f"connexion refusée depuis {address} : {reason}")

    def context(self):
        return server_context(self.config, self.trust)

    def start(self):
        certs.ensure(self.config.node_id, self.config.tls_cert, self.config.tls_key)
        try:
            self._tcp = _TCP((self.config.tls_listen, self.config.tls_port), _Handler)
        except OSError as exc:
            raise RuntimeError(f"impossible d'écouter sur le port {self.config.tls_port} : {exc.strerror or exc}") from exc
        self._tcp.owner = self
        self._thread = threading.Thread(target=self._tcp.serve_forever, daemon=True, name="dfr-net")
        self._thread.start()
        return self._tcp.server_address[1]

    @property
    def port(self):
        return self._tcp.server_address[1] if self._tcp else self.config.tls_port

    def stop(self):
        if self._tcp:
            self._tcp.shutdown()
            self._tcp.server_close()
            self._tcp = None
