"""SPAKE2 sur P-256 : accord de clé à partir d'un code court (6 chiffres) sans l'exposer à une attaque hors ligne.

Un attaquant qui écoute ou s'interpose ne peut tester qu'**un seul** code par tentative en ligne (le serveur limite les
essais) ; il ne peut pas retrouver les 10^6 codes en calculant à l'avance, contrairement à un simple HMAC du code.
Arithmétique en Python pur (quelques millisecondes par multiplication) : aucune dépendance supplémentaire.
Les points M et N sont dérivés par hachage vers la courbe (« nothing up my sleeve », logarithme discret inconnu).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets

P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
     0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
INF = None


def _on_curve(pt) -> bool:
    x, y = pt
    return (y * y - (x * x * x + A * x + B)) % P == 0


def add(p1, p2):
    if p1 is INF:
        return p2
    if p2 is INF:
        return p1
    (x1, y1), (x2, y2) = p1, p2
    if x1 == x2:
        if (y1 + y2) % P == 0:
            return INF
        lam = (3 * x1 * x1 + A) * pow(2 * y1, -1, P) % P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (lam * lam - x1 - x2) % P
    return x3, (lam * (x1 - x3) - y1) % P


def neg(pt):
    return INF if pt is INF else (pt[0], (-pt[1]) % P)


def mul(k: int, pt):
    k %= N_ORDER
    result, addend = INF, pt
    while k:
        if k & 1:
            result = add(result, addend)
        addend = add(addend, addend)
        k >>= 1
    return result


def hash_to_point(seed: bytes):
    counter = 0
    while True:
        x = int.from_bytes(hashlib.sha256(seed + counter.to_bytes(4, "big")).digest(), "big") % P
        rhs = (x * x * x + A * x + B) % P
        y = pow(rhs, (P + 1) // 4, P)  # P ≡ 3 (mod 4)
        if y * y % P == rhs:
            return x, y
        counter += 1


M = hash_to_point(b"DFR SPAKE2 P-256 M v1")
N = hash_to_point(b"DFR SPAKE2 P-256 N v1")


def encode(pt) -> bytes:
    return b"\x04" + pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big")


def decode(raw: bytes):
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("point invalide")
    pt = (int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big"))
    if pt[0] >= P or pt[1] >= P or not _on_curve(pt):
        raise ValueError("point invalide")
    return pt


class Spake2:
    """role = « client » (celui qui saisit le code) ou « serveur » (celui qui l'affiche)."""

    def __init__(self, role: str, code: str, client_id: str = "", server_id: str = ""):
        if role not in ("client", "serveur"):
            raise ValueError("rôle invalide")
        self.role, self.ids = role, (client_id, server_id)
        self.w = int.from_bytes(hashlib.sha256(b"DFR-pairing\0" + code.encode()).digest(), "big") % N_ORDER
        self._secret = secrets.randbelow(N_ORDER - 1) + 1
        mask = M if role == "client" else N
        self.message = encode(add(mul(self._secret, G), mul(self.w, mask)))
        self.key: bytes | None = None
        self._transcript = b""

    def finish(self, peer_message: bytes) -> None:
        peer = decode(peer_message)
        other_mask = N if self.role == "client" else M
        unmasked = add(peer, neg(mul(self.w, other_mask)))
        if unmasked is INF:
            raise ValueError("message invalide")
        shared = mul(self._secret, unmasked)
        if shared is INF:
            raise ValueError("message invalide")
        mine, theirs = self.message, peer_message
        x_msg, y_msg = (mine, theirs) if self.role == "client" else (theirs, mine)
        tt = hashlib.sha256(b"|".join([self.ids[0].encode(), self.ids[1].encode(), x_msg, y_msg, encode(shared),
                                       self.w.to_bytes(32, "big")])).digest()
        self.key = tt
        self._transcript = x_msg + y_msg

    def _mac(self, label: bytes, data: bytes = b"") -> bytes:
        assert self.key is not None
        return hmac.new(self.key, label + b"\0" + self._transcript + data, hashlib.sha256).digest()

    def confirmation(self, data: bytes = b"") -> bytes:
        """Preuve que cette extrémité connaît le code (et lie `data`, p. ex. l'empreinte de son certificat)."""
        return self._mac(b"confirm-" + self.role.encode(), data)

    def verify(self, proof: bytes, data: bytes = b"") -> bool:
        other = b"serveur" if self.role == "client" else b"client"
        return hmac.compare_digest(proof, self._mac(b"confirm-" + other, data))
