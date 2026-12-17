"""Lanceur « DFR » du menu des applications (`dfr-open`) : prépare le dossier ~/DFR puis ouvre l'interface.

Aucun mot de passe, aucune commande à taper : tout ce qui demande des droits d'administrateur est fait à l'installation.
"""
from __future__ import annotations

import grp
import os
import shutil
import subprocess
import sys
from pathlib import Path

SHARED_ROOT = Path("/srv/dfr/data")
DEFAULT_URL = "http://127.0.0.1:8080/"


def ensure_link(home: Path, target: Path = SHARED_ROOT, name: str = "DFR") -> str:
    """Crée ~/DFR → dossier partagé. Retourne created | exists | conflict (jamais d'écrasement)."""
    link = home / name
    if link.is_symlink():
        return "exists" if link.resolve() == target.resolve() else "conflict"
    if link.exists():
        return "conflict"
    link.symlink_to(target)
    return "created"


def user_in_group(group: str = "dfr", groups_of_process=None) -> bool:
    ids = os.getgroups() if groups_of_process is None else groups_of_process
    try:
        return grp.getgrnam(group).gr_gid in ids
    except KeyError:
        return False


def group_is_configured(group: str = "dfr", user: str | None = None) -> bool:
    """Le compte appartient au groupe (même si la session en cours ne le sait pas encore)."""
    try:
        entry = grp.getgrnam(group)
    except KeyError:
        return False
    return (user or os.environ.get("USER", "")) in entry.gr_mem


def web_url(config_path: str = "/etc/dfr/dfr.conf") -> str:
    try:
        from .config import Config
        return "http://" + Config.load(config_path).bind + "/"
    except Exception:  # noqa: BLE001 - illisible : valeur par défaut
        return DEFAULT_URL


def diagnose(home: Path, *, in_group: bool, configured: bool, link: str) -> list[str]:
    """Messages en français simple à montrer à l'utilisateur (liste vide = tout va bien)."""
    notes = []
    if link == "conflict":
        notes.append("Un élément nommé « DFR » existe déjà dans votre dossier personnel : DFR n'y a rien modifié. "
                     "Renommez-le pour obtenir le raccourci.")
    if not in_group:
        if configured:
            notes.append("Votre compte vient d'être autorisé à utiliser DFR. Fermez votre session puis rouvrez-la "
                         "une fois pour pouvoir enregistrer des fichiers dans le dossier DFR.")
        else:
            notes.append("Votre compte n'est pas encore autorisé à utiliser DFR. Demandez à la personne qui administre "
                         "l'ordinateur de l'ajouter au groupe « dfr ».")
    return notes


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    home = Path.home()
    link = ensure_link(home) if SHARED_ROOT.exists() else "missing"
    notes = diagnose(home, in_group=user_in_group(), configured=group_is_configured(), link=link)
    if link == "missing":
        notes.append("Le dossier partagé n'existe pas : DFR n'est pas correctement installé.")
    for note in notes:
        print(note, file=sys.stderr)
        if shutil.which("notify-send"):
            subprocess.run(["notify-send", "-a", "DFR", "DFR", note], check=False)
    opener = shutil.which("xdg-open")
    target = str(home / "DFR") if "--dossier" in args else web_url()
    if opener:
        subprocess.Popen([opener, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        print(f"Ouvrez {target} dans votre navigateur.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
