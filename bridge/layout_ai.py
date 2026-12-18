"""Layouts from Home Assistant, and the layout as text (docs/layouts.md).

- :func:`starter` (J11): a first layout for one or more HA areas, sized to a deck's grid. Lights
  become dimmers, climate a thermostat, temperature/humidity/power sensors tiles, a weather
  entity the weather tile, scenes and scripts keys, covers and switches toggles, a camera a
  camera key.
- :func:`check_text` (J29): the layout editor's text tab. A layout text's problems in plain
  words, each on its line, with "did you mean" for entity ids and grid cells.

Pure and standard-library only: Home Assistant comes in as :class:`HAData` (the host reads the
area/device/entity registries over the websocket, read-only).
"""
from __future__ import annotations

import difflib
import re
import tomllib
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

import key_types as K
import layouts as L

DEFAULT_ROWS, DEFAULT_COLS = 3, 5  # a new layout's grid (layout_editor.EditorDoc.new)
_ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")

Tr = Callable[..., str]


def _tr_default(key: str, **kw: Any) -> str:
    import i18n
    return i18n.tr(key, **kw)


# --------------------------------------------------------------------------------------------
# Home Assistant, as the host reads it
# --------------------------------------------------------------------------------------------

@dataclass
class HAData:
    """HA's registries (``config/{area,device,entity}_registry/list``) and states
    (``get_states``), as the websocket returns them. Any part may be empty."""
    areas: list[dict[str, Any]] = field(default_factory=list)
    devices: list[dict[str, Any]] = field(default_factory=list)
    entities: list[dict[str, Any]] = field(default_factory=list)
    states: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "HAData":
        def lst(k: str) -> list[dict[str, Any]]:
            v = d.get(k)
            return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
        return cls(lst("areas"), lst("devices"), lst("entities"), lst("states"))

    def area_names(self) -> dict[str, str]:
        return {a["area_id"]: str(a.get("name") or a["area_id"]) for a in self.areas
                if isinstance(a.get("area_id"), str)}

    def entity_rows(self, extra: bool = False) -> list[dict[str, Any]]:
        """Every usable entity: ``{entity_id, name, domain, area_id, area, attributes,
        state, extra}``. Disabled entities are left out; hidden, config and diagnostic ones
        too, unless ``extra`` (then they come with ``extra = True``: the editor's "Show
        all"). An entity in the states but not the registry (a YAML one) has no area."""
        dev_area = {d.get("id"): d.get("area_id") for d in self.devices}
        names = self.area_names()
        states = {s.get("entity_id"): s for s in self.states}
        seen: set[str] = set()
        out = []
        for e in self.entities:
            eid = e.get("entity_id")
            if not isinstance(eid, str) or not _ENTITY_RE.match(eid):
                continue
            seen.add(eid)  # left out below stays left out (not re-added from the states)
            if e.get("disabled_by"):
                continue
            hidden = bool(e.get("hidden_by") or e.get("entity_category"))
            if hidden and not extra:
                continue
            area = e.get("area_id") or dev_area.get(e.get("device_id"))
            st = states.get(eid) or {}
            attrs = st.get("attributes") or {}
            name = attrs.get("friendly_name") or e.get("name") or e.get("original_name") or eid
            out.append({"entity_id": eid, "name": str(name), "domain": eid.split(".", 1)[0],
                        "area_id": area, "area": names.get(area, "") if area else "",
                        "attributes": attrs, "state": st.get("state"), "extra": hidden})
        for eid, st in states.items():
            if isinstance(eid, str) and eid not in seen and _ENTITY_RE.match(eid):
                attrs = st.get("attributes") or {}
                out.append({"entity_id": eid, "name": str(attrs.get("friendly_name") or eid),
                            "domain": eid.split(".", 1)[0], "area_id": None, "area": "",
                            "attributes": attrs, "state": st.get("state"), "extra": False})
        return out

    def entity_ids(self) -> set[str]:
        return {r["entity_id"] for r in self.entity_rows()} | {
            s["entity_id"] for s in self.states if isinstance(s.get("entity_id"), str)}


# --------------------------------------------------------------------------------------------
# J11: a starter layout from HA areas
# --------------------------------------------------------------------------------------------

# kind -> (group, icon, icon_color, order). Order = where it lands in the grid: values first.
# The keys themselves (type, icon, colours, labels) come from key_types, shared with the editor.
KINDS: dict[str, tuple[str, str, str, int]] = {
    "weather": ("tiles", "partly_cloudy_day", "#f5d061", 0),
    "temperature": ("tiles", "thermometer", "#ff9e64", 1),
    "humidity": ("tiles", "humidity_percentage", "#7dcfff", 2),
    "power": ("tiles", "bolt", "#f5d061", 3),
    "climate": ("buttons", "device_thermostat", "", 4),
    "light": ("buttons", "lightbulb", "", 5),
    "cover": ("buttons", "light_mode", "", 6),
    "switch": ("buttons", "power", "", 7),
    "scene": ("buttons", "light_mode", "#bb9af7", 8),
    "script": ("buttons", "bolt", "#7aa2f7", 9),
    "camera": ("buttons", "videocam", "#9ece6a", 10),
}
WARM_BG, WARM_ICON = K.WARM_BG, K.WARM_ICON
ON_BG, ON_ICON = K.ON_BG, K.ON_ICON
MAX_LABEL = K.MAX_LABEL
terse_label = K.terse_label


def kind_of(row: Mapping[str, Any]) -> str | None:
    """What a starter layout makes of an entity, or None (nothing)."""
    d = row["domain"]
    if d in ("light", "climate", "scene", "script", "cover", "switch", "camera", "weather"):
        return d
    return K.sensor_kind(row)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_")
    return s or "key"


@dataclass
class Candidate:
    """One proposed key or tile (the user ticks it or not)."""
    id: str
    kind: str
    group: str
    entity: str
    name: str
    area: str
    label: str
    table: dict[str, Any]
    checked: bool = True

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "group": self.group, "entity": self.entity,
                "name": self.name, "area": self.area, "label": self.label,
                "checked": self.checked}


def _table(row: Mapping[str, Any], label: str, rows: int, cols: int
           ) -> tuple[str, dict[str, Any]]:
    """(group, key): key_types' suggestion for this grid, in its standard look."""
    return K.make_key(K.suggest(row, rows, cols), row, label)


def fits(kind: str, rows: int, cols: int) -> bool:
    """Whether this deck's grid can hold that kind (layouts.parse_layout's rules). A light
    always fits: on a one-row grid it becomes a plain toggle (see candidates)."""
    return kind != "climate" or (rows >= 2 and cols >= 4)


def candidates(ha: HAData, areas: Iterable[str], rows: int, cols: int) -> list[Candidate]:
    """Everything a starter layout could hold for these areas (area ids or names), in grid
    order. The first ``rows * cols`` are ticked; the rest are offered unticked. A weather
    entity has no area in most homes, so the first one is always offered."""
    names = ha.area_names()
    want = set()
    for a in areas:
        want.add(a)
        want.update(aid for aid, n in names.items() if n.lower() == str(a).lower())
    order = {aid: i for i, aid in enumerate(a for a in areas)}
    rows_ = ha.entity_rows()
    picked: list[tuple[int, int, str, dict[str, Any], str]] = []
    weather_done = False
    for r in rows_:
        kind = kind_of(r)
        if kind is None or not fits(kind, rows, cols):
            continue
        if kind == "weather":  # one weather tile, in whatever area (most have none)
            if weather_done:
                continue
            weather_done = True
        elif r["area_id"] not in want:
            continue
        picked.append((KINDS[kind][3], order.get(r["area_id"], order.get(r["area"], 99)),
                       r["name"].lower(), r, kind))
    picked.sort(key=lambda x: (x[0], x[1], x[2]))
    out: list[Candidate] = []
    used: set[str] = set()
    for _, _, _, r, kind in picked:
        label = terse_label(r["name"], r["area"], kind)
        base = _slug(r["entity_id"].split(".", 1)[1])
        cid, n = base, 2
        while cid in used:
            cid, n = f"{base}_{n}", n + 1
        used.add(cid)
        group, tbl = _table(r, label, rows, cols)  # a light on one row: a toggle
        out.append(Candidate(cid, kind, group, r["entity_id"], r["name"], r["area"],
                             label, tbl))
    for i, c in enumerate(out):
        c.checked = i < rows * cols
    return out


def starter(ha: HAData, areas: Iterable[str], rows: int, cols: int, *, title: str = "",
            layout_id: str = "starter", pick: Iterable[str] | None = None
            ) -> tuple[dict[str, Any], list[Candidate]]:
    """(raw layout, candidates). ``pick`` = the candidate ids the user ticked (None: the
    defaults). Ticked items fill the grid row by row; what doesn't fit is left out and
    unticked in the returned candidates."""
    areas = list(areas)
    cands = candidates(ha, areas, rows, cols)
    chosen = set(pick) if pick is not None else {c.id for c in cands if c.checked}
    names = ha.area_names()
    if not title:
        title = ", ".join(names.get(a, a) for a in areas) or "Home"
    raw: dict[str, Any] = {"layout": {"title": title, "rows": rows, "cols": cols}}
    cell = 0
    for c in cands:
        if c.id not in chosen or cell >= rows * cols:
            c.checked = False
            continue
        c.checked = True
        t = {"row": cell // cols, "col": cell % cols, **c.table}
        raw.setdefault(c.group, {})[c.id] = t
        cell += 1
    L.parse_layout(raw, layout_id)  # a bug here must not reach a deck
    return raw, cands


def starter_text(raw: Mapping[str, Any], layout_id: str) -> str:
    return L.format_layout(L.parse_layout(raw, layout_id))


# --------------------------------------------------------------------------------------------
# J29: where in the text a problem is
# --------------------------------------------------------------------------------------------

def _split_key(k: str) -> list[str]:
    parts, cur, q = [], "", None
    for ch in k.strip():
        if q:
            if ch == q:
                q = None
            else:
                cur += ch
        elif ch in "\"'":
            q = ch
        elif ch == ".":
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    parts.append(cur.strip())
    return [p for p in parts if p != ""]


_HEADER_RE = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")
_KEY_RE = re.compile(r"""^\s*((?:[A-Za-z0-9_-]+|"[^"]*"|'[^']*')(?:\s*\.\s*(?:[A-Za-z0-9_-]+|"[^"]*"|'[^']*'))*)\s*=""")


def key_lines(text: str) -> list[tuple[tuple[str, ...], int]]:
    """Every table header and key in a TOML text as (path, 1-based line). Inline tables
    count as their key's line; that's precise enough to point at."""
    out: list[tuple[tuple[str, ...], int]] = []
    table: list[str] = []
    depth = 0  # inside a multi-line array: no keys there
    for n, ln in enumerate(text.split("\n"), 1):
        if depth > 0:
            depth += ln.count("[") - ln.count("]")
            continue
        m = _HEADER_RE.match(ln)
        if m:
            table = _split_key(m.group(1))
            out.append((tuple(table), n))
            continue
        m = _KEY_RE.match(ln)
        if m:
            out.append((tuple(table + _split_key(m.group(1))), n))
            rest = ln[m.end():]
            rest = re.sub(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'', '""', rest).split("#", 1)[0]
            depth = max(0, rest.count("[") - rest.count("]"))
    return out


def locate(text: str, path: Iterable[str]) -> int | None:
    """The line of the longest prefix of ``path`` that's in the text (None: not there)."""
    want = tuple(path)
    best, best_len = None, 0
    for p, n in key_lines(text):
        k = len(p)
        if k > best_len and want[:k] == p:
            best, best_len = n, k
        elif k == best_len and k and want[:k] == p and best is not None and n < best:
            best = n
    return best


_WHERE_RE = re.compile(r"^\[?((?:layout|notify|tiles|pickers|buttons|camera)"
                       r"(?:\.[A-Za-z0-9_-]+)*)\]?(?=[:. ]|$)")


def where_of(message: str) -> list[str]:
    """``buttons.kitchen.row must be…`` -> ["buttons", "kitchen", "row"]."""
    m = _WHERE_RE.match(message)
    return m.group(1).split(".") if m else []


# --------------------------------------------------------------------------------------------
# J29: checking a text
# --------------------------------------------------------------------------------------------

@dataclass
class Problem:
    message: str
    line: int | None = None
    level: str = "error"     # error / warning
    item: str | None = None  # the key's id, when there is one
    hint: str | None = None  # "did you mean …" (also in message)

    def to_json(self) -> dict[str, Any]:
        return {"level": self.level, "message": self.message, "line": self.line,
                "item": self.item, "hint": self.hint}


@dataclass
class TextCheck:
    ok: bool
    raw: dict[str, Any] | None
    problems: list[Problem]
    text: str               # the text that was checked
    canonical: str | None   # format_layout(raw) when ok

    def to_json(self) -> dict[str, Any]:
        return {"ok": self.ok, "raw": self.raw, "text": self.text,
                "canonical": self.canonical,
                "problems": [p.to_json() for p in self.problems]}


def _entity_refs(raw: Mapping[str, Any]) -> list[tuple[list[str], str]]:
    """(path, entity id) for every entity a layout names."""
    out: list[tuple[list[str], str]] = []

    def add(path: list[str], v: Any) -> None:
        if isinstance(v, str):
            for e in v.split(","):
                if e.strip():
                    out.append((path, e.strip()))
        elif isinstance(v, list):
            for e in v:
                if isinstance(e, str):
                    out.append((path, e))

    def walk(path: list[str], tbl: Any) -> None:
        if not isinstance(tbl, dict):
            return
        for k, v in tbl.items():
            if k in ("entity", "entity_id", "state_entity", "trigger", "early"):
                add(path + [k], v)
            elif isinstance(v, dict):
                walk(path + [k], v)

    for top in ("notify", "tiles", "buttons", "pickers", "camera"):
        walk([top], raw.get(top))
    return out


def free_cells(raw: Mapping[str, Any], rows: int, cols: int) -> list[tuple[int, int]]:
    used = set()
    for g in L.GROUPS:
        for t in (raw.get(g) or {}).values():
            if isinstance(t, dict) and isinstance(t.get("row"), int) \
                    and isinstance(t.get("col"), int):
                used.add((t["row"], t["col"]))
    return [(r, c) for r in range(rows) for c in range(cols) if (r, c) not in used]


def _grid_problems(raw: Mapping[str, Any], text: str, rows: int, cols: int,
                   caps: Mapping[str, Any] | None, tr: Tr) -> list[Problem]:
    """Plain words for keys outside the grid and a grid bigger than the deck."""
    out: list[Problem] = []
    mr = caps.get("max_rows") if caps else None
    mc = caps.get("max_cols") if caps else None
    if isinstance(mr, int) and rows > mr:
        out.append(Problem(tr("txt_p_rows_deck", rows=rows, max=mr),
                           locate(text, ["layout", "rows"]), item=None))
    if isinstance(mc, int) and cols > mc:
        out.append(Problem(tr("txt_p_cols_deck", cols=cols, max=mc),
                           locate(text, ["layout", "cols"]), item=None))
    free = free_cells(raw, rows, cols)
    for g in L.GROUPS:
        tbls = raw.get(g)
        if not isinstance(tbls, dict):
            continue
        for iid, t in tbls.items():
            if not isinstance(t, dict):
                continue
            for axis, n in (("row", rows), ("col", cols)):
                v = t.get(axis)
                if isinstance(v, int) and not isinstance(v, bool) and not 0 <= v < n:
                    hint = (tr("txt_p_free_cell", row=free[0][0], col=free[0][1])
                            if free else tr("txt_p_grid_full"))
                    out.append(Problem(
                        tr("txt_p_off_grid_" + axis, id=iid, v=v, last=n - 1) + " " + hint,
                        locate(text, [g, iid, axis]), item=iid, hint=hint))
    return out


def _entity_problems(raw: Mapping[str, Any], text: str, known: set[str],
                     tr: Tr) -> list[Problem]:
    out: list[Problem] = []
    seen: set[str] = set()
    pool = sorted(known)
    for path, eid in _entity_refs(raw):
        if eid in known or eid in seen:
            continue
        seen.add(eid)
        dom = eid.split(".", 1)[0]
        same = [e for e in pool if e.startswith(dom + ".")]
        close = difflib.get_close_matches(eid, same, n=1, cutoff=0.6) or \
            difflib.get_close_matches(eid, pool, n=1, cutoff=0.75)
        hint = tr("txt_p_did_you_mean", entity=close[0]) if close else None
        msg = tr("txt_p_unknown_entity", entity=eid) + (" " + hint if hint else "")
        item = path[1] if len(path) > 1 and path[0] != "notify" else None
        out.append(Problem(msg, locate(text, path), "warning", item, hint))
    return out


def _toml_error(e: tomllib.TOMLDecodeError, tr: Tr) -> Problem:
    line = getattr(e, "lineno", None)
    msg = getattr(e, "msg", None) or str(e)
    if line is None:
        m = re.search(r"at line (\d+)", str(e))
        line = int(m.group(1)) if m else None
    msg = re.sub(r"\s*\(at (line \d+, column \d+|end of document)\)$", "", msg)
    return Problem(tr("txt_p_toml", detail=msg), line)


def check_text(text: str, layout_id: str, *, icons: set[str] | None = None,
               caps: Mapping[str, Any] | None = None, entities: set[str] | None = None,
               validate: Callable[[str, dict[str, Any]], tuple[list[tuple[str, str]], str | None]]
               | None = None, tr: Tr | None = None) -> TextCheck:
    """Check a layout text (the editor's text tab: Validate, Use).

    Problems come in the user's words, each on its line: TOML syntax, keys outside the grid,
    a grid bigger than the deck (``caps``), entity ids HA doesn't know (``entities``; None =
    HA not reachable, not checked) with "did you mean", then the layout parser and, through
    ``validate`` (the host's ``layout_editor.validate``), the bridge's own checks. ``ok`` =
    no errors; unknown entities are warnings (HA may be down or the entity new)."""
    tr = tr or _tr_default
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    problems: list[Problem] = []
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        problems.append(_toml_error(e, tr))
        return TextCheck(False, None, problems, text, None)
    if not isinstance(raw.get("layout"), dict):
        problems.append(Problem(tr("txt_p_no_layout")))
        return TextCheck(False, None, problems, text, None)
    rows, cols = raw["layout"].get("rows"), raw["layout"].get("cols")
    grid_ok = isinstance(rows, int) and isinstance(cols, int) and not isinstance(rows, bool)
    if grid_ok:
        problems += _grid_problems(raw, text, rows, cols, caps, tr)
    if entities is not None:
        problems += _entity_problems(raw, text, entities, tr)
    grid_msgs = {p.item for p in problems if p.level == "error" and p.item}
    canonical = None
    try:
        lay = L.parse_layout(raw, layout_id, icons=icons)
    except L.LayoutError as e:
        msg = str(e)
        path = where_of(msg)
        item = path[1] if len(path) > 1 and path[0] in L.GROUPS else None
        # The parser stops at the first problem; ours said it in plain words already.
        if not (item in grid_msgs and re.search(r"\.(row|col) must be an integer", msg)):
            problems.append(Problem(msg, locate(text, path) if path else None, item=item))
    else:
        for w in lay.warnings:
            path = where_of(w)
            problems.append(Problem(w, locate(text, path) if path else None, "warning",
                                    path[1] if len(path) > 1 else None))
        if validate is not None:
            errs, canonical = validate(layout_id, raw)
            for item, msg in errs:
                if any(p.message == msg for p in problems):
                    continue
                path = where_of(msg)
                problems.append(Problem(msg, locate(text, path) if path else
                                        (locate(text, [g, item]) if item else None), item=item)
                                if item else Problem(msg))
        else:
            canonical = L.format_layout(lay)
    ok = not any(p.level == "error" for p in problems)
    problems.sort(key=lambda p: (p.line is None, p.line or 0, p.level != "error"))
    return TextCheck(ok, raw, problems, text, canonical if ok else None)
