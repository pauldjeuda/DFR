"""dfr-ctl: local daemon control and restricted SSH peer operations."""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import socket
import stat as statmod
import sys
import time
from pathlib import Path

from . import safety, versions
from .config import Config
from .state import State


def local_control(config: Config, command: str, args=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10); client.connect(str(config.socket))
        client.sendall((json.dumps({"command": command, "args": args or {}}) + "\n").encode())
        response = json.loads(client.makefile("r", encoding="utf-8").readline())
    if not response.get("ok"): raise RuntimeError(response.get("error", "commande refusée"))
    return response["result"]


def safe_path(config, rel, allow_internal=False, allow_root=False):
    if allow_root and rel == ".": return config.root.resolve()
    p = Path(rel)
    if not rel or p.is_absolute() or ".." in p.parts or "\x00" in rel: raise ValueError("chemin invalide")
    if not allow_internal and ".dfr" in p.parts: raise ValueError("chemin réservé au service DFR")
    root = config.root.resolve(); target = (root / p).resolve(strict=False)
    raw_target = root / p
    parent = raw_target.parent.resolve(strict=False)
    if parent != root and root not in parent.parents: raise ValueError("chemin hors racine")
    if raw_target.is_symlink(): return raw_target
    if target != root and root not in target.parents: raise ValueError("chemin hors racine")
    return target


def _tomb_json(tomb):
    return {"mtime_ns": tomb["mtime_ns"], "node": tomb["node"], "vv": versions.parse(tomb["vv"])} if tomb else None


def apply_delete(config, state, rel, mtime_ns, node, *, gated=True, vv=None):
    """Applique une suppression distante (corbeille + tombstone). Utilisé par `apply-delete` et par la confirmation."""
    p = safe_path(config, rel)
    mtime_ns = int(mtime_ns)
    vv = vv or {}
    existing_tombstone = state.tombstone(rel)
    if existing_tombstone and (
        int(existing_tombstone["mtime_ns"]) > mtime_ns
        or (int(existing_tombstone["mtime_ns"]) == mtime_ns and existing_tombstone["node"] < node)
    ):
        mtime_ns = int(existing_tombstone["mtime_ns"])
        node = existing_tombstone["node"]
    exists = p.exists() or p.is_symlink()
    is_plain_dir = exists and p.is_dir() and not p.is_symlink()
    local_vv = state.file_vv(rel)
    if exists and not is_plain_dir:
        if vv and local_vv:
            modified_since = not versions.covers(vv, local_vv)  # la suppression n'a pas vu la dernière modification
        else:
            modified_since = p.lstat().st_mtime_ns > mtime_ns
        if modified_since:
            return {"deleted": False, "newer": True, "mtime_ns": p.lstat().st_mtime_ns}
    if exists and p.is_dir() and not p.is_symlink() and any(os.scandir(p)):
        return {"deleted": False, "not_empty": True}
    if gated and exists:
        total = state.db.execute("SELECT count(*) FROM files").fetchone()[0]
        item = {"path": rel, "mtime_ns": mtime_ns, "node": node}
        if not safety.gate_deletions(state, config, f"peer:{node}", [item], total):
            state.log(config.node_id, "warning", "safety_pending", rel, result="held",
                      detail="suppression en attente de confirmation")
            return {"deleted": False, "held": True}
    applying = config.root / ".dfr" / "applying"; applying.mkdir(parents=True, exist_ok=True)
    marker = applying / f"delete-{time.time_ns()}"
    marker.write_text(json.dumps({"path": rel, "expires": time.time()+5}), encoding="utf-8")
    trash = config.trash_dir / f"{time.time_ns()}-{rel}"
    if exists:
        trash.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(p), str(trash))
    backup = config.root / ".dfr" / "versions" / rel
    if backup.exists() or backup.is_symlink(): backup.unlink()
    prefix = rel + "/"
    children = state.db.execute("SELECT path FROM files WHERE substr(path,1,?)=?", (len(prefix), prefix)).fetchall()
    state.add_tombstone(rel, mtime_ns, node, vv=vv or None)
    for child in children:
        state.add_tombstone(child["path"], mtime_ns, node, vv=versions.bump(state.file_vv(child["path"]), node))
    state.log(config.node_id, "info", "apply_delete", rel, result="ok", detail=f"tombstone de {node}")
    return {"deleted": True}


LIST_PAGE = 1500  # lignes par page d'inventaire


def remote(config, operation, values, state=None):
    """Opération distante. `state` : connexion déjà ouverte par l'appelant (lots de fichiers) ; sinon une est ouverte."""
    own_state = state is None
    if own_state: state = State(config.state_db)
    try:
        status = safety.check_root(config, state, adopt=False)
        if not status.ok:
            raise RuntimeError(f"racine indisponible ({status.reason})")
        if operation == "list":
            # LECTURE SEULE (C1) : aucune écriture dans l'état, aucun tombstone créé ici.
            # Les fichiers disparus sont détectés par le seul démon local, avec ses garde-fous.
            # Pagination (C7) : un inventaire de 10 000 fichiers dépasse la taille maximale d'une trame (1 Mio).
            # values = [après, limite, "files"|"tombs"] ; la page suivante est demandée avec `next`.
            after = values[0] if len(values) > 0 else ""
            limit = max(1, min(int(values[1]) if len(values) > 1 and values[1] else LIST_PAGE, 5000))
            what = values[2] if len(values) > 2 and values[2] else "files"
            header = {"node": config.node_id, "server_time_ns": time.time_ns()}
            if what == "tombs":
                tombs = state.db.execute("SELECT path,mtime_ns,node,vv FROM tombstones WHERE path>? ORDER BY path LIMIT ?",
                                         (after, limit + 1)).fetchall()
                page = tombs[:limit]
                return {**header, "tombstones": [{**dict(r), "vv": versions.parse(r["vv"])} for r in page],
                        "next": page[-1]["path"] if len(tombs) > limit else None}
            entries = []  # (chemin relatif, chemin absolu, type)
            for base, dirs, files in os.walk(config.root, followlinks=False):
                dirs[:] = [d for d in dirs if d != ".dfr"]
                for name in list(dirs):
                    p = Path(base) / name
                    if p.is_symlink():
                        dirs.remove(name); files.append(name); continue
                    if any(fnmatch.fnmatch(name, pattern) for pattern in config.excludes): continue
                    entries.append((p.relative_to(config.root).as_posix(), p, "dir"))
                for name in files:
                    p = Path(base) / name
                    if any(fnmatch.fnmatch(p.name, pattern) for pattern in config.excludes): continue
                    entries.append((p.relative_to(config.root).as_posix(), p, "file"))
            entries.sort(key=lambda entry: entry[0])
            rows, more = [], None
            for rel, p, kind in entries:
                if rel <= after: continue
                if len(rows) >= limit:
                    more = rows[-1]["path"]; break
                try:
                    if kind == "dir":
                        rows.append({"path": rel, "size": 0, "mtime_ns": p.lstat().st_mtime_ns, "sha256": "dir", "type": "dir"})
                        continue
                    st = p.lstat()
                    if not (statmod.S_ISREG(st.st_mode) or statmod.S_ISLNK(st.st_mode)): continue
                    tomb = state.db.execute("SELECT mtime_ns FROM tombstones WHERE path=?", (rel,)).fetchone()
                    if tomb and int(tomb[0]) >= st.st_mtime_ns: continue
                    digest = state.cached_fingerprint(p, rel)
                    row = state.file(rel)
                    # `dirty` (C7) : ce nœud n'a pas encore enregistré ce contenu ; son vecteur de versions est donc vide ou
                    # périmé. Un pair qui le récupérerait maintenant ne saurait pas qu'il l'a vu : sa propre suppression
                    # serait alors jugée « concurrente » et le fichier reviendrait.
                    rows.append({"path": rel, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                 "sha256": digest, "vv": versions.parse(row["vv"]) if row else {},
                                 "dirty": row is None or row["sha256"] != digest, "mode": statmod.S_IMODE(st.st_mode),
                                 "type": "symlink" if p.is_symlink() else "file"})
                except (OSError, ValueError): continue
            result = {**header, "files": rows, "next": more}
            if len(values) < 3:  # appel sans pagination (usage local, tests) : tombstones inclus
                tombs = state.db.execute("SELECT path,mtime_ns,node,vv FROM tombstones").fetchall()
                result["tombstones"] = [{**dict(r), "vv": versions.parse(r["vv"])} for r in tombs]
            return result
        if operation == "digest":
            digest, count = state.tree_digest()
            return {"digest": digest, "count": count, "node": config.node_id, "server_time_ns": time.time_ns()}
        if operation == "stat":
            rel = values[0]; p = safe_path(config, rel, allow_root=True)
            if not p.exists() and not p.is_symlink():
                tomb = state.tombstone(rel)
                return {"exists": False, "tombstone": _tomb_json(tomb),
                        "pending_delete": rel in safety.pending_local_paths(state),
                        "node": config.node_id, "server_time_ns": time.time_ns()}
            if p.is_dir() and not p.is_symlink(): return {"exists": True, "type": "directory", "node": config.node_id, "server_time_ns": time.time_ns()}
            st = p.lstat()
            if not (statmod.S_ISREG(st.st_mode) or statmod.S_ISLNK(st.st_mode)):
                return {"exists": False, "type": "special", "node": config.node_id, "server_time_ns": time.time_ns()}
            tomb = state.tombstone(rel)
            digest = state.cached_fingerprint(p, rel)
            row = state.file(rel)
            # `dirty` : le contenu sur le disque n'a pas encore été enregistré par le démon de ce nœud (modification
            # locale en cours de prise en compte). Son vecteur est donc périmé : l'appelant ne doit rien décider.
            dirty = row is None or row["sha256"] != digest
            return {"exists": True, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "vv": state.file_vv(rel), "dirty": dirty,
                    "sha256": digest, "type": "symlink" if p.is_symlink() else "file",
                    "mode": statmod.S_IMODE(st.st_mode), "tombstone": _tomb_json(tomb),
                    "node": config.node_id, "server_time_ns": time.time_ns()}
        if operation == "hash":
            p = safe_path(config, values[0])
            if not p.exists() and not p.is_symlink(): raise FileNotFoundError(values[0])
            return {"sha256": state.fingerprint(p, values[0], force=True)}
        if operation == "begin-apply":
            p = safe_path(config, values[0]); (config.root / ".dfr" / "applying").mkdir(parents=True, exist_ok=True)
            marker = config.root / ".dfr" / "applying" / str(abs(hash(values[0])))
            marker.write_text(json.dumps({"path": values[0], "hash": values[1], "mtime_ns": int(values[2]), "expires": time.time()+60}), encoding="utf-8")
            return {"applying": True, "path": str(p)}
        if operation == "record":
            rel, digest, mtime_ns, size = values[:4]; p = safe_path(config, rel)
            try: inode = p.lstat().st_ino
            except OSError: inode = 0
            state.record_file(rel, int(size), int(mtime_ns), digest, origin="peer", inode=inode,
                              vv=versions.parse(values[4]) if len(values) > 4 else None)
            markerdir = config.root / ".dfr" / "applying"
            for marker in markerdir.glob("*") if markerdir.exists() else []:
                try:
                    data=json.loads(marker.read_text(encoding="utf-8"))
                    if data.get("path")==rel: marker.unlink()
                except (OSError, ValueError): pass
            return {"recorded": True, "exists": p.exists()}
        if operation == "apply-delete":
            rel, mtime_ns, node = values[:3]
            # 4e valeur « 1 » : l'utilisateur a confirmé la suppression sur la machine d'origine.
            return apply_delete(config, state, rel, mtime_ns, node, gated=not (len(values) > 3 and values[3] == "1"),
                                vv=versions.parse(values[4]) if len(values) > 4 else None)
        if operation == "mkdir":
            rel = values[0]; p = safe_path(config, rel)
            if p.is_symlink() or (p.exists() and not p.is_dir()): raise ValueError("un fichier existe déjà à cet emplacement")
            p.mkdir(parents=True, exist_ok=True)
            st = p.lstat()
            state.record_file(rel, 0, st.st_mtime_ns, "dir", origin="peer", inode=st.st_ino, kind="dir")
            return {"created": True}
        if operation == "apply-rename":
            old, new, _node = values[:3]; src, dst = safe_path(config, old), safe_path(config, new)
            applying = config.root / ".dfr" / "applying"; applying.mkdir(parents=True, exist_ok=True)
            marker = applying / f"rename-{time.time_ns()}"
            marker.write_text(json.dumps({"old": old, "new": new, "expires": time.time()+30}), encoding="utf-8")
            if src.exists() or src.is_symlink(): dst.parent.mkdir(parents=True, exist_ok=True); src.rename(dst)
            for table in ("files", "tombstones"):
                state.db.execute(
                    f"UPDATE {table} SET path=? || substr(path, ?) WHERE path=? OR substr(path,1,?)=?",
                    (new, len(old) + 1, old, len(old) + 1, old + "/"),
                )
            state.db.commit()
            old_backup = config.root / ".dfr" / "versions" / old
            new_backup = config.root / ".dfr" / "versions" / new
            if old_backup.exists() or old_backup.is_symlink():
                new_backup.parent.mkdir(parents=True, exist_ok=True); old_backup.rename(new_backup)
            return {"renamed": True}
        if operation == "save-conflict":
            rel, node = values[:2]; p = safe_path(config, rel)
            if not p.exists() and not p.is_symlink(): raise FileNotFoundError(rel)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + f"-{time.time_ns() % 1_000_000_000:09d}"
            saved = config.conflicts_dir / f"{stamp}-{node}" / rel
            saved.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(p, saved, follow_symlinks=False)
            return {"saved": str(saved.relative_to(config.root))}
        if operation == "restore-conflict":
            rel, archive_rel = values[:2]
            destination = safe_path(config, rel)
            archive = safe_path(config, archive_rel, allow_internal=True)
            if not archive.exists() and not archive.is_symlink(): raise FileNotFoundError("version conservée introuvable")
            destination.parent.mkdir(parents=True, exist_ok=True)
            temp = config.root / ".dfr" / "tmp" / rel; temp.parent.mkdir(parents=True, exist_ok=True)
            if temp.exists() or temp.is_symlink(): temp.unlink()
            if archive.is_symlink(): temp.symlink_to(archive.readlink())
            else: shutil.copy2(archive, temp)
            temp.replace(destination); os.utime(destination, None, follow_symlinks=not destination.is_symlink())
            return {"restored": True}
        raise ValueError("opération distante refusée")
    finally:
        if own_state: state.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dfr-ctl")
    parser.add_argument("--config", default="/etc/dfr/dfr.conf")
    parser.add_argument("--remote-json", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--check", action="store_true", help="valide la configuration")
    parser.add_argument("command", nargs="?")
    parser.add_argument("args", nargs="*")
    opts, extra = parser.parse_known_args(argv)
    if extra: opts.args.extend(extra)
    try:
        config = Config.load(opts.config)
        if opts.check:
            print(f"Configuration valide : nœud={config.node_id}, racine={config.root}, pairs={len(config.peers)}"); return 0
        if opts.remote_json:
            result = remote(config, opts.command or "", opts.args)
            print(json.dumps(result, ensure_ascii=False)); return 0
        cmd = opts.command or "status"
        if cmd in ("status", "peers", "conflicts", "safety", "confirm-root"): result = local_control(config, cmd)
        elif cmd in ("confirm-deletes", "cancel-deletes"):
            result = local_control(config, cmd, {"id": int(opts.args[0])} if opts.args else {})
        elif cmd == "dismiss-review":
            if len(opts.args) != 1: raise ValueError("usage : dfr-ctl dismiss-review ID")
            result = local_control(config, "dismiss-review", {"id": int(opts.args[0])})
        elif cmd == "logs":
            ap=argparse.ArgumentParser(prog="dfr-ctl logs", add_help=False); ap.add_argument("--limit",type=int,default=200); ap.add_argument("--offset",type=int,default=0)
            ap.add_argument("--node"); ap.add_argument("--type"); ap.add_argument("--level"); ap.add_argument("--from",dest="from_"); ap.add_argument("--to")
            f=ap.parse_args(opts.args); result=local_control(config,"logs",{"limit":f.limit,"offset":f.offset,"node":f.node,"type":f.type,"level":f.level,"from":f.from_,"to":f.to})
        elif cmd in ("discover", "pair-start", "pair-cancel", "pair-status"): result = local_control(config, cmd)
        elif cmd == "pair-join":
            if len(opts.args) < 2: raise ValueError("usage : dfr-ctl pair-join HÔTE CODE [PORT]")
            result = local_control(config, cmd, {"host": opts.args[0], "code": opts.args[1],
                                                 "port": int(opts.args[2]) if len(opts.args) > 2 else None})
        elif cmd == "revoke":
            if len(opts.args) != 1: raise ValueError("usage : dfr-ctl revoke ID_PAIR")
            result = local_control(config, cmd, {"peer": opts.args[0]})
        elif cmd == "firewall":
            result = local_control(config, cmd, {"host": opts.args[0] if opts.args else None})
        elif cmd == "identity":
            from .net import certs
            fp = certs.ensure(config.node_id, config.tls_cert, config.tls_key)
            result = {"node": config.node_id, "fingerprint": fp, "certificate": str(config.tls_cert)}
        elif cmd == "trust":
            from .net.trust import TrustStore
            if len(opts.args) != 2: raise ValueError("usage : dfr-ctl trust ID_PAIR FICHIER_CERTIFICAT.pem")
            if opts.args[0] not in config.peers: raise ValueError(f"pair inconnu : {opts.args[0]}")
            fp = TrustStore(config.tls_peers_dir).add(opts.args[0], Path(opts.args[1]).read_text(encoding="ascii"))
            result = {"peer": opts.args[0], "fingerprint": fp}
        elif cmd in ("pause", "resume", "resync", "reload"): result = local_control(config, cmd)
        elif cmd == "restore":
            if len(opts.args) != 1: raise ValueError("usage : dfr-ctl restore ID_CONFLIT")
            result = local_control(config, "restore-conflict", {"id": int(opts.args[0])})
        else: raise ValueError(f"commande inconnue : {cmd}")
        print(json.dumps(result, ensure_ascii=False, indent=2)); return 0
    except Exception as exc:
        print(f"dfr-ctl: {exc}", file=sys.stderr); return 1


if __name__ == "__main__": raise SystemExit(main())
