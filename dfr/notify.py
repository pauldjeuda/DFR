"""Notifications de bureau (`dfr-notify`, lancé à l'ouverture de session) : seulement ce qui demande l'attention.

Messages en langage simple. Pas de vocabulaire technique. Aucune donnée ne quitte la machine.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time

from .cli import local_control
from .config import Config


def observe(config) -> dict:
    """État utile aux notifications ; ne lève jamais (service arrêté = information en soi)."""
    try:
        status = local_control(config, "status")
        peers = local_control(config, "peers")
        conflicts = local_control(config, "conflicts")
    except Exception:  # noqa: BLE001
        return {"running": False}
    return {"running": True, "state": status.get("state"), "pending": status.get("pending_deletions", 0),
            "offline": sorted(p["id"] for p in peers if not p.get("reachable", True) and not p.get("stale")),
            "stale": sorted(p["id"] for p in peers if p.get("stale")),
            "conflicts": sum(1 for c in conflicts if c.get("status", "open") == "open")}


def messages(prev: dict | None, cur: dict) -> list[tuple[str, str]]:
    """Nouveautés entre deux observations. (titre, texte) ; vide si rien de neuf."""
    prev = prev or {"running": True, "state": "ok", "pending": 0, "offline": [], "stale": [], "conflicts": 0}
    out = []
    if not cur.get("running"):
        if prev.get("running"):
            out.append(("DFR est arrêté", "Vos fichiers ne sont plus synchronisés. Il redémarrera tout seul ; "
                        "si cela dure, redémarrez l'ordinateur."))
        return out
    if cur["state"] == "root_unavailable" and prev.get("state") != "root_unavailable":
        out.append(("Dossier DFR introuvable", "DFR a mis la synchronisation en pause pour ne rien effacer. "
                    "Vérifiez que le disque ou le dossier est bien branché."))
    if cur["pending"] and cur["pending"] > prev.get("pending", 0):
        out.append(("Beaucoup de fichiers vont être supprimés", "DFR attend votre accord avant de les supprimer. "
                    "Ouvrez DFR pour vérifier."))
    for peer in sorted(set(cur["offline"]) - set(prev.get("offline", []))):
        out.append((f"« {peer} » est injoignable", "Les modifications seront envoyées dès qu'elle sera de nouveau allumée."))
    for peer in sorted(set(cur["stale"]) - set(prev.get("stale", []))):
        out.append((f"« {peer} » est absente depuis longtemps", "Ses fichiers seront vérifiés avec vous à son retour."))
    if cur["conflicts"] > prev.get("conflicts", 0):
        out.append(("Un fichier a été modifié à deux endroits", "Les deux versions sont conservées. Ouvrez DFR pour choisir."))
    return out


def send(title: str, body: str) -> None:
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-a", "DFR", "-i", "dfr", title, body], check=False)
    else:
        print(f"{title} — {body}", flush=True)


def main(argv=None) -> int:
    path = (argv or sys.argv[1:] or ["/etc/dfr/dfr.conf"])[0]
    try:
        config = Config.load(path)
    except Exception as exc:  # noqa: BLE001
        print(f"dfr-notify : configuration illisible ({exc})", file=sys.stderr)
        return 1
    previous = None
    while True:
        current = observe(config)
        if previous is not None:  # pas de rafale de notifications au démarrage de la session
            for title, body in messages(previous, current):
                send(title, body)
        previous = current
        time.sleep(15)


if __name__ == "__main__":
    raise SystemExit(main())
