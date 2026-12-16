"""Appairage par code à 6 chiffres (SPAKE2). Le code ne circule jamais ; les certificats sont liés à la preuve.

Déroulé : la machine A affiche un code (valable 5 min, 5 essais, usage unique) et écoute sur `pair_port` ; la machine B
saisit ce code. Si les deux connaissent le même code, elles échangent leur certificat, chacune l'enregistre comme pair de
confiance, et la réplication peut démarrer. Aucun mot de passe, aucune clé à copier.
"""
from __future__ import annotations

import re
import secrets
import socket
import socketserver
import threading
import time

from .. import clock
from . import certs
from .protocol import ProtocolError, recv_header, send_header
from .spake2 import Spake2
from .trust import TrustStore

CODE_TTL = 300
MAX_ATTEMPTS = 5
MAX_PEERS = 4
ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


class PairingError(RuntimeError):
    """Erreur d'appairage avec un message destiné à l'utilisateur."""


def new_code() -> str:
    return f"{secrets.randbelow(10 ** 6):06d}"


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        host: PairingHost = self.server.owner
        self.request.settimeout(10)
        try:
            host.serve(self.request, self.client_address[0])
        except (ProtocolError, OSError, ValueError, KeyError, TypeError):
            host.fail()


class _TCP(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class PairingHost:
    """Côté qui affiche le code."""

    def __init__(self, config, log=None, on_paired=None):
        self.config, self.log, self.on_paired = config, log, on_paired
        self.trust = TrustStore(config.tls_peers_dir)
        self._lock = threading.Lock()
        self._tcp = None
        self.code: str | None = None
        self.expires = 0.0
        self.attempts = 0

    # --- cycle de vie ---------------------------------------------------------
    def start(self) -> dict:
        with self._lock:
            self._close()
            self.code, self.expires, self.attempts = new_code(), clock.now() + CODE_TTL, 0
            try:
                self._tcp = self._bind()
            except OSError as exc:
                self.code = None
                raise PairingError(f"impossible d'ouvrir le port d'appairage {self.config.pair_port} : "
                                   f"{exc.strerror or exc}") from exc
            self._tcp.owner = self
            threading.Thread(target=self._tcp.serve_forever, daemon=True, name="dfr-pair").start()
            return {"code": self.code, "expires_in": CODE_TTL, "port": self._tcp.server_address[1]}

    def _bind(self):
        """La fermeture de l'ancien port est asynchrone : on réessaie brièvement (trouvé en qualification C7)."""
        end = time.monotonic() + 3.0
        while True:
            try:
                return _TCP(("0.0.0.0", self.config.pair_port), _Handler)
            except OSError:
                if time.monotonic() >= end:
                    raise
                time.sleep(0.05)

    def _close(self):
        self.code = None
        if self._tcp:
            tcp, self._tcp = self._tcp, None
            threading.Thread(target=lambda: (tcp.shutdown(), tcp.server_close()), daemon=True).start()

    def stop(self):
        with self._lock:
            self._close()

    @property
    def active(self) -> bool:
        return bool(self.code) and clock.now() < self.expires

    def status(self) -> dict:
        if self.code and clock.now() >= self.expires:
            self.stop()
        return {"active": self.active, "expires_in": max(0, int(self.expires - clock.now())) if self.code else 0}

    def fail(self):
        with self._lock:
            if not self.code:
                return
            self.attempts += 1
            if self.attempts >= MAX_ATTEMPTS:
                self._close()  # trop d'essais : il faut redemander un nouveau code
                if self.log:
                    self.log("warning", "pairing_locked", "", "", "refused", 0, 0, "appairage fermé : trop d'essais")

    # --- échange ------------------------------------------------------------------
    def serve(self, sock, address: str):
        with self._lock:
            code = self.code if self.active else None
        if code is None:
            return
        hello = recv_header(sock)
        client_id = hello.get("node", "")
        if hello.get("op") != "pair" or not ID_RE.fullmatch(client_id) or client_id == self.config.node_id:
            raise ProtocolError("demande invalide")
        if not (1 <= int(hello["tls_port"]) <= 65535):
            raise ProtocolError("demande invalide")
        existing = self.trust.paired()
        if client_id in existing or (len(existing) >= MAX_PEERS):
            send_header(sock, {"ok": False, "error": "already" if client_id in existing else "full"})
            return
        spake = Spake2("serveur", code, client_id, self.config.node_id)
        spake.finish(bytes.fromhex(hello["msg"]))
        send_header(sock, {"ok": True, "node": self.config.node_id, "msg": spake.message.hex()})
        proof = recv_header(sock)
        client_pem = proof["cert"]
        client_fp = certs.fingerprint_pem(client_pem)
        if not spake.verify(bytes.fromhex(proof["proof"]), client_fp.encode()):
            self.fail()
            send_header(sock, {"ok": False, "error": "code"})
            if self.log:
                self.log("warning", "pairing_failed", "", client_id, "refused", 0, 0, f"code incorrect depuis {address}")
            return
        with self._lock:
            if not self.active:
                return
            self.trust.add(client_id, client_pem)
            self.trust.set_address(client_id, address, int(hello["tls_port"]))
            self._close()
        own_pem = self.config.tls_cert.read_text(encoding="ascii")
        send_header(sock, {"ok": True, "proof": spake.confirmation(certs.fingerprint_pem(own_pem).encode()).hex(),
                           "cert": own_pem, "tls_port": self.config.tls_port})
        if self.log:
            self.log("info", "paired", "", client_id, "ok", 0, 0, f"« {client_id} » est maintenant appairée")
        if self.on_paired:
            self.on_paired(client_id)


def join(config, host: str, code: str, port: int | None = None, log=None) -> dict:
    """Côté qui saisit le code. Retourne {"peer": id, "fingerprint": …}."""
    if not re.fullmatch(r"[0-9]{6}", code or ""):
        raise PairingError("Le code doit comporter 6 chiffres.")
    certs.ensure(config.node_id, config.tls_cert, config.tls_key)
    trust = TrustStore(config.tls_peers_dir)
    if len(trust.paired()) >= MAX_PEERS:
        raise PairingError("Le nombre maximal de machines appairées est atteint.")
    try:
        sock = socket.create_connection((host, port or config.pair_port), timeout=8)
    except OSError as exc:
        raise PairingError(f"Impossible de joindre {host} ({exc.strerror or exc}). Vérifiez que l'autre machine affiche "
                           "bien un code et que son pare-feu autorise le port d'appairage.") from exc
    with sock:
        sock.settimeout(10)
        try:
            spake = Spake2("client", code, config.node_id, "")
            # l'identifiant du serveur n'est connu qu'après sa réponse : on l'ajoute à la transcription via la clé
            send_header(sock, {"op": "pair", "node": config.node_id, "tls_port": config.tls_port,
                               "msg": spake.message.hex()})
            answer = recv_header(sock, eof_ok=True)
            if answer is None:
                raise PairingError("L'autre machine n'attend pas d'appairage (code expiré ou trop d'essais). "
                                   "Demandez-lui un nouveau code.")
            if not answer.get("ok"):
                raise PairingError("Cette machine est déjà appairée avec l'autre : retirez-la d'abord des deux côtés."
                                   if answer.get("error") == "already" else "L'autre machine n'accepte plus de nouvel appairage.")
            server_id = answer["node"]
            if not ID_RE.fullmatch(server_id) or server_id == config.node_id:
                raise PairingError("Identifiant de machine invalide.")
            spake.ids = (config.node_id, server_id)  # doit être connu des deux côtés avant le calcul de la clé
            spake.finish(bytes.fromhex(answer["msg"]))
            own_pem = config.tls_cert.read_text(encoding="ascii")
            send_header(sock, {"proof": spake.confirmation(certs.fingerprint_pem(own_pem).encode()).hex(), "cert": own_pem})
            final = recv_header(sock, eof_ok=True)
        except (ProtocolError, ValueError, KeyError, OSError) as exc:
            raise PairingError("L'appairage a échoué (code incorrect ou liaison coupée).") from exc
    if not final or not final.get("ok"):
        raise PairingError("Code incorrect. Vérifiez les 6 chiffres affichés sur l'autre machine.")
    server_pem = final["cert"]
    if not spake.verify(bytes.fromhex(final["proof"]), certs.fingerprint_pem(server_pem).encode()):
        raise PairingError("L'autre machine n'a pas prouvé qu'elle connaît le code : appairage annulé.")
    fp = trust.add(server_id, server_pem)
    trust.set_address(server_id, host, int(final["tls_port"]))
    if log:
        log("info", "paired", "", server_id, "ok", 0, 0, f"« {server_id} » est maintenant appairée")
    return {"peer": server_id, "fingerprint": fp}
