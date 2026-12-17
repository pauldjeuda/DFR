"""Diagnostic de pare-feu : LECTURE SEULE. DFR ne modifie jamais le pare-feu ; il explique et propose la commande."""
from __future__ import annotations

import shutil
import socket
import subprocess
from pathlib import Path


def local_firewall() -> dict:
    """Pare-feu actif sur cette machine (ufw ou firewalld), sans droits particuliers."""
    try:
        text = Path("/etc/ufw/ufw.conf").read_text(encoding="utf-8")
        if any(line.strip().lower() == "enabled=yes" for line in text.splitlines()):
            return {"name": "ufw", "active": True}
    except OSError:
        pass
    if shutil.which("firewall-cmd"):
        try:
            out = subprocess.run(["firewall-cmd", "--state"], capture_output=True, text=True, timeout=3, check=False)
            if out.stdout.strip() == "running":
                return {"name": "firewalld", "active": True}
        except (OSError, subprocess.SubprocessError):
            pass
    return {"name": "", "active": False}


def allow_command(firewall: dict, ports: list[int]) -> str:
    """Commande à copier si l'utilisateur le décide (elle n'est jamais exécutée par DFR)."""
    if firewall.get("name") == "firewalld":
        return "sudo firewall-cmd --permanent " + " ".join(f"--add-port={p}/tcp" for p in ports) + " && sudo firewall-cmd --reload"
    return " && ".join(f"sudo ufw allow {p}/tcp" for p in ports)


def probe(host: str, port: int, timeout: float = 3.0) -> dict:
    """Teste l'accès TCP à un pair vu par la découverte. `state` : open | closed | filtered | unreachable."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"state": "open", "message": ""}
    except socket.timeout:
        return {"state": "filtered", "message": f"Aucune réponse de {host} sur le port {port} : un pare-feu bloque "
                "probablement la connexion (sur l'autre machine ou sur le réseau)."}
    except ConnectionRefusedError:
        return {"state": "closed", "message": f"{host} répond mais DFR n'écoute pas sur le port {port} : "
                "vérifiez que DFR est démarré sur cette machine."}
    except OSError as exc:
        return {"state": "unreachable", "message": f"{host} est injoignable ({exc.strerror or exc})."}
