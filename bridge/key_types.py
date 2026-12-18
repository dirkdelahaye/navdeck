"""What a Home Assistant entity becomes on a deck: the one place that knows (J11, J12).

The simple layout editor (J12) and the starter layout (J11, ``layout_ai.starter``) both ask
here. An entity gets a short list of **key types**, the best one first:

==============  ===============================================================
type            for
==============  ===============================================================
``dimmer``      a light with brightness: tap on/off, hold for brightness/colour
``toggle``      a light without brightness, a switch, fan or input_boolean
``thermostat``  a climate entity (needs a grid of at least 2 x 4)
``camera``      a camera: a tap shows it on the deck
``value``       a view-only tile: a sensor, a binary sensor, or any entity's state
``weather``     a weather entity: icon, temperature, today's high/low
``run``         a scene, script or button: a tap runs it
``cover``       a cover: tap opens/closes
``media``       a media player that can pause: tap plays/pauses
==============  ===============================================================

:func:`make_key` builds the key's table in NavDeck's standard look for that type and domain
(icon, colours); the editor offers no colour or icon fields: those are hand edits in the text.
:func:`classify` reads a key back (which entity, which type), so the editor can show it.

Pure and standard-library only. An entity comes in as a row of ``layout_ai.HAData.entity_rows``:
``{entity_id, name, domain, area, attributes, state, extra}``.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

TYPES = ("dimmer", "toggle", "thermostat", "camera", "value", "weather", "run", "cover",
         "media")

# Domains that make sense as a key; the rest (update, automation, zone, device_tracker, number,
# select, ...) only show under "Show all", where they can still be a value tile.
DECK_DOMAINS = frozenset({
    "light", "switch", "fan", "input_boolean", "climate", "camera", "sensor", "binary_sensor",
    "weather", "scene", "script", "button", "input_button", "cover", "media_player"})

WARM_BG, WARM_ICON = "#3a2c10", "#ffc94a"  # an "on" light (docs/layouts.md example)
ON_BG, ON_ICON = "#16301f", "#9ece6a"      # an "on" switch, an open cover, a playing player

# A sensor's kind (J11's names): (icon, icon colour, decimals)
SENSOR_LOOK: dict[str, tuple[str, str, int]] = {
    "temperature": ("thermometer", "#ff9e64", 1),
    "humidity": ("humidity_percentage", "#7dcfff", 0),
    "power": ("bolt", "#f5d061", 0),
}
# Icons per domain, for a key and for the entity list in the editor.
DOMAIN_ICON = {
    "light": "lightbulb", "switch": "power", "fan": "mode_fan", "input_boolean": "power",
    "climate": "device_thermostat", "camera": "videocam", "weather": "partly_cloudy_day",
    "scene": "light_mode", "script": "bolt", "button": "power_settings_new",
    "input_button": "power_settings_new", "cover": "light_mode", "media_player": "volume_up",
    "binary_sensor": "electrical_services", "sensor": "electrical_services",
}
_RUN_COLOR = {"scene": "#bb9af7", "script": "#7aa2f7", "button": "#7aa2f7",
              "input_button": "#7aa2f7"}
_OPENINGS = {"door", "window", "opening", "garage_door"}
_PRESENCE = {"motion", "occupancy", "presence", "moving", "sound", "vibration"}
_PLAY_PAUSE = 1 | 16384  # media_player features PAUSE | PLAY


# --------------------------------------------------------------------------------------------
# which entities, which types
# --------------------------------------------------------------------------------------------

def sensor_kind(row: Mapping[str, Any]) -> str | None:
    """temperature / humidity / power for a sensor that is one (J11's tiles), else None."""
    if row.get("domain") != "sensor":
        return None
    a = row.get("attributes") or {}
    dc, unit = a.get("device_class"), str(a.get("unit_of_measurement") or "")
    if dc == "temperature" or unit in ("°C", "°F"):
        return "temperature"
    if dc == "humidity":
        return "humidity"
    if dc == "power" or unit in ("W", "kW"):
        return "power"
    return None


def deck_worthy(row: Mapping[str, Any]) -> bool:
    """Whether the editor lists an entity without "Show all": a domain a deck can use, and
    not a config, diagnostic or hidden one (``extra``)."""
    return row.get("domain") in DECK_DOMAINS and not row.get("extra")


def dimmable(row: Mapping[str, Any]) -> bool:
    """A light with brightness. HA lists its colour modes; only ``onoff`` means none. A light
    whose modes aren't known (HA unreachable, an old state) counts as dimmable."""
    modes = (row.get("attributes") or {}).get("supported_color_modes")
    if isinstance(modes, list) and modes:
        return any(m != "onoff" for m in modes)
    return True


def can_play_pause(row: Mapping[str, Any]) -> bool:
    feats = (row.get("attributes") or {}).get("supported_features")
    return isinstance(feats, int) and bool(feats & _PLAY_PAUSE)


def fits(typ: str, rows: int, cols: int) -> bool:
    """Whether this grid can hold that type (layouts.parse_layout's rules): a thermostat's
    pop-over needs 2 x 4, a dimmer's fader two rows."""
    if typ == "thermostat":
        return rows >= 2 and cols >= 4
    if typ == "dimmer":
        return rows >= 2
    return True


def options(row: Mapping[str, Any], rows: int = 3, cols: int = 5) -> list[str]:
    """The key types that make sense for an entity on this grid, the suggestion first.
    Never empty: anything with a state can at least show it."""
    d = row.get("domain")
    if d == "light":
        out = ["dimmer", "toggle"] if dimmable(row) else ["toggle"]
    elif d in ("switch", "fan", "input_boolean"):
        out = ["toggle"]
    elif d == "climate":
        out = ["thermostat"]
    elif d == "camera":
        out = ["camera"]
    elif d == "weather":
        out = ["weather"]
    elif d in ("scene", "script", "button", "input_button"):
        out = ["run"]
    elif d == "cover":
        out = ["cover"]
    elif d == "media_player":
        out = ["media"] if can_play_pause(row) else []
    else:
        out = []
    # Its state as a tile: not for things whose state means nothing on a key (a scene's
    # state is when it last ran, a camera's "idle").
    if d not in ("camera", "scene", "script", "button", "input_button"):
        out.append("value")
    return [t for t in out if fits(t, rows, cols)] or ["value"]


def suggest(row: Mapping[str, Any], rows: int = 3, cols: int = 5) -> str:
    return options(row, rows, cols)[0]


def group_of(typ: str) -> str:
    """The layout table a type lives in."""
    return "tiles" if typ in ("value", "weather") else "buttons"


# --------------------------------------------------------------------------------------------
# labels
# --------------------------------------------------------------------------------------------

MAX_LABEL = 12
# Words that say what a thing is, dropped from labels: the icon already says it.
_FILLER = {"light": {"light", "lights", "licht"}, "switch": {"switch", "schakelaar"},
           "temperature": {"temperature", "temperatuur", "temp"},
           "humidity": {"humidity", "vochtigheid"}, "power": {"power", "vermogen"},
           "climate": {"climate", "thermostat", "thermostaat"}, "camera": {"camera"},
           "scene": {"scene", "scène"}, "script": {"script"}, "cover": {"cover"},
           "media_player": {"speaker", "player"}}
_KIND_LABEL = {"temperature": "Temp", "humidity": "Humidity", "power": "Power",
               "weather": "Weather", "climate": "Climate", "light": "Light", "cover": "Blinds",
               "switch": "Switch", "scene": "Scene", "script": "Script", "camera": "Camera",
               "fan": "Fan", "media_player": "Music", "binary_sensor": "Sensor",
               "sensor": "Sensor"}


def label_kind(row: Mapping[str, Any]) -> str:
    """The word list :func:`terse_label` drops for an entity (J11's kinds)."""
    return sensor_kind(row) or str(row.get("domain") or "")


def terse_label(name: str, area: str, kind: str) -> str:
    """A Stream Deck label: the area and words like "light" dropped (the icon and the deck
    say those), at most ~12 characters, cut at a word."""
    if kind == "weather":  # its name is the home's or a place's: the icon says weather
        return _KIND_LABEL[kind]
    words = [w for w in re.split(r"[\s_]+", name) if w]
    area_words = {w.lower() for w in re.split(r"[\s_]+", area) if w}
    filler = _FILLER.get(kind, set())
    kept = [w for w in words if w.lower() not in area_words and w.lower() not in filler]
    label = " ".join(kept).strip(" -·:")
    if not label:
        label = _KIND_LABEL.get(kind) or (words[0] if words else "Key")
    label = label[0].upper() + label[1:]
    if len(label) > MAX_LABEL:
        cut = label[:MAX_LABEL + 1].rsplit(" ", 1)[0]
        label = cut if 3 <= len(cut) <= MAX_LABEL else label[:MAX_LABEL].rstrip()
    return label


def label_for(row: Mapping[str, Any]) -> str:
    return terse_label(str(row.get("name") or row.get("entity_id") or ""),
                       str(row.get("area") or ""), label_kind(row))


# --------------------------------------------------------------------------------------------
# the key itself
# --------------------------------------------------------------------------------------------

def _light_icon(row: Mapping[str, Any]) -> str:
    """A lamp looks like one."""
    low, eid = str(row.get("name") or "").lower(), str(row.get("entity_id") or "")
    return ("floor_lamp" if "floor" in low or "lamp" in low or "lamp" in eid
            else "desk" if "desk" in low else "lightbulb")


def icon_for(row: Mapping[str, Any]) -> str:
    """The icon an entity's key gets (and the editor's list shows)."""
    d = row.get("domain")
    if d == "light":
        return _light_icon(row)
    k = sensor_kind(row)
    if k:
        return SENSOR_LOOK[k][0]
    return DOMAIN_ICON.get(str(d), "electrical_services")


def _on_state_labels(row: Mapping[str, Any]) -> dict[str, Any]:
    """How a tile says an on/off state, in both languages."""
    dc = (row.get("attributes") or {}).get("device_class")
    if row.get("domain") == "binary_sensor" and dc in _OPENINGS:
        return {"on": {"en": "Open", "nl": "Open"}, "off": {"en": "Closed", "nl": "Dicht"}}
    if row.get("domain") == "binary_sensor" and dc in _PRESENCE:
        return {"on": {"en": "Yes", "nl": "Ja"}, "off": {"en": "No", "nl": "Nee"}}
    if row.get("domain") == "cover":
        return {"open": {"en": "Open", "nl": "Open"}, "closed": {"en": "Closed", "nl": "Dicht"}}
    return {"on": {"en": "On", "nl": "Aan"}, "off": {"en": "Off", "nl": "Uit"}}


def make_key(typ: str, row: Mapping[str, Any], label: str | None = None) -> tuple[str, dict[str, Any]]:
    """(group, table) for an entity as a key of ``typ``, in NavDeck's standard look. No
    ``row``/``col``: the caller places it."""
    if typ not in TYPES:
        raise ValueError(f"unknown key type {typ!r}")
    eid = str(row["entity_id"])
    d = eid.split(".", 1)[0]
    label = label if label is not None else label_for(row)
    t: dict[str, Any] = {"label": label, "icon": icon_for(row)}
    if typ == "dimmer":
        t.update(active_color=WARM_BG, active_icon_color=WARM_ICON, type="dimmer",
                 target={"entity_id": eid})
    elif typ == "toggle":
        service = f"{d}.toggle" if d in ("light", "switch", "fan", "input_boolean") \
            else "homeassistant.toggle"
        bg, fg = (WARM_BG, WARM_ICON) if d == "light" else (ON_BG, ON_ICON)
        t.update(active_color=bg, active_icon_color=fg, type="service", service=service,
                 target={"entity_id": eid}, state_entity=eid, active_when={"state": "on"})
    elif typ == "thermostat":
        t.update(type="thermostat", target={"entity_id": eid})
    elif typ == "camera":
        t.update(icon_color="#9ece6a", type="camera", entity=eid)
    elif typ == "weather":
        t.update(icon="partly_cloudy_day", icon_color="#f5d061", type="weather", entity=eid)
    elif typ == "run":
        service = {"scene": "scene.turn_on", "script": "script.turn_on",
                   "button": "button.press", "input_button": "input_button.press"}.get(
            d, "homeassistant.turn_on")
        if d in _RUN_COLOR:
            t["icon_color"] = _RUN_COLOR[d]
        t.update(type="service", service=service, target={"entity_id": eid})
    elif typ == "cover":
        t.update(active_color=ON_BG, active_icon_color=ON_ICON, type="service",
                 service="cover.toggle", target={"entity_id": eid}, state_entity=eid,
                 active_when={"state": "open"})
    elif typ == "media":
        t.update(active_color=ON_BG, active_icon_color=ON_ICON, type="service",
                 service="media_player.media_play_pause", target={"entity_id": eid},
                 state_entity=eid, active_when={"state": "playing"})
    elif typ == "value":
        kind = sensor_kind(row)
        a = row.get("attributes") or {}
        unit = str(a.get("unit_of_measurement") or "")
        if kind:
            icon, color, decimals = SENSOR_LOOK[kind]
            t.update(icon=icon, icon_color=color, decimals=decimals)
        t["entity"] = eid
        if unit:
            t["suffix"] = unit if unit in ("%", "°C", "°F") else " " + unit
        if d in ("binary_sensor", "light", "switch", "fan", "input_boolean", "cover"):
            # the words, not "on"/"off": state_labels only fill {label} in the format
            t["state_labels"] = _on_state_labels(row)
            t["format"] = "{label}"
        if not kind and d in ("sensor", "binary_sensor"):
            del t["icon"]  # no icon says "a door" or "a meter": the label and value do
    return group_of(typ), t


# --------------------------------------------------------------------------------------------
# reading a key back
# --------------------------------------------------------------------------------------------

def entity_of(group: str, tbl: Mapping[str, Any]) -> str | None:
    """The entity a key is about: ``entity``, ``target.entity_id`` (one), ``state_entity``."""
    for v in (tbl.get("entity"),
              (tbl.get("target") or {}).get("entity_id") if isinstance(tbl.get("target"), dict)
              else None,
              tbl.get("state_entity")):
        if isinstance(v, list) and len(v) == 1:
            v = v[0]
        if isinstance(v, str) and re.match(r"^[a-z_]+\.[a-z0-9_]+$", v):
            return v
    return None


def classify(group: str, tbl: Mapping[str, Any]) -> str | None:
    """Which key type a key is, or None: made by hand in the text (a picker, a step key, a
    webhook, a service with data, ...)."""
    if not isinstance(tbl, Mapping):
        return None
    typ = tbl.get("type")
    if group == "tiles":
        return "weather" if typ == "weather" else "value" if tbl.get("entity") else None
    if group != "buttons":
        return None
    if typ == "dimmer":
        return "dimmer"
    if typ == "thermostat":
        return "thermostat"
    if typ == "camera":
        return "camera"
    if typ not in (None, "service") or tbl.get("data"):
        return None
    svc = str(tbl.get("service") or "")
    if svc.endswith(".toggle") and not svc.startswith("cover."):
        return "toggle"
    if svc == "cover.toggle":
        return "cover"
    if svc == "media_player.media_play_pause":
        return "media"
    if svc in ("scene.turn_on", "script.turn_on", "button.press", "input_button.press") \
            or svc.startswith("script."):
        return "run"
    return None


# --------------------------------------------------------------------------------------------
# another entity for a key
# --------------------------------------------------------------------------------------------

def _entity_re(eid: str) -> re.Pattern[str]:
    # the id on its own, also inside a template: not climate.bureau_2 for climate.bureau
    return re.compile(r"(?<![A-Za-z0-9_.])" + re.escape(eid) + r"(?![A-Za-z0-9_])")


def replace_entity(value: Any, old: str, new: str) -> Any:
    """``value`` with every mention of entity ``old`` made ``new``: plain values, lists,
    tables (their values, not their keys), templates."""
    pat = _entity_re(old)

    def walk(v: Any) -> Any:
        if isinstance(v, str):
            return pat.sub(new, v)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v
    return walk(value)


def fits_key(typ: str | None, domain: str | None, row: Mapping[str, Any],
             rows: int = 3, cols: int = 5) -> bool:
    """Whether an entity fits a key that is ``typ`` (or, made by hand, about ``domain``):
    the entity list offers these first when a key gets another entity."""
    if typ is not None:
        return typ in options(row, rows, cols)
    return domain is not None and row.get("domain") == domain


def rebind(group: str, tbl: Mapping[str, Any], old: Mapping[str, Any], new: Mapping[str, Any],
           rows: int = 3, cols: int = 5) -> tuple[str, dict[str, Any], str | None]:
    """The key ``tbl`` about entity ``new`` instead of ``old``: (group, table, type).

    Same cell. A key type that still fits stays; then whatever still is NavDeck's standard
    look for ``old`` (label, icon, ...) becomes the standard look for ``new``, everything
    changed or added by hand (a label typed, colours, hold, confirm, data, notes) stays, with
    ``old`` made ``new`` wherever it's mentioned. A type that doesn't fit is the suggestion
    for ``new``, as for a new key, keeping only a typed label and the notes. A key made by
    hand (no type) stays as it is, about ``new``."""
    o, n = str(old["entity_id"]), str(new["entity_id"])
    typ = classify(group, tbl)
    out: dict[str, Any] = {k: tbl[k] for k in ("row", "col") if k in tbl}
    if typ is None:
        for k, v in tbl.items():
            if k in ("row", "col"):
                continue
            if k == "label":
                out[k] = label_for(new) if v == label_for(old) else v
            else:
                out[k] = v if k == "notes" else replace_entity(v, o, n)
        return group, out, None
    _, std_old = make_key(typ, old)
    if typ in options(new, rows, cols):
        new_group, std_new = make_key(typ, new)
        for k, v in tbl.items():
            if k in ("row", "col"):
                continue
            if k in std_old and v == std_old[k]:
                if k in std_new:  # still the standard look: the new entity's
                    out[k] = std_new[k]
            else:
                out[k] = v if k in ("label", "notes") else replace_entity(v, o, n)
        for k, v in std_new.items():  # parts of the look the old entity didn't have
            if k not in std_old and k not in out:
                out[k] = v
        return new_group, out, typ
    nt = suggest(new, rows, cols)
    new_group, std_new = make_key(nt, new)
    out.update(std_new)
    if "label" in tbl and tbl["label"] != std_old.get("label"):
        out["label"] = tbl["label"]
    if "notes" in tbl:
        out["notes"] = tbl["notes"]
    return new_group, out, nt
