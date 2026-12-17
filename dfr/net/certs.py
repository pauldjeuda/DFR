"""Certificats de nœud (auto-signés, ECDSA P-256). L'identité d'un nœud = empreinte SHA-256 de son certificat."""
from __future__ import annotations

import datetime
import hashlib
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def fingerprint_der(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def fingerprint_pem(pem: bytes | str) -> str:
    data = pem.encode() if isinstance(pem, str) else pem
    return fingerprint_der(x509.load_pem_x509_certificate(data).public_bytes(serialization.Encoding.DER))


def generate(node_id: str, cert_path: Path, key_path: Path, *, days: int = 3650, not_before=None) -> str:
    """Crée la paire clé/certificat (clé en 0600). Retourne l'empreinte."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id)])
    start = not_before or (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5))
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(start)
            .not_valid_after(start + datetime.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(key, hashes.SHA256()))
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return fingerprint_pem(cert_path.read_bytes())


def ensure(node_id: str, cert_path: Path, key_path: Path) -> str:
    """Génère les certificats s'ils n'existent pas ; ne remplace jamais une identité existante."""
    if cert_path.exists() and key_path.exists():
        return fingerprint_pem(cert_path.read_bytes())
    return generate(node_id, cert_path, key_path)
