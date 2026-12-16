"""Chantier C5 : installation sans configuration (lanceur, notifications, fichiers du paquet)."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from dfr import launcher, notify
from dfr.config import Config

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "packaging"


# --- configuration par défaut ----------------------------------------------------------------------

def test_default_config_is_valid_and_contains_only_one_placeholder(tmp_path):
    text = (PKG / "dfr.conf.default").read_text()
    assert text.count("@NODE_ID@") == 1
    conf = tmp_path / "dfr.conf"
    conf.write_text(text.replace("@NODE_ID@", "salon"))
    config = Config.load(conf)
    assert (config.node_id, str(config.root), config.bind, config.peers) == ("salon", "/srv/dfr/data", "127.0.0.1:8080", {})
    assert config.discovery and config.tls_port == 7420 and config.pair_port == 7421


def test_web_interface_is_not_reachable_from_the_network_by_default():
    assert re.search(r"^bind = 127\.0\.0\.1:\d+$", (PKG / "dfr.conf.default").read_text(), re.M)


# --- postinst ---------------------------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("sh"), reason="sh requis")
def test_maintainer_scripts_are_valid_posix_sh():
    for name in ("dfr.postinst", "dfr.prerm", "dfr.postrm"):
        assert subprocess.run(["sh", "-n", str(PKG / "debian" / name)]).returncode == 0
        assert (PKG / "debian" / name).read_text().startswith("#!/bin/sh")


def test_postinst_is_non_interactive_and_never_touches_user_data():
    post = (PKG / "debian" / "dfr.postinst").read_text()
    assert "read " not in post.replace("read -r", "") and "passwd" not in post.replace("getent passwd", "")
    assert "rm -" not in post and "sudo" not in post
    assert "[ ! -f /etc/dfr/dfr.conf ]" in post  # configuration existante conservée
    assert "2775" in post and "/usr/sbin/nologin" in post
    postrm = (PKG / "debian" / "dfr.postrm").read_text()
    assert "/srv/dfr" not in postrm.replace("# Le dossier partagé /srv/dfr/data", "")  # jamais supprimé


# --- unités systemd -----------------------------------------------------------------------------------

@pytest.mark.parametrize("unit", ["dfr.service", "dfr.dfr-web.service"])
def test_units_are_hardened_and_restart_automatically(unit):
    text = (PKG / "debian" / unit).read_text()
    for directive in ("NoNewPrivileges=true", "ProtectSystem=strict", "ProtectHome=true", "PrivateTmp=true",
                      "PrivateDevices=true", "ProtectKernelTunables=true", "ProtectKernelModules=true",
                      "ProtectControlGroups=true", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
                      "RestrictNamespaces=true", "LockPersonality=true", "CapabilityBoundingSet=",
                      "SystemCallFilter=@system-service", "Restart=always", "User=dfr", "UMask=0002"):
        assert directive in text, directive
    assert "User=root" not in text


def test_units_verify_with_systemd_analyze(tmp_path):
    if not shutil.which("systemd-analyze"):
        pytest.skip("systemd-analyze absent")
    out = subprocess.run(["systemd-analyze", "verify", str(PKG / "debian" / "dfr.service"),
                          str(PKG / "debian" / "dfr.dfr-web.service")], capture_output=True, text=True)
    problems = [line for line in out.stderr.splitlines()
                if line and "not executable" not in line and "IPv6" not in line and "dfrd" not in line]
    assert not [p for p in problems if "Unknown key" in p or "Failed" in p or "invalid" in p.lower()], problems


# --- fichiers de bureau ----------------------------------------------------------------------------------

def test_desktop_files_are_valid():
    if not shutil.which("desktop-file-validate"):
        pytest.skip("desktop-file-validate absent")
    for name in ("dfr.desktop", "dfr-notify.desktop"):
        out = subprocess.run(["desktop-file-validate", str(PKG / "desktop" / name)], capture_output=True, text=True)
        assert out.returncode == 0, out.stdout + out.stderr
    assert "Name=DFR" in (PKG / "desktop" / "dfr.desktop").read_text()
    assert (ROOT / "design" / "icones" / "dfr.svg").exists()


def test_rules_install_everything_the_user_needs():
    rules = (PKG / "debian" / "rules").read_text()
    for needle in ("dfr-open", "dfr-notify", "dfr.desktop", "dfr-notify.desktop", "dfr.svg", "dfr.conf.default", "dfr/net"):
        assert needle in rules, needle
    control = (PKG / "debian" / "control").read_text()
    assert "python3-cryptography" in control and "python3 (>= 3.10)" in control


# --- lanceur ------------------------------------------------------------------------------------------------

def test_launcher_creates_link_and_never_overwrites(tmp_path):
    shared = tmp_path / "shared"; shared.mkdir()
    home = tmp_path / "home"; home.mkdir()
    assert launcher.ensure_link(home, shared) == "created" and (home / "DFR").resolve() == shared.resolve()
    assert launcher.ensure_link(home, shared) == "exists"
    other = tmp_path / "other"; other.mkdir()
    (home / "DFR").unlink(); (home / "DFR").symlink_to(other)
    assert launcher.ensure_link(home, shared) == "conflict" and (home / "DFR").resolve() == other.resolve()
    (home / "DFR").unlink(); (home / "DFR").write_text("mes notes")
    assert launcher.ensure_link(home, shared) == "conflict" and (home / "DFR").read_text() == "mes notes"
    (home / "DFR").unlink(); (home / "DFR").mkdir(); (home / "DFR" / "x").write_text("1")
    assert launcher.ensure_link(home, shared) == "conflict" and (home / "DFR" / "x").exists()


def test_launcher_messages_are_plain_french_without_jargon(tmp_path):
    notes = launcher.diagnose(tmp_path, in_group=False, configured=True, link="created")
    assert len(notes) == 1 and "session" in notes[0]
    notes += launcher.diagnose(tmp_path, in_group=False, configured=False, link="conflict")
    assert launcher.diagnose(tmp_path, in_group=True, configured=True, link="exists") == []
    for text in notes:
        assert not re.search(r"sudo|rsync|daemon|tombstone|SHA|groupe dfr\b.*chmod", text)


def test_launcher_main_without_desktop_tools_prints_address(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "SHARED_ROOT", tmp_path / "absent")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert launcher.main([]) == 0
    captured = capsys.readouterr()
    assert "127.0.0.1" in captured.out and "n'est pas correctement installé" in captured.err


# --- notifications ------------------------------------------------------------------------------------------------

BASE = {"running": True, "state": "ok", "pending": 0, "offline": [], "stale": [], "conflicts": 0}


def test_notifications_only_for_new_events():
    assert notify.messages(BASE, BASE) == []
    titles = lambda cur, prev=BASE: [t for t, _ in notify.messages(prev, {**BASE, **cur})]  # noqa: E731
    assert titles({"state": "root_unavailable"}) == ["Dossier DFR introuvable"]
    assert titles({"state": "root_unavailable"}, {**BASE, "state": "root_unavailable"}) == []
    assert titles({"pending": 120}) == ["Beaucoup de fichiers vont être supprimés"]
    assert titles({"offline": ["portable"]}) == ["« portable » est injoignable"]
    assert titles({"offline": ["portable"]}, {**BASE, "offline": ["portable"]}) == []
    assert titles({"stale": ["vieux"]}) == ["« vieux » est absente depuis longtemps"]
    assert titles({"conflicts": 1}) == ["Un fichier a été modifié à deux endroits"]
    assert notify.messages(BASE, {"running": False})[0][0] == "DFR est arrêté"
    assert notify.messages({"running": False}, {"running": False}) == []


def test_notification_texts_use_no_technical_vocabulary():
    cases = [{"state": "root_unavailable"}, {"pending": 5}, {"offline": ["a"]}, {"stale": ["a"]}, {"conflicts": 2}]
    texts = [t + " " + b for c in cases for t, b in notify.messages(BASE, {**BASE, **c})]
    texts += [t + " " + b for t, b in notify.messages(BASE, {"running": False})]
    assert texts and not [t for t in texts if re.search(r"rsync|tombstone|daemon|SHA|TLS|systemd|socket|inotify", t, re.I)]


def test_observe_returns_not_running_when_service_is_down(tmp_path):
    from dfr.config import Config
    conf = tmp_path / "c.conf"
    conf.write_text((PKG / "dfr.conf.default").read_text().replace("@NODE_ID@", "x").replace("/run/dfr/dfr.sock", f"{tmp_path}/none.sock"))
    assert notify.observe(Config.load(conf)) == {"running": False}
