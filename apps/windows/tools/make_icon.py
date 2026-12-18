"""Draw src/NavDeck.App/Assets/NavDeck.ico: the deck's green lamp on its dark housing
(the same look as the tray icon, NavDeck.Core.TrayLamp), at 16-256 px. Needs Pillow."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "src" / "NavDeck.App" / "Assets" / "NavDeck.ico"


def lamp(size: int) -> Image.Image:
    ss = 4
    s = size * ss
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = s / 2 - ss / 2
    c = s / 2
    d.ellipse((c - r, c - r, c + r, c + r), fill=(40, 41, 46, 255))
    rl = r * 0.74
    d.ellipse((c - rl, c - rl, c + rl, c + rl), fill=(61, 220, 132, 255))
    hx, hy, hr = c - rl * 0.32, c - rl * 0.32, rl * 0.3
    d.ellipse((hx - hr, hy - hr, hx + hr, hy + hr), fill=(255, 255, 255, 115))
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    sizes = [16, 20, 24, 32, 40, 48, 64, 256]
    big = lamp(256)
    big.save(OUT, sizes=[(n, n) for n in sizes], append_images=[lamp(n) for n in sizes[:-1]])
    lamp(256).save(OUT.with_suffix(".png"))
    print("wrote", OUT)
