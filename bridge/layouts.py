"""NavDeck layouts: standalone, deployable deck screens (see docs/layouts.md).

A layout is one TOML file (``deck/layouts/<id>.toml``) that describes a deck screen completely:
grid size, every tile/button/picker with its position and look, and the Home Assistant part
(actions, feedback, tile formatting) the bridge needs.

This module is pure and standard-library only. It knows nothing about Home Assistant beyond
which keys belong to it: ``bridge.py`` feeds :func:`ha_tables` to its existing button/tile
parsers. Everything here is deterministic, so the same file always gives the same ``rev``.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
DEFAULT_LAYOUTS_DIR = PROJECT_ROOT / "deck" / "layouts"
DEFAULT_ICONS_DIR = PROJECT_ROOT / "deck" / "icons"

FALLBACK_LANG = "en"
STYLES = ("key", "step_up", "step_down")
MAX_GRID = 12
_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

# ---- key sets and canonical order ------------------------------------------------------------
LAYOUT_KEYS = ("title", "rows", "cols", "background", "key_color", "icon_color", "text_color",
               "notes")
LAYOUT_COLORS = ("background", "key_color", "icon_color", "text_color")
NOTIFY_KEYS = ("entity", "notes")
# Look keys: drawn by the deck, sent in the spec. Order = canonical order in a file.
LOOK_KEYS = ("row", "col", "label", "icon", "style", "color", "icon_color", "active_color",
             "active_icon_color", "fill_color", "close_after", "colors", "flyout")
ITEM_COLORS = ("color", "icon_color", "active_color", "active_icon_color", "fill_color")
DIMMER_LOOK = ("fill_color", "close_after", "colors", "flyout")  # type = "dimmer" only
MAX_COLORS = 6  # a dimmer's colour presets (dimmer.MAX_COLORS)
TILE_HA_KEYS = ("type", "entity", "attribute", "decimals", "unit", "suffix", "format",
                "state_labels", "state_formats", "off_text", "unavailable_text", "formatter",
                "forecast")
TILE_TYPES = ("weather",)  # no type = a plain value tile
# type = "weather": what goes under the temperature. "today" = today's high/low (one
# weather.get_forecasts call per half hour), "none" = the label.
WEATHER_FORECASTS = ("today", "none")
# Keys a weather tile draws itself: a format can't express its icon/high-low.
WEATHER_REFUSED = ("attribute", "format", "state_labels", "state_formats", "off_text",
                   "formatter")
BUTTON_HA_KEYS = ("type", "domain", "service", "target", "data", "webhook_id", "include_event",
                  "level", "toggle",  # type = "backlight": the deck's own screen
                  "throttle",  # type = "dimmer": s between brightness calls while dragging
                  # type = "thermostat": the fly-out's choices and the -/+ debounce
                  "hvac_modes", "preset_modes", "fan_modes", "debounce",
                  "timeout", "confirm",  # ask on the deck before the tap's action
                  "press", "release",
                  "hold",  # the action of a long press (~0.5 s): a table like the tap's
                  "cooldown", "state_entity", "active_when",
                  # type = "camera": which camera, and its window (camera.py KEY_KEYS)
                  "camera", "entity", "crop", "window", "duration",
                  # type = "pc": an action on this PC (pcaction.py KEYS)
                  "action", "open", "run", "args", "keys", "steps")
# A hold action: the tap action's keys, one level down. Not "dimmer": a fly-out is local.
HOLD_KEYS = ("type", "domain", "service", "target", "data", "webhook_id", "include_event",
             "level", "toggle", "action", "open", "run", "args", "keys", "steps", "timeout",
             "confirm")
HOLD_TYPES = ("service", "webhook", "voice", "backlight", "pc")
FLYOUTS = ("tap", "hold")  # dimmers: which gesture opens the fader (the other one toggles)
PICKER_KEYS = ("row", "col", "label", "icon", "color", "icon_color", "options")
GROUPS = ("tiles", "pickers", "buttons")
DEFAULT_CLOSE_AFTER = 10  # dimmer fly-out: s without a touch before it closes (dimmer.py)
THERMO_CLOSE_AFTER = 15  # thermostat fly-out: the same (climate.py)
THERMO_KEYS = ("hvac_modes", "preset_modes", "fan_modes", "debounce")  # type = "thermostat"
TOP_ORDER = ("layout", "notify") + GROUPS + ("camera",)

# Strings that may be a {lang = text} table. state_labels is a table of these.
TRANSLATABLE = ("title", "label", "suffix", "unit", "off_text", "unavailable_text")


class LayoutError(ValueError):
    pass


# --------------------------------------------------------------------------------------------
# Translatable text
# --------------------------------------------------------------------------------------------

def _check_text(v: Any, where: str, warnings: list[str]) -> None:
    if isinstance(v, str):
        return
    if (isinstance(v, dict) and v and all(isinstance(k, str) and isinstance(t, str)
                                          for k, t in v.items())):
        if FALLBACK_LANG not in v:
            warnings.append(f"{where}: no '{FALLBACK_LANG}' text (falls back to "
                            f"'{next(iter(v))}')")
        return
    raise LayoutError(f"{where} must be a string or a table of language = string")


def resolve_text(v: Any, lang: str) -> Any:
    """Pick one language from a translatable value. Plain strings pass through.

    Fallback: ``lang``, then ``en``, then the first language listed.
    """
    if isinstance(v, dict) and v and all(isinstance(t, str) for t in v.values()):
        if lang in v:
            return v[lang]
        if FALLBACK_LANG in v:
            return v[FALLBACK_LANG]
        return next(iter(v.values()))
    return v


def languages(raw: Mapping[str, Any]) -> list[str]:
    """Every language code used anywhere in a raw layout, sorted."""
    found: set[str] = set()

    def walk(tbl: Any) -> None:
        if not isinstance(tbl, dict):
            return
        for k, v in tbl.items():
            if k in TRANSLATABLE and isinstance(v, dict):
                found.update(v)
            elif k == "state_labels" and isinstance(v, dict):
                for lv in v.values():
                    if isinstance(lv, dict):
                        found.update(lv)
            elif isinstance(v, dict):
                walk(v)

    walk(raw)
    return sorted(found)


# --------------------------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------------------------

@dataclass
class Layout:
    id: str
    raw: dict[str, Any]
    path: Path | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def rows(self) -> int:
        return self.raw["layout"]["rows"]

    @property
    def cols(self) -> int:
        return self.raw["layout"]["cols"]

    def title(self, lang: str) -> str:
        return resolve_text(self.raw["layout"].get("title", self.id), lang)

    def group(self, name: str) -> dict[str, dict[str, Any]]:
        return self.raw.get(name, {})

    def icons_used(self) -> set[str]:
        return {t["icon"] for g in GROUPS for t in self.group(g).values() if "icon" in t}

    def styles_used(self) -> set[str]:
        return {t.get("style", "key") for t in self.group("buttons").values()}

    def dimmers(self) -> list[str]:
        return [b for b, t in self.group("buttons").items() if t.get("type") == "dimmer"]

    def weather_tiles(self) -> list[str]:
        return [t for t, v in self.group("tiles").items() if v.get("type") == "weather"]
    def thermostats(self) -> list[str]:
        return [b for b, t in self.group("buttons").items() if t.get("type") == "thermostat"]

    def uses_hold(self) -> list[str]:
        """Buttons that need a deck app with hold and confirm (``caps.hold``)."""
        return [b for b, t in self.group("buttons").items()
                if "hold" in t or t.get("confirm") or t.get("flyout") == "hold"]


def known_icons(icons_dir: Path = DEFAULT_ICONS_DIR) -> set[str]:
    try:
        return {p.stem for p in icons_dir.glob("*.png")}
    except OSError:
        return set()


def _int(tbl: Mapping[str, Any], key: str, lo: int, hi: int, where: str) -> int:
    v = tbl.get(key)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise LayoutError(f"{where}.{key} must be an integer {lo}..{hi}")
    return v


def parse_layout(raw: Mapping[str, Any], layout_id: str, *, path: Path | None = None,
                 icons: set[str] | None = None) -> Layout:
    """Validate a raw (tomllib-parsed) layout. ``icons`` = known icon names (None: don't check)."""
    if not _ID_RE.match(layout_id):
        raise LayoutError(f"layout id {layout_id!r}: use letters, digits, '_' or '-'")
    warnings: list[str] = []
    raw = json.loads(json.dumps(raw))  # deep copy, plain dict/list only
    for k in raw:
        if k not in TOP_ORDER:
            warnings.append(f"unknown top-level table [{k}] kept as is")
    lay = raw.get("layout")
    if not isinstance(lay, dict):
        raise LayoutError("missing [layout] table (needs rows and cols)")
    rows = _int(lay, "rows", 1, MAX_GRID, "layout")
    cols = _int(lay, "cols", 1, MAX_GRID, "layout")
    if "title" in lay:
        _check_text(lay["title"], "layout.title", warnings)
    for c in LAYOUT_COLORS:
        if c in lay and not (isinstance(lay[c], str) and _COLOR_RE.match(lay[c])):
            raise LayoutError(f"layout.{c} must be a colour like \"#1e1f22\"")
    for k in lay:
        if k not in LAYOUT_KEYS:
            warnings.append(f"layout.{k}: unknown key kept as is")
    notify = raw.get("notify", {})
    if not isinstance(notify, dict):
        raise LayoutError("[notify] must be a table")
    _check_cameras(raw.get("camera", {}), warnings)
    for bid, b in (raw.get("buttons") or {}).items():  # camera keys point at a [camera.*]
        if isinstance(b, dict) and b.get("type") == "camera":
            import camera as CAM
            try:
                CAM.check_key(b, f"buttons.{bid}")
            except CAM.CameraConfigError as e:
                raise LayoutError(str(e)) from None
            if b.get("camera") and b["camera"] not in (raw.get("camera") or {}):
                raise LayoutError(f"buttons.{bid}.camera: no [camera.{b['camera']}] in this "
                                  "layout")

    seen_ids: dict[str, str] = {}
    cells: dict[tuple[int, int], str] = {}
    for g in GROUPS:
        tbls = raw.get(g, {})
        if not isinstance(tbls, dict):
            raise LayoutError(f"[{g}] must be a table of tables")
        for iid, tbl in tbls.items():
            where = f"{g}.{iid}"
            if not _ID_RE.match(iid):
                raise LayoutError(f"{where}: ids use letters, digits, '_' or '-'")
            if not isinstance(tbl, dict):
                raise LayoutError(f"{where} must be a table")
            if iid in seen_ids:
                raise LayoutError(f"{where}: id also used by {seen_ids[iid]}.{iid}")
            seen_ids[iid] = g
            has_r, has_c = "row" in tbl, "col" in tbl
            if has_r != has_c:
                raise LayoutError(f"{where}: set both row and col, or neither")
            if has_r:
                r = _int(tbl, "row", 0, rows - 1, where)
                c = _int(tbl, "col", 0, cols - 1, where)
                if (r, c) in cells:
                    raise LayoutError(f"{where}: cell row {r}, col {c} is already used by "
                                      f"{cells[(r, c)]}")
                cells[(r, c)] = where
            elif g != "buttons":
                raise LayoutError(f"{where}: needs row and col")
            if "label" in tbl:
                _check_text(tbl["label"], f"{where}.label", warnings)
            for k in TRANSLATABLE:
                if k != "label" and k in tbl:
                    _check_text(tbl[k], f"{where}.{k}", warnings)
            if "state_labels" in tbl:
                sl = tbl["state_labels"]
                if not isinstance(sl, dict):
                    raise LayoutError(f"{where}.state_labels must be a table")
                for sk, sv in sl.items():
                    _check_text(sv, f"{where}.state_labels.{sk}", warnings)
            if "icon" in tbl:
                if not isinstance(tbl["icon"], str) or not _ID_RE.match(tbl["icon"]):
                    raise LayoutError(f"{where}.icon must be an icon name like \"lightbulb\"")
                if icons is not None and tbl["icon"] not in icons:
                    raise LayoutError(f"{where}.icon: unknown icon {tbl['icon']!r} "
                                      f"(not in deck/icons/)")
            for c in ITEM_COLORS:
                if c in tbl and not (isinstance(tbl[c], str) and _COLOR_RE.match(tbl[c])):
                    raise LayoutError(f"{where}.{c} must be a colour like \"#1e1f22\"")
            if "style" in tbl and tbl["style"] not in STYLES:
                raise LayoutError(f"{where}.style must be one of {list(STYLES)}")
            if "style" in tbl and g != "buttons":
                raise LayoutError(f"{where}: style is only for buttons")
            if g == "tiles":
                _check_tile_type(tbl, where)
            kind = tbl.get("type") if g == "buttons" else None
            if g == "buttons":
                _check_gestures(tbl, where, warnings)
            if kind == "dimmer":
                _check_dimmer(tbl, where)
            elif kind == "thermostat":
                _check_thermostat(tbl, where)
            elif any(k in tbl for k in DIMMER_LOOK + ("throttle",)):
                bad = [k for k in DIMMER_LOOK + ("throttle",) if k in tbl]
                raise LayoutError(f"{where}: {', '.join(bad)} only go with type = \"dimmer\"")
            if kind != "thermostat" and any(k in tbl for k in THERMO_KEYS):
                bad = [k for k in THERMO_KEYS if k in tbl]
                raise LayoutError(f"{where}: {', '.join(bad)} only go with "
                                  "type = \"thermostat\"")
            known = set(LOOK_KEYS) | {"notes"} | set(
                PICKER_KEYS if g == "pickers" else TILE_HA_KEYS if g == "tiles"
                else BUTTON_HA_KEYS)
            for k in tbl:
                if k not in known:
                    warnings.append(f"{where}.{k}: unknown key kept as is (not used)")

    buttons = raw.get("buttons", {})
    in_picker: dict[str, str] = {}
    for pid, p in raw.get("pickers", {}).items():
        opts = p.get("options")
        if (not isinstance(opts, list) or not opts
                or not all(isinstance(o, str) for o in opts)):
            raise LayoutError(f"pickers.{pid}.options must be a non-empty list of button ids")
        if len(opts) > cols:
            raise LayoutError(f"pickers.{pid}: {len(opts)} options don't fit in {cols} columns")
        for o in opts:
            if o not in buttons:
                raise LayoutError(f"pickers.{pid}.options: no button {o!r}")
            if o in in_picker:
                raise LayoutError(f"pickers.{pid}.options: {o!r} is already in picker "
                                  f"{in_picker[o]!r}")
            if "row" in buttons[o]:
                raise LayoutError(f"pickers.{pid}.options: button {o!r} has a grid position; "
                                  "picker options must not")
            in_picker[o] = pid
    for bid, b in buttons.items():
        if "row" not in b and bid not in in_picker:
            raise LayoutError(f"buttons.{bid}: no row/col and not in any picker (unreachable)")
        if b.get("type") == "dimmer" and bid in in_picker:
            raise LayoutError(f"buttons.{bid}: a dimmer can't be a picker option (its fly-out "
                              "opens from its own key)")
    for bid, b in buttons.items():
        if b.get("type") == "thermostat" and bid in in_picker:
            raise LayoutError(f"buttons.{bid}: a thermostat can't be a picker option (its "
                              "fly-out opens from its own key)")
    if any(b.get("type") == "thermostat" for b in buttons.values()) and (rows < 2 or cols < 4):
        raise LayoutError("thermostats need a grid of at least 2 rows and 4 columns: their "
                          "fly-out puts -, the set point and + in one row and the modes below")
    if any(b.get("type") == "dimmer" for b in buttons.values()) and rows < 2:
        raise LayoutError("dimmers need a grid of at least 2 rows: their fader spans the "
                          "grid's height")
    return Layout(layout_id, raw, path, warnings)


def _check_cameras(cams: Any, warnings: list[str]) -> None:
    """``[camera.<id>]`` (camera.py, docs/layouts.md "Cameras"); ``label`` may be per language."""
    import camera as CAM
    if not isinstance(cams, dict):
        raise LayoutError("[camera] must be a table of tables ([camera.<id>])")
    for cid, tbl in cams.items():
        if isinstance(tbl, dict) and "label" in tbl:
            _check_text(tbl["label"], f"camera.{cid}.label", warnings)
            tbl = {**tbl, "label": resolve_text(tbl["label"], FALLBACK_LANG)}
        try:
            CAM.parse_camera(cid, tbl)
        except CAM.CameraConfigError as e:
            raise LayoutError(str(e)) from None


def _check_tile_type(tbl: Mapping[str, Any], where: str) -> None:
    """A tile's ``type`` (none = a value tile) and ``type = "weather"``'s own rules."""
    typ = tbl.get("type")
    if typ is not None and typ not in TILE_TYPES:
        raise LayoutError(f"{where}.type must be one of {list(TILE_TYPES)} (or left out for a "
                          "value tile)")
    if typ != "weather":
        if "forecast" in tbl:
            raise LayoutError(f'{where}.forecast only goes with type = "weather"')
        return
    ent = tbl.get("entity")
    if not isinstance(ent, str) or not ent.startswith("weather.") or "," in ent:
        raise LayoutError(f'{where}: a weather tile needs entity = "weather.<name>"')
    fc = tbl.get("forecast")
    if fc is not None and fc not in WEATHER_FORECASTS:
        raise LayoutError(f"{where}.forecast must be one of {list(WEATHER_FORECASTS)}")
    bad = [k for k in WEATHER_REFUSED if k in tbl]
    if bad:
        raise LayoutError(f"{where}: {', '.join(bad)} not used by a weather tile (it shows "
                          "the condition icon, the temperature and today's high/low)")


def _check_dimmer(tbl: Mapping[str, Any], where: str) -> None:
    """``type = "dimmer"``: one light, by entity id (``target = { entity_id = "light.x" }``)."""
    ent = (tbl.get("target") or {}).get("entity_id") if isinstance(tbl.get("target"), dict)         else None
    if not isinstance(ent, str) or not ent.startswith("light.") or "," in ent:
        raise LayoutError(f'{where}: a dimmer needs target = {{ entity_id = "light.<name>" }} '
                          "(exactly one light)")
    if "row" not in tbl:
        raise LayoutError(f"{where}: a dimmer needs row and col")
    for k in ("service", "data", "webhook_id", "press", "release", "level", "toggle"):
        if k in tbl:
            raise LayoutError(f"{where}.{k}: not used by a dimmer (it always calls "
                              "light.turn_on / light.turn_off on its target)")
    ca = tbl.get("close_after")
    if ca is not None and (isinstance(ca, bool) or not isinstance(ca, int)
                           or not 3 <= ca <= 120):
        raise LayoutError(f"{where}.close_after must be a whole number of seconds 3..120")
    th = tbl.get("throttle")
    if th is not None and (isinstance(th, bool) or not isinstance(th, (int, float))
                           or not 0.1 <= th <= 5):
        raise LayoutError(f"{where}.throttle must be a number of seconds 0.1..5")
    cs = tbl.get("colors")
    if cs is not None and (not isinstance(cs, list) or len(cs) > MAX_COLORS or not all(
            isinstance(c, str) and _COLOR_RE.match(c) and len(c) == 7 for c in cs)):
        raise LayoutError(f'{where}.colors must be a list of up to {MAX_COLORS} colours like '
                          '"#ff3b30" ([] = no colour presets)')


def _check_thermostat(tbl: Mapping[str, Any], where: str) -> None:
    """``type = "thermostat"``: one climate entity (``target = { entity_id = "climate.x" }``)."""
    ent = (tbl.get("target") or {}).get("entity_id") if isinstance(tbl.get("target"), dict) \
        else None
    if not isinstance(ent, str) or not ent.startswith("climate.") or "," in ent:
        raise LayoutError(f'{where}: a thermostat needs target = '
                          f'{{ entity_id = "climate.<name>" }} (exactly one)')
    if "row" not in tbl:
        raise LayoutError(f"{where}: a thermostat needs row and col")
    for k in ("service", "data", "webhook_id", "press", "release", "level", "toggle",
              "fill_color", "throttle"):
        if k in tbl:
            raise LayoutError(f"{where}.{k}: not used by a thermostat (it calls "
                              "climate.set_temperature / set_hvac_mode / set_preset_mode / "
                              "set_fan_mode on its target)")
    for k in ("hvac_modes", "preset_modes", "fan_modes"):
        v = tbl.get(k)
        if v is not None and (not isinstance(v, list)
                              or not all(isinstance(x, str) and x for x in v)):
            raise LayoutError(f"{where}.{k} must be a list of mode names, e.g. "
                              '["off", "heat", "cool"] (an empty list hides them)')
    ca = tbl.get("close_after")
    if ca is not None and (isinstance(ca, bool) or not isinstance(ca, int)
                           or not 3 <= ca <= 120):
        raise LayoutError(f"{where}.close_after must be a whole number of seconds 3..120")
    db = tbl.get("debounce")
    if db is not None and (isinstance(db, bool) or not isinstance(db, (int, float))
                           or not 0.2 <= db <= 5):
        raise LayoutError(f"{where}.debounce must be a number of seconds 0.2..5")


def _check_gestures(tbl: Mapping[str, Any], where: str, warnings: list[str]) -> None:
    """``confirm``, ``hold`` and a dimmer's ``flyout`` (docs/layouts.md "Tap and hold")."""
    dimmer = tbl.get("type") == "dimmer"
    flyout = tbl.get("flyout", "tap")
    if flyout not in FLYOUTS:
        raise LayoutError(f'{where}.flyout must be "tap" or "hold"')
    if "confirm" in tbl and not isinstance(tbl["confirm"], bool):
        raise LayoutError(f"{where}.confirm must be true or false")
    if dimmer and flyout == "tap" and tbl.get("confirm"):
        raise LayoutError(f"{where}.confirm: a dimmer's tap opens its fader, which has nothing "
                          'to confirm (flyout = "hold" makes the tap a toggle you can confirm)')
    if tbl.get("type") == "thermostat" and tbl.get("confirm"):
        raise LayoutError(f"{where}.confirm: a thermostat's tap opens its fly-out, which has "
                          "nothing to confirm")
    if "hold" not in tbl:
        return
    hold = tbl["hold"]
    hw = f"{where}.hold"
    if not isinstance(hold, dict):
        raise LayoutError(f'{hw} must be a table, like {{ type = "service", '
                          'service = "light.turn_on" }')
    if dimmer and flyout == "hold":
        raise LayoutError(f"{hw}: this dimmer's hold opens its fader (flyout = \"hold\")")
    if hold.get("type") not in HOLD_TYPES:
        raise LayoutError(f"{hw}.type must be one of {list(HOLD_TYPES)}")
    if "confirm" in hold and not isinstance(hold["confirm"], bool):
        raise LayoutError(f"{hw}.confirm must be true or false")
    for k in hold:
        if k not in HOLD_KEYS:
            warnings.append(f"{hw}.{k}: unknown key kept as is (not used)")


def load_layout(path: Path, *, icons: set[str] | None = None) -> Layout:
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise LayoutError(f"{path.name}: {e}") from None
    except OSError as e:
        raise LayoutError(f"{path}: {e.strerror}") from None
    try:
        return parse_layout(raw, path.stem, path=path, icons=icons)
    except LayoutError as e:
        raise LayoutError(f"{path.name}: {e}") from None


def library(layouts_dir: Path) -> dict[str, Path]:
    """Layout id -> file, for every ``*.toml`` in ``layouts_dir``."""
    try:
        return {p.stem: p for p in sorted(layouts_dir.glob("*.toml"))}
    except OSError:
        return {}


# --------------------------------------------------------------------------------------------
# Canonical order
# --------------------------------------------------------------------------------------------

def item_order(lay: Layout, group: str) -> list[str]:
    """Ids of one group in canonical order: by (row, col), then off-grid in picker order."""
    tbls = lay.group(group)
    on = sorted((i for i in tbls if "row" in tbls[i]),
                key=lambda i: (tbls[i]["row"], tbls[i]["col"], i))
    off = [i for i in tbls if "row" not in tbls[i]]
    if group == "buttons":
        ordered: list[str] = []
        for pid in item_order(lay, "pickers"):
            ordered += [o for o in lay.group("pickers")[pid]["options"] if o in tbls]
        off = ordered + sorted(i for i in off if i not in ordered)
    else:
        off.sort()
    return on + off


def _key_order(tbl: Mapping[str, Any], known: Iterable[str]) -> list[str]:
    known = list(dict.fromkeys(known))
    return [k for k in known if k in tbl] + sorted(k for k in tbl if k not in known)


# --------------------------------------------------------------------------------------------
# What the bridge needs (HA) and what the deck needs (spec)
# --------------------------------------------------------------------------------------------

def _resolve_tbl(tbl: Mapping[str, Any], lang: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in tbl.items():
        if k in TRANSLATABLE:
            out[k] = resolve_text(v, lang)
        elif k == "state_labels" and isinstance(v, dict):
            out[k] = {sk: resolve_text(sv, lang) for sk, sv in v.items()}
        else:
            out[k] = v
    return out


def ha_tables(lay: Layout, lang: str) -> dict[str, Any]:
    """The legacy-shaped ``buttons``/``tiles``/``notify``/``camera`` tables, text resolved to
    ``lang``.

    Look keys (except ``label``), ``notes`` and unknown keys are dropped, so the result parses
    with bridge.py's existing (strict) button/tile parsers.
    """
    tiles = {}
    for tid in item_order(lay, "tiles"):
        t = _resolve_tbl(lay.group("tiles")[tid], lang)
        tiles[tid] = {k: v for k, v in t.items() if k in TILE_HA_KEYS or k == "label"}
    buttons = {}
    for bid in item_order(lay, "buttons"):
        b = _resolve_tbl(lay.group("buttons")[bid], lang)
        buttons[bid] = {k: v for k, v in b.items() if k in BUTTON_HA_KEYS or k == "label"}
    notify = {k: v for k, v in lay.raw.get("notify", {}).items() if k == "entity"}
    camera = {cid: {k: v for k, v in _resolve_tbl(tbl, lang).items() if k != "notes"}
              for cid, tbl in lay.raw.get("camera", {}).items()}
    return {"buttons": buttons, "tiles": tiles, "notify": notify, "camera": camera}


def spec(lay: Layout, lang: str) -> dict[str, Any]:
    """The look-only layout sent to the deck: no entities, services or other HA data."""
    lt = lay.raw["layout"]
    out: dict[str, Any] = {"lang": lang, "title": lay.title(lang), "rows": lay.rows,
                           "cols": lay.cols}
    for c in LAYOUT_COLORS:
        if c in lt:
            out[c] = lt[c].lower()
    items = []
    for g, kind in (("tiles", "tile"), ("pickers", "picker"), ("buttons", "button")):
        for iid in item_order(lay, g):
            t = lay.group(g)[iid]
            it: dict[str, Any] = {"id": iid, "kind": kind}
            for k in LOOK_KEYS:
                if k in t:
                    v = resolve_text(t[k], lang) if k == "label" else t[k]
                    it[k] = v.lower() if k in ITEM_COLORS else \
                        [c.lower() for c in v] if k == "colors" else v
            if kind == "picker":
                it["options"] = list(t["options"])
            if kind == "button":
                # Tap and hold: only what the deck needs to tell the gestures apart. Absent
                # keys stay absent, so a layout without them keeps its rev.
                if isinstance(t.get("hold"), dict):
                    it["hold"] = True
                    if t["hold"].get("confirm"):
                        it["hold_confirm"] = True
                if t.get("confirm"):
                    it["confirm"] = True
            if kind == "button" and t.get("type") == "dimmer":
                # Still a "button" for an older deck (it just toggles); a newer one opens the
                # fly-out. close_after is always sent, so the deck needs no default of its own.
                it["dimmer"] = True
                it.setdefault("close_after", DEFAULT_CLOSE_AFTER)
            if kind == "tile" and t.get("type") == "weather":
                # A newer deck swaps in the condition icon and the high/low the bridge's
                # "weather" lines carry; an older one shows a plain tile with the temperature.
                it["weather"] = True
            if kind == "button" and t.get("type") == "thermostat":
                # An older deck draws a plain key (a press only wakes the screen); a newer
                # one draws the climate face and opens the fly-out. Modes come live.
                it["thermostat"] = True
                it.setdefault("close_after", THERMO_CLOSE_AFTER)
            items.append(it)
    out["items"] = items
    return out


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def rev(spec_obj: Mapping[str, Any]) -> str:
    """First 12 hex chars of the SHA-256 of the canonical spec JSON."""
    return hashlib.sha256(canonical_json(spec_obj).encode("utf-8")).hexdigest()[:12]


def layout_message(layout_id: str, spec_obj: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": "layout", "id": layout_id, "rev": rev(spec_obj), "spec": spec_obj}


def caps_problems(lay: Layout, caps: Mapping[str, Any] | None) -> list[tuple[str, dict[str, Any]]]:
    """Why the deck described by ``caps`` can't show ``lay``, as ``(i18n key, fields)``
    (``caps_*`` in i18n.py). Missing caps = unknown = ok."""
    if not caps:
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    mr, mc = caps.get("max_rows"), caps.get("max_cols")
    if isinstance(mr, int) and lay.rows > mr:
        out.append(("caps_rows", {"rows": lay.rows, "max": mr}))
    if isinstance(mc, int) and lay.cols > mc:
        out.append(("caps_cols", {"cols": lay.cols, "max": mc}))
    icons = caps.get("icons")
    if isinstance(icons, list):
        missing = sorted(lay.icons_used() - set(icons))
        if missing:
            out.append(("caps_icons", {"names": ", ".join(missing)}))
    styles = caps.get("styles")
    if isinstance(styles, list):
        missing = sorted(lay.styles_used() - set(styles))
        if missing:
            out.append(("caps_styles", {"names": ", ".join(missing)}))
    if lay.uses_hold() and "pickers" in caps and not caps.get("hold"):
        # A layout-aware deck that predates hold/confirm: it would tap where the layout says
        # hold, and the bridge refuses its unconfirmed presses of confirm keys.
        out.append(("caps_hold", {"keys": ", ".join(lay.uses_hold())}))
    if caps.get("pickers") is False and lay.group("pickers"):
        out.append(("caps_pickers", {}))
    if lay.thermostats() and "thermostats" in caps and not caps.get("thermostats"):
        out.append(("caps_thermostats", {}))
    if lay.dimmers() and "dimmers" in caps and not caps.get("dimmers"):
        out.append(("caps_dimmers", {}))
    if lay.weather_tiles() and "weather" in caps and not caps.get("weather"):
        out.append(("caps_weather", {}))
    return out


def check_caps(lay: Layout, caps: Mapping[str, Any] | None,
               tr: Callable[..., str] | None = None) -> list[str]:
    """:func:`caps_problems` in words: ``tr(key, **fields)``, by default i18n's current
    language (the app's choice)."""
    if tr is None:
        import i18n
        tr = i18n.tr
    return [tr(k, **f) for k, f in caps_problems(lay, caps)]


# --------------------------------------------------------------------------------------------
# Canonical TOML writer (bridge.py fmt)
# --------------------------------------------------------------------------------------------

_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if _BARE.match(k) else json.dumps(k, ensure_ascii=False)


def _value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        r = repr(v)
        return r if any(c in r for c in ".en") else r + ".0"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        return "{ " + ", ".join(f"{_key(k)} = {_value(x)}" for k, x in v.items()) + " }"
    raise LayoutError(f"can't write {type(v).__name__} to TOML")


def _table(header: str, tbl: Mapping[str, Any], order: Iterable[str]) -> str:
    lines = [f"[{header}]"]
    for k in _key_order(tbl, order):
        lines.append(f"{_key(k)} = {_value(tbl[k])}")
    return "\n".join(lines)


# The published JSON Schema (docs/layout-schema.json, written by `bridge.py schema` from
# json_schema() below). Editors that read a ``#:schema`` first line (Taplo, Even Better TOML)
# and AIs can check a layout with it on their own.
SCHEMA_URL = ("https://raw.githubusercontent.com/owner/navdeck/main/docs/"
              "layout-schema.json")
HEADER = (f"#:schema {SCHEMA_URL}\n"
          "# NavDeck layout -- see docs/layouts.md. Canonical form, written by "
          "`bridge.py fmt`:\n# comments are not kept; put free text in `notes`.\n")


def format_layout(lay: Layout) -> str:
    """The layout as canonical TOML. ``parse(format(x)) == x``; ``format`` is idempotent."""
    # Unknown top-level scalars must come before the first table header.
    parts = [f"{_key(k)} = {_value(v)}" for k, v in sorted(lay.raw.items())
             if k not in TOP_ORDER and not isinstance(v, dict)]
    parts.append(_table("layout", lay.raw["layout"], LAYOUT_KEYS))
    if "notify" in lay.raw:
        parts.append(_table("notify", lay.raw["notify"], NOTIFY_KEYS))
    for g, extra in (("tiles", TILE_HA_KEYS), ("pickers", PICKER_KEYS),
                     ("buttons", BUTTON_HA_KEYS)):
        for iid in item_order(lay, g):
            order = list(LOOK_KEYS) + list(extra) + ["notes"]
            tbl = lay.group(g)[iid]
            if isinstance(tbl.get("hold"), dict):  # its keys in the tap action's order
                tbl = {**tbl, "hold": {k: tbl["hold"][k] for k in _key_order(tbl["hold"],
                                                                           HOLD_KEYS)}}
            parts.append(_table(f"{g}.{_key(iid)}", tbl, order))
    import camera as CAM
    for cid, tbl in lay.raw.get("camera", {}).items():
        parts.append(_table(f"camera.{_key(cid)}", tbl, CAM.CAMERA_KEYS))
    for k in sorted(lay.raw):
        if k not in TOP_ORDER and isinstance(lay.raw[k], dict):
            parts.append(_table(_key(k), lay.raw[k], ()))
    return HEADER + "\n" + "\n\n".join(parts) + "\n"


# --------------------------------------------------------------------------------------------
# JSON Schema (docs/layout-schema.json)
# --------------------------------------------------------------------------------------------

BUTTON_TYPES = ("service", "webhook", "voice", "backlight", "dimmer", "thermostat", "camera",
                "pc")


def json_schema() -> dict[str, Any]:
    """A JSON Schema (draft 2020-12) for a layout file, built from the key sets above so it
    can't drift from the parser (``tests/test_layout_ai.py`` also checks every layout in the
    repo against it). Stricter than the parser on one point: unknown keys, which the parser
    keeps with a warning, are refused (they do nothing)."""
    import camera as CAM
    import pcaction as PC

    def ref(name: str) -> dict[str, str]:
        return {"$ref": f"#/$defs/{name}"}

    pos = {"type": "integer", "minimum": 0, "maximum": MAX_GRID - 1,
           "description": "zero-based; must be inside the grid (rows/cols)"}
    secs = {"type": "number", "minimum": 0}
    entity_target = {"type": "object", "properties": {"entity_id": {
        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}}}
    look: dict[str, Any] = {
        "row": pos, "col": pos, "label": ref("text"), "icon": ref("icon"),
        "style": {"enum": list(STYLES)}, "notes": {"type": "string"},
        **{c: ref("color") for c in ITEM_COLORS},
        "close_after": {"type": "integer", "minimum": 3, "maximum": 120},
        "colors": {"type": "array", "maxItems": MAX_COLORS, "items": ref("color6")},
        "flyout": {"enum": list(FLYOUTS)},
    }
    action: dict[str, Any] = {
        "type": {"enum": list(BUTTON_TYPES)},
        "domain": {"type": "string"},
        "service": {"type": "string", "description": "\"domain.service\""},
        "target": entity_target, "data": {"type": "object"},
        "webhook_id": {"type": "string"}, "include_event": {"type": "boolean"},
        "level": {"type": "integer", "minimum": 0, "maximum": 100},
        "toggle": {"type": "boolean"}, "timeout": secs, "confirm": {"type": "boolean"},
        "action": {"enum": list(PC.ACTIONS), "description": "type = \"pc\": what to do on "
                   "this PC"},
        "open": {"type": "string", "description": "a program, shortcut, file, folder, URL "
                 "or app link, like \"discord://\""},
        "run": {"type": "string", "description": "a program to start, like "
                "\"C:/Tools/app.exe\""},
        "args": {"type": "array", "items": {"type": "string"}},
        "keys": {"type": "string", "description": "a key combination, like "
                 "\"ctrl+shift+m\""},
        "steps": {"type": "integer", "minimum": 1, "maximum": PC.MAX_STEPS},
    }
    hold = {"type": "object", "additionalProperties": False, "required": ["type"],
            "properties": {**{k: action[k] for k in HOLD_KEYS},
                           "type": {"enum": list(HOLD_TYPES)}}}
    button_props: dict[str, Any] = {k: look[k] for k in LOOK_KEYS}
    button_props.update(notes=look["notes"], **action)
    button_props.update({
        "throttle": {"type": "number", "minimum": 0.1, "maximum": 5},
        "hvac_modes": ref("names"), "preset_modes": ref("names"), "fan_modes": ref("names"),
        "debounce": {"type": "number", "minimum": 0.2, "maximum": 5},
        "press": {"type": "object"}, "release": {"type": "object"}, "hold": hold,
        "cooldown": secs, "state_entity": ref("entity"),
        "active_when": {"type": "object", "description": "e.g. { state = \"on\" }"},
        "camera": {"type": "string", "pattern": _ID_RE.pattern,
                   "description": "the id of a [camera.<id>] table in this layout"},
        "entity": ref("entity"),
        "crop": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "number"}},
        "window": {"type": "number"}, "duration": {"type": "number"},
    })
    assert set(button_props) == set(LOOK_KEYS) | set(BUTTON_HA_KEYS) | {"notes"}

    def needs_one(typ: str, domain: str) -> dict[str, Any]:
        return {"if": {"properties": {"type": {"const": typ}}, "required": ["type"]},
                "then": {"required": ["row", "col", "target"], "properties": {"target": {
                    "required": ["entity_id"], "properties": {"entity_id": {
                        "type": "string", "pattern": rf"^{domain}\.[a-z0-9_]+$"}}}}}}

    button = {"type": "object", "additionalProperties": False, "properties": button_props,
              "allOf": [needs_one("dimmer", "light"), needs_one("thermostat", "climate"),
                        {"if": {"properties": {"type": {"const": "camera"}},
                                "required": ["type"]},
                         "then": {"oneOf": [{"required": ["camera"]},
                                            {"required": ["entity"]}]}},
                        {"if": {"properties": {"type": {"const": "pc"}},
                                "required": ["type"]},
                         "then": {"required": ["action"]}}]}
    tile_props: dict[str, Any] = {k: look[k] for k in LOOK_KEYS}
    tile_props.update({
        "notes": look["notes"],
        "type": {"enum": list(TILE_TYPES), "description": "left out: a value tile"},
        "entity": ref("entity"), "attribute": {"type": "string"},
        "decimals": {"type": "integer", "minimum": 0}, "unit": ref("text"),
        "suffix": ref("text"), "format": {"type": "string"},
        "state_labels": {"type": "object", "additionalProperties": ref("text")},
        "state_formats": {"type": "object"}, "off_text": ref("text"),
        "unavailable_text": ref("text"), "formatter": {"type": "string"},
        "forecast": {"enum": list(WEATHER_FORECASTS)},
    })
    assert set(tile_props) == set(LOOK_KEYS) | set(TILE_HA_KEYS) | {"notes"}
    tile = {"type": "object", "additionalProperties": False, "required": ["row", "col"],
            "properties": tile_props,
            "allOf": [{"if": {"properties": {"type": {"const": "weather"}},
                              "required": ["type"]},
                       "then": {"required": ["entity"], "properties": {"entity": {
                           "pattern": r"^weather\.[a-z0-9_]+$"}}}}]}
    picker = {"type": "object", "additionalProperties": False,
              "required": ["row", "col", "options"],
              "properties": {**{k: look[k] for k in PICKER_KEYS if k != "options"},
                             "notes": look["notes"],
                             "options": {"type": "array", "minItems": 1,
                                         "items": {"type": "string"},
                                         "description": "ids of buttons without row/col"}}}
    cam_props: dict[str, Any] = {k: {} for k in CAM.CAMERA_KEYS}
    cam_props.update(entity=ref("entity"), label=ref("text"), notes=look["notes"],
                     crop=button_props["crop"])
    camera_tbl = {"type": "object", "additionalProperties": False, "required": ["entity"],
                  "properties": cam_props}
    layout_tbl = {"type": "object", "additionalProperties": False, "required": ["rows", "cols"],
                  "properties": {"title": ref("text"),
                                 "rows": {"type": "integer", "minimum": 1, "maximum": MAX_GRID},
                                 "cols": {"type": "integer", "minimum": 1, "maximum": MAX_GRID},
                                 **{c: ref("color") for c in LAYOUT_COLORS},
                                 "notes": look["notes"]}}
    assert set(layout_tbl["properties"]) == set(LAYOUT_KEYS)
    ids = {"type": "object", "propertyNames": {"pattern": _ID_RE.pattern}}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_URL,
        "title": "NavDeck layout",
        "description": "One deck screen (a TOML file; see docs/layouts.md). Generated by "
                       "`bridge.py schema` from bridge/layouts.py: don't edit by hand. The "
                       "parser checks more than this schema can (cells used twice, picker "
                       "options, icons, the deck's size).",
        "type": "object", "additionalProperties": False, "required": ["layout"],
        "properties": {
            "layout": layout_tbl,
            "notify": {"type": "object", "additionalProperties": False,
                       "properties": {"entity": ref("entity"), "notes": look["notes"]}},
            "tiles": {**ids, "additionalProperties": tile},
            "pickers": {**ids, "additionalProperties": picker},
            "buttons": {**ids, "additionalProperties": button},
            "camera": {**ids, "additionalProperties": camera_tbl},
        },
        "$defs": {
            "text": {"description": "a string, or a table of language = string "
                                    "(e.g. { en = \"Light\", nl = \"Licht\" })",
                     "anyOf": [{"type": "string"},
                               {"type": "object", "minProperties": 1,
                                "additionalProperties": {"type": "string"}}]},
            "color": {"type": "string", "pattern": _COLOR_RE.pattern},
            "color6": {"type": "string", "pattern": r"^#[0-9a-fA-F]{6}$"},
            "icon": {"type": "string", "pattern": _ID_RE.pattern,
                     "description": "an icon name from deck/icons (e.g. \"lightbulb\")"},
            "entity": {"type": "string", "pattern": r"^[a-z_]+\.[a-z0-9_]+$",
                       "description": "a Home Assistant entity id"},
            "names": {"type": "array", "items": {"type": "string", "minLength": 1}},
        },
    }


def schema_text() -> str:
    """docs/layout-schema.json's exact content."""
    return json.dumps(json_schema(), indent=2, ensure_ascii=False) + "\n"
