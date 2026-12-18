#!/bin/sh
# Rasterise icons/src/*.svg into white-on-transparent 144x144 PNGs in icons/.
# Run on the host when the SVG set changes (needs rsvg-convert: apt install librsvg2-bin).
# The PNGs are shipped; the deck itself never renders SVG.
#
# The SVGs are Google Material Symbols (Rounded, filled), Apache-2.0 - see SOURCE.md / LICENSE.
set -eu
cd "$(dirname "$0")"
SIZE=${SIZE:-144}
command -v rsvg-convert >/dev/null || { echo "rsvg-convert not found (apt install librsvg2-bin)"; exit 1; }
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
for svg in src/*.svg; do
    name=$(basename "$svg" .svg)
    # Material Symbols paths have no fill; paint them white so the deck can tint them.
    sed 's/<path /<path fill="#ffffff" /g' "$svg" > "$tmp"
    rsvg-convert -w "$SIZE" -h "$SIZE" -f png -o "$name.png" "$tmp"
    echo "$name.png"
done
