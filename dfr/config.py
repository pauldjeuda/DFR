"""Validated INI configuration for a DFR node."""
from __future__ import annotations

import configparser
import json
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    node_id: str
    root: Path
    debounce_ms: int = 1000
    reconcile_interval_s: int = 300
    max_hash_size_mb: int = 100
    trash_retention_days: int = 7
    excludes: tuple[str, ...] = ("*.swp", "*.tmp", ".~lock.*")
    peers: dict[str, str] = field(default_factory=dict)
    tls_listen: str = "0.0.0.0"
    tls_port: int = 7420
    tls_cert: Path = Path("/var/lib/dfr/tls/node.crt")
    tls_key: Path = Path("/var/lib/dfr/tls/node.key")
    tls_peers_dir: Path = Path("/var/lib/dfr/tls/peers")
    max_parallel_transfers: int = 4
    pair_port: int = 7421
    discovery: bool = True
    discovery_group: str = "239.255.77.20"
    discovery_port: int = 7422
    paired: tuple = ()  # pairs ajoutés par appairage (fichiers <id>.json du dossier des certificats)
    log_level: str = "info"
    log_retention_days: int = 30
    bind: str = "127.0.0.1:8080"
    state_db: Path = Path("/var/lib/dfr/state.db")
    log_file: Path = Path("/var/log/dfr/dfr.log")
    socket: Path = Path("/run/dfr/dfr.sock")
    trash_dir: Path | None = None
    conflicts_dir: Path | None = None
    # [safety] — garde-fous de sécurité des données (chantier C1)
    max_delete_count: int = 100
    max_delete_percent: int = 30
    percent_min_files: int = 10
    require_mount: bool = False
    peer_stale_days: int = 30

    @classmethod
    def load(cls, filename: str | Path) -> "Config":
        parser = configparser.ConfigParser(interpolation=None, strict=True)
        path = Path(filename)
        with path.open(encoding="utf-8") as stream:
            parser.read_file(stream)
        for section in ("node", "sync", "logging", "web"):
            if not parser.has_section(section):
                raise ValueError(f"section [{section}] manquante")
        node_id = parser.get("node", "id").strip()
        root = Path(parser.get("node", "root")).expanduser()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", node_id):
            raise ValueError("[node] id doit être un identifiant simple")
        if not root.is_absolute():
            raise ValueError("[node] root doit être un chemin absolu")
        peers = {key.strip(): value.strip() for key, value in parser.items("peers")} if parser.has_section("peers") else {}
        if node_id in peers:
            raise ValueError("le nœud local ne peut pas être déclaré comme son propre pair")
        if len(peers) > 4:
            raise ValueError("DFR v1 accepte au maximum 4 pairs")
        for peer_id, target in peers.items():
            if not peer_id or not re.fullmatch(r"[A-Za-z0-9_.-]+", peer_id):
                raise ValueError(f"identifiant de pair invalide : {peer_id}")
            if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+@)?(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]{1,5})?", target):
                raise ValueError(f"déclaration de pair invalide : {peer_id}")
        debounce = parser.getint("sync", "debounce_ms", fallback=1000)
        interval = parser.getint("sync", "reconcile_interval_s", fallback=300)
        hash_limit = parser.getint("sync", "max_hash_size_mb", fallback=100)
        retention = parser.getint("sync", "trash_retention_days", fallback=7)
        if min(debounce, interval, hash_limit, retention) < 1:
            raise ValueError("les seuils [sync] doivent être supérieurs à zéro")
        excludes = tuple(x.strip() for x in parser.get("sync", "exclude", fallback="*.swp, *.tmp, .~lock.*").split(",") if x.strip())
        tls_port = parser.getint("tls", "port", fallback=7420)
        if not 1 <= tls_port <= 65535: raise ValueError("[tls] port invalide")
        parallel = parser.getint("sync", "max_parallel_transfers", fallback=4)
        if parallel < 1: raise ValueError("[sync] max_parallel_transfers doit être supérieur à zéro")
        pair_port = parser.getint("tls", "pair_port", fallback=7421)
        discovery_port = parser.getint("discovery", "port", fallback=7422)
        if not (1 <= pair_port <= 65535 and 1 <= discovery_port <= 65535):
            raise ValueError("port invalide dans [tls] pair_port ou [discovery] port")
        tls_paths = {name: Path(parser.get("tls", name, fallback=default)).expanduser() for name, default in (
            ("cert", "/var/lib/dfr/tls/node.crt"), ("key", "/var/lib/dfr/tls/node.key"), ("peers_dir", "/var/lib/dfr/tls/peers"))}
        if any(not p.is_absolute() for p in tls_paths.values()):
            raise ValueError("les chemins [tls] doivent être absolus")
        state_db = Path(parser.get("node", "state_db", fallback="/var/lib/dfr/state.db")).expanduser()
        log_file = Path(parser.get("logging", "file", fallback="/var/log/dfr/dfr.log")).expanduser()
        control_socket = Path(parser.get("web", "socket", fallback="/run/dfr/dfr.sock")).expanduser()
        if any(not p.is_absolute() for p in (state_db, log_file, control_socket)):
            raise ValueError("les chemins node.state_db, logging.file et web.socket doivent être absolus")
        log_level = parser.get("logging", "level", fallback="info").lower()
        if log_level not in {"debug", "info", "warning", "error"}:
            raise ValueError("[logging] level doit être debug, info, warning ou error")
        bind = parser.get("web", "bind", fallback="127.0.0.1:8080")
        host, separator, port_text = bind.rpartition(":")
        if not separator or not host.strip("[]") or not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
            raise ValueError("web.bind doit être hôte:port")
        log_retention = parser.getint("logging", "retention_days", fallback=30)
        if log_retention < 1: raise ValueError("logging.retention_days doit être supérieur à zéro")
        safety = {"max_delete_count": 100, "max_delete_percent": 30, "percent_min_files": 10, "peer_stale_days": 30}
        for key in safety:
            safety[key] = parser.getint("safety", key, fallback=safety[key])
        if safety["max_delete_count"] < 1 or safety["peer_stale_days"] < 1 or safety["percent_min_files"] < 1:
            raise ValueError("[safety] : max_delete_count, percent_min_files et peer_stale_days doivent être supérieurs à zéro")
        if not 1 <= safety["max_delete_percent"] <= 100:
            raise ValueError("[safety] max_delete_percent doit être compris entre 1 et 100")
        require_mount = parser.getboolean("safety", "require_mount", fallback=False)
        peers_dir = tls_paths["peers_dir"]
        paired = []
        if peers_dir.is_dir():
            for item in sorted(peers_dir.glob("*.json")):
                try:
                    info = json.loads(item.read_text(encoding="utf-8"))
                    pid, host, port = item.stem, str(info["host"]), int(info["port"])
                    if (re.fullmatch(r"[A-Za-z0-9_.-]+", pid) and pid != node_id and pid not in peers
                            and (peers_dir / f"{pid}.crt").exists() and 1 <= port <= 65535
                            and re.fullmatch(r"[A-Za-z0-9.:-]+", host) and len(peers) < 4):
                        peers[pid] = f"{host}:{port}" if ":" not in host else f"[{host}]:{port}"
                        paired.append(pid)
                except (OSError, ValueError, KeyError, TypeError):
                    continue  # fichier d'appairage illisible : le pair est ignoré
        return cls(
            node_id=node_id, root=root, debounce_ms=debounce,
            reconcile_interval_s=interval, max_hash_size_mb=hash_limit,
            trash_retention_days=retention, excludes=excludes, peers=peers,
            log_level=log_level,
            log_retention_days=log_retention,
            bind=bind,
            state_db=state_db,
            log_file=log_file,
            socket=control_socket,
            trash_dir=root / ".dfr" / "trash", conflicts_dir=root / ".dfr" / "conflicts",
            require_mount=require_mount, **safety,
            tls_listen=parser.get("tls", "listen", fallback="0.0.0.0"), tls_port=tls_port,
            tls_cert=tls_paths["cert"], tls_key=tls_paths["key"], tls_peers_dir=tls_paths["peers_dir"],
            max_parallel_transfers=parallel, pair_port=pair_port, paired=tuple(paired),
            discovery=parser.getboolean("discovery", "enabled", fallback=True),
            discovery_group=parser.get("discovery", "group", fallback="239.255.77.20"), discovery_port=discovery_port,
        )
