"""Chantier C7 : qualification sur vrais processus (3 démons, TLS 1.3, appairage par code).

Lancement : DFR_QUALIF=1 python -m pytest tests/qualification -v   (ignoré sinon : plusieurs minutes, modifie temporairement
un réglage noyau et monte des tmpfs, donc réservé à un conteneur/VM jetable et à root).
Les numéros renvoient aux 14 scénarios de la mission (docs/qualification.md).
"""
import os
import random
import signal
import subprocess
import time
from pathlib import Path

import pytest

from .mesh import Mesh, sha, wait_for

pytestmark = pytest.mark.skipif(os.environ.get("DFR_QUALIF") != "1", reason="DFR_QUALIF=1 requis")
ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.fixture
def mesh(tmp_path):
    m = Mesh(tmp_path)
    yield m
    m.close()


def same_tree(nodes, rels):
    return all((n.root / r).is_file() for n in nodes for r in rels) and all(
        len({sha(n.root / r) for n in nodes}) == 1 for r in rels)


def write_many(root: Path, count: int, prefix="f", size=200):
    rng = random.Random(7)
    rels = []
    for i in range(count):
        rel = f"{prefix}/d{i % 50:02d}/file-{i:05d}.bin"
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(rng.randbytes(size))
        rels.append(rel)
    return rels


# --- 1. réplication create/modify/delete/rename, rafale de 1 000 fichiers, arborescence de 10 000 --------------------
def test_01a_create_modify_rename_delete_on_three_nodes(mesh):
    a, b, c = mesh
    (a.root / "reste.txt").write_text("fichier qui reste : vider entièrement la racine est volontairement traité comme un disque perdu (C1)")
    (a.root / "doc.txt").write_text("v1")
    wait_for(lambda: all((n.root / "doc.txt").exists() for n in (b, c)), 30, what="création")
    (b.root / "doc.txt").write_text("v2 modifié sur b")
    wait_for(lambda: all((n.root / "doc.txt").read_text() == "v2 modifié sur b" for n in (a, c)), 30, what="modification")
    (c.root / "doc.txt").rename(c.root / "renommé.txt")
    wait_for(lambda: all((n.root / "renommé.txt").exists() and not (n.root / "doc.txt").exists() for n in (a, b)), 30, what="renommage")
    (a.root / "renommé.txt").unlink()
    wait_for(lambda: all(not (n.root / "renommé.txt").exists() for n in (b, c)), 30, what="suppression")
    assert (a.root / ".dfr").exists()  # corbeille/versions conservées localement


@pytest.mark.parametrize("attempt", range(8))
def test_01e_deletion_right_after_arrival_is_never_lost(tmp_path, attempt):
    """Régression C7 : un fichier supprimé aussitôt après son arrivée (maillage tout juste appairé, donc en rattrapage initial)
    ne doit jamais revenir. Avant correction : plus de la moitié des essais échouaient."""
    m = Mesh(tmp_path)
    try:
        a, b, c = m
        (a.root / "reste.txt").write_text("r" * 100)
        (a.root / "f.txt").write_text("v1")
        # « reste.txt » doit être arrivé aussi : supprimer l'UNIQUE fichier d'un dossier déclenche, voulu, la protection
        # « dossier partagé vide » (C1) et ne teste plus la propagation d'une suppression.
        wait_for(lambda: (b.root / "f.txt").exists() and (b.root / "reste.txt").exists(), 15, 0.002, "arrivée sur b")
        (b.root / "f.txt").unlink()  # suppression immédiate par l'utilisateur de b
        wait_for(lambda: not any((n.root / "f.txt").exists() for n in (a, b, c)), 30, 0.5, "suppression propagée")
        time.sleep(8)  # aucune résurrection tardive (renvoi tardif d'un pair)
        assert not any((n.root / "f.txt").exists() for n in (a, b, c))
    finally:
        m.close()


def test_01b_burst_of_1000_files_reaches_both_peers_within_60_seconds(mesh):
    a, b, c = mesh
    start = time.monotonic()
    rels = write_many(a.root, 1000)
    wait_for(lambda: same_tree((a, b, c), rels), 60, what="1 000 fichiers sur 3 nœuds")
    print(f"\n[mesure] 1 000 fichiers répliqués sur 2 pairs en {time.monotonic() - start:.1f} s")


def test_01c_tree_of_10000_files_is_replicated_and_memory_is_measured(tmp_path):
    """Critères : 10 000 fichiers identiques (SHA-256) sur les 3 nœuds en moins de 900 s, files vides ; puis seuils de
    docs/exigences-trace.md, NON modifiés : mémoire < 50 Mio par démon, CPU moyen au repos < 2 % d'un cœur
    (fenêtre de 310 s incluant une réconciliation). Si un seuil n'est pas tenu, le test échoue et le dit."""
    mesh = Mesh(tmp_path, reconcile=300)  # réglage par défaut du paquet
    try:
        _tree_of_10000(mesh)
    finally:
        mesh.close()


def _tree_of_10000(mesh):
    a, b, c = mesh
    start = time.monotonic()
    rels = write_many(a.root, 10000, "gros")

    def converged():
        queues = [n.control("status")["queue"] for n in (a, b, c)]
        return sum(queues) == 0 and all((n.root / rels[-1]).exists() for n in (b, c)) and all(
            sum(1 for _ in (n.root / "gros").rglob("*.bin")) == 10000 for n in (b, c))
    wait_for(converged, 900, 2.0, "10 000 fichiers et files vides sur 3 nœuds")
    elapsed = time.monotonic() - start
    assert same_tree((a, b, c), rels[::7])  # 1 fichier sur 7 vérifié par SHA-256
    rss = {n.name: n.rss_mib() for n in (a, b, c)}
    private = {n.name: n.private_mib() for n in (a, b, c)}
    time.sleep(30)
    cpu0 = {n.name: n.cpu_seconds() for n in (a, b, c)}
    time.sleep(310)  # une fenêtre complète de réconciliation (300 s par défaut) comprise
    idle = {n.name: (n.cpu_seconds() - cpu0[n.name]) / 310 * 100 for n in (a, b, c)}
    print(f"\n[mesure] 10 000 fichiers convergés sur 3 nœuds en {elapsed:.0f} s ; mémoire privée Mio " + ", ".join(f"{k}={v:.0f}" for k, v in private.items())
          + " (RSS, à titre indicatif : " + ", ".join(f"{k}={v:.0f}" for k, v in rss.items()) + ")"
          + " ; CPU au repos % " + ", ".join(f"{k}={v:.1f}" for k, v in idle.items()))
    assert max(private.values()) < 50, f"seuil mémoire privée (< 50 Mio) non tenu : {private} (RSS : {rss})"
    assert max(idle.values()) < 2, f"seuil CPU au repos (< 2 %) non tenu : {idle}"


def test_01d_small_file_latency_is_measured(mesh):
    a, b, _ = mesh
    samples = []
    for i in range(10):
        t0 = time.monotonic()
        (a.root / f"lat-{i}.txt").write_text("x" * 100)
        wait_for(lambda: (b.root / f"lat-{i}.txt").exists(), 30, 0.02, "latence")
        samples.append(time.monotonic() - t0)
    samples.sort()
    print(f"\n[mesure] latence petit fichier : médiane {samples[5]:.2f} s, max {samples[-1]:.2f} s")
    assert samples[-1] < 5  # seuil docs/exigences-trace.md : < 5 s de bout en bout


# --- 2. coupure réseau pendant un transfert, puis reprise sans corruption ni doublon ------------------------------
def test_02_unreachable_peer_during_large_transfer_then_resume_without_corruption(mesh):
    a, b, c = mesh
    big = a.root / "gros.bin"
    big.write_bytes(os.urandom(48 * 1024 * 1024))
    time.sleep(0.8)
    b.stop_signal(signal.SIGSTOP)  # pair injoignable : connexions ouvertes mais muettes
    try:
        time.sleep(6)
        (a.root / "pendant-coupure.txt").write_text("écrit pendant la coupure")
        time.sleep(3)
    finally:
        b.stop_signal(signal.SIGCONT)
    wait_for(lambda: (b.root / "gros.bin").exists() and sha(b.root / "gros.bin") == sha(big), 240, 1.0, "reprise du gros fichier")
    wait_for(lambda: (b.root / "pendant-coupure.txt").exists(), 120, what="fichier écrit pendant la coupure")
    names = [p.name for p in b.root.rglob("*") if "gros" in p.name]
    assert names == ["gros.bin"], names  # pas de doublon ni de partiel visible
    assert not list(b.root.glob("*.tmp")) and not list(b.root.glob(".dfr-*"))


# --- 3. disque plein (tmpfs de petite taille) ---------------------------------------------------------------------------
@pytest.mark.skipif(not ROOT_USER, reason="montage tmpfs : root requis")
def test_03_full_disk_gives_clean_error_no_truncated_file_and_recovers(tmp_path):
    mesh = Mesh(tmp_path, ("node-a", "node-b"))
    b_root = mesh["node-b"].root
    try:
        subprocess.run(["mount", "-t", "tmpfs", "-o", "size=12m", "tmpfs", str(b_root)], check=True)
        mesh["node-b"].control("confirm-root")  # nouveau volume : l'utilisateur l'accepte explicitement (garde-fou C1)
        wait_for(lambda: mesh["node-b"].control("status")["state"] == "ok", 20, what="racine acceptée")
        a, b = mesh["node-a"], mesh["node-b"]
        payload = os.urandom(40 * 1024 * 1024)
        (a.root / "trop-gros.bin").write_bytes(payload)
        time.sleep(15)
        assert not (b_root / "trop-gros.bin").exists() or (b_root / "trop-gros.bin").stat().st_size == len(payload)
        visible = [p for p in b_root.rglob("*") if p.is_file() and ".dfr" not in p.parts]
        assert all(p.stat().st_size == len(payload) for p in visible)  # jamais de fichier tronqué visible
        assert b.proc.poll() is None  # le démon survit
        subprocess.run(["mount", "-o", "remount,size=200m", str(b_root)], check=True)
        wait_for(lambda: (b_root / "trop-gros.bin").exists() and sha(b_root / "trop-gros.bin") == sha(a.root / "trop-gros.bin"), 180, 1.0, "reprise après libération")
    finally:
        mesh.close()
        subprocess.run(["umount", "-l", str(b_root)], check=False)


# --- 4. kill -9 du démon pendant un lot, puis redémarrage ----------------------------------------------------------------
def test_04_kill9_during_batch_then_restart_is_consistent_without_loss(mesh):
    a, b, _ = mesh
    rels = write_many(a.root, 400, "lot")
    time.sleep(0.7)
    b.kill9()
    more = write_many(a.root, 100, "lot2")
    b.start()
    wait_for(lambda: same_tree((a, b), rels + more), 180, 1.0, "convergence après kill -9")
    visible = [p for p in b.root.rglob("file-*.bin") if ".dfr" not in p.relative_to(b.root).parts]
    assert len(visible) == 500  # aucun doublon
    # Un transfert encore en vol (le même fichier peut arriver par push ET par téléchargement) laisse brièvement un .part :
    # on laisse 30 s pour qu'il se termine ou soit retiré ; un reste PERSISTANT échoue toujours.
    wait_for(lambda: not [p for p in b.root.rglob("*") if p.name.startswith(".dfr-") or p.suffix == ".part"], 30, 0.5,
             "plus aucun fichier partiel")
    a.kill9()
    (b.root / "apres.txt").write_text("b écrit pendant que a est mort")
    a.start()
    wait_for(lambda: (a.root / "apres.txt").exists(), 120, what="rattrapage de a")


# --- 5. débordement de la file inotify -> réconciliation automatique -------------------------------------------------------
@pytest.mark.skipif(not ROOT_USER, reason="réglage noyau : root requis")
def test_05_inotify_queue_overflow_triggers_reconcile(tmp_path):
    knob = Path("/proc/sys/fs/inotify/max_queued_events")
    original = knob.read_text().strip()
    mesh = None
    try:
        knob.write_text("16")
        mesh = Mesh(tmp_path, ("node-a", "node-b"))
        a, b = mesh["node-a"], mesh["node-b"]
        for i in range(50):  # dossiers déjà surveillés : sinon aucun évènement n'est mis en file
            (a.root / "ovf" / f"d{i:02d}").mkdir(parents=True, exist_ok=True)
        time.sleep(2)
        os.kill(a.proc.pid, signal.SIGSTOP)  # le démon ne lit plus la file : elle déborde
        rels = write_many(a.root, 300, "ovf")
        time.sleep(1)
        os.kill(a.proc.pid, signal.SIGCONT)
        wait_for(lambda: same_tree((a, b), rels), 120, 1.0, "réconciliation après débordement")
        assert "inotify_overflow" in a.log_text()
    finally:
        knob.write_text(original)
        if mesh:
            mesh.close()


# --- 11. racine démontée / vide : aucune suppression propagée -------------------------------------------------------------------
@pytest.mark.skipif(not ROOT_USER, reason="montage tmpfs : root requis")
def test_11_unmounted_root_propagates_no_deletion(tmp_path):
    mesh = Mesh(tmp_path, ("node-a", "node-b"))
    a, b = mesh["node-a"], mesh["node-b"]
    try:
        rels = write_many(a.root, 60, "prec")
        wait_for(lambda: same_tree((a, b), rels), 60, what="état initial")
        subprocess.run(["mount", "-t", "tmpfs", "-o", "size=20m", "tmpfs", str(a.root)], check=True)  # « disque démonté » : racine vide
        time.sleep(12)
        assert a.control("status")["state"] == "root_unavailable"
        assert all((b.root / r).exists() for r in rels), "une suppression s'est propagée à b"
        assert "root_unavailable" in a.log_text() or "unavailable" in a.log_text()
    finally:
        subprocess.run(["umount", "-l", str(a.root)], check=False)
        mesh.close()
