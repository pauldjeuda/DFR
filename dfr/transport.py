"""Transport DFR sur TLS 1.3 (authentification mutuelle) : opérations distantes, envoi et réception de fichiers."""
from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import clock, versions
from .net import BLOCK_SIZE, DELTA_MIN_SIZE
from .net.blocks import block_hashes, diff_ranges
from .net.client import Connection, TransportError
from .net.protocol import file_chunks
from .net.trust import TrustStore
from .state import State

SMALL_FILE = 256 * 1024
BATCH_BYTES = 4 * 1024 * 1024
BATCH_FILES = 200
RESUME_MIN = 1024 * 1024
ATTEMPTS = 3


class Transport:
    def __init__(self, config, state, logger):
        self.config, self.state, self.logger = config, state, logger
        self.last_transfer_bytes = 0
        self.trust = TrustStore(config.tls_peers_dir)
        self._idle: dict[str, list[Connection]] = {}
        self._lock = threading.Lock()
        self.bytes_sent = 0
        self.bytes_received = 0
        self.connect_timeout = 30

    # --- liaisons -----------------------------------------------------------
    def _address(self, peer_id: str) -> tuple[str, int]:
        target = self.config.peers[peer_id].rpartition("@")[2]
        host, sep, port = target.rpartition(":")
        if sep and port.isdigit() and not host.endswith(":"):
            return host.strip("[]"), int(port)
        return target.strip("[]"), self.config.tls_port

    def _acquire(self, peer_id: str) -> tuple[Connection, bool]:
        with self._lock:
            pool = self._idle.get(peer_id, [])
            while pool:
                conn = pool.pop()
                if not conn.broken:
                    return conn, True
        if self.trust.is_paused(peer_id):
            raise TransportError(f"La synchronisation avec « {peer_id} » est en pause.", "paused")
        pem = self.trust.peer_pem(peer_id)
        if pem is None:
            raise TransportError(f"« {peer_id} » n'est pas appairée avec cette machine.", "unpaired")
        host, port = self._address(peer_id)
        return Connection(peer_id, host, port, self.config, pem, self.connect_timeout), False

    def _release(self, peer_id: str, conn: Connection):
        with self._lock:
            self.bytes_sent += conn.sent
            self.bytes_received += conn.received
            conn.sent = conn.received = 0
            if conn.broken or len(self._idle.setdefault(peer_id, [])) >= 8:
                conn.close()
            else:
                self._idle[peer_id].append(conn)

    def close(self):
        with self._lock:
            for pool in self._idle.values():
                for conn in pool:
                    conn.close()
            self._idle.clear()

    def _drop_idle(self, peer_id: str):
        with self._lock:
            for conn in self._idle.pop(peer_id, []):
                conn.close()

    def _with_conn(self, peer_id, action):
        """Exécute `action(conn)` ; si une liaison réutilisée est morte, recommence une fois sur une neuve."""
        for attempt in (0, 1):
            conn, reused = self._acquire(peer_id)
            try:
                return action(conn)
            except TransportError as exc:
                if conn.broken and reused and attempt == 0 and exc.code == "link":
                    self._drop_idle(peer_id)  # les autres liaisons au repos sont sûrement mortes aussi (pair redémarré, délai)
                    continue
                raise
            finally:
                self._release(peer_id, conn)

    def request(self, peer_id: str, op: str, args=None, timeout=None):
        def run(conn):
            if timeout:
                conn.sock.settimeout(timeout)
            try:
                return conn.call(op, args)
            finally:
                if timeout and not conn.broken:
                    conn.sock.settimeout(30)
        return self._with_conn(peer_id, run)

    # --- opérations distantes (mêmes noms que l'ancien transport SSH) ----------
    def call(self, peer_id: str, command: list[str], timeout=30):
        return self.request(peer_id, "rpc", {"op": command[0], "values": [str(v) for v in command[1:]]}, timeout)

    def hello(self, peer_id: str):
        return self.request(peer_id, "hello", {}, 6)

    def delete(self, peer_id: str, rel: str, mtime_ns: int, origin_node: str | None = None, confirmed: bool = False,
               vv: dict | None = None):
        args = ["apply-delete", rel, str(mtime_ns), origin_node or self.config.node_id, "1" if confirmed else "0"]
        if vv: args.append(versions.dump(vv))
        return self.call(peer_id, args)

    def mkdir(self, peer_id: str, rel: str):
        return self.call(peer_id, ["mkdir", rel])

    def rename(self, peer_id: str, old: str, new: str):
        self.call(peer_id, ["apply-rename", old, new, self.config.node_id])

    def stat(self, peer_id: str, rel: str):
        result = self.call(peer_id, ["stat", rel])
        self._clock(peer_id, result)
        return result

    def digest(self, peer_id: str) -> dict:
        """Empreinte de l'arbre du pair (voir State.tree_digest) ; échoue chez un pair qui ne connaît pas l'opération."""
        result = self.call(peer_id, ["digest"], timeout=60)
        self._clock(peer_id, result)
        return result

    def list(self, peer_id: str):
        """Inventaire complet du pair, reconstitué page par page (une trame est limitée à 1 Mio)."""
        files, tombstones, result = [], [], {}
        for what, bucket in (("files", files), ("tombs", tombstones)):
            after = ""
            while True:
                page = self.call(peer_id, ["list", after, "", what], timeout=60)
                result = {**result, **{k: v for k, v in page.items() if k not in ("files", "tombstones", "next")}}
                bucket.extend(page.get("files" if what == "files" else "tombstones", []))
                after = page.get("next")
                if not after:
                    break
        result = {**result, "files": files, "tombstones": tombstones}
        self._clock(peer_id, result)
        return result

    def peer_status(self, peer_id: str):
        """Vérifie le pair : liaison authentifiée, version compatible, racine partagée disponible."""
        result = self.call(peer_id, ["stat", "."], timeout=6)
        if not result.get("exists") or result.get("type") != "directory":
            raise RuntimeError("la racine partagée distante est inaccessible")
        return result

    def _clock(self, peer_id: str, result):
        if not result.get("server_time_ns"): return
        delta = (int(result["server_time_ns"]) - time.time_ns()) / 1_000_000_000
        previous = self.state.db.execute("SELECT clock_delta FROM peers WHERE id=?", (peer_id,)).fetchone()
        self.state.db.execute("UPDATE peers SET clock_delta=? WHERE id=?", (delta, peer_id)); self.state.db.commit()
        if abs(delta) > 2 and (not previous or abs(previous[0]) <= 2):
            self.logger("warning", "clock_drift", "", peer_id, "alert", 0, 0, f"écart d'horloge {delta:.2f} s")

    # --- envoi ----------------------------------------------------------------
    def push(self, peer_id: str, rel: str):
        source = self.config.root / rel
        if not source.exists() and not source.is_symlink(): return
        if source.is_dir() and not source.is_symlink(): return
        st = source.lstat()
        self.push_batch(peer_id, {rel: (self.state.fingerprint(source, rel, self.config.max_hash_size_mb),
                                      st.st_mtime_ns, st.st_size, st.st_mode & 0o7777)})

    def _entry(self, rel, digest, mtime_ns, size, mode) -> dict:
        path = self.config.root / rel
        return {"path": rel, "sha256": digest, "size": size, "mtime_ns": mtime_ns, "mode": mode,
                "type": "symlink" if path.is_symlink() else "file", "vv": self.state.file_vv(rel)}

    def push_batch(self, peer_id: str, items: dict[str, tuple[str, int, int, int]]):
        items = {rel: info for rel, info in items.items()
                 if ((self.config.root / rel).exists() or (self.config.root / rel).is_symlink())
                 and not ((self.config.root / rel).is_dir() and not (self.config.root / rel).is_symlink())}
        if not items: return
        start = time.monotonic()
        sent_before = self.bytes_sent
        entries = []
        for rel, (digest, mtime_ns, size, mode) in items.items():
            entry = self._entry(rel, digest, mtime_ns, size, mode)
            entry["size"] = os.lstat(self.config.root / rel).st_size if not (self.config.root / rel).is_symlink() else size
            entries.append(entry)
        small = [e for e in entries if e["type"] == "file" and e["size"] <= SMALL_FILE]
        large = [e for e in entries if e not in small]
        jobs = []
        group, group_bytes = [], 0
        for entry in small:
            if group and (len(group) >= BATCH_FILES or group_bytes + entry["size"] > BATCH_BYTES):
                jobs.append(("batch", group)); group, group_bytes = [], 0
            group.append(entry); group_bytes += entry["size"]
        if group: jobs.append(("batch", group))
        jobs += [("one", entry) for entry in large]
        workers = max(1, min(self.config.max_parallel_transfers, len(jobs)))
        errors = []
        def run(job):
            kind, payload = job
            try:
                (self._send_batch if kind == "batch" else self._send_file)(peer_id, payload)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        if workers == 1:
            for job in jobs: run(job)
        else:
            with ThreadPoolExecutor(workers) as pool:
                list(pool.map(run, jobs))
        elapsed = int((time.monotonic() - start) * 1000)
        if errors:
            self.logger("error", "sync_error", "", peer_id, "failed", elapsed, 0, str(errors[0]))
            raise errors[0]
        self.last_transfer_bytes = self.bytes_sent - sent_before
        self.logger("info", "sync_batch", "", peer_id, "ok", elapsed, self.last_transfer_bytes, f"files={len(items)}")
        for entry in entries:
            self.logger("info", "sync_push", entry["path"], peer_id, "ok", elapsed, entry["size"])
        self.state.db.execute("UPDATE peers SET online=1,last_success=?,last_error='' WHERE id=?", (clock.now(), peer_id)); self.state.db.commit()

    def _send_batch(self, peer_id: str, entries: list[dict]):
        def run(conn):
            sent = self.config.root
            blobs = []
            for entry in entries:
                data = (sent / entry["path"]).read_bytes()
                if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    raise TransportError("le fichier a changé pendant l'envoi : il sera renvoyé", "changed")
                blobs.append(data)
            head = [{k: e[k] for k in ("path", "sha256", "size", "mtime_ns", "mode", "type", "vv")} for e in entries]
            for entry, data in zip(head, blobs):
                entry["size"] = len(data)
            result, body = conn.request("put-batch", {"files": head}, iter(blobs), sum(len(b) for b in blobs))
            body.drain()
            return result
        for attempt in range(ATTEMPTS):
            result = self._with_conn(peer_id, run)
            failed = [r for r in result["results"] if not r["ok"]]
            if not failed:
                return
            if all(r.get("code") == "corrupt" for r in failed) and attempt < ATTEMPTS - 1:
                entries = [e for e in entries if e["path"] in {r["path"] for r in failed}]
                continue
            raise TransportError(f"« {failed[0]['path']} » : {failed[0].get('error')}", failed[0].get("code", "error"))

    def _send_file(self, peer_id: str, entry: dict):
        rel, path = entry["path"], self.config.root / entry["path"]
        base = {k: entry[k] for k in ("path", "sha256", "size", "mtime_ns", "mode", "type", "vv")}
        if entry["type"] == "symlink":
            data = os.fsencode(path.readlink())
            self._with_conn(peer_id, lambda c: c.request("put", base, iter([data]), len(data))[1].drain())
            return
        for attempt in range(ATTEMPTS):
            size = path.stat().st_size
            base["size"] = size
            delta = self._delta_plan(peer_id, rel, path, size) if size >= DELTA_MIN_SIZE else None
            if delta:
                ranges, base_sha = delta
                args = {**base, "delta": {"base_sha256": base_sha, "ranges": ranges}}
                chunks = self._range_chunks(path, ranges)
                total = sum(length for _, length in ranges)
                try:
                    self._with_conn(peer_id, lambda c: c.request("put", args, chunks, total)[1].drain())
                    return
                except TransportError as exc:
                    if exc.code not in ("base", "corrupt", "busy"):
                        raise
                    if exc.code == "busy":
                        raise
            offset = 0
            if size >= RESUME_MIN:
                have = self.request(peer_id, "put-status", {"path": rel, "sha256": entry["sha256"]})["partial"]
                offset = have if 0 < have < size else 0
            args = {**base, "offset": offset}
            try:
                self._with_conn(peer_id, lambda c: c.request("put", args, file_chunks(path, offset, size - offset),
                                                             size - offset)[1].drain())
                return
            except TransportError as exc:
                if exc.code in ("corrupt", "offset", "incomplete") and attempt < ATTEMPTS - 1:
                    if State.digest(path) != entry["sha256"]:
                        raise TransportError("le fichier a changé pendant l'envoi : il sera renvoyé", "changed") from exc
                    continue
                raise

    def _delta_plan(self, peer_id, rel, path, size):
        try:
            remote = self.request(peer_id, "blocks", {"path": rel, "block": BLOCK_SIZE})
        except TransportError as exc:
            if exc.code in ("missing", "refused"):
                return None
            raise
        if remote["size"] < DELTA_MIN_SIZE:
            return None
        local = block_hashes(path)
        remote_blocks = remote["blocks"]
        ranges = []
        for index, digest in enumerate(local):
            if index < len(remote_blocks) and remote_blocks[index] == digest:
                continue
            start, length = index * BLOCK_SIZE, min(BLOCK_SIZE, size - index * BLOCK_SIZE)
            if ranges and ranges[-1][0] + ranges[-1][1] == start: ranges[-1][1] += length
            else: ranges.append([start, length])
        return ranges, remote["sha256"]

    @staticmethod
    def _range_chunks(path, ranges):
        for offset, length in ranges:
            yield from file_chunks(path, offset, length)

    # --- réception --------------------------------------------------------------
    def fetch_part(self, rel: str, expected: str | None) -> Path:
        key = hashlib.sha256(f"{rel}\0{expected}".encode("utf-8", "surrogateescape")).hexdigest()[:32]
        return self.config.root / ".dfr" / "tmp" / Path(rel).parent / f".fetch-{key}.part"

    def fetch(self, peer_id: str, rel: str, expected: str | None = None) -> Path:
        """Télécharge `rel` dans `.dfr/tmp/<rel>` avec reprise, delta et vérification SHA-256."""
        temp = self.config.root / ".dfr" / "tmp" / rel
        temp.parent.mkdir(parents=True, exist_ok=True)
        part = self.fetch_part(rel, expected)
        last: Exception | None = None
        for attempt in range(ATTEMPTS):
            try:
                self._fetch_once(peer_id, rel, expected, part, temp, resume=bool(expected) and attempt == 0)
                return temp
            except TransportError as exc:
                last = exc
                part.unlink(missing_ok=True)
                if exc.code != "corrupt":
                    raise
        raise TransportError("empreinte différente après transfert : le fichier sera redemandé", "corrupt") from last

    def _fetch_once(self, peer_id, rel, expected, part: Path, temp: Path, resume: bool):
        local = self.config.root / rel
        delta = None
        if local.is_file() and not local.is_symlink() and local.stat().st_size >= DELTA_MIN_SIZE:
            try:
                remote = self.request(peer_id, "blocks", {"path": rel, "block": BLOCK_SIZE})
                if remote["size"] >= DELTA_MIN_SIZE:
                    delta = remote
            except TransportError as exc:
                if exc.code not in ("missing", "refused"): raise
        if delta:
            ranges = diff_ranges(block_hashes(local), delta["blocks"], delta["size"], BLOCK_SIZE)
            shutil.copyfile(local, part)
            with open(part, "r+b") as out:
                out.truncate(delta["size"])
                for offset, length in ranges:
                    self._get_into(peer_id, rel, out, offset, length)
            sha = delta["sha256"]
        else:
            offset = part.stat().st_size if resume and part.exists() else 0
            mode = "ab" if offset else "wb"
            with open(part, mode) as out:
                head = self._get_into(peer_id, rel, out, offset, None)
            if head["type"] == "symlink":
                target = part.read_bytes()
                part.unlink()
                os.symlink(os.fsdecode(target), part)
            sha = head["sha256"]
        if State.digest(part) != (expected or sha):
            raise TransportError("empreinte différente après transfert", "corrupt")
        if temp.exists() or temp.is_symlink(): temp.unlink()
        os.replace(part, temp)

    def _get_into(self, peer_id, rel, out, offset, length):
        def run(conn):
            args = {"path": rel, "offset": offset}
            if length is not None: args["length"] = length
            head, body = conn.request("get", args)
            if head["offset"] != offset:
                raise TransportError("réponse inattendue", "protocol")
            out.seek(offset)
            for chunk in body.chunks():
                out.write(chunk)
                conn.received += len(chunk)
            return head
        return self._with_conn(peer_id, run)
