"""Format des échanges DFR sur la liaison TLS.

Une requête ou une réponse = un en-tête (4 octets de longueur, grand-boutiste, puis du JSON UTF-8)
suivi d'un corps binaire de `header["body"]` octets (0 s'il n'y en a pas). Les corps sont toujours
lus/écrits en flux, jamais chargés entièrement en mémoire.
"""
from __future__ import annotations

import json
import struct

from . import CHUNK

MAX_HEADER = 1024 * 1024


class ProtocolError(Exception):
    """Trame invalide ou liaison coupée."""


def read_exact(sock, count: int) -> bytes:
    parts, left = [], count
    while left:
        chunk = sock.recv(min(left, CHUNK))
        if not chunk:
            raise ProtocolError("liaison interrompue")
        parts.append(chunk)
        left -= len(chunk)
    return b"".join(parts)


def send_header(sock, header: dict) -> int:
    raw = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_HEADER:
        raise ProtocolError("en-tête trop volumineux")
    sock.sendall(struct.pack(">I", len(raw)) + raw)
    return 4 + len(raw)


def recv_header(sock, *, eof_ok: bool = False) -> dict | None:
    first = sock.recv(4)
    if not first:
        if eof_ok:
            return None
        raise ProtocolError("liaison interrompue")
    if len(first) < 4:
        first += read_exact(sock, 4 - len(first))
    (length,) = struct.unpack(">I", first)
    if length == 0 or length > MAX_HEADER:
        raise ProtocolError("trame invalide")
    try:
        header = json.loads(read_exact(sock, length).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError("trame invalide") from exc
    if not isinstance(header, dict):
        raise ProtocolError("trame invalide")
    return header


class Body:
    """Corps binaire entrant, lu en flux ; `remaining` dit ce qui reste à consommer."""

    def __init__(self, sock, length: int):
        self.sock, self.remaining = sock, length

    def read(self, limit: int = CHUNK) -> bytes:
        if not self.remaining:
            return b""
        chunk = self.sock.recv(min(limit, self.remaining))
        if not chunk:
            raise ProtocolError("liaison interrompue")
        self.remaining -= len(chunk)
        return chunk

    def chunks(self):
        while self.remaining:
            yield self.read()

    def drain(self):
        for _ in self.chunks():
            pass


def send_body(sock, chunks) -> int:
    total = 0
    for chunk in chunks:
        sock.sendall(chunk)
        total += len(chunk)
    return total


def file_chunks(path, offset: int, length: int):
    """Lit `length` octets de `path` à partir de `offset`, par blocs."""
    with open(path, "rb") as stream:
        stream.seek(offset)
        left = length
        while left:
            data = stream.read(min(CHUNK, left))
            if not data:
                raise ProtocolError("le fichier a changé pendant la lecture")
            left -= len(data)
            yield data
