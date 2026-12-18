"""Render the NavDeck boot screen for every NAV4 screen size, next to this file.

    python bridge/profiles/tomtom-nav4/splash/render.py [--all]

From ``source-artwork_1920x1088.png`` (no text, no logos) and the Roboto Medium wordmark
(``deck/fonts``), white with a soft shadow, right of the app tile. One file per TomTom splash
name, ``navdeck_<size>.png`` for the device's ``splash_<size>.png``:

- ``480x272``: e.g. the GO 5000 (in use there since 2026-12-01; hand-checked, so kept unless
  ``--all``)
- ``908x480`` and ``800x480_par_1135``: the wide 800×480 models. ``par_1135`` is a pixel
  aspect ratio of 1.135 (908/800): that file is the 908×480 picture squeezed to 800 wide.
- ``480x800``: portrait models; the tile and the wordmark under it, cut from the middle.

Only 480x272 has been seen on a real screen.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]  # the repo: splash/ < tomtom-nav4/ < profiles/ < bridge/
ART = HERE / "source-artwork_1920x1088.png"
FONT = ROOT / "deck" / "fonts" / "Roboto-Medium.ttf"
OUT = HERE
SIZES = ("480x272", "908x480", "800x480_par_1135", "480x800")

# where the app tile sits in the artwork (pixels of the 1920x1088 source)
TILE = (383, 296, 706, 586)
ICONS_END = 290  # the left column of icon tiles ends here


def wordmark(img: Image.Image, x: int, cy: int, size: int, anchor: str = "lm") -> None:
    """"NavDeck" in white with a soft shadow, anchored at (x, cy)."""
    font = ImageFont.truetype(str(FONT), size)
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(shadow)
    off = max(1, size // 24)
    d.text((x + off, cy + off), "NavDeck", font=font, fill=(0, 0, 0, 150), anchor=anchor)
    shadow = shadow.filter(ImageFilter.GaussianBlur(max(1, size // 12)))
    img.alpha_composite(shadow)
    ImageDraw.Draw(img).text((x, cy), "NavDeck", font=font, fill=(255, 255, 255, 255),
                             anchor=anchor)


def landscape(w: int, h: int) -> Image.Image:
    art = Image.open(ART).convert("RGBA")
    aw, ah = art.size
    # cover: scale to fill, crop the middle
    s = max(w / aw, h / ah)
    big = art.resize((round(aw * s), round(ah * s)), Image.LANCZOS)
    left, top = (big.width - w) // 2, (big.height - h) // 2
    img = big.crop((left, top, left + w, top + h))
    tx1 = TILE[2] * s - left
    cy = (TILE[1] + TILE[3]) / 2 * s - top
    wordmark(img, round(tx1 + 12 * w / 480), round(cy), round(h * 0.17))
    return img


def portrait(w: int, h: int) -> Image.Image:
    art = Image.open(ART).convert("RGBA")
    s = h / art.height
    big = art.resize((round(art.width * s), h), Image.LANCZOS)
    cx = (TILE[0] + TILE[2]) / 2 * s
    # centred on the tile, but never into the left column of icons (it ends at x 290)
    left = max(round(ICONS_END * s), min(big.width - w, round(cx - w / 2)))
    img = big.crop((left, 0, left + w, h))
    wordmark(img, round(cx - left), round(TILE[3] * s + h * 0.07), round(w * 0.15), anchor="mm")
    return img


def render(name: str) -> Image.Image:
    m = re.fullmatch(r"(\d+)x(\d+)(?:_par_(\d+))?", name)
    if not m:
        raise ValueError(name)
    w, h = int(m.group(1)), int(m.group(2))
    if h > w:
        return portrait(w, h).convert("RGB")
    if m.group(3):  # non-square pixels: draw at the shown width, then squeeze
        par = int(m.group(3)) / 1000
        return landscape(round(w * par), h).resize((w, h), Image.LANCZOS).convert("RGB")
    return landscape(w, h).convert("RGB")


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for name in SIZES:
        p = OUT / f"navdeck_{name}.png"
        if name == "480x272" and p.exists() and "--all" not in argv:
            continue
        render(name).save(p, optimize=True)
        print("wrote", p.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
