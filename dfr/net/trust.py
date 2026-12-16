"""Appairage : seuls les nœuds dont le certificat est dans `tls_peers_dir` sont acceptés.

Identité d'un nœud = empreinte SHA-256 de son certificat. Un fichier `<id>.crt` par pair.
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path

from . import certs


class TrustStore:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._lock = threading.Lock()
        self._sig = None
        self._cache: tuple[dict[str, str], str] = ({}, "")

    def _scan(self):
        by_fp, pems = {}, []
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("*.crt")):
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", path.stem):
                    continue
                try:
                    pem = path.read_text(encoding="ascii")
                    by_fp[certs.fingerprint_pem(pem)] = path.stem
                    pems.append(pem)
                except (OSError, ValueError, UnicodeDecodeError):
                    continue  # fichier illisible : ce pair n'est pas de confiance
        return by_fp, "\n".join(pems)

    def snapshot(self) -> tuple[dict[str, str], str]:
        """(empreinte → id du pair, PEM concaténés), relu seulement si le dossier a changé."""
        try:
            sig = tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in sorted(self.directory.glob("*.crt")))
        except OSError:
            sig = ()
        with self._lock:
            if sig != self._sig:
                self._cache, self._sig = self._scan(), sig
            return self._cache

    def peer_pem(self, peer_id: str) -> str | None:
        path = self.directory / f"{peer_id}.crt"
        try:
            return path.read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            return None

    def add(self, peer_id: str, pem: str) -> str:
        """Enregistre le certificat d'un pair (après appairage). Retourne l'empreinte."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", peer_id):
            raise ValueError("identifiant de pair invalide")
        fp = certs.fingerprint_pem(pem)  # lève ValueError si ce n'est pas un certificat
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.directory / f".{peer_id}.tmp"
        tmp.write_text(pem, encoding="ascii")
        os.replace(tmp, self.directory / f"{peer_id}.crt")
        return fp

    def set_address(self, peer_id: str, host: str, port: int) -> None:
        """Adresse d'un pair appairé (utilisée si le pair n'est pas déclaré dans dfr.conf)."""
        import json
        tmp = self.directory / f".{peer_id}.json.tmp"
        tmp.write_text(json.dumps({"host": host, "port": int(port)}), encoding="utf-8")
        os.replace(tmp, self.directory / f"{peer_id}.json")

    def remove(self, peer_id: str) -> bool:
        """Révoque un pair : son certificat n'est plus accepté dès la prochaine connexion."""
        found = False
        for suffix in (".crt", ".json", ".paused"):
            try:
                (self.directory / f"{peer_id}{suffix}").unlink()
                found = found or suffix == ".crt"
            except FileNotFoundError:
                pass
        return found

    def is_paused(self, peer_id: str) -> bool:
        return (self.directory / f"{peer_id}.paused").exists()

    def set_paused(self, peer_id: str, paused: bool) -> None:
        marker = self.directory / f"{peer_id}.paused"
        if paused:
            self.directory.mkdir(parents=True, exist_ok=True)
            marker.write_text("1")
        else:
            marker.unlink(missing_ok=True)

    def paired(self) -> dict[str, str]:
        """id du pair → empreinte de son certificat."""
        return {peer: fp for fp, peer in self.snapshot()[0].items()}
