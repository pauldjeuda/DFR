"""API de l'interface DFR (chantier C6) : profil, appareils, appairage, versions, sécurité, paramètres, flux d'événements."""
from __future__ import annotations

import configparser
import filecmp
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import stat as statmod
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from flask import Response, jsonify, redirect, render_template, request
from markupsafe import Markup, escape

from . import __version__, clock
from .config import Config
from .net import certs
from .net.trust import TrustStore

COLORS = ("#14201A", "#2F6F54", "#3D6B8C", "#8A4B06", "#7A4B7A")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SSE_SLOTS = threading.BoundedSemaphore(3)
SSE_MAX_SECONDS = 55


def _atomic_write(path: Path, text: str, mode=0o640):
    fd, tmp = tempfile.mkstemp(prefix=".dfr-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


class Store:
    """Profil de la machine (un seul, pas de mot de passe) et noms d'affichage des appareils."""

    def __init__(self, config):
        self.dir = config.state_db.parent
        self.path = self.dir / "profile.json"

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, data: dict):
        self.dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=1), 0o640)

    def secret(self) -> bytes:
        path = self.dir / "web-secret"
        try:
            return path.read_bytes()
        except OSError:
            self.dir.mkdir(parents=True, exist_ok=True)
            value = secrets.token_hex(32).encode()
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out:
                    out.write(value)
            except FileExistsError:
                return path.read_bytes()
            return value


def clean_name(value, label, maxlen=40):
    if not isinstance(value, str):
        raise ValueError(f"{label} invalide")
    value = " ".join(value.split())
    if not value or len(value) > maxlen or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} : entre 1 et {maxlen} caractères")
    return value


def register(app, config, config_file: Path, control_fn):
    """`control_fn()` renvoie la fonction de contrôle à jour (permet aux tests de la remplacer)."""
    store = Store(config)
    secret = store.secret()
    trust = TrustStore(config.tls_peers_dir)

    def control(command, args=None):
        return control_fn()(config, command, args)

    def csrf_token() -> str:
        return hmac.new(secret, b"dfr-csrf", hashlib.sha256).hexdigest()

    def network_open() -> bool:
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(config_file, encoding="utf-8")
        return parser.getboolean("web", "network_access", fallback=False)

    # --- protections : Host, Origin, jeton -----------------------------------------------------------------
    @app.before_request
    def guard():
        host = request.host
        name = host.rpartition(":")[0].strip("[]") if (host.count(":") == 1 or host.startswith("[")) else host.strip("[]")
        if host.startswith("[") and "]" in host:
            name = host[1:host.index("]")]
        allowed = name in LOOPBACK
        if not allowed and network_open():
            allowed = bool(re.fullmatch(r"[0-9.]+|[0-9a-fA-F:]+", name)) or name == socket.gethostname()
        if not allowed:
            return jsonify({"error": "adresse non autorisée"}), 403
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            if request.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
                return jsonify({"error": "requête intersite refusée"}), 403
            origin = request.headers.get("Origin")
            if origin:
                parsed = urlsplit(origin)
                if parsed.scheme not in {"http", "https"} or parsed.netloc.casefold() != request.host.casefold():
                    return jsonify({"error": "origine non autorisée"}), 403
            token = request.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(token, csrf_token()):
                return jsonify({"error": "jeton de sécurité manquant ou invalide : rechargez la page"}), 403
        return None

    @app.after_request
    def headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Content-Security-Policy",
                                    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                    "script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    # --- pages ------------------------------------------------------------------------------------------------------
    def icon(name, cls=""):
        return Markup(f'<svg class="i {escape(cls)}" aria-hidden="true"><use href="#i-{escape(name)}"/></svg>')

    app.jinja_env.globals.update(icon=icon, csrf_token=csrf_token)
    pages = {"/": ("accueil", "accueil.html", 0), "/appareils": ("appareils", "appareils.html", 0),
             "/fichiers": ("fichiers", "fichiers.html", 0), "/activite": ("activite", "activite.html", 0),
             "/conflits": ("conflits", "conflits.html", 0), "/securite": ("securite", "securite.html", 0),
             "/ajouter": ("ajouter", "ajouter.html", 0), "/suppression": ("suppression", "securite.html", 0),
             "/profil": ("profil", "profil.html", 0), "/parametres": ("parametres", "parametres.html", 0),
             "/etats": ("etats", "etats.html", 0), "/bienvenue": ("bienvenue", "bienvenue.html", 1),
             "/assistant/dossier": ("assistant-dossier", "assistant_dossier.html", 2),
             "/assistant/appareils": ("assistant-appareils", "assistant_appareils.html", 3)}

    def make_page(path, page, template, step):
        def view():
            if not step and not store.load().get("name") and path != "/etats":
                return redirect("/bienvenue")  # premier lancement : l'assistant d'abord
            return render_template(template, page=page, step=step)
        view.__name__ = "page_" + page.replace("-", "_")
        app.add_url_rule(path, view_func=view, methods=["GET"])

    for path, (page, template, step) in pages.items():
        make_page(path, page, template, step)

    # --- session et profil ---------------------------------------------------------------------------------
    def fingerprint() -> str:
        try:
            return certs.fingerprint_pem(config.tls_cert.read_text(encoding="ascii"))
        except (OSError, ValueError):
            return ""

    def profile_view():
        data = store.load()
        return {"name": data.get("name", ""), "color": data.get("color", COLORS[1]), "language": "fr",
                "notifications": bool(data.get("notifications", True)), "autostart": bool(data.get("autostart", True)),
                "computer_name": data.get("computer_name") or config.node_id, "configured": bool(data.get("name")),
                "cert_id": fingerprint()}

    @app.get("/api/session")
    def session():
        return jsonify({"csrf": csrf_token(), "profile": profile_view(), "node": config.node_id})

    @app.get("/api/profile")
    def get_profile():
        return jsonify(profile_view())

    @app.put("/api/profile")
    def put_profile():
        body = request.get_json(force=True, silent=True) or {}
        data = store.load()
        try:
            if "name" in body:
                data["name"] = clean_name(body["name"], "nom")
            if "color" in body:
                if body["color"] not in COLORS:
                    raise ValueError("couleur invalide")
                data["color"] = body["color"]
            if "computer_name" in body:
                data["computer_name"] = clean_name(body["computer_name"], "nom de l'ordinateur", 60)
            for key in ("notifications", "autostart"):
                if key in body:
                    if not isinstance(body[key], bool):
                        raise ValueError(f"{key} invalide")
                    data[key] = body[key]
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        store.save(data)
        return jsonify(profile_view())

    @app.post("/api/profile/reset")
    def reset_profile():
        data = store.load()
        store.save({"device_names": data.get("device_names", {})})  # seul le profil est réinitialisé : jamais les fichiers
        return jsonify(profile_view())

    # --- état général ----------------------------------------------------------------------------------------------
    def snapshot():
        status = control("status")
        try:
            summary = control("summary")
        except (RuntimeError, ValueError):
            summary = {}
        return {**status, "summary": summary, "profile": {"name": store.load().get("name", "")}}

    @app.get("/api/status")
    def status():
        return jsonify(snapshot())

    @app.post("/api/sync/<action>")
    def sync_action(action):
        if action not in {"pause", "resume", "resync"}:
            return jsonify({"error": "action invalide"}), 404
        return jsonify(control(action))

    @app.get("/api/events")
    def events():
        """Flux d'événements (SSE) : un instantané à chaque changement. Borné pour ne pas épuiser les fils d'exécution."""
        if not SSE_SLOTS.acquire(blocking=False):
            return jsonify({"error": "trop d'onglets ouverts"}), 429

        def stream():
            try:
                last, start = None, time.monotonic()
                yield "retry: 3000\n\n"
                while time.monotonic() - start < SSE_MAX_SECONDS:
                    try:
                        data = json.dumps(snapshot(), ensure_ascii=False, sort_keys=True)
                    except (OSError, RuntimeError):
                        data = json.dumps({"state": "service_unavailable"})
                    if data != last:
                        yield f"event: status\ndata: {data}\n\n"
                        last = data
                    else:
                        yield ": ping\n\n"
                    time.sleep(2)
            finally:
                SSE_SLOTS.release()
        return Response(stream(), mimetype="text/event-stream", headers={"X-Accel-Buffering": "no"})

    # --- appareils --------------------------------------------------------------------------------------------------
    def device_names():
        return store.load().get("device_names", {})

    @app.get("/api/devices")
    def devices():
        try:
            peers = control("peers")
        except (OSError, RuntimeError):
            peers = []
        names, out = device_names(), []
        for peer in peers:
            pid = peer["id"]
            if trust.is_paused(pid):
                state = "paused"
            elif peer.get("stale"):
                state = "review"
            elif peer.get("reachable"):
                state = "online"
            else:
                state = "offline"
            out.append({"id": pid, "name": names.get(pid, pid), "state": state, "last_seen": peer.get("last_success"),
                        "error": "" if state == "online" else (peer.get("probe_error") or peer.get("last_error") or ""),
                        "clock_delta": peer.get("clock_delta_live")})
        try:
            nearby = [n for n in control("discover")["nodes"] if not n["paired"]]
        except (OSError, RuntimeError, KeyError):
            nearby = []
        firewall = None
        try:
            firewall = control("firewall")
        except (OSError, RuntimeError):
            pass
        return jsonify({"items": out, "nearby": nearby, "firewall": firewall})

    def known(peer_id):
        return peer_id in trust.paired() or peer_id in config.peers

    @app.put("/api/devices/<peer_id>")
    def rename_device(peer_id):
        if not known(peer_id):
            return jsonify({"error": "appareil inconnu"}), 404
        try:
            name = clean_name((request.get_json(force=True, silent=True) or {}).get("name"), "nom", 60)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        data = store.load()
        data.setdefault("device_names", {})[peer_id] = name
        store.save(data)
        return jsonify({"id": peer_id, "name": name})

    @app.post("/api/devices/<peer_id>/<action>")
    def device_action(peer_id, action):
        if action not in {"pause", "resume", "revoke"}:
            return jsonify({"error": "action invalide"}), 404
        if not known(peer_id):
            return jsonify({"error": "appareil inconnu"}), 404
        if action == "revoke":
            return jsonify(control("revoke", {"peer": peer_id}))
        trust.set_paused(peer_id, action == "pause")
        return jsonify({"id": peer_id, "paused": action == "pause"})

    # --- appairage ------------------------------------------------------------------------------------------------------
    @app.get("/api/pairing/candidates")
    def pairing_candidates():
        try:
            return jsonify({"items": [n for n in control("discover")["nodes"] if not n["paired"]],
                            "pairing": control("pair-status")})
        except (OSError, RuntimeError):
            return jsonify({"items": [], "pairing": {"active": False}})

    @app.post("/api/pairing/start")
    def pairing_start():
        return jsonify(control("pair-start"))

    @app.post("/api/pairing/cancel")
    def pairing_cancel():
        return jsonify(control("pair-cancel"))

    @app.get("/api/pairing/status")
    def pairing_status():
        return jsonify(control("pair-status"))

    @app.post("/api/pairing/join")
    def pairing_join():
        body = request.get_json(force=True, silent=True) or {}
        host, code = str(body.get("host", "")).strip(), str(body.get("code", "")).replace(" ", "")
        if not re.fullmatch(r"[A-Za-z0-9.:-]{1,255}", host):
            return jsonify({"error": "adresse invalide"}), 400
        port = body.get("port")
        try:
            return jsonify(control("pair-join", {"host": host, "code": code, "port": int(port) if port else None}))
        except RuntimeError as exc:
            return jsonify({"error": str(exc)}), 400

    # --- fichiers : états, versions, corbeille ----------------------------------------------------------------------------
    def rel_of(path: Path) -> str:
        return path.relative_to(config.root.resolve()).as_posix()

    @app.get("/api/files/states")
    def file_states():
        paths = [p for p in request.args.getlist("path") if p and ".dfr" not in p.split("/")]
        try:
            return jsonify(control("file-states", {"paths": paths[:500]}))
        except (OSError, RuntimeError):
            return jsonify({})

    def version_entries(rel: str):
        out = []
        base = config.root / ".dfr"
        backup = base / "versions" / rel
        current = config.root / rel
        # `versions/` est le dernier état synchronisé : identique au fichier actuel, ce n'est pas une version à restaurer.
        if backup.is_file() and not (current.is_file() and filecmp.cmp(backup, current, shallow=False)):
            out.append({"id": f"versions/{rel}", "kind": "ancienne", "modified": backup.stat().st_mtime, "size": backup.stat().st_size})
        history = base / "history" / rel
        if history.is_dir():
            for item in history.iterdir():
                if item.is_file():
                    out.append({"id": f"history/{rel}/{item.name}", "kind": "ancienne", "modified": item.stat().st_mtime,
                                "size": item.stat().st_size})
        trash = base / "trash"
        if trash.is_dir():
            for item in trash.iterdir():
                m = re.fullmatch(r"(\d+)-(.*)", item.name)
                if m and m.group(2) == rel and item.is_file():
                    out.append({"id": f"trash/{item.name}", "kind": "supprimée", "modified": item.stat().st_mtime,
                                "size": item.stat().st_size})
        conflicts = base / "conflicts"
        if conflicts.is_dir():
            for item in conflicts.glob(f"*/{rel}"):
                if item.is_file():
                    out.append({"id": f"conflicts/{item.relative_to(conflicts).as_posix()}", "kind": "conflit",
                                "modified": item.stat().st_mtime, "size": item.stat().st_size})
        return sorted(out, key=lambda e: -e["modified"])

    def checked_rel(rel):
        if not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in rel.split("/") or ".dfr" in rel.split("/") or "\x00" in rel:
            raise ValueError("chemin invalide")
        return rel

    @app.get("/api/files/versions")
    def file_versions():
        try:
            return jsonify({"items": version_entries(checked_rel(request.args.get("path", "")))})
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    def restore_from(version_id: str, rel: str, keep_both=True):
        base = (config.root / ".dfr").resolve()
        source = (base / version_id).resolve()
        if base not in source.parents or not source.is_file():
            raise ValueError("version introuvable")
        if version_id not in {v["id"] for v in version_entries(rel)} and not version_id.startswith("trash/"):
            raise ValueError("version introuvable")
        target = (config.root / rel)
        if target.is_symlink():
            raise ValueError("impossible de restaurer sur un lien")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".dfr-restore-", dir=target.parent)
        os.close(fd)
        shutil.copy2(source, tmp)
        os.replace(tmp, target)
        return rel

    @app.post("/api/files/restore")
    def files_restore():
        body = request.get_json(force=True, silent=True) or {}
        try:
            rel = checked_rel(body.get("path"))
            return jsonify({"restored": restore_from(str(body.get("version", "")), rel)})
        except (ValueError, OSError) as exc:
            return jsonify({"error": str(exc)}), 400

    def trash_items():
        trash = config.root / ".dfr" / "trash"
        out = []
        if trash.is_dir():
            for item in sorted(trash.rglob("*"), key=lambda p: -p.stat().st_mtime):
                if item.is_file():
                    name = item.relative_to(trash).as_posix()
                    m = re.fullmatch(r"(\d+)-(.*)", name)
                    out.append({"id": name, "path": m.group(2) if m else name, "deleted": item.stat().st_mtime,
                                "size": item.stat().st_size})
        return out

    @app.get("/api/trash")
    def trash():
        return jsonify({"items": trash_items()[:200], "total": len(trash_items())})

    @app.post("/api/trash/restore")
    def trash_restore():
        body = request.get_json(force=True, silent=True) or {}
        item = next((t for t in trash_items() if t["id"] == body.get("id")), None)
        if item is None:
            return jsonify({"error": "élément introuvable dans la corbeille"}), 404
        try:
            rel = checked_rel(item["path"])
            if (config.root / rel).exists():
                stem, dot, ext = rel.rpartition(".")
                rel = f"{stem} (restauré){dot}{ext}" if dot and stem else f"{rel} (restauré)"
            return jsonify({"restored": restore_from("trash/" + item["id"], rel)})
        except (ValueError, OSError) as exc:
            return jsonify({"error": str(exc)}), 400

    # --- sécurité des données ------------------------------------------------------------------------------------------------
    @app.get("/api/safety")
    def safety_view():
        return jsonify(control("safety"))

    @app.post("/api/safety/pending/<int:batch_id>/<action>")
    def pending_action(batch_id, action):
        if action not in {"confirm", "cancel"}:
            return jsonify({"error": "action invalide"}), 404
        return jsonify(control("confirm-deletes" if action == "confirm" else "cancel-deletes", {"id": batch_id}))

    @app.post("/api/conflicts/<int:conflict_id>/resolve")
    def resolve_conflict(conflict_id):
        choice = (request.get_json(force=True, silent=True) or {}).get("choice")
        try:
            return jsonify(control("resolve-conflict", {"id": conflict_id, "choice": choice}))
        except (RuntimeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400

    # --- paramètres ---------------------------------------------------------------------------------------------------------------
    def read_ini():
        parser = configparser.ConfigParser(interpolation=None, strict=True)
        with config_file.open(encoding="utf-8") as src:
            parser.read_file(src)
        return parser

    def write_ini(parser):
        tmp = config_file.parent / f".dfr-config-{secrets.token_hex(4)}.tmp"
        with tmp.open("w", encoding="utf-8") as out:
            parser.write(out)
        try:
            os.chmod(tmp, statmod.S_IMODE(config_file.stat().st_mode))
            Config.load(tmp)  # refuse tout fichier que le démon ne pourrait pas relire
            os.replace(tmp, config_file)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def settings_view():
        fresh = Config.load(config_file)
        return {"computer_name": profile_view()["computer_name"], "root": str(fresh.root),
                "safety": {"max_delete_count": fresh.max_delete_count, "max_delete_percent": fresh.max_delete_percent,
                           "peer_stale_days": fresh.peer_stale_days, "trash_retention_days": fresh.trash_retention_days},
                "network_access": network_open(), "web_bind": fresh.bind, "version": __version__, "discovery": fresh.discovery,
                "ports": {"sync": fresh.tls_port, "pairing": fresh.pair_port}}

    @app.get("/api/settings")
    def get_settings():
        return jsonify(settings_view())

    @app.put("/api/settings")
    def put_settings():
        body = request.get_json(force=True, silent=True) or {}
        restart = False
        try:
            parser = read_ini()
            if "computer_name" in body:
                data = store.load()
                data["computer_name"] = clean_name(body["computer_name"], "nom de l'ordinateur", 60)
                store.save(data)
            for key, low, high, section in (("max_delete_count", 1, 100000, "safety"), ("max_delete_percent", 1, 100, "safety"),
                                            ("peer_stale_days", 1, 3650, "safety"), ("trash_retention_days", 1, 3650, "sync")):
                if key in (body.get("safety") or {}):
                    value = body["safety"][key]
                    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                        raise ValueError(f"{key} : entier entre {low} et {high}")
                    if not parser.has_section(section):
                        parser.add_section(section)
                    parser.set(section, key, str(value))
            if "discovery" in body:
                if not isinstance(body["discovery"], bool):
                    raise ValueError("discovery invalide")
                if not parser.has_section("discovery"):
                    parser.add_section("discovery")
                parser.set("discovery", "enabled", "true" if body["discovery"] else "false")
                restart = True
            if "network_access" in body:
                if not isinstance(body["network_access"], bool):
                    raise ValueError("network_access invalide")
                if not parser.has_section("web"):
                    parser.add_section("web")
                parser.set("web", "network_access", "true" if body["network_access"] else "false")
                parser.set("web", "bind", ("0.0.0.0:" if body["network_access"] else "127.0.0.1:") + config.bind.rsplit(":", 1)[1])
                restart = True
            if "root" in body:
                new_root = Path(str(body["root"]))
                if not new_root.is_absolute() or ".." in new_root.parts or str(new_root).startswith(("/proc", "/sys", "/dev", "/etc", "/boot")):
                    raise ValueError("dossier invalide")
                if str(new_root) != str(config.root):
                    used = control("summary").get("files", 0)
                    if used:
                        raise ValueError("le dossier partagé ne peut plus être changé : il contient déjà des fichiers suivis par DFR")
                    parser.set("node", "root", str(new_root))
                    new_root.mkdir(parents=True, exist_ok=True)
                    restart = True
            write_ini(parser)
        except (ValueError, OSError, RuntimeError, configparser.Error) as exc:
            return jsonify({"error": str(exc)}), 400
        try:
            control("restart" if restart else "reload")
        except (OSError, RuntimeError):
            pass
        return jsonify({**settings_view(), "restart_required": restart})

    @app.get("/api/fs/dirs")
    def fs_dirs():
        """Sous-dossiers d'un dossier (noms seulement) pour choisir le dossier partagé ; zones système exclues."""
        raw = request.args.get("path", "/srv")
        path = Path(os.path.normpath(raw))
        if not path.is_absolute() or any(str(path) == p or str(path).startswith(p + "/") for p in ("/proc", "/sys", "/dev", "/etc", "/boot", "/root", "/var/lib/dfr", "/run")):
            return jsonify({"error": "dossier non autorisé"}), 400
        try:
            names = sorted(e.name for e in os.scandir(path) if e.is_dir(follow_symlinks=False) and not e.name.startswith("."))
        except OSError:
            return jsonify({"error": "dossier illisible"}), 400
        return jsonify({"path": str(path), "parent": str(path.parent) if str(path) != "/" else None, "dirs": names[:300]})

    @app.get("/api/diagnostics")
    def diagnostics():
        usage = shutil.disk_usage(config.root) if config.root.exists() else None
        try:
            status_data = control("status")
        except (OSError, RuntimeError):
            status_data = {"state": "service_unavailable"}
        return jsonify({"service": status_data.get("state"), "uptime_s": status_data.get("uptime_s"),
                        "version": __version__, "node": config.node_id, "root": str(config.root),
                        "disk_free": usage.free if usage else None, "disk_total": usage.total if usage else None,
                        "ports": {"sync": config.tls_port, "pairing": config.pair_port, "web": config.bind},
                        "firewall": control("firewall") if status_data.get("state") != "service_unavailable" else None,
                        "clock": clock.now()})
