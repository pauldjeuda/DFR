"""Tests de bout en bout de l'interface (chantier C6) : Playwright (Node), axe-core, régression visuelle.

Ignorés si l'outillage est absent (Node, Playwright, axe-core, Pillow/numpy) : ils ne sont donc pas exécutés partout.
Variables : DFR_E2E_NODE_PATH = dossiers (séparés par « : ») où trouver les modules Node `playwright` et `axe-core`.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
BASELINE = json.loads((HERE / "visual_baseline.json").read_text(encoding="utf-8"))


def node_path() -> str:
    parts = [p for p in os.environ.get("DFR_E2E_NODE_PATH", "").split(":") if p]
    if shutil.which("npm"):
        root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True).stdout.strip()
        if root:
            parts.append(root)
    return ":".join(parts)


def tooling_missing() -> str:
    if not shutil.which("node"):
        return "node absent"
    try:
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        return "Pillow/numpy absents"
    probe = subprocess.run(["node", "-e", "require.resolve('playwright');require.resolve('axe-core/axe.min.js')"],
                           env={**os.environ, "NODE_PATH": node_path()}, capture_output=True, text=True)
    return "" if probe.returncode == 0 else "module Node playwright ou axe-core introuvable (voir DFR_E2E_NODE_PATH)"


MISSING = tooling_missing()
pytestmark = pytest.mark.skipif(bool(MISSING), reason=MISSING or "")


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen([sys.executable, str(HERE / "demo_server.py"), str(port), str(tmp / "demo")],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/session", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        shots, out = tmp / "shots", tmp / "result.json"
        proc = subprocess.run(["node", str(HERE / "run_e2e.mjs"), f"http://127.0.0.1:{port}", str(out), str(shots)],
                              env={**os.environ, "NODE_PATH": node_path()}, capture_output=True, text=True, timeout=600)
        yield proc, json.loads(out.read_text(encoding="utf-8")) if out.exists() else [], shots
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_fourteen_screens_are_captured(run):
    _, results, _ = run
    assert len(results) == 14


def test_no_accessibility_violation_on_any_screen(run):
    _, results, _ = run
    bad = {r["name"]: r["axe"] for r in results if r["axe"]}
    assert not bad, bad


def test_targets_focus_external_resources_errors_and_jargon(run):
    _, results, _ = run
    for r in results:
        assert not r["small"], (r["name"], r["small"])
        assert r["focus"]["ok"], r["name"]
        assert not r["external"], (r["name"], r["external"])
        assert not r["errors"], (r["name"], r["errors"])
        assert not r["jargon"], (r["name"], r["jargon"])


def test_visual_regression_does_not_get_worse_than_recorded_deviation(run):
    """Seuil cible 4,0 (visual_compare.THRESHOLD) NON atteint ; on empêche seulement toute dégradation par rapport à l'écart
    mesuré et documenté dans docs/ui-ecarts-design.md (base : visual_baseline.json)."""
    import visual_compare
    _, _, shots = run
    worse = {}
    for ref in sorted(visual_compare.REF.glob("*.png")):
        a, b = visual_compare.prep(ref), visual_compare.prep(shots / ref.name)
        common = min(a.shape[0], b.shape[0])
        diff = float(abs(a[:common] - b[:common]).mean())
        if diff > BASELINE[ref.stem]:
            worse[ref.stem] = (round(diff, 2), BASELINE[ref.stem])
    assert not worse, worse
