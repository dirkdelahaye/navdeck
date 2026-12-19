"""The layout editor's logic, without any GUI (the window is the Windows app's Layouts page,
through navdeck_host).

- :class:`EditorDoc`: one layout being edited, as the raw TOML table ``layouts.py`` parses.
  Edits never drop keys the editor has no field for; saving goes through the real parser and
  the canonical writer, so a saved file always passes ``bridge.py fmt --check``.
- :data:`FIELDS`, :func:`form_values` / :func:`apply_form`: the item editor's fields, as text,
  to and from the item's table.
- :func:`validate`: the real layout parser, then the bridge's own button/tile parsers in every
  language, as a list of :class:`Issue` (with the item they are about, so the grid can mark it).
- :func:`call_preview`: the exact HA request a press makes (built by ``bridge.build_request``).
- :class:`Demo`: the virtual deck's behaviour. With ``live`` off it never creates an HA client
  or reader and never touches the network: presses return their preview and change simulated
  states. With ``live`` on it reads states and calls HA through the bridge's own classes.
- :func:`checks`: empty cells, labels that don't fit, deck caps, entities HA doesn't know.
- :func:`deploy`: ``bridge.deploy`` (the same code as ``bridge.py deploy``).
"""
from __future__ import annotations

import copy
import json
import re
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import bridge as B
import pcaction as PC
import climate as CL
import dimmer as DM
import layouts as L

LANGS = ("en", "nl")
GROUP_KIND = {"tiles": "tile", "buttons": "button", "pickers": "picker"}
KIND_GROUP = {v: k for k, v in GROUP_KIND.items()}

# The GO 5000 as its deck app reports itself; used for a deck that never sent a hello.
GO5000_CAPS: dict[str, Any] = {
    "screen": [480, 272], "density": 120, "orientation": "landscape", "max_rows": 3,
    "max_cols": 6, "min_key_px": 56, "styles": ["key", "step_up", "step_down"],
    "pickers": True, "dimmers": True, "weather": True, "thermostats": True,
    "langs": ["en", "nl"],
}


# --------------------------------------------------------------------------------------------
# Issues
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Issue:
    level: str  # "error" (can't save) | "warning" | "info"
    message: str
    item: str | None = None  # item id it is about, if any
    cell: tuple[int, int] | None = None

    def __str__(self) -> str:
        return self.message


_ITEM_RE = re.compile(r"\b(?:tiles|buttons|pickers)\.([A-Za-z0-9_-]+)")


def item_of(message: str) -> str | None:
    m = _ITEM_RE.search(message)
    return m.group(1) if m else None


# --------------------------------------------------------------------------------------------
# The document
# --------------------------------------------------------------------------------------------

class EditorDoc:
    def __init__(self, layout_id: str, raw: Mapping[str, Any], path: Path | None = None) -> None:
        self.id = layout_id
        self.raw: dict[str, Any] = copy.deepcopy(dict(raw))
        self.raw.setdefault("layout", {})
        self.path = path
        self.dirty = False

    # -- create ----------------------------------------------------------------------------
    @classmethod
    def load(cls, path: Path) -> "EditorDoc":
        """Read a layout file as is (an invalid layout loads too, so it can be fixed)."""
        try:
            with open(path, "rb") as f:
                raw = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise L.LayoutError(f"{path.name}: {e}") from None
        return cls(path.stem, raw, path)

    @classmethod
    def new(cls, layout_id: str, rows: int = 3, cols: int = 5, title: str = "") -> "EditorDoc":
        doc = cls(layout_id, {"layout": {"title": title or layout_id, "rows": rows,
                                         "cols": cols}})
        doc.dirty = True
        return doc

    def copy_as(self, new_id: str, layouts_dir: Path) -> "EditorDoc":
        """A copy under a new id, to be saved as ``layouts_dir/<new_id>.toml``."""
        if not L._ID_RE.match(new_id):
            raise L.LayoutError(f"layout id {new_id!r}: use letters, digits, '_' or '-'")
        dst = layouts_dir / f"{new_id}.toml"
        if dst.exists():
            raise L.LayoutError(f"there is already a layout {new_id!r}")
        doc = EditorDoc(new_id, self.raw, dst)
        doc.dirty = True
        return doc

    # -- read ------------------------------------------------------------------------------
    @property
    def rows(self) -> int:
        v = self.raw["layout"].get("rows")
        return v if isinstance(v, int) and v > 0 else 1

    @property
    def cols(self) -> int:
        v = self.raw["layout"].get("cols")
        return v if isinstance(v, int) and v > 0 else 1

    def group(self, g: str) -> dict[str, dict[str, Any]]:
        tbl = self.raw.get(g)
        return tbl if isinstance(tbl, dict) else {}

    def ids(self) -> set[str]:
        return {i for g in GROUP_KIND for i in self.group(g)}

    def find(self, iid: str) -> tuple[str, dict[str, Any]] | None:
        for g in GROUP_KIND:
            if iid in self.group(g):
                return g, self.group(g)[iid]
        return None

    def at(self, row: int, col: int) -> str | None:
        for g in GROUP_KIND:
            for iid, t in self.group(g).items():
                if isinstance(t, dict) and t.get("row") == row and t.get("col") == col:
                    return iid
        return None

    def off_grid(self) -> list[str]:
        """Buttons without a cell (picker options), in picker order."""
        out = []
        for pid, p in self.group("pickers").items():
            out += [o for o in p.get("options", []) if o in self.group("buttons")
                    and "row" not in self.group("buttons")[o] and o not in out]
        out += sorted(b for b, t in self.group("buttons").items()
                      if "row" not in t and b not in out)
        return out

    def picker_of(self, bid: str) -> str | None:
        for pid, p in self.group("pickers").items():
            if bid in (p.get("options") or []):
                return pid
        return None

    # -- edit ------------------------------------------------------------------------------
    def _touch(self) -> None:
        self.dirty = True

    def set_item(self, group: str, iid: str, tbl: Mapping[str, Any],
                 old_id: str | None = None) -> None:
        """Add or replace an item. ``old_id`` renames it (picker options follow)."""
        if not L._ID_RE.match(iid):
            raise L.LayoutError(f"id {iid!r}: use letters, digits, '_' or '-'")
        if group not in GROUP_KIND:
            raise L.LayoutError(f"unknown group {group!r}")
        if iid != old_id and iid in self.ids():
            raise L.LayoutError(f"id {iid!r} is already used")
        if old_id is not None:
            found = self.find(old_id)
            if found is not None:
                del self.raw[found[0]][old_id]
            if old_id != iid:
                for p in self.group("pickers").values():
                    opts = p.get("options")
                    if isinstance(opts, list):
                        p["options"] = [iid if o == old_id else o for o in opts]
        self.raw.setdefault(group, {})[iid] = dict(tbl)
        self._touch()

    def delete(self, iid: str) -> None:
        """Remove an item. A picker takes its option buttons with it (only it reached them)."""
        found = self.find(iid)
        if found is None:
            return
        g, t = found
        del self.raw[g][iid]
        if g == "pickers":
            for o in t.get("options") or []:
                b = self.group("buttons").get(o)
                if b is not None and "row" not in b and self.picker_of(o) is None:
                    del self.raw["buttons"][o]
        for p in self.group("pickers").values():
            if isinstance(p.get("options"), list) and iid in p["options"]:
                p["options"] = [o for o in p["options"] if o != iid]
        for g2 in list(GROUP_KIND):
            if g2 in self.raw and not self.raw[g2]:
                del self.raw[g2]
        self._touch()

    def move(self, iid: str, row: int, col: int) -> None:
        """Put an item on (row, col); an item already there swaps to the old cell."""
        found = self.find(iid)
        if found is None:
            raise L.LayoutError(f"no item {iid!r}")
        _, t = found
        if not (0 <= row < self.rows and 0 <= col < self.cols):
            raise L.LayoutError(f"row {row}, col {col} is outside the {self.rows}x{self.cols} grid")
        other = self.at(row, col)
        if other == iid:
            return
        if other is not None:
            ot = self.find(other)[1]  # type: ignore[index]
            if "row" in t:
                ot["row"], ot["col"] = t["row"], t["col"]
            else:
                raise L.LayoutError(f"row {row}, col {col} is taken by {other}")
        if "row" not in t:  # an off-grid button placed on the grid leaves its picker
            pid = self.picker_of(iid)
            if pid is not None:
                p = self.group("pickers")[pid]
                p["options"] = [o for o in p["options"] if o != iid]
        t["row"], t["col"] = row, col
        self._touch()

    def set_grid(self, rows: int, cols: int) -> None:
        self.raw["layout"]["rows"] = rows
        self.raw["layout"]["cols"] = cols
        self._touch()

    def set_layout_field(self, key: str, value: Any) -> None:
        if value is None or value == "":
            self.raw["layout"].pop(key, None)
        else:
            self.raw["layout"][key] = value
        self._touch()

    def unique_id(self, base: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_-]", "_", base) or "item"
        if base not in self.ids():
            return base
        n = 2
        while f"{base}_{n}" in self.ids():
            n += 1
        return f"{base}_{n}"

    # -- save ------------------------------------------------------------------------------
    def save(self, path: Path | None = None, icons: set[str] | None = None) -> Path:
        """Validate and write canonical TOML (atomically). Raises LayoutError on any error."""
        path = path or self.path
        if path is None:
            raise L.LayoutError("no file name")
        if path.stem != self.id:
            raise L.LayoutError(f"the file name must be {self.id}.toml (the id is the name)")
        res = validate(self, icons)
        if res.errors:
            raise L.LayoutError("; ".join(i.message for i in res.errors))
        assert res.text is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(res.text, encoding="utf-8", newline="\n")
        B.replace_retry(tmp, path)
        self.path = path
        self.dirty = False
        return path


def loose_spec(doc: EditorDoc, lang: str) -> dict[str, Any]:
    """Like ``layouts.spec``, but for a layout that may not validate (the editor's grid must
    still draw while you fix it): bad cells, colours and options are left out, not refused."""
    out: dict[str, Any] = {"lang": lang, "rows": doc.rows, "cols": doc.cols}
    lt = doc.raw["layout"]
    for c in L.LAYOUT_COLORS:
        if isinstance(lt.get(c), str) and L._COLOR_RE.match(lt[c]):
            out[c] = lt[c].lower()
    items, taken = [], set()
    for g in ("tiles", "pickers", "buttons"):
        for iid, t in doc.group(g).items():
            if not isinstance(t, dict):
                continue
            it: dict[str, Any] = {"id": iid, "kind": GROUP_KIND[g]}
            r, c = t.get("row"), t.get("col")
            if isinstance(r, int) and isinstance(c, int):
                if not (0 <= r < doc.rows and 0 <= c < doc.cols) or (r, c) in taken:
                    continue
                taken.add((r, c))
                it["row"], it["col"] = r, c
            elif g != "buttons":
                continue
            label = L.resolve_text(t.get("label", ""), lang)
            it["label"] = label if isinstance(label, str) else ""
            if isinstance(t.get("icon"), str):
                it["icon"] = t["icon"]
            if g == "buttons" and t.get("style") in L.STYLES:
                it["style"] = t["style"]
            for k in L.ITEM_COLORS:
                if isinstance(t.get(k), str) and L._COLOR_RE.match(t[k]):
                    it[k] = t[k].lower()
            if g == "buttons" and isinstance(t.get("colors"), list):
                it["colors"] = [c.lower() for c in t["colors"]
                                if isinstance(c, str) and L._COLOR_RE.match(c)]
            # what the deck draws differently (layouts.spec): the dimmer's pill, the
            # thermostat's face, the weather tile's condition
            if g == "buttons" and t.get("type") in ("dimmer", "thermostat"):
                it[t["type"]] = True
            if g == "tiles" and t.get("type") == "weather":
                it["weather"] = True
            if g == "pickers":
                opts = t.get("options")
                it["options"] = [o for o in opts if isinstance(o, str)
                                 and o in doc.group("buttons")] if isinstance(opts, list) else []
            items.append(it)
    out["items"] = items
    return out


# --------------------------------------------------------------------------------------------
# Validation (the real parsers)
# --------------------------------------------------------------------------------------------

@dataclass
class Validation:
    layout: L.Layout | None
    errors: list[Issue]
    warnings: list[Issue]
    text: str | None = None  # canonical TOML, when valid

    @property
    def ok(self) -> bool:
        return not self.errors


def validate(doc: EditorDoc, icons: set[str] | None = None) -> Validation:
    """The layout parser (structure), then the bridge's button/tile parsers in each language
    (every HA error, not just the first), then the canonical round trip."""
    errors: list[Issue] = []
    warnings: list[Issue] = []
    try:
        lay = L.parse_layout(doc.raw, doc.id, icons=icons)
    except L.LayoutError as e:
        lay = None
        errors.append(Issue("error", str(e), item_of(str(e))))
    # HA part, item by item, so one bad button doesn't hide the next
    for lang in LANGS:
        for g, parse in (("buttons", lambda i, t: B._parse_button(i, t, 0.0)),
                         ("tiles", B._parse_tile)):
            for iid, t in doc.group(g).items():
                if not isinstance(t, dict):
                    continue
                ha = {k: v for k, v in L._resolve_tbl(t, lang).items()
                      if k in (L.BUTTON_HA_KEYS if g == "buttons" else L.TILE_HA_KEYS)
                      or k == "label"}
                try:
                    parse(iid, ha)
                except B.ConfigError as e:
                    msg = str(e)
                    if not any(x.message == msg for x in errors):
                        errors.append(Issue("error", msg, iid))
    if lay is not None:
        for w in lay.warnings:
            warnings.append(Issue("warning", w, item_of(w)))
    text = None
    if lay is not None and not errors:
        try:
            text = L.format_layout(lay)
            again = L.parse_layout(tomllib.loads(text), doc.id, icons=icons)
            if L.format_layout(again) != text or again.raw != lay.raw:
                errors.append(Issue("error", "the canonical form doesn't round-trip (a bug: "
                                             "please report it)"))
                text = None
        except (L.LayoutError, tomllib.TOMLDecodeError) as e:
            errors.append(Issue("error", f"can't write it back: {e}"))
            text = None
    return Validation(lay, errors, warnings, text)


# --------------------------------------------------------------------------------------------
# The item editor's fields
# --------------------------------------------------------------------------------------------
# kinds: str, text (translatable: two fields, en + nl), int, float, color, icon, inline (a TOML
# value such as { entity_id = "light.x" }), ids (comma-separated ids), choice:<a>|<b>,
# bool ("true" or "" = absent; a checkbox in the app)

LOOK = [("label", "text"), ("icon", "icon"), ("color", "color"), ("icon_color", "color")]
FIELDS: dict[str, list[tuple[str, str]]] = {
    "buttons": LOOK + [("style", "choice:key|step_up|step_down"), ("active_color", "color"),
                       ("active_icon_color", "color"),
                       ("type", "choice:service|webhook|voice|backlight|dimmer|thermostat|pc"),
                       ("service", "str"),
                       ("target", "inline"), ("data", "inline"), ("webhook_id", "str"),
                       ("level", "int"), ("toggle", "inline"),
                       # type = "pc": an action on this PC (pcaction.py)
                       ("action", "choice:" + "|".join(PC.ACTIONS)), ("open", "str"),
                       ("run", "str"), ("args", "inline"), ("keys", "str"), ("steps", "int"),
                       ("confirm", "bool"),
                       # a long press: { type = "service", service = "...", confirm = true }
                       ("hold", "inline"),
                       ("fill_color", "color"), ("close_after", "int"), ("throttle", "float"),
                       ("colors", "inline"),
                       ("hvac_modes", "inline"), ("preset_modes", "inline"),
                       ("fan_modes", "inline"), ("debounce", "float"),
                       ("flyout", "choice:tap|hold"),
                       ("state_entity", "str"), ("active_when", "inline"),
                       ("cooldown", "float"), ("timeout", "float"), ("notes", "str")],
    "tiles": LOOK + [("type", "choice:weather"), ("entity", "str"),
                     ("forecast", "choice:today|none"), ("attribute", "str"), ("format", "str"),
                     ("decimals", "int"), ("suffix", "text"), ("state_labels", "inline"),
                     ("state_formats", "inline"), ("off_text", "text"), ("notes", "str")],
    "pickers": LOOK + [("options", "ids"), ("notes", "str")],
}


def toml_inline(v: Any) -> str:
    return L._value(v)


def parse_inline(text: str, where: str) -> Any:
    try:
        return tomllib.loads("v = " + text.strip())["v"]
    except tomllib.TOMLDecodeError as e:
        raise L.LayoutError(f"{where}: not a TOML value ({e})") from None


def form_values(group: str, tbl: Mapping[str, Any]) -> dict[str, str]:
    """An item's table as the editor's text fields. A translatable ``k`` gives ``k.en`` and
    ``k.nl`` (empty ``nl`` = same as English)."""
    out: dict[str, str] = {}
    for key, kind in FIELDS[group]:
        v = tbl.get(key)
        if kind == "text":
            if isinstance(v, dict):
                out[f"{key}.en"] = str(v.get("en", ""))
                out[f"{key}.nl"] = str(v.get("nl", ""))
            else:
                out[f"{key}.en"] = "" if v is None else str(v)
                out[f"{key}.nl"] = ""
        elif v is None:
            out[key] = ""
        elif kind == "inline":
            out[key] = toml_inline(v)
        elif kind == "bool":
            out[key] = "true" if v is True else "false" if v is False else str(v)
        elif kind == "ids":
            out[key] = ", ".join(v) if isinstance(v, list) else str(v)
        else:
            out[key] = str(v)
    return out


def apply_form(group: str, tbl: Mapping[str, Any], values: Mapping[str, str]
               ) -> dict[str, Any]:
    """``tbl`` with the editor's fields applied; keys without a field are kept as they are.
    An empty field removes its key. Raises LayoutError for a value that isn't the right type."""
    out = dict(tbl)
    for key, kind in FIELDS[group]:
        if kind == "text":
            if f"{key}.en" not in values:
                continue
            en = values.get(f"{key}.en", "").strip()
            nl = values.get(f"{key}.nl", "").strip()
            old = tbl.get(key)
            extra = {k: v for k, v in old.items() if k not in LANGS} \
                if isinstance(old, dict) else {}
            if not en and not nl and not extra:
                out.pop(key, None)
            elif (not nl or nl == en) and not extra:
                out[key] = en
            else:
                t = {}
                if en:
                    t["en"] = en
                if nl:
                    t["nl"] = nl
                out[key] = {**t, **extra}
            continue
        if key not in values:
            continue
        s = values[key].strip()
        if not s:
            out.pop(key, None)
            continue
        where = f"{key}"
        if kind == "int":
            try:
                out[key] = int(s)
            except ValueError:
                raise L.LayoutError(f"{where}: a whole number, please") from None
        elif kind == "float":
            try:
                f = float(s.replace(",", "."))
            except ValueError:
                raise L.LayoutError(f"{where}: a number, please") from None
            out[key] = int(f) if f.is_integer() and "." not in s and "," not in s else f
        elif kind == "inline":
            out[key] = parse_inline(s, where)
        elif kind == "bool":
            if s.lower() not in ("true", "false"):
                raise L.LayoutError(f"{where}: true or false, please")
            out[key] = s.lower() == "true"
        elif kind == "ids":
            out[key] = [x.strip() for x in s.split(",") if x.strip()]
        elif kind == "color":
            out[key] = s.lower()
        else:
            out[key] = s
    return out


# --------------------------------------------------------------------------------------------
# What a press does
# --------------------------------------------------------------------------------------------

PREVIEW_URL = "http://homeassistant"  # placeholder host for the preview; never contacted


def call_preview(action: B.Action, ev: B.Event) -> dict[str, Any]:
    """The request ``action`` makes for ``ev``, built by the bridge's own build_request."""
    if action.kind == "voice":
        return {"kind": "voice"}
    if action.kind == "backlight":
        return {"kind": "backlight", "level": action.level, "toggle": action.toggle}
    if action.kind == "camera":
        return {"kind": "camera", "camera": action.data.get("camera") or action.data.get("entity")}
    if action.kind == "pc" and action.pc is not None:
        return {"kind": "pc", "action": action.pc.action, "what": action.pc.describe()}
    req = B.build_request(PREVIEW_URL, "preview", action, ev)
    f = B._req_fields(req)
    out: dict[str, Any] = {"kind": action.kind, "method": f["method"], "path": f["path"],
                           "body": f["data"]}
    if action.kind == "service":
        out.update(domain=action.domain, service=action.service, target=dict(action.target),
                   data=dict(action.data))
    else:
        out.update(webhook_id=action.webhook_id)
    return out


def describe_call(p: Mapping[str, Any], tr: Callable[..., str]) -> str:
    if p["kind"] == "voice":
        return tr("ed_would_voice")
    if p["kind"] == "backlight":
        if p.get("toggle"):
            what = tr("ed_bl_toggle", level=p.get("level") or 0)
        elif p.get("level") is not None:
            what = tr("ed_bl_level", level=p["level"])
        else:
            what = tr("ed_bl_wake")
        return tr("ed_would_backlight", what=what)
    if p["kind"] == "camera":
        return tr("ed_would_camera", camera=p.get("camera") or "")
    if p["kind"] == "pc":
        return tr("ed_would_pc", what=p.get("what") or "")
    if p["kind"] == "service":
        parts = [f"{p['domain']}.{p['service']}"]
        if p["target"]:
            parts.append("target " + json.dumps(p["target"], ensure_ascii=False))
        if p["data"]:
            parts.append("data " + json.dumps(p["data"], ensure_ascii=False))
        return "  ".join(parts)
    return f"webhook {p['webhook_id']}  " + json.dumps(p["body"], ensure_ascii=False)


@dataclass
class PressResult:
    button: str
    event: str
    outcome: str  # "preview" | "sent" | "voice" | "backlight" | "pc" | "cooldown" | "none" |
    #               "error"
    #          | "unconfirmed" (an action with confirm, pressed without the deck's yes)
    call: dict[str, Any] | None = None
    status: int | None = None  # HTTP status of a live call


# --------------------------------------------------------------------------------------------
# The demo deck
# --------------------------------------------------------------------------------------------

def demo_config(lay: L.Layout, lang: str, host: B.Host | None = None) -> B.Config:
    """Like the bridge's deck_config: the HA settings of ``host`` + this layout."""
    merged: dict[str, Any] = {}
    if host is not None and not host.legacy:
        merged = {k: dict(host.raw.get(k, {})) for k in B.HOST_SECTIONS if k in host.raw}
    merged.update(L.ha_tables(lay, lang))
    cfg = B.parse_config(merged, host.path if host else None)
    cfg.layout_id = lay.id
    cfg.language = lang
    return cfg


# Today's high/low a weather tile shows in the looks-only demo.
SAMPLE_HIGH_LOW = (14.0, 6.0)


def sample_states(cfg: B.Config) -> dict[str, dict]:
    """Placeholder HA states for the looks-only demo: a number for numeric tiles, a climate
    in "heat" at 21°, everything else "off"."""
    st: dict[str, dict] = {}
    for spec in cfg.tiles.values():
        e = spec.entity
        if spec.type == "weather":
            st[e] = {"state": "partlycloudy", "attributes": {"temperature": 12.4,
                                                              "temperature_unit": "°C"}}
        elif e.startswith("climate.") or spec.formatter == "climate":
            st[e] = {"state": "heat", "attributes": {"temperature": 21}}
        elif spec.decimals is not None or e.startswith("sensor."):
            st[e] = {"state": "21.5", "attributes": {}}
        elif spec.state_labels:
            st[e] = {"state": next(iter(spec.state_labels)), "attributes": {}}
        else:
            st[e] = {"state": "on", "attributes": {}}
    for bm in cfg.buttons.values():  # a dimmer's light: on at 50 %, 2700 K, with colour
        if bm.dimmer and bm.dimmer.entity not in st:
            st[bm.dimmer.entity] = {"state": "on", "attributes": {
                "brightness": 128, "supported_color_modes": ["color_temp", "xy"],
                "color_mode": "color_temp", "color_temp_kelvin": 2700,
                "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500,
                "rgb_color": list(DM.kelvin_rgb(2700))}}
    for bm in cfg.buttons.values():  # a thermostat's entity: heating to 21° in a 20.5° room
        if bm.climate:  # (a tile on the same entity only knows its state)
            st[bm.climate.entity] = sample_climate()
    for bm in cfg.buttons.values():
        if bm.feedback and bm.feedback.entity not in st:
            st[bm.feedback.entity] = {"state": "off", "attributes": {}}
    if cfg.notify_entity:
        st.setdefault(cfg.notify_entity, {"state": "", "attributes": {}})
    return st


def _targets(action: B.Action) -> list[str]:
    ids = action.target.get("entity_id", action.data.get("entity_id", []))
    return [ids] if isinstance(ids, str) else [i for i in ids if isinstance(i, str)]


def sample_climate() -> dict:
    """A placeholder climate entity: everything a thermostat key can show."""
    return {"state": "heat", "attributes": {
        "hvac_modes": ["off", "heat", "cool", "heat_cool", "dry", "fan_only"],
        "min_temp": 7, "max_temp": 35, "target_temp_step": 0.5, "temperature": 21,
        "current_temperature": 20.5, "hvac_action": "heating", "temperature_unit": "°C",
        "preset_modes": ["none", "away", "eco", "boost"], "preset_mode": "none",
        "fan_modes": ["auto", "low", "medium", "high"], "fan_mode": "auto"}}


def _simulate_climate(states: dict[str, dict], action: B.Action) -> None:
    """climate.set_*: the sample entity follows (and hvac_action with its mode)."""
    for e in _targets(action):
        st = states.get(e) or sample_climate()
        attrs = dict(st.get("attributes", {}))
        state = st.get("state", "off")
        d = action.data
        if action.service == "set_temperature" and "temperature" in d:
            attrs["temperature"] = d["temperature"]
        elif action.service == "set_hvac_mode" and "hvac_mode" in d:
            state = d["hvac_mode"]
            attrs["hvac_action"] = {"off": "off", "heat": "heating", "cool": "cooling",
                                    "dry": "drying", "fan_only": "fan"}.get(state, "idle")
        elif action.service == "set_preset_mode" and "preset_mode" in d:
            attrs["preset_mode"] = d["preset_mode"]
        elif action.service == "set_fan_mode" and "fan_mode" in d:
            attrs["fan_mode"] = d["fan_mode"]
        states[e] = {**st, "state": state, "attributes": attrs}


def simulate(states: dict[str, dict], action: B.Action, bm: B.ButtonMapping | None) -> None:
    """What a press would plausibly do to the placeholder states (looks-only mode)."""
    if action.kind != "service":
        return
    svc = action.service
    ents = _targets(action)
    if action.domain == "climate" and svc.startswith("set_"):
        _simulate_climate(states, action)
        return
    if action.domain == "light" and ("color_temp_kelvin" in action.data
                                     or "rgb_color" in action.data):
        k = action.data.get("color_temp_kelvin")
        for e in ents:
            st = states.get(e, {"attributes": {}})
            attrs = dict(st.get("attributes", {}))
            if k is not None:
                attrs.update(color_mode="color_temp", color_temp_kelvin=k,
                             rgb_color=list(DM.kelvin_rgb(k)))
            else:
                attrs.update(color_mode="xy", color_temp_kelvin=None,
                             rgb_color=list(action.data["rgb_color"]))
            states[e] = {**st, "state": "on", "attributes": attrs}
        return
    if action.domain == "light" and "brightness_pct" in action.data:
        for e in ents:
            st = states.get(e, {"attributes": {}})
            attrs = {**st.get("attributes", {}),
                     "brightness": round(action.data["brightness_pct"] * 255 / 100)}
            states[e] = {**st, "state": "on", "attributes": attrs}
        return
    if bm and bm.feedback:
        fb = bm.feedback
        if svc == "toggle" or svc.endswith("_toggle"):
            cur = states.get(fb.entity, {}).get("state")
            states[fb.entity] = {**states.get(fb.entity, {}), "state":
                                 "off" if cur == "on" else "on"}
            return
        if fb.state_in and len(fb.state_in) == 1:
            st = states.setdefault(fb.entity, {"state": "", "attributes": {}})
            states[fb.entity] = {**st, "state": fb.state_in[0]}
            return
    if svc in ("turn_on", "turn_off", "toggle"):
        for e in ents:
            cur = states.get(e, {}).get("state")
            new = "on" if svc == "turn_on" else "off" if svc == "turn_off" else \
                ("off" if cur == "on" else "on")
            states[e] = {**states.get(e, {"attributes": {}}), "state": new}


class DemoFlyout:
    """The virtual deck's open dimmer fly-out: the shared fader (deckrender.Fader, the one the
    speaker and the sun open) over the dimmer key's column, plus what only a light needs
    (MainActivity's dimmer part, without Tk): the icon below the pill switches it on/off, and
    drags are throttled like the bridge does (``dimmer.Throttle``): the first value at once,
    then at most one per ``throttle`` s, and the release value always; a held value becomes
    due at :meth:`next_due`, when the window calls :meth:`flush`.

    Coordinates are deck screen px (like the fader). Each method returns what the window
    should do: ``("send", level, on)`` (one ``Demo.dimmer`` call) or ``("close", why)``.
    """

    def __init__(self, button: str, fader: Any, *, throttle: float = DM.DEFAULT_THROTTLE,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.button = button
        self.fader = fader
        self.throttle = DM.Throttle(throttle, clock)
        self.power_pressed = False
        self.local: int | None = None  # the finger's level while dragging (and just after)

    @property
    def dragging(self) -> bool:
        return bool(self.fader.dragging)

    def _offer(self) -> list[tuple]:
        self.local = self.fader.percent
        v = self.throttle.offer(self.button, self.local)
        return [("send", v, None)] if v is not None else []

    def down(self, x: float, y: float) -> list[tuple]:
        import deckrender as R  # Pillow: only the window has it
        if R.dimmer_on_power(self.fader, x, y):
            self.power_pressed = True
            return []
        if self.fader.contains(x, y):
            self.fader.drag(y)
            return self._offer()
        return [("close", "tap outside")]

    def move(self, x: float, y: float) -> list[tuple]:
        if not self.dragging:
            return []
        self.fader.drag(y)
        return self._offer()

    def up(self, x: float, y: float, on_now: bool) -> list[tuple]:
        """Finger up; ``on_now`` = whether the light shows as on (for the on/off icon)."""
        import deckrender as R
        if self.power_pressed:
            self.power_pressed = False
            if R.dimmer_on_power(self.fader, x, y):
                self.throttle.forget(self.button)
                return [("send", None, not on_now)]
            return []
        if self.dragging:
            self.fader.drag(y)
            self.fader.release()
            return self._offer()  # held: due at next_due()
        return []

    def next_due(self) -> float | None:
        return self.throttle.next_due()

    def flush(self) -> list[tuple]:
        return [("send", v, None) for _, v in self.throttle.take_due()]


class Demo:
    """The virtual deck's behaviour (the window only draws and forwards clicks).

    ``live`` off: no HA client or reader is ever created, nothing goes on the network; a press
    returns the call it would make. ``live`` on: ``client_factory(cfg)`` / ``reader_factory(cfg)``
    (default: the bridge's HAClient / HAStateReader with the bridge's token) do the real work.
    """

    def __init__(self, cfg: B.Config, *,
                 client_factory: Callable[[B.Config], Any] | None = None,
                 reader_factory: Callable[[B.Config], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.client_factory = client_factory or _real_client
        self.reader_factory = reader_factory or _real_reader
        self.clock = clock
        self.mapper = B.Mapper(cfg, clock)
        self.live = False
        self._client: Any = None
        self._reader: Any = None
        self.states = sample_states(cfg)
        self.unknown: set[str] = set()  # entities HA answered 404 for (live mode)
        self.ha_ok: bool | None = None
        self._forecasts: B.ForecastCache | None = None  # live: weather tiles' high/low

    def set_config(self, cfg: B.Config) -> None:
        self.cfg = cfg
        self.mapper.update_config(cfg)
        if not self.live:
            fresh = sample_states(cfg)
            for e, st in self.states.items():
                if e in fresh:
                    fresh[e] = st  # keep what presses changed
            self.states = fresh
        if self._client is not None:
            self._client.cfg = cfg

    def set_live(self, on: bool) -> None:
        """Turning it on creates the HA client and reader (loads the token: may raise
        ConfigError). Turning it off drops them and goes back to placeholder values."""
        if on and not self.live:
            client = self.client_factory(self.cfg)
            reader = self.reader_factory(self.cfg)
            self._client, self._reader = client, reader
            self.live = True
            self.ha_ok = None
            fetch = getattr(reader, "forecasts", None)
            self._forecasts = B.ForecastCache(fetch) if callable(fetch) else None
        elif not on and self.live:
            self.live = False
            self._client = self._reader = None
            self._forecasts = None
            self.states = sample_states(self.cfg)
            self.unknown = set()
            self.ha_ok = None

    # -- states --------------------------------------------------------------------------
    def poll(self) -> None:
        """Live: read every watched entity from HA (slow; run it off the UI thread)."""
        if not self.live or self._reader is None:
            return
        reader = self._reader
        try:
            got = {e: reader.fetch(e) for e in B.watched_entities(self.cfg)}
        except B.HAUnreachable:
            self.ha_ok = False
            return
        self.states = {e: s for e, s in got.items() if s is not None}
        self.unknown = {e for e, s in got.items() if s is None}
        self.ha_ok = True
        if self._forecasts is not None:  # rate-limited like the bridge's (30 min)
            self._forecasts.get(B.forecast_entities(self.cfg))

    def view(self) -> B.View:
        ents = B.forecast_entities(self.cfg)
        if not self.live:
            fc = {e: SAMPLE_HIGH_LOW for e in ents}
        else:
            fc = self._forecasts.cached(ents) if self._forecasts is not None else {}
        return B.compute_view(self.cfg, self.states, fc)

    def light(self) -> str:
        if not self.live:
            return "green"
        return {True: "green", False: "amber", None: "amber"}[self.ha_ok]

    # -- dimmers --------------------------------------------------------------------------
    def dimmer(self, button: str, *, level: int | None = None, on: bool | None = None,
               kelvin: int | None = None, rgb: str | None = None) -> PressResult:
        """A dimmer fly-out's fader (``level`` 0..100), on/off button (``on``), colour
        temperature fader (``kelvin``) or colour preset (``rgb``, "#rrggbb"): the same
        light.turn_on / turn_off call the bridge makes (dimmer.service_call). Looks only: the
        call it would make, and the sample light follows. Live: really calls HA. The caller
        throttles drags (dimmer.Throttle), as the bridge does."""
        bm = self.cfg.buttons.get(button)
        if bm is None or bm.dimmer is None:
            return PressResult(button, "dimmer", "none")
        if kelvin is not None:
            kelvin = max(DM.KELVIN_MIN, min(DM.KELVIN_MAX, int(kelvin)))
        domain, service, data = DM.service_call(bm.dimmer.entity, level, on, kelvin=kelvin,
                                                rgb=DM.parse_rgb(rgb))
        data = dict(data)
        action = B.Action("service", domain=domain, service=service,
                          target={"entity_id": data.pop("entity_id")}, data=data)
        ev = B.Event(button, "dimmer")
        preview = call_preview(action, ev)
        if not self.live:
            simulate(self.states, action, bm)
            return PressResult(button, "dimmer", "preview", preview)
        try:
            status = self._client.call(action, ev)
        except Exception as e:  # noqa: BLE001 - shown to the user
            return PressResult(button, "dimmer", "error", {**preview, "error": str(e)})
        return PressResult(button, "dimmer", "sent", preview, status)

    # -- thermostats ----------------------------------------------------------------------
    def climate(self, button: str, kind: str, value: Any) -> PressResult:
        """A thermostat fly-out's -/+ (``kind`` ``target``, the new setpoint) or a choice
        (``hvac_mode`` / ``preset_mode`` / ``fan_mode``): the call the bridge makes
        (climate.service_call). Looks only: the call it would make, and the sample entity
        follows. Live: really calls HA. The caller debounces -/+, as the bridge does."""
        bm = self.cfg.buttons.get(button)
        if bm is None or bm.climate is None or (kind != "target" and kind not in CL.KINDS):
            return PressResult(button, "thermostat", "none")
        domain, service, data = CL.service_call(bm.climate.entity, kind, value)
        data = dict(data)
        action = B.Action("service", domain=domain, service=service,
                          target={"entity_id": data.pop("entity_id")}, data=data)
        ev = B.Event(button, "thermostat")
        preview = call_preview(action, ev)
        if not self.live:
            simulate(self.states, action, bm)
            return PressResult(button, "thermostat", "preview", preview)
        try:
            status = self._client.call(action, ev)
        except Exception as e:  # noqa: BLE001 - shown to the user
            return PressResult(button, "thermostat", "error", {**preview, "error": str(e)})
        return PressResult(button, "thermostat", "sent", preview, status)

    def dimmer_warnings(self) -> list[str]:
        """Live: dimmers whose light HA says can't dim (they act as toggles on the deck)."""
        return B.dimmer_warnings(self.cfg, self.states) if self.live else []

    # -- presses -------------------------------------------------------------------------
    def press(self, button: str, event: str = "press", *,
              confirmed: bool = False) -> PressResult:
        """``event``: "press" (a tap), "release" or "hold". ``confirmed``: the demo's confirm
        overlay said yes; like the bridge, an action with ``confirm`` is refused without it."""
        bm = self.cfg.buttons.get(button)
        if bm is None or event not in bm.actions:
            return PressResult(button, event, "none")
        if event in bm.confirm and not confirmed:
            return PressResult(button, event, "unconfirmed")
        ev = B.Event(button, event, confirmed=confirmed)
        action = self.mapper.lookup(ev)
        if action is None:
            return PressResult(button, event, "cooldown")
        preview = call_preview(action, ev)
        if action.kind == "voice":
            return PressResult(button, event, "voice", preview)  # simulated in both modes
        if action.kind == "backlight":  # the deck's screen: never HA, so never really sent
            return PressResult(button, event, "backlight", preview)
        if action.kind == "camera":  # the deck's camera window: never an HA call
            return PressResult(button, event, "camera", preview)
        if action.kind == "pc":  # this PC: the demo only says it (a real deck press does it)
            return PressResult(button, event, "pc", preview)
        if not self.live:
            simulate(self.states, action, bm)
            return PressResult(button, event, "preview", preview)
        try:
            status = self._client.call(action, ev)
        except Exception as e:  # noqa: BLE001 - shown to the user
            return PressResult(button, event, "error", preview, None) if not str(e) else \
                PressResult(button, event, "error", {**preview, "error": str(e)})
        return PressResult(button, event, "sent", preview, status)


def _real_client(cfg: B.Config) -> B.HAClient:
    return B.HAClient(cfg, B.load_token(cfg))


def _real_reader(cfg: B.Config) -> B.HAStateReader:
    if not cfg.ha_url:
        raise B.ConfigError("homeassistant.url is not set in the bridge config")
    return B.HAStateReader(cfg, B.load_token(cfg))


# --------------------------------------------------------------------------------------------
# Checks
# --------------------------------------------------------------------------------------------

def checks(doc: EditorDoc, lay: L.Layout | None, caps: Mapping[str, Any] | None, *,
           unknown_entities: set[str] = frozenset(),  # type: ignore[assignment]
           label_problems: Callable[[dict], list[tuple[str, str]]] | None = None,
           dimmer_warnings: Iterable[str] = (),
           tr: Callable[..., str] = lambda k, **f: k) -> list[Issue]:
    out: list[Issue] = []
    for r in range(doc.rows):
        for c in range(doc.cols):
            if doc.at(r, c) is None:
                out.append(Issue("info", tr("ed_chk_empty", row=r, col=c), cell=(r, c)))
    if lay is None:
        return out
    for p in L.check_caps(lay, caps, tr=tr):
        out.append(Issue("warning", tr("ed_chk_caps", problem=p)))
    if label_problems is not None:
        seen: set[tuple[str, str]] = set()
        for lang in LANGS:
            for iid, msg in label_problems(L.spec(lay, lang)):
                if (iid, msg) not in seen:
                    seen.add((iid, msg))
                    out.append(Issue("warning", f"{iid} ({lang}): {msg}", iid))
    for w in dimmer_warnings:  # live: a dimmer on a light that can't dim
        out.append(Issue("warning", w, item_of(w)))
    if unknown_entities:
        for g in ("tiles", "buttons"):
            for iid, t in lay.group(g).items():
                ents = [t.get(k) for k in ("entity", "state_entity")]
                if t.get("type") == "dimmer" and isinstance(t.get("target"), dict):
                    ents.append(t["target"].get("entity_id"))
                for ent in dict.fromkeys(e for e in ents if isinstance(e, str)):
                    if ent in unknown_entities:
                        out.append(Issue("warning", tr("ed_chk_unknown", item=iid,
                                                       entity=ent), iid))
        notify = lay.raw.get("notify", {}).get("entity")
        if notify in unknown_entities:
            out.append(Issue("warning", tr("ed_chk_unknown", item="notify", entity=notify)))
    return out


# --------------------------------------------------------------------------------------------
# Decks
# --------------------------------------------------------------------------------------------

def deck_caps(host: B.Host | None, name: str | None) -> dict[str, Any]:
    """A deck's stored caps (decks.json), else the GO 5000's."""
    if host is None or name is None:
        return dict(GO5000_CAPS)
    try:
        caps = B.DeckStore(host.decks_file).deck(name).get("caps")
    except OSError:
        caps = None
    return {**GO5000_CAPS, **caps} if isinstance(caps, dict) and caps else dict(GO5000_CAPS)


def decks_using(host: B.Host | None, layout_id: str) -> list[str]:
    if host is None or host.legacy:
        return []
    store = B.DeckStore(host.decks_file)
    try:
        return [n for n, d in host.devices.items() if B.assigned_layout(host, d, store)
                == layout_id]
    except OSError:
        return []


def deploy(config_path: Path, layout_id: str, device: str, *, status_file: Path | None,
           say: Callable[[str], None], push: Callable[..., Any] | None = None,
           timeout: float = 10.0) -> int:
    """Deploy through ``bridge.deploy`` (the same path as ``bridge.py deploy``). A running
    bridge (the tray's: ``status_file``) picks it up itself and pushes it to the deck."""
    return B.deploy(config_path, layout_id, device, status_file=status_file, say=say,
                    push=push, timeout=timeout)
