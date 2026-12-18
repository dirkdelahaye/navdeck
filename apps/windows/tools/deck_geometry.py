"""Write tests/NavDeck.Core.Tests/deck_geometry.json: deckrender.py's geometry numbers and
sample results, which NavDeck.Core.DeckGeometry (the C# port used for clicks on the deck
pictures) must reproduce. The pictures themselves come from deckrender.py via the host
(GET/POST /v1/render), so only the geometry lives in two languages.

    python apps/windows/tools/deck_geometry.py          # write it
    python apps/windows/tools/deck_geometry.py --check  # exit 1 if out of date
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
OUT = HERE.parent / "tests" / "NavDeck.Core.Tests" / "deck_geometry.json"

CONSTS = ("KEY", "GAP", "MARGIN", "LIGHT_STRIP", "LIGHT_H", "BANNER_HEIGHT",
          "STRIP_ICON", "STRIP_ICON_STEP", "STRIP_ICON_BOTTOM", "MIN_BRIGHT", "DEFAULT_VOLUME",
          "FADER_LABEL_H", "FADER_ICON_H", "FADER_TRACK_W", "FADER_RADIUS", "FADER_HIT")
CASES = [((480, 272), 3, 5), ((480, 272), 3, 6), ((480, 272), 2, 4), ((800, 480), 4, 7),
         ((480, 272), 1, 1), ((800, 480), 3, 5), ((1920, 1200), 3, 5), ((1920, 1200), 4, 7)]


def render() -> str:
    sys.path.insert(0, str(ROOT / "bridge"))
    import deckrender as R  # noqa: E402
    out: dict = {"consts": {k: getattr(R, k) for k in CONSTS}, "cases": []}
    for screen, rows, cols in CASES:
        g = R.Geometry(screen[0], screen[1], rows, cols)
        probes = []
        for x in range(0, screen[0], 37):
            for y in range(0, screen[1], 29):
                cell = g.cell_at(x + 0.5, y + 0.5)
                probes.append([x + 0.5, y + 0.5, list(cell) if cell else None,
                               g.strip_icon_at(x + 0.5, y + 0.5), g.in_light(x + 0.5, y + 0.5)])
        sf = g.strip_fader("volume", 0.5)
        out["cases"].append({
            "screen": list(screen), "rows": rows, "cols": cols,
            "scale": round(g.scale, 9), "grid_w": g.grid_w, "grid_h": g.grid_h,
            "light_cx": round(g.light_cx(), 6), "light_top": round(g.light_top(), 6),
            "strip_icon_cy": [round(g.strip_icon_cy(i), 6) for i in range(2)],
            "key_box_last": [round(v, 6) for v in g.key_box(rows - 1, cols - 1)],
            "strip_fader": [round(v, 6) for v in (sf.left, sf.top, sf.right, sf.bottom)],
            "probes": probes,
            # the confirm overlay's cells for a key on every cell: [row, col, *confirm_cells]
            "confirm": [[r, c, *R.confirm_cells(rows, cols, r, c)] for r in range(rows)
                        for c in range(cols)],
        })
    return json.dumps(out, indent=1) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    text = render()
    if ap.parse_args().check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT} is out of date: run python apps/windows/tools/deck_geometry.py")
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
