"""Client TLS 1.3 de DFR : une liaison = une session authentifiée mutuellement avec un pair précis."""
from __future__ import annotations

import socket
import ssl

from . import PROTOCOL_VERSION, certs
from .protocol import Body, ProtocolError, recv_header, send_body, send_header


class TransportError(RuntimeError):
    """Erreur de transport, avec un message déjà compréhensible."""

    def __init__(self, message, code="error", **extra):
        super().__init__(message)
        self.code, self.extra = code, extra


class VersionError(TransportError):
    pass


def client_context(config, peer_pem: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False  # l'identité est le certificat épinglé, pas un nom DNS
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(str(config.tls_cert), str(config.tls_key))
    ctx.load_verify_locations(cadata=peer_pem)
    return ctx


def _explain_ssl(peer_id: str, exc: Exception) -> TransportError:
    text = str(exc).lower()
    if "expired" in text:
        return TransportError(f"Le certificat de « {peer_id} » a expiré : il faut refaire l'appairage.", "cert")
    if isinstance(exc, ssl.SSLCertVerificationError) or "certificate" in text:
        return TransportError(f"L'identité de « {peer_id} » ne correspond plus à celle enregistrée : "
                              "refusé par sécurité. Refaites l'appairage si la machine a été réinstallée.", "identity")
    return TransportError(f"« {peer_id} » a refusé la connexion : cette machine n'est pas (ou plus) appairée avec elle.", "refused")


class Connection:
    def __init__(self, peer_id: str, host: str, port: int, config, peer_pem: str, timeout: float = 30):
        self.peer_id, self.sent, self.received = peer_id, 0, 0
        self.broken = False
        ctx = client_context(config, peer_pem)
        try:
            raw = socket.create_connection((host, port), timeout=min(timeout, 10))
        except OSError as exc:
            raise TransportError(f"« {peer_id} » est injoignable ({exc.strerror or exc})", "unreachable") from exc
        try:
            self.sock = ctx.wrap_socket(raw, server_hostname=None)
        except (ssl.SSLError, OSError) as exc:
            raw.close()
            raise _explain_ssl(peer_id, exc) from exc
        if certs.fingerprint_der(self.sock.getpeercert(binary_form=True)) != certs.fingerprint_pem(peer_pem):
            self.sock.close()
            raise TransportError(f"L'identité de « {peer_id} » ne correspond plus à celle enregistrée.", "identity")
        self.sock.settimeout(timeout)

    def close(self):
        self.broken = True
        try:
            self.sock.close()
        except OSError:
            pass

    def request(self, op: str, args: dict | None = None, body=None, body_len: int = 0):
        """Envoie une requête ; retourne (résultat, flux du corps de réponse). Le flux doit être consommé."""
        try:
            header = {"v": PROTOCOL_VERSION, "op": op, "args": args or {}, "body": body_len}
            self.sent += send_header(self.sock, header)
            if body is not None:
                self.sent += send_body(self.sock, body)
            answer = recv_header(self.sock)
        except ssl.SSLError as exc:
            self.close()
            raise _explain_ssl(self.peer_id, exc) from exc
        except (ProtocolError, OSError) as exc:
            self.close()
            raise TransportError(f"la liaison avec « {self.peer_id} » a été interrompue ({exc})", "link") from exc
        if not answer.get("ok"):
            if answer.get("code") == "version":
                self.close()
                raise VersionError(f"« {self.peer_id} » n'utilise pas la même version de DFR "
                                   f"(protocole {answer.get('supported')} contre {PROTOCOL_VERSION}). "
                                   "Mettez à jour toutes les machines ensemble.", "version")
            extra = {k: v for k, v in answer.items() if k not in ("ok", "error", "code")}
            raise TransportError(answer.get("error") or "erreur distante", answer.get("code", "error"), **extra)
        return answer.get("result"), Body(self.sock, int(answer.get("body", 0)))

    def call(self, op: str, args: dict | None = None):
        result, body = self.request(op, args)
        if body.remaining:
            body.drain()
        return result
