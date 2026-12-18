"""J13: the camera setup page's view of a layout, and its edits.

The Windows app's Cameras tab (Layouts) shows each camera of a layout with a few choices: the
camera, what makes it pop up (a sensor, or nothing: a key only), the clip length, sound and
window size, and whether a key on the deck opens it. This module reads those from the raw
layout table and writes them back, in the layout's own terms (docs/layouts.md "Cameras"):

- a camera **with** a trigger is a ``[camera.<id>]`` table (entity, trigger, duration, sound,
  window); a key that opens it is ``type = "camera"`` with ``camera = "<id>"``;
- a camera **without** a trigger (key only) is just a ``type = "camera"`` key with its own
  ``entity`` (and ``window``/``duration``).

Switching between the two converts one into the other. Everything else in a ``[camera.*]``
table (quiet hours, crop, cooldown, early sensors, ...) is kept as it is: that is text-tab
territory, like the key editor's (J12). Every function works on a ``layout_editor.EditorDoc``.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

import camera as CAM
import key_types as K

DEFAULT_DURATION = 15
SOUND_OFF = "none"
# what the page offers as the window size (the share of the deck's screen); another value
# from the text tab shows as itself
WINDOW_SIZES = (1.0, 0.9, 0.75, 0.6)
# the settings the page itself sets; anything else in a [camera.*] table is "set by hand"
PAGE_KEYS = ("entity", "trigger", "duration", "sound", "window", "label")


class SetupError(ValueError):
    """A camera setup the layout can't take (the message says why, in plain words)."""


def _cams(doc: Any) -> dict[str, dict[str, Any]]:
    c = doc.raw.get("camera")
    return c if isinstance(c, dict) else {}


def _camera_keys(doc: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(bid, b) for bid, b in doc.group("buttons").items()
            if isinstance(b, dict) and b.get("type") == "camera"]


def _triggers(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v] if v else []
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _num(v: Any, default: float) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def cameras(doc: Any) -> list[dict[str, Any]]:
    """The layout's cameras as the page shows them, the ``[camera.*]`` tables first.

    ``{id, kind: "popup"|"key", entity, trigger [ids], duration, sound (bool), window,
    label, keys [key ids], key_cells [[row, col]], custom [other keys set by hand]}``."""
    out = []
    keys = _camera_keys(doc)
    for cid, t in _cams(doc).items():
        if not isinstance(t, dict):
            continue
        mine = [(bid, b) for bid, b in keys if b.get("camera") == cid]
        out.append({
            "id": cid, "kind": "popup", "entity": str(t.get("entity") or ""),
            "trigger": _triggers(t.get("trigger")),
            "duration": _num(t.get("duration"), DEFAULT_DURATION),
            "sound": t.get("sound", "") != SOUND_OFF,
            "window": _num(t.get("window"), CAM.WINDOW_DEFAULT),
            "label": t.get("label", "") if isinstance(t.get("label", ""), str) else "",
            "keys": [bid for bid, _ in mine],
            "key_cells": [[b["row"], b["col"]] for _, b in mine if "row" in b and "col" in b],
            "custom": sorted(k for k in t if k not in PAGE_KEYS),
        })
    for bid, b in keys:
        if b.get("camera") or not isinstance(b.get("entity"), str):
            continue
        out.append({
            "id": bid, "kind": "key", "entity": b["entity"], "trigger": [],
            "duration": _num(b.get("duration"), DEFAULT_DURATION), "sound": False,
            "window": _num(b.get("window"), CAM.WINDOW_DEFAULT), "label": "",
            "keys": [bid],
            "key_cells": [[b["row"], b["col"]]] if "row" in b and "col" in b else [],
            "custom": sorted(k for k in ("crop",) if k in b),
        })
    return out


def find(doc: Any, cid: str) -> dict[str, Any] | None:
    return next((c for c in cameras(doc) if c["id"] == cid), None)


def _free_cell(doc: Any) -> tuple[int, int]:
    """The first free cell, row by row (a new camera key goes there)."""
    for r in range(doc.rows):
        for c in range(doc.cols):
            if doc.at(r, c) is None:
                return r, c
    raise SetupError("no_free_cell")


def _new_camera_id(doc: Any, entity: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", entity.split(".", 1)[1]).strip("_") or "camera"
    taken = set(_cams(doc))
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def _new_key(doc: Any, entity: str, row: Mapping[str, Any] | None, cell: tuple[int, int] | None,
             label: str | None) -> tuple[str, dict[str, Any]]:
    """A camera key in NavDeck's standard look (key_types), on ``cell`` or the first free one."""
    r, c = cell if cell is not None else _free_cell(doc)
    if doc.at(r, c) is not None:
        raise SetupError("cell_taken")
    row = row or {"entity_id": entity, "name": entity.split(".", 1)[1].replace("_", " ")
                  .capitalize(), "domain": "camera", "attributes": {}}
    _, tbl = K.make_key("camera", row, label or None)
    base = re.sub(r"[^a-z0-9_]+", "_", entity.split(".", 1)[1].lower()).strip("_") or "camera"
    return doc.unique_id(base), {"row": r, "col": c, **tbl}


def apply(doc: Any, setup: Mapping[str, Any], *, entity_row: Mapping[str, Any] | None = None
          ) -> str:
    """Write one camera from the page. ``setup``: ``id`` (the camera being changed, absent
    for a new one), ``entity``, ``trigger`` (a list; empty = no pop-up, key only), ``duration``,
    ``sound`` (bool), ``window``, ``key`` (bool: a key on the deck opens it; always true
    without a trigger), ``cell`` ([row, col] for a new key; default the first free cell).
    Returns the camera's id on the page (a ``[camera.<id>]`` table's id, or the key's)."""
    entity = setup.get("entity")
    if not isinstance(entity, str) or not entity.startswith("camera.") \
            or not CAM._ENTITY_RE.match(entity):
        raise SetupError("entity")
    triggers = _triggers(setup.get("trigger"))
    for t in triggers:
        if not CAM._ENTITY_RE.match(t):
            raise SetupError("trigger")
    duration = _num(setup.get("duration"), DEFAULT_DURATION)
    window = _num(setup.get("window"), CAM.WINDOW_DEFAULT)
    if not 3 <= duration <= 300:
        raise SetupError("duration")
    if not 0.5 <= window <= 1.0:
        raise SetupError("window")
    duration_v: int | float = int(duration) if duration == int(duration) else duration
    want_key = bool(setup.get("key", True)) or not triggers
    cell = setup.get("cell")
    cell_t = (int(cell[0]), int(cell[1])) if isinstance(cell, list) and len(cell) == 2 else None
    label = setup.get("label") if isinstance(setup.get("label"), str) else None

    old = find(doc, str(setup["id"])) if setup.get("id") else None
    if setup.get("id") and old is None:
        raise SetupError("gone")
    old_keys = [(bid, doc.group("buttons")[bid]) for bid in (old["keys"] if old else [])]

    if triggers:  # a pop-up: a [camera.<id>] table, its keys point at it
        cid = old["id"] if old and old["kind"] == "popup" else _new_camera_id(doc, entity)
        tbl = dict(_cams(doc).get(cid, {})) if old and old["kind"] == "popup" else {}
        tbl["entity"] = entity
        tbl["trigger"] = triggers[0] if len(triggers) == 1 else triggers
        tbl["duration"] = duration_v
        tbl["window"] = window
        if setup.get("sound", True):
            if tbl.get("sound") == SOUND_OFF:
                del tbl["sound"]  # the deck's notification chime (a chosen sound stays)
        else:
            tbl["sound"] = SOUND_OFF
        if label:
            tbl["label"] = label
        doc.raw.setdefault("camera", {})[cid] = tbl
        if want_key:
            if old_keys:
                for bid, b in old_keys:  # a key-only camera's key now opens the table
                    for k in ("entity", "window", "duration"):
                        b.pop(k, None)
                    b["camera"] = cid
            else:
                kid, kt = _new_key(doc, entity, entity_row, cell_t, None)
                kt.pop("entity", None)
                kt["camera"] = cid
                doc.set_item("buttons", kid, kt)
        else:
            for bid, _ in old_keys:
                doc.delete(bid)
        doc._touch()
        return cid

    # key only: no [camera.*] table; the key carries the entity and its window
    if old and old["kind"] == "popup":
        del doc.raw["camera"][old["id"]]
        if not doc.raw["camera"]:
            del doc.raw["camera"]
    if old_keys:
        first, *rest = old_keys
        for bid, _ in rest:
            doc.delete(bid)
        kid, kt = first
    else:
        kid, kt = _new_key(doc, entity, entity_row, cell_t, label)
        doc.set_item("buttons", kid, kt)
        kt = doc.group("buttons")[kid]
    kt.pop("camera", None)
    kt["type"] = "camera"
    kt["entity"] = entity
    kt["window"] = window
    if duration_v != DEFAULT_DURATION:
        kt["duration"] = duration_v
    else:
        kt.pop("duration", None)
    doc._touch()
    return kid


def remove(doc: Any, cid: str) -> None:
    """Remove a camera from the layout: its ``[camera.*]`` table and the keys that open it."""
    old = find(doc, cid)
    if old is None:
        return
    for bid in old["keys"]:
        doc.delete(bid)
    if old["kind"] == "popup":
        del doc.raw["camera"][cid]
        if not doc.raw["camera"]:
            del doc.raw["camera"]
    doc._touch()


# --------------------------------------------------------------------------------------------
# what Home Assistant has: cameras, and the sensors that could make one pop up
# --------------------------------------------------------------------------------------------

# words in a sensor's id or name that say "someone/something is there", best first
_TRIGGER_WORDS = ("person", "people", "visitor", "doorbell", "ding", "motion", "vehicle",
                  "animal", "pet", "occupancy", "presence")
_TRIGGER_CLASSES = ("motion", "occupancy", "presence", "moving")


def _rank_word(r: Mapping[str, Any]) -> int | None:
    text = (str(r["entity_id"]) + " " + str(r.get("name") or "")).lower()
    for i, w in enumerate(_TRIGGER_WORDS):
        if re.search(rf"(^|[^a-z]){w}", text):
            return i
    dc = (r.get("attributes") or {}).get("device_class")
    if dc in _TRIGGER_CLASSES:
        return _TRIGGER_WORDS.index("motion")
    return None


def is_trigger(r: Mapping[str, Any]) -> bool:
    """A binary_sensor that says someone or something is there (motion, person, occupancy)."""
    return r.get("domain") == "binary_sensor" and _rank_word(r) is not None


def ha_cameras(ha: Any) -> dict[str, Any]:
    """For the page's lists: HA's cameras, and per camera the trigger sensors in the order the
    page suggests them (same device first, then same area, then the rest; person before
    motion). ``ha`` is a ``layout_ai.HAData``."""
    rows = ha.entity_rows(extra=True)
    dev_of = {e.get("entity_id"): e.get("device_id") for e in ha.entities}
    sensors = [r for r in rows if is_trigger(r)]
    cams = [r for r in rows if r["domain"] == "camera" and not r.get("extra")] or \
        [r for r in rows if r["domain"] == "camera"]
    out_cams = []
    for c in sorted(cams, key=lambda r: (r["area"] == "", r["area"].lower(), r["name"].lower())):
        dev = dev_of.get(c["entity_id"])

        def rank(s: Mapping[str, Any], dev: Any = dev, area: Any = c["area_id"]) -> tuple:
            near = 0 if dev and dev_of.get(s["entity_id"]) == dev else \
                1 if area and s["area_id"] == area else 2
            return (near, _rank_word(s), s["name"].lower())
        ordered = sorted(sensors, key=rank)
        out_cams.append({"entity_id": c["entity_id"], "name": c["name"], "area": c["area"],
                         "suggested": [s["entity_id"] for s in ordered if rank(s)[0] < 2],
                         "triggers": [s["entity_id"] for s in ordered]})
    return {"cameras": out_cams,
            "sensors": [{"entity_id": s["entity_id"], "name": s["name"], "area": s["area"]}
                        for s in sorted(sensors, key=lambda r: r["name"].lower())]}


def test_spec(setup: Mapping[str, Any]) -> dict[str, Any]:
    """The bridge's ``camera_test`` request for the page's Test: a camera table as the page
    has it now (saved or not), shown as a pop-up would show it (with its sound)."""
    entity = setup.get("entity")
    if not isinstance(entity, str) or not entity.startswith("camera.") \
            or not CAM._ENTITY_RE.match(entity):
        raise SetupError("entity")
    tbl: dict[str, Any] = {"entity": entity, "trigger": "binary_sensor.test",
                           "duration": _num(setup.get("duration"), DEFAULT_DURATION),
                           "window": _num(setup.get("window"), CAM.WINDOW_DEFAULT)}
    if not setup.get("sound", True):
        tbl["sound"] = SOUND_OFF
    if isinstance(setup.get("label"), str) and setup["label"]:
        tbl["label"] = setup["label"]
    try:
        CAM.parse_camera("test", tbl)
    except CAM.CameraConfigError as e:
        raise SetupError(str(e)) from None
    del tbl["trigger"]
    return tbl

