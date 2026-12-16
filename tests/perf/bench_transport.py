"""Mesure du transport TLS (chantier C3). Usage : python tests/perf/bench_transport.py [--gib 1] [--small 1000].

Deux nœuds réels sur boucle locale (serveur TLS 1.3 + transport), dans un dossier temporaire.
Sortie : un tableau Markdown à coller dans docs/performance.md. Aucune donnée utilisateur n'est touchée.
"""
import argparse
import hashlib
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.unit.netkit import make_pair  # noqa: E402


def write_random(path: Path, size: int):
    with open(path, "wb") as out:
        left = size
        while left:
            chunk = os.urandom(min(left, 8 * 1024 * 1024))
            out.write(chunk)
            left -= len(chunk)


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def item(node, rel):
    st = (node.root / rel).stat()
    return {rel: (sha_file(node.root / rel), st.st_mtime_ns, st.st_size, st.st_mode & 0o7777)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gib", type=float, default=1.0)
    parser.add_argument("--small", type=int, default=1000)
    parser.add_argument("--parallel", type=int, default=4)
    args = parser.parse_args()
    rows = []
    with tempfile.TemporaryDirectory(prefix="dfr-bench-") as tmp:
        a, b = make_pair(Path(tmp), max_parallel_transfers=args.parallel)
        try:
            items = {}
            for i in range(args.small):
                rel = f"petits/d{i % 20}/f{i}.txt"
                (a.root / rel).parent.mkdir(parents=True, exist_ok=True)
                (a.root / rel).write_bytes(os.urandom(2048 + (i * 37) % 8192))
                items.update(item(a, rel))
            total = sum(v[2] for v in items.values())
            start = time.monotonic()
            a.transport.push_batch("node-b", items)
            elapsed = time.monotonic() - start
            rows.append((f"{args.small} petits fichiers ({total / 1e6:.1f} Mo)", elapsed, a.transport.last_transfer_bytes))

            size = int(args.gib * 1024 ** 3)
            write_random(a.root / "gros.bin", size)
            big = item(a, "gros.bin")
            start = time.monotonic()
            a.transport.push_batch("node-b", big)
            elapsed = time.monotonic() - start
            rows.append((f"1 fichier de {args.gib:g} Gio (premier envoi)", elapsed, a.transport.last_transfer_bytes))
            assert sha_file(b.root / "gros.bin") == big["gros.bin"][0]
            st = (b.root / "gros.bin").stat()
            b.state.record_file("gros.bin", st.st_size, st.st_mtime_ns, big["gros.bin"][0], inode=st.st_ino)

            with open(a.root / "gros.bin", "r+b") as f:  # 1 Mio modifié au milieu
                f.seek(size // 2)
                f.write(os.urandom(1024 * 1024))
            os.utime(a.root / "gros.bin", None)
            modified = item(a, "gros.bin")
            start = time.monotonic()
            a.transport.push_batch("node-b", modified)
            elapsed = time.monotonic() - start
            rows.append((f"{args.gib:g} Gio, 1 Mio modifié (envoi)", elapsed, a.transport.last_transfer_bytes))
            assert sha_file(b.root / "gros.bin") == modified["gros.bin"][0]

            with open(b.root / "gros.bin", "r+b") as f:  # modification côté b, récupération par a
                f.seek(size // 4)
                f.write(os.urandom(1024 * 1024))
            expected = sha_file(b.root / "gros.bin")
            before = a.transport.bytes_received
            start = time.monotonic()
            temp = a.transport.fetch("node-b", "gros.bin", expected)
            elapsed = time.monotonic() - start
            rows.append((f"{args.gib:g} Gio, 1 Mio modifié (réception)", elapsed, a.transport.bytes_received - before))
            assert sha_file(temp) == expected
        finally:
            a.stop(); b.stop()
    print(f"Plateforme : {platform.platform()}, Python {platform.python_version()}, {os.cpu_count()} cœurs, "
          f"max_parallel_transfers={args.parallel}\n")
    print("| Scénario | Durée (s) | Octets transférés (émis ou reçus par le client) |\n|---|---:|---:|")
    for name, secs, sent in rows:
        print(f"| {name} | {secs:.2f} | {sent:,} |".replace(",", " "))


if __name__ == "__main__":
    main()
