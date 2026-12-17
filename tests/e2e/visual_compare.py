"""Régression visuelle (chantier C6) : compare les captures de l'interface aux références design/captures/*.png.

Méthode FIXÉE À L'AVANCE (avant toute mesure, pour ne pas l'ajuster aux résultats) :
  - niveaux de gris, flou gaussien de rayon 6 px (on compare la mise en page et les masses de couleur, pas le texte),
  - mise à l'échelle à 360 px de large (proportions conservées ; comparaison sur la hauteur commune, hauteurs signalées),
  - métrique : écart absolu moyen par pixel, sur 255.
  - SEUIL : 4,0 / 255 (≈ 1,6 %). Au-delà, l'écran est déclaré « différent » et l'écart doit figurer dans docs/ui-ecarts-design.md.
Les textes d'exemple (noms, dates, chiffres) diffèrent forcément des maquettes : c'est pourquoi on floute.
Usage : python visual_compare.py DOSSIER_CAPTURES [SORTIE.json]
"""
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

THRESHOLD = 4.0
REF = Path(__file__).resolve().parents[2] / "design" / "captures"


def prep(path):
    """Flou, puis mise à l'échelle à 360 px de large en conservant les proportions (captures pleine page comprises)."""
    img = Image.open(path).convert("L").filter(ImageFilter.GaussianBlur(6))
    return np.asarray(img.resize((360, max(1, round(img.height * 360 / img.width))), Image.BILINEAR), dtype=np.float32)


def main(shots: Path, out=None):
    rows = []
    for ref in sorted(REF.glob("*.png")):
        got = shots / ref.name
        if not got.exists():
            rows.append({"screen": ref.stem, "diff": None, "ok": False, "note": "capture absente"})
            continue
        a, b = prep(ref), prep(got)
        common = min(a.shape[0], b.shape[0])  # écart de hauteur signalé à part, comparaison sur la zone commune
        diff = float(np.abs(a[:common] - b[:common]).mean())
        rows.append({"screen": ref.stem, "diff": round(diff, 2), "ok": diff <= THRESHOLD, "height_ref": a.shape[0], "height_got": b.shape[0]})
    for r in rows:
        print(f"{r['screen']:28s} écart {r['diff']}  {'OK' if r['ok'] else 'AU-DELÀ DU SEUIL'}  (hauteur réf {r.get('height_ref')} / obtenue {r.get('height_got')})")
    if out:
        Path(out).write_text(json.dumps({"threshold": THRESHOLD, "rows": rows}, indent=1))
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None))
