"""The deck screen, drawn on the PC: the layout editor's virtual demo deck (docs/layouts.md §7).

This is the one place the PC side knows how a deck draws a layout. It is a port of the Android
app's ``DeckView`` (apps/android/src/com/navdeck/MainActivity.java: ``onDraw``, ``drawTile``,
``drawTrafficLight``, ``drawBanner``, ``fitText``, ``scale``), and it draws from the very same
look-only ``spec`` the bridge pushes to the deck (``layouts.spec``) plus the same ``view`` the
bridge computes from HA states (``bridge.compute_view``). ``tests/test_editor.py`` compares the
constants below with the Java source, so a change on one side that isn't made on the other
fails a test instead of drifting silently.

Intentional differences from the real deck (also in docs/layouts.md §7):

- Text is drawn with FreeType (Pillow) instead of Android's Skia; same font file
  (deck/fonts/Roboto-Medium.ttf) and sizes, so glyph shapes and widths match to about a pixel,
  but anti-aliasing and hinting differ slightly. Label fitting measures unhinted widths.
- The demo draws at an integer zoom (2x by default) with 3x supersampling, so it looks sharper
  than the 120 dpi panel.
- No sounds, no notification cycling, no "link quiet" timer: the traffic light shows what the
  demo is told (green in looks-only mode; HA's real status in live mode).

Needs Pillow (the tray app has it); nothing here touches Tk, HA or a deck.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from PIL import Image, ImageDraw, ImageFont

import dimmer as DM  # bridge/dimmer.py: kelvin_rgb, the default colour presets

HERE = Path(__file__).resolve().parent
DECK_DIR = HERE.parent / "deck"
ICONS_DIR = DECK_DIR / "icons"
FONT_PATH = DECK_DIR / "fonts" / "Roboto-Medium.ttf"

# ---- MainActivity.DeckView constants (design units; checked against the Java by a test) ----
KEY = 72
GAP = 18
MARGIN = 8
LIGHT_STRIP = 40
MIN_KEY_PX = 56
KEY_COLOR = 0xFF1E1F22
EMPTY_KEY_COLOR = 0xFF111214
LABEL_COLOR = 0xFFA9ADB4
BUTTON_LABEL_COLOR = 0xFFD6D9DE
STALE_COLOR = 0xFF5C6370
ICON_COLOR = 0xFFC8CCD2
ACTIVE_COLOR = 0xFF1F5FAE
WHITE = 0xFFFFFFFF
LAMP_COLORS = (0xFFFF4D4D, 0xFFFFB020, 0xFF3DDC84)  # red, amber, green
BANNER_HEIGHT = 30
LIGHT_H, LAMP_R = 20, 7  # one status lamp; LIGHT_H is its box, halo excluded
# speaker + sun in the bottom-right corner, and their fly-out faders (MainActivity strip icons, Fader.java)
STRIP_KINDS = ("volume", "brightness")
STRIP_ICONS = ("volume_up", "light_mode")
STRIP_ICON, STRIP_ICON_STEP, STRIP_ICON_BOTTOM = 22, 46, 19
VOLUME_ACCENT = 0xFF6CB6FF
BRIGHT_ACCENT = 0xFFFFC94D
FADER_SCRIM = 0xB0000000
FADER_TRACK = 0xFF2A2C31
FADER_LABEL_H, FADER_ICON_H, FADER_TRACK_W, FADER_RADIUS, FADER_HIT = 26, 30, 30, 10, 10
DEFAULT_VOLUME = 60     # Volume.DEFAULT
MIN_BRIGHT = 10         # Backlight.MIN_BRIGHT: 0 would put the GO 5000 to sleep
BANNER_BG = 0xF2202226
NOTIFY_ACCENT = 0xFF6CB6FF
VOICE_ACCENT = 0xFFFF5C5C
# text sizes (design px): stat value 20..11 in KEY-10, button label 11..9 in KEY-8,
# stat label 11 (not fitted on the deck), banner 13..10 in width-44
VALUE_MAX, VALUE_MIN = 20, 11
LABEL_MAX, LABEL_MIN = 11, 9
BANNER_MAX, BANNER_MIN = 13, 10

LIGHTS = {"red": 0, "amber": 1, "green": 2}
# weather tiles: the condition icon's size and centre (a plain tile's icon is 22 at y + 17)
WX_ICON, WX_ICON_Y = 26, 19

# ---- a dimmer key's fly-out: the shared Fader over its own column (Dimmer.java) -----------
DIMMER_KIND = "dimmer"
DIMMER_FILL = 0xFFFFC107  # default pill colour: HA's warm yellow (Dimmer.FILL)
CLOSE_AFTER_S = 10
# ... and, for a light with colour, its kelvin fader and preset column beside it
DIMMER_CT_KIND = "dimmer_ct"  # Dimmer.CT_KIND
KELVIN_STEP = 50              # Dimmer.KELVIN_STEP
SWATCH_PAD = 10               # Dimmer.SWATCH_PAD
THUMB_H = 6                   # Fader.THUMB_H

# ---- a thermostat key: its face and its pop-over panels (Thermostat.java) -----------------
THERMO_HOLD_MS = 6000
THERMO_CLOSE_AFTER_S = 15
SETPOINT, MODES, FANS, PRESETS = range(4)  # pop-over panels, left to right
THERMO_PAD, THERMO_HEAD_H, THERMO_MIN_ROW, CHOICE_H = 8, 28, 26, 30  # panel geometry, px
CHOICE_FILL = 0xFF2F5F8F  # the active fan/preset pill
CHOICE_IDLE = 0x1FFFFFFF  # the others (and idle modes)
PILL_TOP, PILL_BOTTOM, PILL_INSET = 50, 64, 9
THERMO_MODES = ("off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only")
THERMO_MODE_ICONS = ("power_settings_new", "heat", "ac_unit", "thermostat", "thermostat",
                     "humidity_percentage", "mode_fan")
THERMO_MODE_FILLS = (0xFF18314F, 0xFF5A2A12, 0xFF1F5FAE, 0xFF1B4A40, 0xFF1B4A40, 0xFF4A3F12,
                     0xFF24323F)
THERMO_MODE_ICON_COLORS = (0xFF6CB6FF, 0xFFFF9E64, 0xFFCFEAFF, 0xFF7FE0C8, 0xFF7FE0C8,
                           0xFFF5D061, 0xFF9FD8FF)
OTHER_MODE_ICON = "device_thermostat"
OTHER_FILL, OTHER_ICON_COLOR = 0xFF263A52, 0xFF9CC4FF
THERMO_ACTIONS = ("heating", "preheating", "cooling", "defrosting", "drying", "fan", "idle",
                  "off")
THERMO_ACTION_COLORS = (0xFFD9692F, 0xFFD9692F, 0xFF2F7FE0, 0xFF2F7FE0, 0xFFB8901C, 0xFF3D9AA6,
                        0xFF464B53, 0xFF2C2F35)
OTHER_ACTION_COLOR = 0xFF464B53
STEP_UP_COLOR, STEP_DOWN_COLOR = 0xFFFF9E64, 0xFF6CB6FF  # the setpoint's -/+ chevrons

# The GO 5000's screen, for a deck that never reported its caps (layout_editor.GO5000_CAPS).
DEFAULT_SCREEN = (480, 272)

# Tap and hold (Gesture.java, MainActivity "tap and hold")
HOLD_MS = 500
CONFIRM_OK_COLOR = 0xFF1B4A2A   # the confirm overlay's tick key
CONFIRM_OK_ICON = 0xFF7FE08A
HOLD_TRACK = 0x30FFFFFF         # the hold bar's empty part

# --------------------------------------------------------------------------------------------
# colours (ARGB ints, like android.graphics.Color)
# --------------------------------------------------------------------------------------------

def parse_color(s: Any) -> int | None:
    """``"#rrggbb"`` / ``"#aarrggbb"`` -> ARGB int (DeckLayout.color)."""
    if not isinstance(s, str) or not s.startswith("#") or len(s) not in (7, 9):
        return None
    try:
        v = int(s[1:], 16)
    except ValueError:
        return None
    return v | 0xFF000000 if len(s) == 7 else v


def rgba(c: int) -> tuple[int, int, int, int]:
    return (c >> 16) & 0xFF, (c >> 8) & 0xFF, c & 0xFF, (c >> 24) & 0xFF


def mix(a: int, b: int, f: float) -> int:
    ar, ag, ab, aa = rgba(a)
    br, bg, bb, _ = rgba(b)
    r = int(ar + (br - ar) * f)
    g = int(ag + (bg - ag) * f)
    bl = int(ab + (bb - ab) * f)
    return (aa << 24) | (r << 16) | (g << 8) | bl


def dim(c: int) -> int:
    r, g, b, a = rgba(c)
    return (a << 24) | (int(r * 0.7) << 16) | (int(g * 0.7) << 8) | int(b * 0.7)


def with_alpha(c: int, a: int) -> int:
    return (c & 0x00FFFFFF) | (a << 24)


# --------------------------------------------------------------------------------------------
# items as the deck builds them (applyLayout)
# --------------------------------------------------------------------------------------------

@dataclass
class Key:
    id: str
    kind: str  # "stat" | "button" | "step_up" | "step_down" | "picker"
    row: int
    col: int
    label: str
    icon: str | None
    color: int
    icon_color: int
    active_color: int
    active_icon_color: int
    options: list["Key"] = field(default_factory=list)
    dimmer: bool = False  # a light dimmer: a tap opens the fly-out
    flyout_on_hold: bool = False  # dimmers: the hold opens the fader, a tap toggles
    hold: bool = False  # has a hold action
    confirm: bool = False  # asks before the tap
    hold_confirm: bool = False  # asks before the hold
    fill_color: int = DIMMER_FILL
    close_after: int = CLOSE_AFTER_S
    weather: bool = False  # a weather tile: "weather" view entries swap icon and label
    fill_set: bool = False  # the layout chose fill_color (else the pill takes the light's)
    colors: tuple[int, ...] | None = None  # colour presets (None = DM.DEFAULT_COLORS)
    thermostat: bool = False  # a climate entity: face + a tap opens the thermostat pop-over

    @property
    def is_button(self) -> bool:
        return self.kind != "stat"


@dataclass
class Deck:
    """A spec turned into keys: ``grid`` (on-grid keys) and ``by_id`` (every key)."""
    rows: int
    cols: int
    background: int
    grid: list[Key]
    by_id: dict[str, Key]


def build_deck(spec: Mapping[str, Any]) -> Deck:
    key_color = parse_color(spec.get("key_color")) or KEY_COLOR
    icon_color = parse_color(spec.get("icon_color")) or ICON_COLOR
    by_id: dict[str, Key] = {}
    grid: list[Key] = []
    for it in spec.get("items", []):
        if it["kind"] == "tile":
            kind = "stat"
        elif it["kind"] == "picker":
            kind = "picker"
        elif it.get("style") in ("step_up", "step_down"):
            kind = it["style"]
        else:
            kind = "button"
        k = Key(it["id"], kind, it.get("row", -1), it.get("col", -1), it.get("label", ""),
                it.get("icon"),
                parse_color(it.get("color")) or key_color,
                parse_color(it.get("icon_color")) or icon_color,
                parse_color(it.get("active_color")) or ACTIVE_COLOR,
                parse_color(it.get("active_icon_color")) or WHITE)
        if it.get("dimmer") and kind == "button":
            k.dimmer = True
            k.fill_color = parse_color(it.get("fill_color")) or DIMMER_FILL
            k.fill_set = parse_color(it.get("fill_color")) is not None
            if isinstance(it.get("colors"), list):
                k.colors = tuple(c for c in (parse_color(x) for x in it["colors"]) if c)
            k.close_after = int(it.get("close_after", CLOSE_AFTER_S))
        if it.get("weather") and kind == "stat":
            k.weather = True
        if it.get("thermostat") and kind == "button":
            k.thermostat = True
            k.close_after = int(it.get("close_after", THERMO_CLOSE_AFTER_S))
        if kind != "stat" and kind != "picker":
            k.hold = bool(it.get("hold"))
            k.hold_confirm = k.hold and bool(it.get("hold_confirm"))
            k.confirm = bool(it.get("confirm"))
            k.flyout_on_hold = k.dimmer and it.get("flyout") == "hold"
        by_id[k.id] = k
        if "row" in it:
            grid.append(k)
    for it in spec.get("items", []):
        if it["kind"] != "picker":
            continue
        p = by_id[it["id"]]
        for c, o in enumerate(it.get("options", [])):
            opt = by_id.get(o)
            if opt is not None:
                opt.row, opt.col = p.row, c  # options take over the picker's row, from the left
                p.options.append(opt)
    bg = parse_color(spec.get("background")) or 0xFF000000
    return Deck(int(spec.get("rows", 1)), int(spec.get("cols", 1)), bg, grid, by_id)


def visible_keys(deck: Deck, open_picker: str | None) -> list[Key]:
    """The grid, with an open picker's row replaced by its options (visibleTiles)."""
    p = deck.by_id.get(open_picker) if open_picker else None
    if p is None or p.kind != "picker":
        return deck.grid
    return [k for k in deck.grid if k.row != p.row] + p.options


# --------------------------------------------------------------------------------------------
# geometry (screen pixels of the deck, before zoom)
# --------------------------------------------------------------------------------------------

def key_x(col: int) -> float:
    return MARGIN + col * (KEY + GAP)


def key_y(row: int) -> float:
    return MARGIN + row * (KEY + GAP)


@dataclass(frozen=True)
class Geometry:
    width: int
    height: int
    rows: int
    cols: int

    @property
    def grid_w(self) -> float:
        return MARGIN + self.cols * (KEY + GAP) - GAP

    @property
    def grid_h(self) -> float:
        return 2 * MARGIN + self.rows * (KEY + GAP) - GAP

    @property
    def scale(self) -> float:
        # the strip right of the grid is LIGHT_STRIP design units wide, scaled like the keys
        return min(self.width / (self.grid_w + LIGHT_STRIP), self.height / self.grid_h)

    @property
    def key_px(self) -> float:
        return KEY * self.scale

    def key_box(self, row: int, col: int) -> tuple[float, float, float, float]:
        s = self.scale
        x, y = key_x(col), key_y(row)
        return x * s, y * s, (x + KEY) * s, (y + KEY) * s

    def cell_at(self, x: float, y: float) -> tuple[int, int] | None:
        """The grid cell under screen pixel (x, y), or None (gaps count as no cell)."""
        s = self.scale
        dx, dy = x / s, y / s
        for r in range(self.rows):
            for c in range(self.cols):
                if key_x(c) <= dx <= key_x(c) + KEY and key_y(r) <= dy <= key_y(r) + KEY:
                    return r, c
        return None

    def light_cx(self) -> float:
        return (self.grid_w * self.scale + self.width) / 2

    def light_top(self) -> float:
        """Row 0's top edge in screen px: the status light starts level with the keys."""
        return key_y(0) * self.scale

    def in_light(self, x: float, y: float) -> bool:
        return (x >= self.grid_w * self.scale
                and y <= self.light_top() + (LIGHT_H + 12) * self.scale)

    # -- speaker and sun, stacked in the bottom-right corner --
    def strip_icon_cy(self, i: int) -> float:
        last = len(STRIP_KINDS) - 1
        bottom = (self.grid_h - MARGIN) * self.scale
        return bottom - (STRIP_ICON_BOTTOM + (last - i) * STRIP_ICON_STEP) * self.scale

    def strip_icon_at(self, x: float, y: float) -> int:
        """0 = speaker, 1 = sun, -1 = neither (MainActivity.stripIconAt)."""
        if x < self.grid_w * self.scale:
            return -1
        for i in range(len(STRIP_KINDS)):
            if abs(y - self.strip_icon_cy(i)) <= STRIP_ICON_STEP * self.scale / 2:
                return i
        return -1

    def strip_fader(self, kind: str, value: float) -> "Fader":
        """The speaker's/sun's fly-out over the grid's last column (openStripFader)."""
        s = self.scale
        i = STRIP_KINDS.index(kind)
        f = Fader(kind, STRIP_ICONS[i], (VOLUME_ACCENT, BRIGHT_ACCENT)[i], value,
                  0.0 if kind == "volume" else MIN_BRIGHT / 100, scale=s)
        return f.at(key_x(self.cols - 1) * s, self.light_top(),
                    (key_x(self.cols - 1) + KEY) * s, (self.grid_h - MARGIN) * s)

    def dimmer_fader(self, k: "Key") -> "Fader":
        """A dimmer key's fly-out: the shared fader over the key's own column (openDimmer)."""
        s = self.scale
        f = Fader(DIMMER_KIND, k.icon or "", k.fill_color, 0.0, 0.0, scale=s)
        return f.at(key_x(k.col) * s, self.light_top(), (key_x(k.col) + KEY) * s,
                    (self.grid_h - MARGIN) * s)

    def dimmer_panels(self, k: "Key", look: Mapping[str, Any]
                      ) -> tuple["Fader", "Fader | None", "Swatches | None"]:
        """MainActivity.placeDimmerPanels: the brightness fader over the key, then the kelvin
        fader and the presets in the next columns (dimmer_columns)."""
        s = self.scale
        top, bottom = self.light_top(), (self.grid_h - MARGIN) * s
        presets = dimmer_presets(k, look)
        has_ct = _has_ct(look)
        cs = dimmer_columns(k.col, self.cols, 1 + has_ct + (presets is not None))

        def box(c: int) -> tuple[float, float, float, float]:
            return key_x(c) * s, top, (key_x(c) + KEY) * s, bottom

        f = self.dimmer_fader(k).at(*box(cs[0]))
        ct = sw = None
        i = 1
        if has_ct and i < len(cs):
            ct = Fader(DIMMER_CT_KIND, "", WHITE, 0.0, 0.0, scale=s).at(*box(cs[i]))
            ct.gradient = kelvin_gradient(int(look["kmin"]), int(look["kmax"]))
            i += 1
        if presets is not None and i < len(cs):
            sw = Swatches(*box(cs[i]), colors=presets)
        return f, ct, sw

    def thermo_boxes(self, k: "Key", v: Mapping[str, Any] | None
                     ) -> list[tuple[int, tuple[float, float, float, float]]]:
        """MainActivity.placeThermo: (kind, box) of each pop-over panel, the setpoint over
        the key, the rest in the next columns (dimmer_columns)."""
        s = self.scale
        top, bottom = self.light_top(), (self.grid_h - MARGIN) * s
        kinds = thermo_panels(v)
        cs = dimmer_columns(k.col, self.cols, len(kinds))
        return [(kind, (key_x(c) * s, top, (key_x(c) + KEY) * s, bottom))
                for kind, c in zip(kinds, cs)]

    def in_banner(self, y: float) -> bool:
        return y <= BANNER_HEIGHT * self.scale


# ---- thermostats (Thermostat.java) --------------------------------------------------------

def _pick(names: tuple[str, ...], values: tuple, name: str, other: Any) -> Any:
    return values[names.index(name)] if name in names else other


def mode_icon(mode: str) -> str:
    return _pick(THERMO_MODES, THERMO_MODE_ICONS, mode, OTHER_MODE_ICON)


def mode_fill(mode: str) -> int:
    return _pick(THERMO_MODES, THERMO_MODE_FILLS, mode, OTHER_FILL)


def mode_icon_color(mode: str) -> int:
    return _pick(THERMO_MODES, THERMO_MODE_ICON_COLORS, mode, OTHER_ICON_COLOR)


def action_color(action: str) -> int:
    return _pick(THERMO_ACTIONS, THERMO_ACTION_COLORS, action, OTHER_ACTION_COLOR)


def _jround(v: float) -> int:
    return math.floor(v + 0.5)  # Java's Math.round


def fmt_target(v: float, step: float) -> str:
    """Thermostat.fmtTarget: "21°" / "21.5°"."""
    whole = step >= 1 and abs(step - round(step)) < 1e-6
    if whole or abs(v - round(v)) < 0.05:
        return f"{_jround(v)}°"
    return f"{v:.1f}°"


def fmt_current(v: float) -> str:
    return f"{_jround(v)}°" if abs(v - round(v)) < 0.05 else f"{v:.1f}°"


def _num(v: float) -> str:
    r = round(v * 100) / 100
    return str(int(r)) if r == int(r) else str(r)


def step_label(up: bool, step: float) -> str:
    return ("+" if up else "-") + _num(step) + "°"


def _choices(v: Mapping[str, Any] | None, key: str) -> list[tuple[str, str]]:
    out = []
    for e in (v or {}).get(key) or []:
        if isinstance(e, (list, tuple)) and len(e) >= 2 and isinstance(e[0], str):
            out.append((e[0], str(e[1])))
    return out


def thermo_running(v: Mapping[str, Any] | None) -> bool:
    return bool(v) and v.get("available", True) and v.get("mode") not in (None, "", "off")


def thermo_can_step(v: Mapping[str, Any] | None) -> bool:
    return (bool(v) and bool(v.get("available", True))
            and isinstance(v.get("target"), (int, float)) and v.get("mode") != "off")


def thermo_panels(v: Mapping[str, Any] | None) -> list[int]:
    """Thermostat.panels: the setpoint, then modes / fans / presets when HA lists any."""
    return [SETPOINT] + [k for k, n in ((MODES, "modes"), (FANS, "fans"), (PRESETS, "presets"))
                         if _choices(v, n)]


def thermo_choices(v: Mapping[str, Any] | None, kind: int) -> list[tuple[str, str]]:
    return _choices(v, {MODES: "modes", FANS: "fans", PRESETS: "presets"}.get(kind, ""))


def thermo_active(v: Mapping[str, Any] | None, kind: int) -> str:
    return str((v or {}).get({MODES: "mode", FANS: "fan", PRESETS: "preset"}.get(kind, ""))
               or "")


def thermo_head(kind: int) -> float:
    return THERMO_HEAD_H if kind == FANS else 0


def thermo_fit(top: float, bottom: float, kind: int, n: int) -> int:
    """Thermostat.fit: how many of n choices fit (rows of at least THERMO_MIN_ROW)."""
    h = bottom - top - thermo_head(kind) - 2 * THERMO_PAD
    return max(0, min(n, math.floor(h / THERMO_MIN_ROW)))


def thermo_row_h(top: float, bottom: float, kind: int, n: int) -> float:
    return (bottom - top - thermo_head(kind) - 2 * THERMO_PAD) / max(1, n)


def thermo_row_cy(top: float, bottom: float, kind: int, n: int, i: int) -> float:
    return top + thermo_head(kind) + THERMO_PAD + thermo_row_h(top, bottom, kind, n) * (i + 0.5)


def thermo_row_at(top: float, bottom: float, kind: int, n: int, y: float) -> int:
    """Thermostat.rowAt: the nearest row, -1 on the header."""
    if n <= 0 or y < top + thermo_head(kind):
        return -1
    i = math.floor((y - top - thermo_head(kind) - THERMO_PAD)
                   / thermo_row_h(top, bottom, kind, n))
    return min(max(i, 0), n - 1)


def thermo_step_at(top: float, bottom: float, y: float) -> int:
    """Thermostat.stepAt: +1 in the top third, -1 in the bottom third, else 0."""
    third = (bottom - top) / 3
    return 1 if y < top + third else -1 if y > bottom - third else 0


def thermo_target_text(v: Mapping[str, Any]) -> str:
    """MainActivity.thermoTargetText."""
    if not v.get("available", True):
        return "--"
    step = float(v.get("step") or 0.5)
    tgt = v.get("target")
    if isinstance(tgt, (int, float)):
        return fmt_target(float(tgt), step)
    if isinstance(v.get("low"), (int, float)) and isinstance(v.get("high"), (int, float)):
        return fmt_target(float(v["low"]), step) + "-" + fmt_target(float(v["high"]), step)
    return "--"


# ---- vertical faders (Fader.java): shared math for the strip faders and the dimmer bar ----

def fader_level_at(y: float, top: float, bottom: float, pad: float, default: int) -> int:
    """Fader.levelAt: the level for a touch at y on a track inset by ``pad`` at both ends
    (Java's Math.round, so halves round up as on the deck)."""
    t0, t1 = top + pad, bottom - pad
    if t1 <= t0:
        return default
    return max(0, min(100, math.floor((t1 - y) / (t1 - t0) * 100 + 0.5)))


def fader_y(pct: int, top: float, bottom: float, pad: float) -> float:
    """Fader.yFor: the y of a level's edge (inverse of fader_level_at)."""
    t0, t1 = top + pad, bottom - pad
    return t1 - (t1 - t0) * max(0, min(100, pct)) / 100


@dataclass
class Fader:
    """A fly-out fader (a Fader.java instance): the speaker's, the sun's, or a dimmer key's
    (Geometry.dimmer_fader; ``text`` and ``icon_lit`` come from its light).

    ``value`` is 0..1, never below ``min``; the panel is ``(left, top, right, bottom)`` in
    screen px. A touch anywhere on the panel sets the value from its height."""
    kind: str
    icon: str
    accent: int
    value: float
    min: float = 0.0
    left: float = 0.0
    top: float = 0.0
    right: float = 0.0
    bottom: float = 0.0
    dragging: bool = False
    text: str | None = None  # shown instead of "42%" (a dimmer: "Uit")
    icon_lit: bool = False   # icon in the accent colour (a dimmer that is on)
    gradient: tuple[int, ...] | None = None  # the whole track, bottom to top, plus a thumb
    blank: bool = False      # no value to show: no fill, no thumb
    scale: float = 1.0       # Geometry.scale: the FADER_* design units -> screen px

    def __post_init__(self) -> None:
        self.min = max(0.0, min(1.0, self.min))
        self.value = self._clamp(self.value)

    def _clamp(self, v: float) -> float:
        return max(self.min, max(0.0, min(1.0, v)))

    def at(self, left: float, top: float, right: float, bottom: float) -> "Fader":
        self.left, self.top, self.right, self.bottom = left, top, right, bottom
        return self

    def track(self) -> tuple[float, float, float, float]:
        cx = (self.left + self.right) / 2
        u = self.scale
        return (cx - FADER_TRACK_W * u / 2, self.top + FADER_LABEL_H * u,
                cx + FADER_TRACK_W * u / 2, self.bottom - FADER_ICON_H * u)

    @property
    def hit(self) -> float:
        """Fader.hitMargin: the touch margin around the panel, screen px."""
        return FADER_HIT * self.scale

    def fill_top(self) -> float:
        _l, t, _r, b = self.track()
        return b - (b - t) * self.value

    def contains(self, x: float, y: float) -> bool:
        m = self.hit
        return (self.left - m <= x <= self.right + m and self.top - m <= y <= self.bottom + m)

    def value_at(self, y: float) -> float:
        _l, t, _r, b = self.track()
        return self.value if b <= t else self._clamp((b - y) / (b - t))

    def drag(self, y: float) -> bool:
        self.dragging = True
        v = self.value_at(y)
        changed = v != self.value
        self.value = v
        return changed

    def release(self) -> None:
        self.dragging = False

    @property
    def percent(self) -> int:
        return int(self.value * 100 + 0.5)  # Math.round


def geometry(spec: Mapping[str, Any], caps: Mapping[str, Any] | None) -> Geometry:
    screen = (caps or {}).get("screen") or DEFAULT_SCREEN
    return Geometry(int(screen[0]), int(screen[1]), int(spec.get("rows", 1)),
                    int(spec.get("cols", 1)))


def key_at(deck: Deck, geo: Geometry, open_picker: str | None, x: float, y: float
           ) -> Key | None:
    cell = geo.cell_at(x, y)
    if cell is None:
        return None
    for k in visible_keys(deck, open_picker):
        if (k.row, k.col) == cell:
            return k
    return None


# --------------------------------------------------------------------------------------------
# text
# --------------------------------------------------------------------------------------------

@lru_cache(maxsize=64)
def font(size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_PATH), max(1, round(size)))


_MEASURE = 160  # measure at a large size and scale down: unhinted advance widths


def text_width(text: str, size: float) -> float:
    return font(_MEASURE).getlength(text) * size / _MEASURE


def fit_size(text: str, width: float, max_size: int, min_size: int) -> int:
    """fitText: shrink from ``max_size`` by 1 until ``text`` fits ``width`` or ``min_size``."""
    size = max_size
    while size > min_size and text_width(text, size) > width:
        size -= 1
    return size


def fits(text: str, width: float, max_size: int, min_size: int) -> bool:
    return text_width(text, fit_size(text, width, max_size, min_size)) <= width


def label_problems(spec: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(item id, message) for every label the deck would draw wider than its key."""
    deck = build_deck(spec)
    out = []
    for k in deck.by_id.values():
        if k.kind == "stat":
            if text_width(k.label, LABEL_MAX) > KEY - 4:
                out.append((k.id, f"label {k.label!r} is wider than the key (tile labels "
                                  "don't shrink)"))
            continue
        labels = [k.label]
        if k.kind == "picker":  # "Mode · <option>" while an option is active
            labels += [f"{k.label} · {o.label}" for o in k.options]
        for lb in labels:
            if not fits(lb, KEY - 8, LABEL_MAX, LABEL_MIN):
                out.append((k.id, f"label {lb!r} doesn't fit, even at {LABEL_MIN} px"))
                break
    return out


# --------------------------------------------------------------------------------------------
# drawing
# --------------------------------------------------------------------------------------------

@dataclass
class DeckState:
    """What the deck shows besides the layout: the bridge's view and local UI state."""
    view: Mapping[tuple[str, str], Any] = field(default_factory=dict)  # bridge.compute_view
    light: str = "green"  # red | amber | green
    open_picker: str | None = None
    pressed: str | None = None
    banner: tuple[str, int] | None = None  # (text, accent ARGB)
    volume: int = DEFAULT_VOLUME  # the speaker's level, 0..100
    brightness: int = 100         # the sun's level (normal backlight), 10..100
    fader: Fader | None = None    # an open fly-out fader (Geometry.strip_fader, the dimmer)
    dimmer: str | None = None     # or: this dimmer's whole fly-out, drawn from the view
    strip_pressed: int = -1       # 0 speaker / 1 sun held down
    open_thermo: str | None = None  # the thermostat whose pop-over is open
    thermo_pressed: tuple[int, int] | None = None  # (panel, row / setpoint +1 -1) under a finger
    waiting: bool = False  # "Waiting for PC": no bridge link since the app started
    lang: str = "en"  # the deck's own text (a dimmer fader's "Off")
    hold_progress: float = 0.0  # the pressed key's hold bar, 0..1 (0 = hidden)
    confirm: tuple[str, bool] | None = None  # (key id, its hold?): the confirm overlay is open
    confirm_pressed: str | None = None  # "ok" | "cancel": the overlay key under the finger
    # the camera window (camera.py, MainActivity.drawCamera): (label, frame or None, video w, h)
    camera: tuple[str, Any, int, int] | None = None


@lru_cache(maxsize=128)
def _icon(name: str, px: int, color: int) -> Image.Image | None:
    p = ICONS_DIR / f"{name}.png"
    try:
        src = Image.open(p).convert("RGBA")
    except OSError:
        return None
    alpha = src.getchannel("A").resize((px, px), Image.LANCZOS)
    r, g, b, a = rgba(color)
    out = Image.new("RGBA", (px, px), (r, g, b, 0))
    if a < 255:
        alpha = alpha.point(lambda v: v * a // 255)
    out.putalpha(alpha)
    return out


class _Painter:
    def __init__(self, w: int, h: int, f: float, bg: int) -> None:
        self.f = f
        self.img = Image.new("RGBA", (round(w * f), round(h * f)), rgba(bg))
        self.draw = ImageDraw.Draw(self.img)

    def layer(self, box, radius: float, top: int, bottom: int, width: float = 0) -> None:
        """A rounded rect (filled, or a ``width`` outline) with a vertical gradient."""
        x0, y0, x1, y1 = (round(v * self.f) for v in box)
        w, h = max(1, x1 - x0), max(1, y1 - y0)
        grad = Image.linear_gradient("L").resize((w, h))
        fill = Image.composite(Image.new("RGBA", (w, h), rgba(bottom)),
                               Image.new("RGBA", (w, h), rgba(top)), grad)
        mask = Image.new("L", (w, h), 0)
        md = ImageDraw.Draw(mask)
        r = radius * self.f
        if width:
            md.rounded_rectangle((0, 0, w - 1, h - 1), r, outline=255,
                                 width=max(1, round(width * self.f)))
        else:
            md.rounded_rectangle((0, 0, w - 1, h - 1), r, fill=255)
        alpha = Image.composite(fill.getchannel("A"), Image.new("L", (w, h), 0), mask)
        fill.putalpha(alpha)
        self.img.alpha_composite(fill, (x0, y0))

    def vgradient(self, box, radius: float, stops) -> None:
        """A rounded rect filled with a vertical multi-stop gradient, ``stops[0]`` at the
        bottom (LinearGradient(0, bottom, 0, top, stops, null, CLAMP))."""
        x0, y0, x1, y1 = (round(v * self.f) for v in box)
        w, h = max(1, x1 - x0), max(1, y1 - y0)
        cols = [rgba(c) for c in stops]
        n = len(cols) - 1
        col = Image.new("RGBA", (1, h))
        for py in range(h):
            t = (1 - (py + 0.5) / h) * n
            i = min(n - 1, int(t))
            u = t - i
            col.putpixel((0, py), tuple(round(a + (b - a) * u)
                                        for a, b in zip(cols[i], cols[i + 1])))
        fill = col.resize((w, h))
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius * self.f, fill=255)
        fill.putalpha(mask)
        self.img.alpha_composite(fill, (x0, y0))

    def rrect(self, box, radius: float, color: int) -> None:
        self.layer(box, radius, color, color)

    def circle(self, cx: float, cy: float, r: float, color: int) -> None:
        f = self.f
        layer = Image.new("RGBA", self.img.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse(((cx - r) * f, (cy - r) * f, (cx + r) * f, (cy + r) * f),
                                      fill=rgba(color))
        self.img.alpha_composite(layer)

    def radial(self, cx: float, cy: float, r: float, inner: int, outer: int,
               clip: tuple[float, float, float] | None = None) -> None:
        """RadialGradient(cx, cy, r, inner -> outer, CLAMP) filling circle ``clip``
        ((cx, cy, r); default: the gradient's own circle). Small circles only (lamps)."""
        f = self.f
        ccx, ccy, cr = clip or (cx, cy, r)
        x0, y0 = int((ccx - cr) * f), int((ccy - cr) * f)
        size = int(2 * cr * f) + 2
        ia, oa = rgba(inner), rgba(outer)
        data = []
        for py in range(size):
            for px in range(size):
                X, Y = (x0 + px + 0.5) / f, (y0 + py + 0.5) / f
                if (X - ccx) ** 2 + (Y - ccy) ** 2 > cr * cr:
                    data.append((0, 0, 0, 0))
                    continue
                t = min(1.0, ((X - cx) ** 2 + (Y - cy) ** 2) ** 0.5 / r)
                data.append(tuple(round(i + (o - i) * t) for i, o in zip(ia, oa)))
        layer = Image.new("RGBA", (size, size))
        layer.putdata(data)
        self.img.alpha_composite(layer, (x0, y0))

    def text(self, x: float, y: float, s: str, size: float, color: int, anchor: str) -> None:
        self.draw.text((x * self.f, y * self.f), s, font=font(size * self.f),
                       fill=rgba(color), anchor=anchor)

    def icon(self, name: str | None, cx: float, cy: float, size: float, color: int) -> None:
        if not name:
            return
        px = max(1, round(size * self.f))
        im = _icon(name, px, color)
        if im is not None:
            self.img.alpha_composite(im, (round(cx * self.f - px / 2),
                                          round(cy * self.f - px / 2)))

    def polyline(self, pts, width: float, color: int) -> None:
        f = self.f
        p = [(x * f, y * f) for x, y in pts]
        w = max(1, round(width * f))
        self.draw.line(p, fill=rgba(color), width=w, joint="curve")
        for x, y in (p[0], p[-1]):  # round caps
            self.draw.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=rgba(color))


def _draw_key(p: _Painter, k: Key, st: DeckState, s: float, opts_active: Key | None) -> None:
    pressed = k.id == st.pressed
    lit = bool(st.view.get(("state", k.id))) and k.kind == "button"
    clim = st.view.get(("climate", k.id))
    clim = clim if isinstance(clim, Mapping) else None
    if k.thermostat and clim is not None:  # lit in its mode's colours (onClimate)
        k.active_color = mode_fill(str(clim.get("mode") or ""))
        k.active_icon_color = mode_icon_color(str(clim.get("mode") or ""))
    x0, y0 = key_x(k.col), key_y(k.row)
    cx, cy = x0 + KEY / 2, y0 + KEY / 2
    q = 0.92 if pressed else 1.0  # the deck's pressed scale, about the key's centre

    def P(x: float, y: float) -> tuple[float, float]:
        return (cx + (x - cx) * q) * s, (cy + (y - cy) * q) * s

    def L(v: float) -> float:
        return v * q * s

    r = KEY * 0.14
    base = k.active_color if lit else k.color
    top = mix(base, WHITE, 0.14 if lit else 0.07)
    bottom = mix(base, 0xFF000000, 0.28)
    if pressed:
        top, bottom = dim(top), dim(bottom)
    bx0, by0 = P(x0, y0)
    bx1, by1 = P(x0 + KEY, y0 + KEY)
    p.layer((bx0, by0, bx1, by1), L(r), top, bottom)
    rim_top = with_alpha(k.active_icon_color, 0xC0) if lit else 0x2EFFFFFF
    rim_bottom = with_alpha(k.active_icon_color, 0x40) if lit else 0x0AFFFFFF
    p.layer((bx0, by0, bx1, by1), L(r), rim_top, rim_bottom, width=L(1.2))

    tint = k.active_icon_color if lit else k.icon_color
    glow = k.active_icon_color  # the LED
    if opens_flyout(k, st.view):  # a light with colour: its colour tints icon and LED
        c = dimmer_tint(k, st.view)
        if c:
            tint = glow = c
    if pressed:
        tint = dim(tint)
    if k.thermostat and clim is not None:
        _draw_thermo_face(p, clim, st, x0, y0, lit, pressed, P, L)
    elif k.kind == "stat":
        icon, label = k.icon, k.label
        if k.weather:  # the condition's icon (if the deck has it) and today's high/low
            wx = st.view.get(("weather", k.id))
            wx = wx if isinstance(wx, Mapping) else {}
            if wx.get("icon") and (ICONS_DIR / f"{wx['icon']}.png").is_file():
                icon = wx["icon"]
            if wx.get("sub"):
                label = str(wx["sub"])
            p.icon(icon, *P(cx, y0 + WX_ICON_Y), L(WX_ICON), tint)
        else:
            p.icon(icon, *P(cx, y0 + 17), L(22), tint)
        val = st.view.get(("tile", k.id))
        v = val if isinstance(val, str) else "--"
        fresh = st.light == "green" and isinstance(val, str)
        size = fit_size(v, KEY - 10, VALUE_MAX, VALUE_MIN)
        p.text(*P(cx, y0 + 49), v, L(size), WHITE if fresh else STALE_COLOR, "ms")
        p.text(*P(cx, y0 + 64), label, L(LABEL_MAX), LABEL_COLOR, "ms")
    else:
        if k.kind in ("step_up", "step_down"):
            up = k.kind == "step_up"
            d = 1 if up else -1
            ccy = y0 + 27
            pts = [P(cx - 12, ccy + d * 6), P(cx, ccy - d * 6), P(cx + 12, ccy + d * 6)]
            p.polyline(pts, L(4.5), tint)
        elif k.kind == "picker":
            m = opts_active
            c = m.active_icon_color if m else k.icon_color
            p.icon(m.icon if m else k.icon, *P(cx, y0 + 27), L(32), dim(c) if pressed else c)
        else:
            p.icon(k.icon, *P(cx, y0 + 27), L(32), tint)
        label = k.label
        if k.kind == "picker" and opts_active is not None:
            label = f"{k.label} · {opts_active.label}"
        size = fit_size(label, KEY - 8, LABEL_MAX, LABEL_MIN)
        p.text(*P(cx, y0 + 63), label, L(size), WHITE if lit else BUTTON_LABEL_COLOR, "ms")
        lv = dimmer_shown(k, st.view)
        if lv is not None and lv[1]:  # the brightness, small, top left
            p.text(*P(x0 + 7, y0 + 15), f"{lv[0]}%", L(10),
                   k.active_icon_color if lit else BUTTON_LABEL_COLOR, "ls")
    if lit:
        p.circle(*P(x0 + KEY - 9, y0 + 9), L(4.5), with_alpha(glow, 0x55))
        p.circle(*P(x0 + KEY - 9, y0 + 9), L(2.5), glow)
    if pressed and st.hold_progress > 0:  # MainActivity.drawHoldBar
        left, right = x0 + 10, x0 + KEY - 10
        top, bot = y0 + KEY - 5, y0 + KEY - 2.5
        color = k.active_icon_color if lit else k.icon_color
        p.rrect((*P(left, top), *P(right, bot)), L(1.25), HOLD_TRACK)
        fill = left + (right - left) * min(1.0, st.hold_progress)
        p.rrect((*P(left, top), *P(fill, bot)), L(1.25), color)


def confirm_cells(rows: int, cols: int, key_row: int, key_col: int
                  ) -> tuple[int, int, int, int]:
    """Gesture.confirmCells: (row, icon col, cancel col, ok col), -1 = not shown. The middle
    row, centred: the key's icon, the cross, the tick; never the tick on the asking key."""
    row = rows // 2
    icon = cancel = -1
    if cols >= 3:
        c0 = (cols - 3) // 2
        icon, cancel, ok = c0, c0 + 1, c0 + 2
    elif cols == 2:
        cancel, ok = 0, 1
    else:
        ok = 0
    if row == key_row and ok == key_col and cancel >= 0:
        ok, cancel = cancel, ok
    return row, icon, cancel, ok


def _plain_key(p: _Painter, row: int, col: int, base: int, pressed: bool, s: float) -> None:
    """MainActivity.drawPlainKey: a key face without content."""
    x0, y0 = key_x(col), key_y(row)
    cx, cy = x0 + KEY / 2, y0 + KEY / 2
    q = 0.92 if pressed else 1.0
    top, bottom = mix(base, WHITE, 0.07), mix(base, 0xFF000000, 0.28)
    if pressed:
        top, bottom = dim(top), dim(bottom)
    box = tuple(v * s for v in (cx - KEY / 2 * q, cy - KEY / 2 * q, cx + KEY / 2 * q,
                                cy + KEY / 2 * q))
    p.layer(box, KEY * 0.14 * q * s, top, bottom)
    p.layer(box, KEY * 0.14 * q * s, 0x2EFFFFFF, 0x0AFFFFFF, width=1.2 * q * s)


def _draw_confirm(p: _Painter, deck: "Deck", st: DeckState, s: float) -> None:
    """MainActivity.drawConfirm: the key's icon, a cross (cancel) and a tick (go ahead)."""
    k = deck.by_id.get(st.confirm[0]) if st.confirm else None
    if k is None:
        return
    row, icon, cancel, ok = confirm_cells(deck.rows, deck.cols, k.row, k.col)
    if icon >= 0:
        lit = bool(st.view.get(("state", k.id))) and k.kind == "button"
        _plain_key(p, row, icon, k.active_color if lit else k.color, False, s)
        cx, cy = key_x(icon) + KEY / 2, key_y(row) + KEY / 2
        tint = k.active_icon_color if lit else k.icon_color
        if k.kind in ("step_up", "step_down"):
            d = 1 if k.kind == "step_up" else -1
            p.polyline([(v[0] * s, v[1] * s) for v in ((cx - 12, cy + d * 6), (cx, cy - d * 6),
                                                       (cx + 12, cy + d * 6))], 4.5 * s, tint)
        else:
            p.icon(k.icon, cx * s, cy * s, 32 * s, tint)
    if cancel >= 0:
        pr = st.confirm_pressed == "cancel"
        _plain_key(p, row, cancel, KEY_COLOR, pr, s)
        cx, cy, h = key_x(cancel) + KEY / 2, key_y(row) + KEY / 2, 11
        c = dim(ICON_COLOR) if pr else ICON_COLOR
        p.polyline([((cx - h) * s, (cy - h) * s), ((cx + h) * s, (cy + h) * s)], 4.5 * s, c)
        p.polyline([((cx - h) * s, (cy + h) * s), ((cx + h) * s, (cy - h) * s)], 4.5 * s, c)
    pr = st.confirm_pressed == "ok"
    _plain_key(p, row, ok, CONFIRM_OK_COLOR, pr, s)
    cx, cy = key_x(ok) + KEY / 2, key_y(row) + KEY / 2
    p.polyline([((cx - 13) * s, (cy + 1) * s), ((cx - 4) * s, (cy + 10) * s),
                ((cx + 14) * s, (cy - 9) * s)], 4.5 * s,
               dim(CONFIRM_OK_ICON) if pr else CONFIRM_OK_ICON)


def _draw_thermo_face(p: _Painter, v: Mapping[str, Any] | None, st: DeckState, x0: float,
                      y0: float, lit: bool, pressed: bool, P, L) -> None:
    """MainActivity.drawThermoFace: the room temperature large, the setpoint small top left
    while it runs, the action pill at the bottom."""
    v = v or {}
    cx = x0 + KEY / 2
    avail = bool(v) and bool(v.get("available", True))
    fresh = st.light == "green" and avail
    cur = v.get("current")
    big = fmt_current(float(cur)) if avail and isinstance(cur, (int, float)) else "--"
    small = thermo_target_text(v) if avail and thermo_running(v) else None
    color = WHITE if fresh else STALE_COLOR
    if pressed:
        color = dim(color)
    p.text(*P(cx, y0 + 40), big, L(fit_size(big, KEY - 10, 22, 11)), color, "ms")
    if small is not None:
        p.text(*P(x0 + 7, y0 + 15), small, L(10),
               mode_icon_color(str(v.get("mode") or "")) if lit else BUTTON_LABEL_COLOR, "ls")
    label = str(v.get("action_label") or "")
    if avail and label:
        bx0, by0 = P(x0 + PILL_INSET, y0 + PILL_TOP)
        bx1, by1 = P(x0 + KEY - PILL_INSET, y0 + PILL_BOTTOM)
        p.rrect((bx0, by0, bx1, by1), L((PILL_BOTTOM - PILL_TOP) / 2),
                action_color(str(v.get("action") or "")))
        size = fit_size(label, KEY - 2 * PILL_INSET - 6, 10, 8)
        p.text(*P(cx, y0 + PILL_BOTTOM - 4), label, L(size), WHITE, "ms")


def dimmer_shown(k: Key, view: Mapping[tuple[str, str], Any]) -> tuple[int, bool, bool] | None:
    """(level, on, available) of a dimmer key's light, or None (not a dimmer, no level yet,
    or a light that can't dim: then it is a plain toggle)."""
    if not k.dimmer:
        return None
    v = view.get(("level", k.id))
    if not isinstance(v, Mapping) or not v.get("dimmable", True):
        return None
    on = bool(v.get("on"))
    return (int(v.get("value", 0)) if on else 0), on, bool(v.get("available", True))


def opens_flyout(k: Key, view: Mapping[tuple[str, str], Any]) -> bool:
    """MainActivity.opensFlyout: a dimmer, unless HA said its light can't dim."""
    if not k.dimmer:
        return False
    v = view.get(("level", k.id))
    return not isinstance(v, Mapping) or bool(v.get("dimmable", True))


# ---- a dimmer's colour: kelvin fader and presets (Dimmer.java's colour half) -------------

@dataclass
class Swatches:
    """A colour light's preset column (MainActivity.swatchBox + its colours)."""
    left: float
    top: float
    right: float
    bottom: float
    colors: tuple[int, ...] = ()
    selected: int = -1  # the light's colour (ringed)
    pressed: int = -1

    def cy(self, i: int) -> float:
        return swatch_cy(self.top, self.bottom, len(self.colors), i)

    @property
    def r(self) -> float:
        return swatch_r(self.left, self.top, self.right, self.bottom, len(self.colors))

    def at(self, x: float, y: float) -> int:
        return swatch_at(self.left, self.top, self.right, self.bottom, len(self.colors), x, y)


def _has_ct(look: Mapping[str, Any]) -> bool:
    lo, hi = look.get("kmin"), look.get("kmax")
    return isinstance(lo, int) and isinstance(hi, int) and 0 < lo < hi


def dimmer_presets(k: Key, look: Mapping[str, Any]) -> tuple[int, ...] | None:
    """MainActivity.presets: the key's colour presets, if its light takes colour."""
    cs = k.colors if k.colors is not None else tuple(parse_color(c) or 0
                                                     for c in DM.DEFAULT_COLORS)
    return cs if look.get("color") and cs else None


def dimmer_columns(col: int, cols: int, n: int) -> list[int]:
    """Dimmer.columns: the key's column, then right while they fit, then left."""
    n = max(1, min(n, cols))
    out = [col]
    out += [c for c in range(col + 1, cols)][:n - 1]
    out += [c for c in range(col - 1, -1, -1)][:n - len(out)]
    return out


def kelvin_rgb(kelvin: float) -> int:
    """Dimmer.kelvinRgb as ARGB (bridge/dimmer.py kelvin_rgb)."""
    r, g, b = DM.kelvin_rgb(kelvin)
    return 0xFF000000 | r << 16 | g << 8 | b


def kelvin_gradient(kmin: int, kmax: int) -> tuple[int, ...]:
    """Dimmer.kelvinGradient: 5 stops, warm (bottom) to cool (top)."""
    return tuple(kelvin_rgb(kmin + (kmax - kmin) * i / 4) for i in range(5))


def kelvin_at(value: float, kmin: int, kmax: int) -> int:
    """Dimmer.kelvinAt: fader value -> kelvin snapped to KELVIN_STEP (Java's Math.round)."""
    k = math.floor((kmin + (kmax - kmin) * value) / KELVIN_STEP + 0.5) * KELVIN_STEP
    return max(kmin, min(kmax, k))


def kelvin_value(kelvin: int, kmin: int, kmax: int) -> float:
    return 0.0 if kmax <= kmin else max(0.0, min(1.0, (kelvin - kmin) / (kmax - kmin)))


def swatch_cy(top: float, bottom: float, n: int, i: int) -> float:
    step = (bottom - top - 2 * SWATCH_PAD) / n
    return top + SWATCH_PAD + step * (i + 0.5)


def swatch_r(left: float, top: float, right: float, bottom: float, n: int) -> float:
    step = (bottom - top - 2 * SWATCH_PAD) / max(1, n)
    return max(4.0, min((right - left) / 2 - 12, step / 2 - 5))


def swatch_at(left: float, top: float, right: float, bottom: float, n: int,
              x: float, y: float) -> int:
    if n <= 0 or not (left - FADER_HIT <= x <= right + FADER_HIT
                      and top - FADER_HIT <= y <= bottom + FADER_HIT):
        return -1
    step = (bottom - top - 2 * SWATCH_PAD) / n
    return max(0, min(n - 1, math.floor((y - top - SWATCH_PAD) / step)))


def _hsv(c: int) -> tuple[float, float, float]:
    import colorsys
    h, s_, v = colorsys.rgb_to_hsv(((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255,
                                   (c & 255) / 255)
    return h * 360, s_, v


def preset_for(rgb: int, presets: tuple[int, ...] | None) -> int:
    """Dimmer.presetFor: the preset within 20 degrees of hue of a saturated colour, or -1."""
    if not rgb or not presets:
        return -1
    h, sat, _v = _hsv(rgb)
    if sat < 0.3:
        return -1
    best, best_d = -1, 20.0
    for i, c in enumerate(presets):
        d = abs(_hsv(c)[0] - h)
        d = min(d, 360 - d)
        if d <= best_d:
            best, best_d = i, d
    return best


def dimmer_look(k: Key, view: Mapping[tuple[str, str], Any]) -> Mapping[str, Any]:
    v = view.get(("level", k.id)) if k.dimmer else None
    return v if isinstance(v, Mapping) else {}


def dimmer_tint(k: Key, view: Mapping[tuple[str, str], Any]) -> int:
    """Dimmer.Model.tint (no finger): the light's colour while on, 0 = none."""
    lv = dimmer_shown(k, view)
    if lv is None or not lv[1]:
        return 0
    return parse_color(dimmer_look(k, view).get("rgb")) or 0


def sync_ct_fader(f: Fader, k: Key, view: Mapping[tuple[str, str], Any]) -> None:
    """MainActivity.syncCtFader: HA's kelvin, "--" outside colour-temperature mode."""
    look = dimmer_look(k, view)
    kmin, kmax = int(look.get("kmin", 0)), int(look.get("kmax", 0))
    on = bool(look.get("on"))
    kel = look.get("kelvin") if on else None
    kel = kel if isinstance(kel, int) and kel > 0 else -1
    if f.dragging:
        kel = kelvin_at(f.value, kmin, kmax)
    elif kel > 0:
        f.value = kelvin_value(kel, kmin, kmax)
    f.blank = kel <= 0
    f.text = f"{kel}K" if kel > 0 else "--"


def sync_swatches(sw: Swatches, k: Key, view: Mapping[tuple[str, str], Any]) -> None:
    look = dimmer_look(k, view)
    on = bool(look.get("on"))
    sw.selected = preset_for(parse_color(look.get("rgb")) or 0, sw.colors) \
        if on and not look.get("kelvin") else -1


def dimmer_flyout(geo: "Geometry", k: Key, view: Mapping[tuple[str, str], Any], lang: str
                  ) -> tuple[Fader, Fader | None, Swatches | None]:
    """A dimmer's whole fly-out as the deck shows it now (render's ``DeckState.dimmer``)."""
    f, ct, sw = geo.dimmer_panels(k, dimmer_look(k, view))
    sync_dimmer_fader(f, k, view, lang)
    if ct is not None:
        sync_ct_fader(ct, k, view)
    if sw is not None:
        sync_swatches(sw, k, view)
    return f, ct, sw


def dimmer_on_power(f: Fader, x: float, y: float) -> bool:
    """Dimmer.onPower: the icon below the pill switches the light on/off."""
    m = f.hit
    return f.left - m <= x <= f.right + m and f.track()[3] < y <= f.bottom + m


def sync_dimmer_fader(f: Fader, k: Key, view: Mapping[tuple[str, str], Any],
                      lang: str, local: int | None = None) -> None:
    """MainActivity.syncDimmerFader: value, text and icon from the light (unless dragging;
    ``local`` = the finger's value held just after a release)."""
    shown = dimmer_shown(k, view)
    known = ("level", k.id) in view
    level, on, avail = shown if shown is not None else (0, False, True)
    if local is not None:
        level, on = local, local > 0
    if not f.dragging:
        f.value = f._clamp(level / 100)
    lit = known and avail and on
    f.icon_lit = lit
    f.text = "--" if not known or not avail else None if lit else ("Uit" if lang == "nl"
                                                                    else "Off")
    tint = dimmer_tint(k, view) if lit and local is None else 0
    f.accent = k.fill_color if k.fill_set or not tint else tint


def _draw_light(p: _Painter, geo: Geometry, light: int) -> None:
    """MainActivity.drawTrafficLight: one lamp, green, amber or red."""
    u = geo.scale  # the strip is in design units, like the keys
    cx, cy, r = geo.light_cx(), geo.light_top() + LIGHT_H / 2 * u, LAMP_R * u
    c = LAMP_COLORS[light]
    p.radial(cx, cy, r * 2.1, with_alpha(c, 0x80), with_alpha(c, 0))
    p.radial(cx - 2 * u, cy - 2 * u, r * 1.3, mix(c, WHITE, 0.55), c, clip=(cx, cy, r))


def _draw_strip_icons(p: _Painter, geo: Geometry, st: "DeckState") -> None:
    """MainActivity.drawStripIcons: speaker and sun, each with its level in small print."""
    cx, u = geo.light_cx(), geo.scale
    levels = (st.volume, st.brightness)
    for i, kind in enumerate(STRIP_KINDS):
        cy = geo.strip_icon_cy(i)
        is_open = st.fader is not None and st.fader.kind == kind
        color = (VOLUME_ACCENT, BRIGHT_ACCENT)[i] if is_open else ICON_COLOR
        if st.strip_pressed == i:
            color = dim(color)
        p.icon(STRIP_ICONS[i], cx, cy - 6 * u, STRIP_ICON * u, color)
        p.text(cx, cy + 17 * u, str(levels[i]), 9 * u, LABEL_COLOR, "ms")


def _draw_fader(p: _Painter, f: Fader) -> None:
    """MainActivity.drawFader: key-style panel, a pill filled from the bottom, the value on
    top, the icon at the bottom."""
    cx, u = (f.left + f.right) / 2, f.scale
    _draw_panel(p, f.left, f.top, f.right, f.bottom, u)
    tl, tt, tr_, tb = f.track()
    r = (FADER_TRACK_W / 2 - 3) * u
    th = THUMB_H * u
    ft = f.fill_top()
    if f.gradient is not None:
        p.vgradient((tl, tt, tr_, tb), r, f.gradient)
        if not f.blank:
            ty = max(tt + th / 2, min(tb - th / 2, ft))
            p.rrect((tl - 4 * u, ty - th / 2 - 1.5 * u, tr_ + 4 * u, ty + th / 2 + 1.5 * u),
                    4 * u, 0x99000000)
            p.rrect((tl - 3 * u, ty - th / 2, tr_ + 3 * u, ty + th / 2), 3 * u,
                    WHITE if f.dragging else 0xFFE8E8E8)
    else:
        p.rrect((tl, tt, tr_, tb), r, FADER_TRACK)
    if f.gradient is None and not f.blank and tb - ft >= 1:
        p.rrect((tl, ft, tr_, tb), min(r, (tb - ft) / 2),
                f.accent if f.dragging else mix(f.accent, 0xFF000000, 0.15))
    p.text(cx, f.top + 18 * u, f.text if f.text is not None else f"{f.percent}%", 15 * u,
           WHITE, "ms")
    p.icon(f.icon, cx, f.bottom - FADER_ICON_H / 2 * u, 20 * u,
           f.accent if f.dragging or f.icon_lit else ICON_COLOR)


def _draw_panel(p: _Painter, left: float, top: float, right: float, bottom: float,
                s: float = 1.0) -> None:
    """MainActivity.drawPanel: a fly-out panel in the key look (corner radius x scale)."""
    p.layer((left, top, right, bottom), FADER_RADIUS * s, mix(KEY_COLOR, WHITE, 0.07),
            mix(KEY_COLOR, 0xFF000000, 0.28))
    p.layer((left + 0.6, top + 0.6, right - 0.6, bottom - 0.6), FADER_RADIUS * s,
            0x2EFFFFFF, 0x2EFFFFFF, width=1.2)


def _draw_swatches(p: _Painter, sw: Swatches, s: float = 1.0) -> None:
    """MainActivity.drawSwatches: the preset column, the light's colour ringed."""
    _draw_panel(p, sw.left, sw.top, sw.right, sw.bottom, s)
    cx, r = (sw.left + sw.right) / 2, sw.r
    for i, c in enumerate(sw.colors):
        cy = sw.cy(i)
        if i == sw.selected:
            p.circle(cx, cy, r + 3.5, WHITE)
            p.circle(cx, cy, r + 1.5, mix(KEY_COLOR, 0xFF000000, 0.15))
        p.circle(cx, cy, r, dim(c) if i == sw.pressed else c)


def _draw_chevron(p: _Painter, cx: float, cy: float, up: bool, color: int) -> None:
    """MainActivity.drawChevron (12 px each side, 4.5 px stroke)."""
    d = 1 if up else -1
    p.polyline([(cx - 12, cy + d * 6), (cx, cy - d * 6), (cx + 12, cy + d * 6)], 4.5, color)


def _draw_setpoint_panel(p: _Painter, b: tuple[float, float, float, float],
                         v: Mapping[str, Any], st: DeckState, press: int | None) -> None:
    """MainActivity.drawSetpointPanel: up chevron, room temperature, setpoint, action pill,
    down chevron."""
    l, t, r, bt = b
    cx, w = (l + r) / 2, r - l
    third, mid = (bt - t) / 3, (t + bt) / 2
    avail = bool(v.get("available", True))
    fresh = st.light == "green" and avail
    can = thermo_can_step(v)
    up = STEP_UP_COLOR if can else STALE_COLOR
    down = STEP_DOWN_COLOR if can else STALE_COLOR
    _draw_chevron(p, cx, t + third / 2, True, dim(up) if press == 1 else up)
    _draw_chevron(p, cx, bt - third / 2, False, dim(down) if press == -1 else down)
    cur = v.get("current")
    cur_text = fmt_current(float(cur)) if avail and isinstance(cur, (int, float)) else "--"
    p.text(cx, mid - 22, cur_text, 11, LABEL_COLOR if fresh else STALE_COLOR, "ms")
    tgt = thermo_target_text(v)
    p.text(cx, mid + 9, tgt, fit_size(tgt, w - 10, 26, 12),
           WHITE if fresh and can else STALE_COLOR, "ms")
    label = str(v.get("action_label") or "")
    if avail and label:
        pt = mid + 17
        pb = pt + (PILL_BOTTOM - PILL_TOP)
        p.rrect((l + PILL_INSET, pt, r - PILL_INSET, pb), (pb - pt) / 2,
                action_color(str(v.get("action") or "")))
        p.text(cx, pb - 4, label, fit_size(label, w - 2 * PILL_INSET - 6, 10, 8), WHITE, "ms")


def _draw_choice_panel(p: _Painter, b: tuple[float, float, float, float], kind: int,
                       v: Mapping[str, Any], press: int | None) -> None:
    """MainActivity.drawChoicePanel: modes as round icons with their name, fan modes (under
    a fan icon) and presets as pills; the active one in colour."""
    l, t, r, bt = b
    cs = thermo_choices(v, kind)
    n = thermo_fit(t, bt, kind, len(cs))
    act = thermo_active(v, kind)
    cx, w = (l + r) / 2, r - l
    rh = thermo_row_h(t, bt, kind, n)
    if kind == FANS:
        p.icon("mode_fan", cx, t + THERMO_HEAD_H / 2 + 4, 18, ICON_COLOR)
    for j in range(n):
        cid, label = cs[j]
        cy = thermo_row_cy(t, bt, kind, n, j)
        on, pr = cid == act, press == j
        if kind == MODES:
            named = rh >= 48
            rr = min(w / 2 - 16, (rh - 22 if named else rh - 8) / 2)
            ccy = cy - 6 if named else cy
            if on:
                p.circle(cx, ccy, rr + 3.5, WHITE)
                p.circle(cx, ccy, rr + 1.5, mix(KEY_COLOR, 0xFF000000, 0.15))
            fill = mode_fill(cid) if on else CHOICE_IDLE
            p.circle(cx, ccy, rr, dim(fill) if pr else fill)
            ic = mode_icon_color(cid) if on else ICON_COLOR
            p.icon(mode_icon(cid), cx, ccy, rr * 1.15, dim(ic) if pr else ic)
            if named:
                p.text(cx, ccy + rr + 13, label, fit_size(label, w - 8, 10, 8),
                       WHITE if on else LABEL_COLOR, "ms")
        else:
            ph = min(CHOICE_H, rh - 4)
            fill = CHOICE_FILL if on else CHOICE_IDLE
            p.rrect((l + 8, cy - ph / 2, r - 8, cy + ph / 2), ph / 2, dim(fill) if pr else fill)
            p.text(cx, cy + 4, label, fit_size(label, w - 24, 12, 8),
                   WHITE if on else BUTTON_LABEL_COLOR, "ms")


def _draw_thermo_panels(p: _Painter, geo: "Geometry", k: Key, v: Mapping[str, Any],
                        st: DeckState) -> None:
    """MainActivity.drawThermoPanels."""
    for i, (kind, b) in enumerate(geo.thermo_boxes(k, v)):
        _draw_panel(p, *b, geo.scale)
        tp = st.thermo_pressed
        press = tp[1] if tp is not None and tp[0] == i else None
        if kind == SETPOINT:
            _draw_setpoint_panel(p, b, v, st, press)
        else:
            _draw_choice_panel(p, b, kind, v, press)


WAITING_TEXT = {"en": "Waiting for PC", "nl": "Wacht op pc"}  # Strings.java "waiting_pc"


def _draw_waiting(p: _Painter, geo: "Geometry", deck: "Deck", lang: str) -> None:
    """MainActivity.drawWaiting: until the first bridge link, one panel in the middle row:
    a monitor and "Waiting for PC"."""
    s = geo.scale
    rows, cols = deck.rows, deck.cols
    c0, c1 = (1, cols - 2) if cols >= 3 else (0, cols - 1)
    l, r = key_x(c0) * s, (key_x(c1) + KEY) * s
    t, b = key_y(rows // 2) * s, (key_y(rows // 2) + KEY) * s
    _draw_panel(p, l, t, r, b, s)
    text = WAITING_TEXT.get(lang, WAITING_TEXT["en"])
    tw = text_width(text, 15)
    gw, gap = 34, 12
    x0 = (l + r) / 2 - (gw + gap + tw) / 2
    cy = (t + b) / 2
    p.layer((x0, cy - 14, x0 + gw, cy + 8), 3, ICON_COLOR, ICON_COLOR, width=2.5)
    p.polyline([(x0 + gw / 2, cy + 8), (x0 + gw / 2, cy + 13)], 2.5, ICON_COLOR)
    p.polyline([(x0 + gw / 2 - 7, cy + 14), (x0 + gw / 2 + 7, cy + 14)], 2.5, ICON_COLOR)
    p.circle(x0 + gw / 2, cy - 3, 3.5, BRIGHT_ACCENT)
    p.text(x0 + gw + gap + tw / 2, cy + 5, text, 15, BUTTON_LABEL_COLOR, "ms")


def _draw_banner(p: _Painter, w: int, text: str, accent: int, u: float = 1.0) -> None:
    """MainActivity.drawBannerLine / drawBannerText: design units x ``u`` (the scale)."""
    p.rrect((4 * u, 3 * u, w - 4 * u, BANNER_HEIGHT * u), 8 * u, BANNER_BG)
    p.circle(18 * u, (3 + BANNER_HEIGHT) / 2 * u, 4 * u, accent)
    size = fit_size(text, (w - 44 * u) / u, BANNER_MAX, BANNER_MIN) * u
    p.text(30 * u, ((3 + BANNER_HEIGHT) / 2 + 4.5) * u, text, size, WHITE, "ls")


def render(spec: Mapping[str, Any], state: DeckState | None = None,
           caps: Mapping[str, Any] | None = None, *, zoom: float = 2, supersample: int = 3
           ) -> Image.Image:
    """The deck screen for ``spec`` at the deck's resolution x ``zoom`` (an RGB image)."""
    st = state or DeckState()
    geo = geometry(spec, caps)
    deck = build_deck(spec)
    f = zoom * supersample
    p = _Painter(geo.width, geo.height, f, deck.background)
    s = geo.scale
    keys = visible_keys(deck, st.open_picker)
    taken = {(k.row, k.col) for k in keys}
    for r in range(deck.rows):
        for c in range(deck.cols):
            if (r, c) not in taken:
                x, y = key_x(c), key_y(r)
                p.rrect((x * s, y * s, (x + KEY) * s, (y + KEY) * s), KEY * 0.14 * s,
                        EMPTY_KEY_COLOR)
    for k in keys:
        active = None
        if k.kind == "picker":
            active = next((o for o in k.options if st.view.get(("state", o.id))), None)
        _draw_key(p, k, st, s, active)
    _draw_light(p, geo, LIGHTS.get(st.light, 0))
    _draw_strip_icons(p, geo, st)
    if st.banner:
        _draw_banner(p, geo.width, st.banner[0], st.banner[1], s)
    if st.fader is not None:
        p.rrect((0, 0, geo.width, geo.height), 0, FADER_SCRIM)
        _draw_fader(p, st.fader)
    elif st.dimmer is not None and st.dimmer in deck.by_id and deck.by_id[st.dimmer].dimmer:
        df, ct, sw = dimmer_flyout(geo, deck.by_id[st.dimmer], st.view, st.lang)
        p.rrect((0, 0, geo.width, geo.height), 0, FADER_SCRIM)
        _draw_fader(p, df)
        if ct is not None:
            _draw_fader(p, ct)
        if sw is not None:
            _draw_swatches(p, sw, s)
    elif st.open_thermo is not None and st.open_thermo in deck.by_id \
            and deck.by_id[st.open_thermo].thermostat:
        v = st.view.get(("climate", st.open_thermo))
        p.rrect((0, 0, geo.width, geo.height), 0, FADER_SCRIM)
        _draw_thermo_panels(p, geo, deck.by_id[st.open_thermo],
                            v if isinstance(v, Mapping) else {}, st)
    if st.confirm is not None:
        p.rrect((0, 0, geo.width, geo.height), 0, FADER_SCRIM)
        _draw_confirm(p, deck, st, s)
    if st.waiting:
        p.rrect((0, 0, geo.width, geo.height), 0, FADER_SCRIM)
        _draw_waiting(p, geo, deck, st.lang)
    video = _draw_camera(p, geo, st.camera) if st.camera is not None else None
    out = p.img.resize((round(geo.width * zoom), round(geo.height * zoom)), Image.LANCZOS)
    out = out.convert("RGB")
    if video is not None and st.camera is not None and st.camera[1] is not None:
        box = [round(v * zoom) for v in video]
        out.paste(st.camera[1].convert("RGB").resize((box[2] - box[0], box[3] - box[1])),
                  (box[0], box[1]))
    return out


CAM_DIM = 0xC0000000      # MainActivity.CAM_DIM
CAM_RIM = 0xFF3A3D44
CAM_X_FILL = 0xFF2E3036
CAM_X_COLOR = 0xFFD6D9DE


def _draw_camera(p: _Painter, geo: Geometry, cam: tuple[str, Any, int, int]) -> list[int]:
    """The camera window as the deck draws it; returns the video box (the frame goes there)."""
    import camera as CAM
    label, frame, vw, vh = cam
    w, h = geo.width, geo.height
    g = CAM.window_layout(w, h, vw, vh)
    title = CAM.chrome(h)[0]
    r = max(6, title * 0.3)
    rim = max(1.5, title * 0.05)
    p.rrect((0, 0, w, h), 0, CAM_DIM)
    p.rrect((g[0], g[1], g[2], g[3]), r, CAM_RIM)
    p.rrect((g[0] + rim, g[1] + rim, g[2] - rim, g[3] - rim), max(1, r - rim), KEY_COLOR)
    p.rrect((g[4], g[5], g[6], g[7]), 0, 0xFF000000)
    cy = g[1] + (g[5] - g[1]) / 2
    dot = title * 0.14
    dx = g[0] + title * 0.45
    p.circle(dx, cy, dot, 0xFFFF3B30 if frame is not None else 0xFF8A8F98)
    size = fit_size(label, g[8] - (dx + dot * 2.5) - title * 0.3, round(title * 0.46),
                    round(title * 0.3))
    p.text(dx + dot * 2.5, cy, label, size, WHITE, "lm")
    p.rrect((g[8], g[9], g[10], g[11]), r * 0.7, CAM_X_FILL)
    i = (g[10] - g[8]) * 0.3
    sw = max(2.0, title * 0.08)
    p.polyline([(g[8] + i, g[9] + i), (g[10] - i, g[11] - i)], sw, CAM_X_COLOR)
    p.polyline([(g[10] - i, g[9] + i), (g[8] + i, g[11] - i)], sw, CAM_X_COLOR)
    return g[4:8]
