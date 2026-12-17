"""Découverte des machines DFR du réseau local (annonces UDP multicast).

Une annonce ne contient que : identifiant du nœud, ports DFR, et « en attente d'appairage ». Jamais de nom de fichier,
de chemin ni de contenu. Elle ne donne aucune autorisation : seule la saisie du code appaire deux machines.
"""
from __future__ import annotations

import json
import socket
import struct
import threading

from .. import clock

TTL = 120
INTERVAL = 30
MAX_PACKET = 512


class Discovery:
    def __init__(self, config, pairing_active=lambda: False):
        self.config, self.pairing_active = config, pairing_active
        self._seen: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self.targets = [(config.discovery_group, config.discovery_port)]  # remplaçable (tests : boucle locale)

    # --- paquets --------------------------------------------------------------------
    def packet(self) -> bytes:
        return json.dumps({"dfr": 1, "node": self.config.node_id, "port": self.config.tls_port,
                           "pair_port": self.config.pair_port, "pairing": bool(self.pairing_active())},
                          separators=(",", ":")).encode()

    def handle(self, data: bytes, address: str) -> bool:
        """Retient une annonce valide d'une autre machine ; ignore tout le reste sans erreur."""
        if len(data) > MAX_PACKET:
            return False
        try:
            msg = json.loads(data)
            node, port, pair_port = str(msg["node"]), int(msg["port"]), int(msg["pair_port"])
            if msg.get("dfr") != 1 or not (1 <= port <= 65535 and 1 <= pair_port <= 65535):
                return False
        except (ValueError, KeyError, TypeError):
            return False
        import re
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", node) or node == self.config.node_id:
            return False
        with self._lock:
            if len(self._seen) >= 64 and node not in self._seen:
                return False
            self._seen[node] = {"node": node, "host": address, "port": port, "pair_port": pair_port,
                                "pairing": bool(msg.get("pairing")), "seen": clock.now()}
        return True

    def nodes(self) -> list[dict]:
        now = clock.now()
        with self._lock:
            for key in [k for k, v in self._seen.items() if now - v["seen"] > TTL]:
                del self._seen[key]
            return sorted((dict(v) for v in self._seen.values()), key=lambda v: v["node"])

    # --- réseau ---------------------------------------------------------------------
    def announce(self):
        if self._sock is None:
            return
        data = self.packet()
        for target in self.targets:
            try:
                self._sock.sendto(data, target)
            except OSError:
                pass  # réseau absent : on réessaiera à la prochaine annonce

    def start(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", self.config.discovery_port))
        except OSError as exc:
            sock.close()
            raise RuntimeError(f"découverte indisponible (port UDP {self.config.discovery_port}) : {exc.strerror or exc}") from exc
        try:  # sans multicast (conteneur, réseau filtré) la découverte reste utilisable en direct
            membership = struct.pack("4sl", socket.inet_aton(self.config.discovery_group), socket.INADDR_ANY)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)  # jamais au-delà du réseau local
        except OSError:
            pass
        sock.settimeout(1.0)
        self._sock = sock
        threading.Thread(target=self._loop, daemon=True, name="dfr-discovery").start()
        return sock.getsockname()[1]

    def _loop(self):
        last = -INTERVAL
        import time
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last >= INTERVAL:
                self.announce(); last = now
            try:
                data, (address, _port) = self._sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                return
            self.handle(data, address)

    def stop(self):
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
