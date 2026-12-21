#!/usr/bin/env python3
"""NavDeck: Android decks -> Home Assistant bridge.

Reads newline-delimited JSON button events from a deck (the Android app, apps/android)
(``{"button": "<id>", "event": "press"|"release", "ts": <unix_ms>}``) over a
TCP connection (normally an ``adb forward`` of device-local 127.0.0.1:7070),
maps each event to an action from the deck's layout and calls Home Assistant's
REST API.

Host settings and the decks live in ``bridge.toml``; what a deck shows and does lives in a
layout (``deck/layouts/<name>.toml``), deployed with ``bridge.py deploy <layout> --device
<deck>`` (docs/layouts.md). A single-file ``actions.toml`` (the pre-layout format) still works.

Python 3.11+, standard library only.

The HA long-lived access token is read from the ``HA_TOKEN`` environment
variable or from a token file outside the project folder. It is never logged.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import queue
import random
import re
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import backlight as BL  # noqa: E402  (bridge/backlight.py)
import dimmer as DM  # noqa: E402  (bridge/dimmer.py)
import climate as CL  # noqa: E402  (bridge/climate.py)
import camera as CAM  # noqa: E402  (bridge/camera.py: the camera overlay)
import pcaction as PC  # noqa: E402  (bridge/pcaction.py: type = "pc", keys for this PC)
import layouts as L  # noqa: E402  (bridge/layouts.py)
import i18n  # noqa: E402  (bridge/i18n.py)
from wsclient import HAAuthInvalid, WebSocket, WSError, ha_authenticate, ws_url  # noqa: E402

import userconfig  # noqa: E402  (bridge/userconfig.py: %APPDATA%\NavDeck, docs/install.md)
import dpapi  # noqa: E402  (bridge/dpapi.py: the HA token encrypted for the Windows user)

DEFAULT_CONFIG = HERE / "bridge.toml"  # a checkout's own config (dev runs, before migrating)
LEGACY_CONFIG = HERE / "actions.toml"
VALID_EVENTS = ("press", "release", "hold")  # hold: a long press, docs/protocol.md
# The deck's hello lists every sound it has (~180 on the GO 5000, ~5 KB), so allow far more
# than a button event needs.
MAX_LINE_BYTES = 64 * 1024

log = logging.getLogger("bridge")


# --------------------------------------------------------------------------
# Structured logging
# --------------------------------------------------------------------------

def logev(level: int, msg: str, /, **fields: Any) -> None:
    """Log ``msg`` with structured key/value ``fields``."""
    log.log(level, msg, extra={"fields": fields})


class RedactFilter(logging.Filter):
    """Last line of defence: scrub known secrets from every log record."""

    def __init__(self) -> None:
        super().__init__()
        self.secrets: set[str] = set()

    def add(self, secret: str | None) -> None:
        if secret and len(secret) >= 8:
            self.secrets.add(secret)

    def _scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            for s in self.secrets:
                value = value.replace(s, "***")
            return value
        if isinstance(value, dict):
            return {k: self._scrub(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return type(value)(self._scrub(v) for v in value)
        return value

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secrets:
            record.msg = self._scrub(record.getMessage())
            record.args = None
            if hasattr(record, "fields"):
                record.fields = self._scrub(record.fields)
        return True


REDACT = RedactFilter()


def _fmt_value(v: Any) -> str:
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False) if (not v or any(c in v for c in ' ="\n')) else v
    return json.dumps(v, separators=(",", ":"), default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created))
        ts += f".{int(record.msecs):03d}"
        parts = [ts, f"{record.levelname:<7}", record.getMessage()]
        for k, v in getattr(record, "fields", {}).items():
            parts.append(f"{k}={_fmt_value(v)}")
        line = " ".join(parts)
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": round(record.created, 3),
            "level": record.levelname.lower(),
            "msg": record.getMessage(),
        }
        for k, v in getattr(record, "fields", {}).items():
            out[k if k not in out else f"field_{k}"] = v  # never clobber ts/level/msg
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def utf8_stderr() -> None:
    """Make redirected stderr UTF-8 on Windows (default is the ANSI code page)."""
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    except (AttributeError, ValueError):
        pass


def setup_logging(level: str = "INFO", fmt: str = "text") -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handler.addFilter(REDACT)
    log.handlers[:] = [handler]
    log.setLevel(level.upper())
    log.propagate = False


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------

class ParseError(ValueError):
    pass


@dataclass(frozen=True)
class Event:
    button: str
    event: str  # "press" | "release" | "hold"
    ts: int | None = None  # device unix ms (device clock may be wrong)
    confirmed: bool = False  # the deck asked "sure?" and the user said yes


def parse_event(line: bytes | str) -> Event | None:
    """Parse one NDJSON line.

    Returns ``None`` for blank lines and for well-formed JSON objects that are
    not button events (e.g. a future hello/heartbeat message). Raises
    ``ParseError`` for malformed input.
    """
    if isinstance(line, bytes):
        try:
            line = line.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ParseError(f"not utf-8: {e}") from None
    line = line.strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as e:
        raise ParseError(f"invalid json: {e.msg}") from None
    if not isinstance(obj, dict):
        raise ParseError("not a json object")
    if "button" not in obj:
        return None  # not a button event; caller may log at debug level
    button = obj["button"]
    if not isinstance(button, (str, int)) or isinstance(button, bool) or str(button) == "":
        raise ParseError("button must be a non-empty string")
    ev = obj.get("event", "press")
    if ev not in VALID_EVENTS:
        raise ParseError(f"unknown event {ev!r}")
    ts = obj.get("ts")
    if ts is not None and (isinstance(ts, bool) or not isinstance(ts, (int, float))):
        raise ParseError("ts must be a number")
    return Event(str(button), ev, int(ts) if ts is not None else None,
                 obj.get("confirmed") is True)


DECK_MESSAGES = ("hello", "layout_ack")


def parse_dimmer_line(line: bytes | str) -> dict[str, Any] | None:
    """A deck ``dimmer`` line (docs/protocol.md "Dimmers"), or ``None`` for anything else."""
    if not (line.startswith(b'{"type":"dimmer"') if isinstance(line, bytes)
            else '"dimmer"' in line):
        return None
    try:
        obj = json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
    except (UnicodeDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) and obj.get("type") == "dimmer" else None


def parse_climate_line(line: bytes | str) -> dict[str, Any] | None:
    """A deck ``climate`` line (docs/protocol.md "Thermostats"), or ``None`` for anything else."""
    if not (line.startswith(b'{"type":"climate"') if isinstance(line, bytes)
            else '"climate"' in line):
        return None
    try:
        obj = json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
    except (UnicodeDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) and obj.get("type") == "climate" else None


def parse_message(line: bytes | str) -> dict[str, Any] | None:
    """A typed deck->host message (``hello``, ``layout_ack``), or ``None`` for anything else."""
    try:
        obj = json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
    except (UnicodeDecodeError, ValueError):
        return None
    if isinstance(obj, dict) and obj.get("type") in DECK_MESSAGES:
        return obj
    return None


REPORT_TYPES = (*BL.REPORTS, "volume")


def parse_report(line: bytes | str) -> dict[str, Any] | None:
    """A deck ``power``/``screen``/``volume`` report (docs/protocol.md), or ``None`` for
    anything else."""
    if not (line.startswith((b'{"type":"power"', b'{"type":"screen"', b'{"type":"volume"'))
            if isinstance(line, bytes) else '"type"' in line):
        return None  # cheap pre-check: every audio frame passes through here
    try:
        obj = json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
    except (UnicodeDecodeError, ValueError):
        return None
    if isinstance(obj, dict) and obj.get("type") in REPORT_TYPES:
        return obj
    return None


def volume_level(v: Any) -> int | None:
    """A volume 0..100 (the deck's, docs/protocol.md), or ``None`` if ``v`` isn't a number."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return max(0, min(100, int(round(v))))


def parse_volume(obj: Mapping[str, Any], at: float | None = None) -> dict[str, Any] | None:
    """A deck ``volume`` report as ``{"level", "at"}``, or ``None`` without a usable level."""
    level = volume_level(obj.get("level"))
    if level is None:
        return None
    return {"level": level, "at": round(time.time() if at is None else at, 1)}


SOUND_KEYS = ("notify_sound", "click_sound")


def parse_hello(line: bytes | str) -> dict[str, Any] | None:
    """The deck's ``hello`` message (docs/protocol.md) as a dict, else ``None``.

    Only the parts the bridge uses are checked: ``caps.sounds`` must be a list of strings
    (anything else is dropped), ``settings`` a dict. Unknown fields are kept as-is.
    """
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("type") != "hello":
        return None
    caps = obj.get("caps")
    if not isinstance(caps, dict):
        caps = {}
    sounds = caps.get("sounds")
    caps["sounds"] = [x for x in sounds if isinstance(x, str)] if isinstance(sounds, list) else []
    obj["caps"] = caps
    if not isinstance(obj.get("settings"), dict):
        obj["settings"] = {}
    return obj


def hello_build(hello: Mapping[str, Any] | None) -> dict[str, str] | None:
    """The hello's ``build`` ({commit, time}: which APK the deck runs), ``None`` if it has none
    (an app older than the build stamp). A build without a commit counts as ``"unknown"``."""
    b = (hello or {}).get("build")
    if not isinstance(b, dict):
        return None
    commit = b.get("commit")
    time_ = b.get("time")
    out = {"commit": commit if isinstance(commit, str) and commit else "unknown",
           "time": time_ if isinstance(time_, str) else ""}
    version = b.get("version")  # since 2026-12-01 (J16): what the deck card shows
    if isinstance(version, str) and version:
        out["version"] = version[:32]
    return out


def language_from(raw: Any) -> str | None:
    """The tray app's ``language`` from its settings dict: ``"en"``/``"nl"``, or ``None`` when
    the key is absent or not a language we have (= no override, bridge.toml/decks.json decide)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("language"), str):
        return None
    lang = i18n.normalize(raw["language"], default="")
    return lang or None


def sound_settings_from(raw: Any) -> dict[str, str]:
    """``notify_sound``/``click_sound`` from a settings dict; missing or bad = "" (deck default)."""
    raw = raw if isinstance(raw, dict) else {}
    return {k: (raw[k].strip() if isinstance(raw.get(k), str) else "") for k in SOUND_KEYS}


def pc_keys_from(raw: Any) -> bool:
    """The Windows app's ``pc_keys`` switch from its settings dict; default on. Anything but
    ``false`` counts as on here: bridge.toml's own ``pc_keys`` is still checked as well."""
    v = raw.get("pc_keys") if isinstance(raw, dict) else None
    return v if isinstance(v, bool) else True


def haptics_from(raw: Any) -> bool:
    """The Windows app's ``haptics`` (the deck vibrates on a press) from its settings dict;
    default on: missing or not a bool = True (docs/protocol.md)."""
    v = raw.get("haptics") if isinstance(raw, dict) else None
    return v if isinstance(v, bool) else True


def message_line(msg: Mapping[str, Any]) -> str:
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n"


class LineReader:
    """Splits a byte stream into lines, dropping overlong ones."""

    def __init__(self, max_line: int = MAX_LINE_BYTES) -> None:
        self.buf = bytearray()
        self.max_line = max_line
        self.discarding = False

    def feed(self, data: bytes) -> list[bytes]:
        lines: list[bytes] = []
        self.buf.extend(data)
        while True:
            nl = self.buf.find(b"\n")
            if nl < 0:
                if len(self.buf) > self.max_line:
                    if not self.discarding:
                        logev(logging.WARNING, "line too long, discarding", limit=self.max_line)
                    self.discarding = True
                    self.buf.clear()
                break
            chunk = bytes(self.buf[:nl])
            del self.buf[: nl + 1]
            if self.discarding:
                self.discarding = False  # tail of an overlong line
                continue
            lines.append(chunk.rstrip(b"\r"))
        return lines


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Action:
    kind: str  # "service" | "webhook" | "voice" | "backlight" | "camera" | "pc"
    domain: str = ""
    service: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)
    webhook_id: str = ""
    include_event: bool = True  # webhook: add button/event/ts to the body
    target: Mapping[str, Any] = field(default_factory=dict)  # service: entity_id/area_id/...
    timeout: float = 0.0  # 0 = homeassistant.timeout
    level: int | None = None  # backlight: 0..100 (None = wake / toggle to 0)
    toggle: bool = False  # backlight: off <-> on
    pc: PC.PcAction | None = None  # type = "pc": what to do on this PC (pcaction.py)

    def describe(self) -> str:
        if self.kind == "pc" and self.pc is not None:
            return self.pc.describe()
        if self.kind == "voice":
            return "voice (push-to-talk)"
        if self.kind == "camera":
            return f"camera {self.data.get('camera') or self.data.get('entity')}"
        if self.kind == "backlight":
            what = "toggle" if self.toggle else ("wake" if self.level is None else "level")
            return f"backlight {what}" + ("" if self.level is None else f" {self.level}")
        if self.kind == "service":
            return f"service {self.domain}.{self.service}"
        return f"webhook {self.webhook_id[:4]}..." if len(self.webhook_id) > 4 else "webhook"


@dataclass(frozen=True)
class Feedback:
    """When a button is 'active' (lit), based on one entity's state."""
    entity: str
    state_in: tuple[str, ...] | None = None  # state must be one of these
    state_not_in: tuple[str, ...] = ()  # state must not be any of these
    attributes: Mapping[str, Any] = field(default_factory=dict)  # attr == value


@dataclass(frozen=True)
class ButtonMapping:
    actions: Mapping[str, Action]  # event -> Action
    cooldown: float = 0.0
    label: str = ""
    feedback: Feedback | None = None
    dimmer: DM.DimmerSpec | None = None  # type = "dimmer": the fly-out's light
    climate: CL.ClimateSpec | None = None  # type = "thermostat": the fly-out's climate entity
    # Events whose action the deck must confirm first ("press" for the tap, "hold"):
    # an event without "confirmed" is refused (an old deck app can't ask).
    confirm: frozenset[str] = frozenset()


@dataclass(frozen=True)
class TileSpec:
    """How to render one display tile from one entity."""
    entity: str
    attribute: str = ""  # use this attribute instead of the state
    decimals: int | None = None
    suffix: str = ""
    format: str = "{value}{suffix}"
    state_labels: Mapping[str, str] = field(default_factory=dict)
    state_formats: Mapping[str, str] = field(default_factory=dict)  # state -> format
    unavailable_text: str = "--"
    formatter: str = ""  # name in FORMATTERS (code hook); overrides format
    label: str = ""
    type: str = ""  # "" = a value tile; "weather" = a weather.* entity (render_weather)
    forecast: str = "today"  # weather: "today" = high/low under the temperature, "none"


@dataclass
class Config:
    # link
    host: str = "127.0.0.1"
    port: int = 7070
    adb_forward: bool = True
    adb_path: str = "adb"
    adb_serial: str = ""
    device_port: int = 7070
    connect_timeout: float = 5.0
    backoff_min: float = 0.5
    backoff_max: float = 30.0
    max_queue_age: float = 10.0
    status_file: str = "status.json"  # host-side health file for the tray app; "" = off
    # home assistant
    ha_url: str = ""
    ha_timeout: float = 5.0
    ha_verify_tls: bool = True
    token_file: str = ""
    # live state (host -> deck)
    poll_interval: float = 5.0
    # "auto": live updates over HA's websocket API (subscribe_entities), REST polling every
    # poll_interval while the websocket is down; "poll": REST polling only (the old way)
    state_source: str = "auto"
    auth_retry: float = 300.0  # s between retries while HA rejects the token (or there is none)
    resend_interval: float = 30.0  # full re-send so the deck's 60 s staleness timer never fires
    heartbeat_interval: float = 5.0  # re-send the status line; the deck drops a link silent 15 s
    # mapping
    default_cooldown: float = 0.0
    buttons: dict[str, ButtonMapping] = field(default_factory=dict)
    tiles: dict[str, TileSpec] = field(default_factory=dict)
    notify_entity: str = ""  # polled like a tile, but pushed as a one-shot "notify" on change
    # camera overlays ([camera.<id>] in the layout, camera.py): a live clip when a sensor fires
    cameras: dict[str, CAM.CameraSpec] = field(default_factory=dict)
    camera_host_port: int = 0  # the deck's camera port on the host without adb (tests); 0 = adb
    # voice (push-to-talk via HA Assist, see assist.py)
    voice_enabled: bool = True
    voice_pipeline: str = ""  # Assist pipeline id; "" = HA's preferred pipeline
    voice_timeout: float = 30.0
    voice_tts_format: str = "ogg"  # answer format the deck can decode ("" = pipeline mp3)
    voice_mic_gain: int = 48  # codec "TT Mic Gain" (0..64, the GO 5000's) set over adb; -1 = leave
    # device capabilities ([devices.<name>], docs/adding-a-device.md)
    dismiss_overlays: bool = False  # press back on the TomTom's nameless USB overlay (ForegroundGuard)
    # type = "pc" keys may act on this PC ([bridge] pc_keys; the app's setting can only turn
    # them off further, never on). A layout can't set this: [bridge] is host-only.
    pc_keys: bool = True
    path: Path | None = None
    # deck + layout (layout mode, see docs/layouts.md); empty for a legacy actions.toml
    device: str = ""
    layout_id: str = ""
    layout_rev: str = ""
    layout_spec: dict | None = None
    language: str = ""


STATE_SOURCES = ("auto", "poll")


def _num(tbl: Mapping[str, Any], key: str, default: float, *, where: str) -> float:
    v = tbl.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        raise ConfigError(f"{where}.{key} must be a non-negative number")
    return float(v)


def _parse_action(tbl: Mapping[str, Any], where: str) -> Action:
    kind = tbl.get("type")
    if kind == "service":
        svc = tbl.get("service")
        domain = tbl.get("domain")
        if not isinstance(svc, str) or not svc:
            raise ConfigError(f"{where}: service action needs 'service'")
        if domain is None:
            if "." not in svc:
                raise ConfigError(f"{where}: use service = \"domain.service\" or set 'domain'")
            domain, svc = svc.split(".", 1)
        if not isinstance(domain, str) or not domain or "/" in domain or "/" in svc:
            raise ConfigError(f"{where}: invalid domain/service")
        data = tbl.get("data", {})
        if not isinstance(data, dict):
            raise ConfigError(f"{where}.data must be a table")
        target = tbl.get("target", {})
        if not isinstance(target, dict):
            raise ConfigError(f"{where}.target must be a table")
        if set(data) & set(target):
            raise ConfigError(f"{where}: keys in both data and target: {sorted(set(data) & set(target))}")
        return Action("service", domain=domain, service=svc, data=data, target=target,
                      timeout=_num(tbl, "timeout", 0.0, where=where))
    if kind == "webhook":
        wid = tbl.get("webhook_id")
        if not isinstance(wid, str) or not wid:
            raise ConfigError(f"{where}: webhook action needs 'webhook_id'")
        data = tbl.get("data", {})
        if not isinstance(data, dict):
            raise ConfigError(f"{where}.data must be a table")
        return Action("webhook", webhook_id=wid, data=data,
                      include_event=bool(tbl.get("include_event", True)))
    if kind == "voice":  # push-to-talk: the deck records, Assist answers (assist.py)
        return Action("voice")
    if kind == "dimmer":  # a plain press (old deck, or a light that can't dim) toggles it
        ent = _dimmer_entity(tbl, where)
        return Action("service", domain="light", service="toggle",
                      target={"entity_id": ent}, timeout=_num(tbl, "timeout", 0.0, where=where))
    if kind == "thermostat":  # a plain press (an old deck without the fly-out): wake only
        _climate_entity(tbl, where)
        return Action("backlight")
    if kind == "backlight":  # the deck's own screen; never reaches Home Assistant
        level = tbl.get("level")
        if level is not None and (isinstance(level, bool) or not isinstance(level, int)
                                  or not 0 <= level <= 100):
            raise ConfigError(f"{where}.level must be an integer 0..100")
        toggle = tbl.get("toggle", False)
        if not isinstance(toggle, bool):
            raise ConfigError(f"{where}.toggle must be true or false")
        return Action("backlight", level=level, toggle=toggle)
    if kind == "camera":  # the camera window on the deck (camera.py); never an HA call
        try:
            CAM.check_key(tbl, where)
        except CAM.CameraConfigError as e:
            raise ConfigError(str(e)) from None
        return Action("camera", data={k: tbl[k] for k in CAM.KEY_KEYS if k in tbl})
    if kind == "pc":  # this PC: open/run a program, a hotkey, volume, mutes (pcaction.py)
        try:
            return Action("pc", pc=PC.parse(tbl, where))
        except PC.PcConfigError as e:
            raise ConfigError(str(e)) from None
    raise ConfigError(f"{where}: type must be 'service', 'webhook', 'voice', 'backlight', "
                      f"'dimmer', 'thermostat', 'camera' or 'pc' (got {kind!r})")


def _dimmer_entity(tbl: Mapping[str, Any], where: str) -> str:
    target = tbl.get("target")
    ent = target.get("entity_id") if isinstance(target, dict) else None
    if not isinstance(ent, str) or not ent.startswith("light."):
        raise ConfigError(f'{where}: a dimmer needs target = {{ entity_id = "light.<name>" }}')
    return ent


def _climate_entity(tbl: Mapping[str, Any], where: str) -> str:
    target = tbl.get("target")
    ent = target.get("entity_id") if isinstance(target, dict) else None
    if not isinstance(ent, str) or not ent.startswith("climate.") or "," in ent:
        raise ConfigError(f'{where}: a thermostat needs target = '
                          f'{{ entity_id = "climate.<name>" }}')
    return ent


def _climate_spec(tbl: Mapping[str, Any], where: str) -> CL.ClimateSpec:
    """``type = "thermostat"``: the entity, the offered choices and the -/+ debounce."""
    lists: dict[str, tuple[str, ...] | None] = {}
    for k in ("hvac_modes", "preset_modes", "fan_modes"):
        v = tbl.get(k)
        if v is not None and (not isinstance(v, list)
                              or not all(isinstance(x, str) and x for x in v)):
            raise ConfigError(f"{where}.{k} must be a list of mode names")
        lists[k] = tuple(v) if v is not None else None
    db = _num(tbl, "debounce", CL.DEFAULT_DEBOUNCE, where=where)
    return CL.ClimateSpec(_climate_entity(tbl, where), lists["hvac_modes"],
                          lists["preset_modes"], lists["fan_modes"],
                          max(CL.MIN_DEBOUNCE, min(CL.MAX_DEBOUNCE, db)))


def _parse_button(bid: str, tbl: Any, default_cooldown: float) -> ButtonMapping:
    where = f"buttons.{bid}"
    if not isinstance(tbl, dict):
        raise ConfigError(f"{where} must be a table")
    actions: dict[str, Action] = {}
    if "type" in tbl:  # shorthand: action fields directly on the button = press
        actions["press"] = _parse_action(tbl, where)
    for ev in VALID_EVENTS:
        if ev in tbl:
            if ev in actions:
                raise ConfigError(f"{where}: both shorthand action and [{where}.{ev}]")
            if not isinstance(tbl[ev], dict):
                raise ConfigError(f"{where}.{ev} must be a table")
            actions[ev] = _parse_action(tbl[ev], f"{where}.{ev}")
    if not actions:
        raise ConfigError(f"{where}: no action (set 'type', or add a press/release table)")
    dim = None
    feedback = _parse_feedback(tbl, where)
    if tbl.get("type") == "dimmer":
        ent = _dimmer_entity(tbl, where)
        th = _num(tbl, "throttle", DM.DEFAULT_THROTTLE, where=where)
        dim = DM.DimmerSpec(ent, max(DM.MIN_THROTTLE, min(DM.MAX_THROTTLE, th)))
        if feedback is None:  # lit while the light is on, like a light toggle
            feedback = Feedback(entity=ent, state_in=("on",))
    clim = None
    if tbl.get("type") == "thermostat":
        clim = _climate_spec(tbl, where)
        if feedback is None:  # lit while it runs in any mode, like HA's card
            feedback = Feedback(entity=clim.entity,
                                state_not_in=("off", "unavailable", "unknown"))
    confirm = set()
    for ev, src in (("press", tbl), ("hold", tbl.get("hold"))):
        c = src.get("confirm", False) if isinstance(src, dict) else False
        if not isinstance(c, bool):
            raise ConfigError(f"{where}{'' if src is tbl else '.hold'}.confirm must be true or "
                              "false")
        if c:
            confirm.add(ev)
    if isinstance(tbl.get("hold"), dict) and tbl["hold"].get("type") == "dimmer":
        raise ConfigError(f"{where}.hold: a dimmer's fader is opened by the deck (flyout)")
    return ButtonMapping(
        actions=actions,
        confirm=frozenset(confirm),
        cooldown=_num(tbl, "cooldown", default_cooldown, where=where),
        label=str(tbl.get("label", "")),
        feedback=feedback,
        dimmer=dim,
        climate=clim,
    )


def _str_tuple(v: Any, where: str) -> tuple[str, ...]:
    if isinstance(v, str):
        return (v,)
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return tuple(v)
    raise ConfigError(f"{where} must be a string or a list of strings")


def _parse_feedback(tbl: Mapping[str, Any], where: str) -> Feedback | None:
    ent = tbl.get("state_entity")
    cond = tbl.get("active_when")
    if ent is None:
        if cond is not None:
            raise ConfigError(f"{where}: active_when needs state_entity")
        return None
    if not isinstance(ent, str) or "." not in ent:
        raise ConfigError(f"{where}.state_entity must be an entity id")
    if cond is None:
        cond = {"state": "on"}
    if not isinstance(cond, dict):
        raise ConfigError(f"{where}.active_when must be a table")
    unknown = set(cond) - {"state", "state_not", "attributes"}
    if unknown:
        raise ConfigError(f"{where}.active_when: unknown keys {sorted(unknown)} "
                          "(use state, state_not, attributes)")
    attrs = cond.get("attributes", {})
    if not isinstance(attrs, dict):
        raise ConfigError(f"{where}.active_when.attributes must be a table")
    return Feedback(
        entity=ent,
        state_in=_str_tuple(cond["state"], f"{where}.active_when.state") if "state" in cond else None,
        state_not_in=_str_tuple(cond.get("state_not", []), f"{where}.active_when.state_not"),
        attributes=attrs,
    )


def _check_format(fmt: Any, where: str) -> str:
    """Allow only plain {name} / {name:spec} fields (no attribute/index access)."""
    if not isinstance(fmt, str):
        raise ConfigError(f"{where} must be a string")
    try:
        for _, name, spec, _ in string.Formatter().parse(fmt):
            if name is not None and not name.isidentifier():
                raise ConfigError(f"{where}: field {{{name}}} must be a plain name")
            if spec and "{" in spec:
                raise ConfigError(f"{where}: nested fields are not supported")
    except ValueError as e:
        raise ConfigError(f"{where}: {e}") from None
    return fmt


def _parse_tile(tid: str, tbl: Any) -> TileSpec:
    where = f"tiles.{tid}"
    if not isinstance(tbl, dict):
        raise ConfigError(f"{where} must be a table")
    ent = tbl.get("entity")
    if not isinstance(ent, str) or "." not in ent:
        raise ConfigError(f"{where}.entity must be an entity id")
    known = {"entity", "attribute", "decimals", "unit", "suffix", "format", "state_labels",
             "state_formats", "off_text", "unavailable_text", "formatter", "label", "type",
             "forecast"}
    unknown = set(tbl) - known
    if unknown:
        raise ConfigError(f"{where}: unknown keys {sorted(unknown)}")
    dec = tbl.get("decimals")
    if dec is not None and (isinstance(dec, bool) or not isinstance(dec, int) or not 0 <= dec <= 6):
        raise ConfigError(f"{where}.decimals must be an integer 0..6")
    suffix = tbl.get("suffix", tbl.get("unit", ""))
    labels = tbl.get("state_labels", {})
    formats = dict(tbl.get("state_formats", {}))
    if not isinstance(labels, dict) or not all(isinstance(v, str) for v in labels.values()):
        raise ConfigError(f"{where}.state_labels must map states to strings")
    if "off_text" in tbl:
        formats.setdefault("off", tbl["off_text"])
    for k, v in formats.items():
        _check_format(v, f"{where}.state_formats.{k}")
    typ = str(tbl.get("type", ""))
    forecast = str(tbl.get("forecast", "today"))
    if typ not in ("", "weather"):
        raise ConfigError(f'{where}.type must be "weather" (or left out for a value tile)')
    if typ == "weather":
        if not ent.startswith("weather."):
            raise ConfigError(f'{where}: a weather tile needs entity = "weather.<name>"')
        if forecast not in ("today", "none"):
            raise ConfigError(f'{where}.forecast must be "today" or "none"')
    elif "forecast" in tbl:
        raise ConfigError(f'{where}.forecast only goes with type = "weather"')
    formatter = str(tbl.get("formatter", ""))
    if formatter and formatter not in FORMATTERS:
        raise ConfigError(f"{where}.formatter: unknown {formatter!r} (have {sorted(FORMATTERS)})")
    return TileSpec(
        entity=ent,
        attribute=str(tbl.get("attribute", "")),
        decimals=dec,
        suffix=str(suffix),
        format=_check_format(tbl.get("format", "{value}{suffix}"), f"{where}.format"),
        state_labels=labels,
        state_formats=formats,
        unavailable_text=str(tbl.get("unavailable_text", "--")),
        formatter=formatter,
        label=str(tbl.get("label", "")),
        type=typ,
        forecast=forecast,
    )


def parse_config(raw: Mapping[str, Any], path: Path | None = None) -> Config:
    cfg = Config(path=path)
    b = raw.get("bridge", {})
    ha = raw.get("homeassistant", {})
    cfg.host = str(b.get("host", cfg.host))
    cfg.port = int(b.get("port", cfg.port))
    cfg.adb_forward = bool(b.get("adb_forward", cfg.adb_forward))
    cfg.adb_path = str(b.get("adb_path", cfg.adb_path))
    cfg.adb_serial = str(b.get("adb_serial", cfg.adb_serial))
    cfg.device_port = int(b.get("device_port", cfg.device_port))
    cfg.connect_timeout = _num(b, "connect_timeout", cfg.connect_timeout, where="bridge")
    cfg.backoff_min = max(0.05, _num(b, "backoff_min", cfg.backoff_min, where="bridge"))
    cfg.backoff_max = max(cfg.backoff_min, _num(b, "backoff_max", cfg.backoff_max, where="bridge"))
    cfg.max_queue_age = _num(b, "max_queue_age", cfg.max_queue_age, where="bridge")
    cfg.default_cooldown = _num(b, "default_cooldown", 0.0, where="bridge")
    cfg.status_file = str(b.get("status_file", cfg.status_file))
    pck = b.get("pc_keys", True)
    if not isinstance(pck, bool):
        raise ConfigError("bridge.pc_keys must be true or false")
    cfg.pc_keys = pck

    cfg.ha_url = str(ha.get("url", "")).rstrip("/")
    if cfg.ha_url and urllib.parse.urlsplit(cfg.ha_url).scheme not in ("http", "https"):
        raise ConfigError("homeassistant.url must start with http:// or https://")
    cfg.ha_timeout = _num(ha, "timeout", cfg.ha_timeout, where="homeassistant")
    cfg.ha_verify_tls = bool(ha.get("verify_tls", True))
    cfg.token_file = str(ha.get("token_file", ""))
    if "token" in ha:
        raise ConfigError("do not put the token in the config; use HA_TOKEN or token_file")

    buttons = raw.get("buttons", {})
    if not isinstance(buttons, dict):
        raise ConfigError("[buttons] must be a table")
    for bid, tbl in buttons.items():
        cfg.buttons[str(bid)] = _parse_button(str(bid), tbl, cfg.default_cooldown)

    st = raw.get("state", {})
    cfg.poll_interval = max(0.5, _num(st, "poll_interval", cfg.poll_interval, where="state"))
    cfg.resend_interval = _num(st, "resend_interval", cfg.resend_interval, where="state")
    cfg.heartbeat_interval = _num(st, "heartbeat_interval", cfg.heartbeat_interval, where="state")
    cfg.state_source = str(st.get("source", cfg.state_source))
    if cfg.state_source not in STATE_SOURCES:
        raise ConfigError(f"state.source must be one of {', '.join(STATE_SOURCES)}")
    cfg.auth_retry = max(5.0, _num(st, "auth_retry", cfg.auth_retry, where="state"))
    tiles = raw.get("tiles", {})
    if not isinstance(tiles, dict):
        raise ConfigError("[tiles] must be a table")
    for tid, tbl in tiles.items():
        cfg.tiles[str(tid)] = _parse_tile(str(tid), tbl)

    notify = raw.get("notify", {})
    if not isinstance(notify, dict):
        raise ConfigError("[notify] must be a table")
    ent = notify.get("entity")
    if ent is not None:
        if not isinstance(ent, str) or "." not in ent:
            raise ConfigError("notify.entity must be an entity id")
        cfg.notify_entity = ent

    try:
        cfg.cameras = CAM.parse_cameras(raw.get("camera", {}))
    except CAM.CameraConfigError as e:
        raise ConfigError(str(e)) from None
    cfg.camera_host_port = int(b.get("camera_host_port", 0))

    voice = raw.get("voice", {})
    if not isinstance(voice, dict):
        raise ConfigError("[voice] must be a table")
    cfg.voice_enabled = bool(voice.get("enabled", cfg.voice_enabled))
    cfg.voice_pipeline = str(voice.get("pipeline", cfg.voice_pipeline))
    cfg.voice_timeout = max(5.0, _num(voice, "timeout", cfg.voice_timeout, where="voice"))
    cfg.voice_tts_format = str(voice.get("tts_format", cfg.voice_tts_format))
    if cfg.voice_tts_format not in ("", "ogg", "wav", "mp3", "flac"):
        raise ConfigError("voice.tts_format must be ogg, wav, mp3, flac or \"\"")
    gain = voice.get("mic_gain", cfg.voice_mic_gain)
    if isinstance(gain, bool) or not isinstance(gain, int) or not -1 <= gain <= 64:
        raise ConfigError("voice.mic_gain must be an integer 0..64 (or -1 to leave it alone)")
    cfg.voice_mic_gain = gain
    return cfg


def load_config(path: Path) -> Config:
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None
    return parse_config(raw, path)


# --------------------------------------------------------------------------
# Host config (bridge.toml), decks and decks.json -- see docs/layouts.md
# --------------------------------------------------------------------------

HOST_SECTIONS = ("bridge", "homeassistant", "state", "voice")
LEGACY_DEVICE = "default"  # the one deck of a legacy actions.toml


@dataclass(frozen=True)
class DeviceSpec:
    """One ``[devices.<name>]`` table. Besides the link (serial, port) and the defaults (layout,
    language) it holds what differs per device model (docs/adding-a-device.md):

    - ``mic_gain``: the codec capture gain set over adb on every link (``alsa_amixer``, the
      GO 5000's "TT Mic Gain", 0..64); ``-1`` = leave the mic alone; ``None`` = ``[voice]
      mic_gain``. A deck whose shell has no ``alsa_amixer`` is noticed and left alone anyway.
    - ``dismiss_overlays``: watch the focused window and press back on a nameless full-screen
      overlay (the TomTom's "connected to your computer" screen, ``ForegroundGuard``). Off by
      default: on another device a nameless window may be something the user needs.
    """
    name: str
    serial: str = ""
    port: int = 7070
    layout: str = ""
    language: str = ""
    mic_gain: int | None = None
    dismiss_overlays: bool = False


@dataclass
class Host:
    path: Path
    raw: dict[str, Any]
    devices: dict[str, DeviceSpec]
    legacy: bool  # single-file actions.toml: inline mapping, nothing pushed
    layouts_dir: Path
    decks_file: Path
    language: str
    # [devices.<name>] enabled = false: kept in the config, never reached (no adb, no port)
    disabled: tuple[str, ...] = ()

    def device(self, ref: str | None) -> DeviceSpec:
        """A deck by friendly name or adb serial; ``None`` = the only deck."""
        if not ref:
            if len(self.devices) == 1:
                return next(iter(self.devices.values()))
            raise ConfigError(f"several decks configured, pick one with --device "
                              f"({', '.join(self.devices)})")
        if ref in self.devices:
            return self.devices[ref]
        for d in self.devices.values():
            if d.serial and d.serial == ref:
                return d
        raise ConfigError(f"no deck {ref!r} (have: {', '.join(self.devices)}; "
                          "a friendly name or an adb serial)")


def _host_path(base: Path, value: str, default: Path) -> Path:
    if not value:
        return default
    p = Path(os.path.expandvars(value)).expanduser()
    return p if p.is_absolute() else base.parent / p


def parse_host(raw: Mapping[str, Any], path: Path) -> Host:
    b = raw.get("bridge", {})
    if not isinstance(b, dict):
        raise ConfigError("[bridge] must be a table")
    language = str(b.get("language", "") or "")  # "" = follow Windows (deck_language)
    layouts_dir = _host_path(path, str(b.get("layouts_dir", "")), L.DEFAULT_LAYOUTS_DIR)
    decks_file = _host_path(path, str(b.get("decks_file", "")), path.parent / "decks.json")
    if "devices" not in raw:
        cfg = parse_config(raw, path)  # validates the whole legacy file
        dev = DeviceSpec(LEGACY_DEVICE, serial=cfg.adb_serial, port=cfg.port)
        return Host(path, dict(raw), {dev.name: dev}, True, layouts_dir, decks_file, language)
    stray = [k for k in ("buttons", "tiles", "notify") if k in raw]
    if stray:
        raise ConfigError(f"{path.name} has [devices], so [{'], ['.join(stray)}] belong in a "
                          "layout (deck/layouts/<name>.toml), not here")
    parse_config({k: raw[k] for k in HOST_SECTIONS if k in raw}, path)  # validate host part
    devs = raw["devices"]
    if not isinstance(devs, dict) or not devs:
        raise ConfigError("[devices] needs at least one [devices.<name>] table")
    devices: dict[str, DeviceSpec] = {}
    ports: dict[int, str] = {}
    serials: dict[str, str] = {}
    disabled: list[str] = []
    n_enabled = sum(1 for d in devs.values()
                    if not (isinstance(d, dict) and d.get("enabled") is False))
    for name, d in devs.items():
        where = f"devices.{name}"
        if not isinstance(d, dict):
            raise ConfigError(f"{where} must be a table")
        if not re.match(r"^[A-Za-z0-9_-]+$", name):
            raise ConfigError(f"{where}: names use letters, digits, '_' or '-'")
        enabled = d.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"{where}.enabled must be true or false")
        if not enabled:  # skipped entirely: no adb forward, no port, no log lines
            disabled.append(name)
            continue
        port = d.get("port", 7070)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ConfigError(f"{where}.port must be a TCP port")
        if port in ports:
            raise ConfigError(f"{where}.port {port} is also used by devices.{ports[port]}; "
                              "every deck needs its own host port")
        ports[port] = name
        serial = str(d.get("serial", ""))
        if serial and serial in serials:
            raise ConfigError(f"{where}.serial is also used by devices.{serials[serial]}")
        if serial:
            serials[serial] = name
        if n_enabled > 1 and not serial:
            raise ConfigError(f"{where}.serial is required when there is more than one deck "
                              f"(keep it out of git: put it in {local_config_path(path).name})")
        gain = d.get("mic_gain")
        if gain is not None and (isinstance(gain, bool) or not isinstance(gain, int)
                                 or not -1 <= gain <= 64):
            raise ConfigError(f"{where}.mic_gain must be an integer 0..64 (or -1 to leave "
                              "the mic alone)")
        overlays = d.get("dismiss_overlays", False)
        if not isinstance(overlays, bool):
            raise ConfigError(f"{where}.dismiss_overlays must be true or false")
        # J31: how the deck runs (the host's business: navdeck_host/setupmode.py)
        if d.get("setup", "simple") not in ("simple", "full"):
            raise ConfigError(f"{where}.setup must be \"simple\" or \"full\"")
        devices[name] = DeviceSpec(name, serial, port, str(d.get("layout", "")),
                                   str(d.get("language", "")), gain, overlays)
    if not devices:
        raise ConfigError("every deck in [devices] is disabled (enabled = false): enable one "
                          "in the NavDeck app, or in " + local_config_path(path).name)
    return Host(path, dict(raw), devices, False, layouts_dir, decks_file, language,
                tuple(disabled))


def local_config_path(path: Path) -> Path:
    """``bridge.toml`` -> ``bridge.local.toml``: this machine's private additions (git-ignored)."""
    return path.with_name(f"{path.stem}.local{path.suffix}")


def merge_local(raw: dict[str, Any], local: Mapping[str, Any]) -> dict[str, Any]:
    """``raw`` with ``local`` laid over it: tables merge key by key, ``[devices.<name>]`` per
    deck (so the local file can add a deck, or just a deck's ``serial``), anything else is
    replaced. ``raw`` itself is left alone."""
    out = dict(raw)
    for k, v in local.items():
        if k == "devices" and isinstance(v, dict) and isinstance(out.get(k), dict):
            devs = dict(out[k])
            for name, d in v.items():
                old = devs.get(name)
                devs[name] = {**old, **d} if isinstance(old, dict) and isinstance(d, dict) else d
            out[k] = devs
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from None


def load_host(path: Path) -> Host:
    """``bridge.toml``, plus ``bridge.local.toml`` next to it if there is one.

    The local file is git-ignored: what must not go into the public repo (a phone's adb
    serial, say) lives there, e.g. ``[devices.desirez] serial = "..."``.
    """
    raw = _read_toml(path)
    local = local_config_path(path)
    if local.is_file():
        raw = merge_local(raw, _read_toml(local))
    return parse_host(raw, path)


def default_config_path(given: Path | None) -> Path:
    """``-c`` if given, else ``%APPDATA%\\NavDeck\\bridge.toml`` (``userconfig``, docs/install.md),
    else bridge.toml next to this file (a checkout not migrated yet), else the legacy
    actions.toml.

    An explicit ``-c actions.toml`` that no longer exists (it was split into bridge.toml and
    deck/layouts/office.toml) falls back to bridge.toml next to it, so old shortcuts keep working.
    """
    if given is None:
        if userconfig.user_config().is_file():
            return userconfig.user_config()
        return DEFAULT_CONFIG if DEFAULT_CONFIG.exists() or not LEGACY_CONFIG.exists() \
            else LEGACY_CONFIG
    if not given.exists() and given.name == "actions.toml":
        alt = given.with_name("bridge.toml")
        if alt.exists():
            logev(logging.WARNING, "actions.toml is gone (split into bridge.toml + a layout); "
                  "using bridge.toml", path=str(alt))
            return alt
    return given


def replace_retry(src: Path, dst: Path, attempts: int = 25) -> None:
    """``os.replace`` that rides out Windows' sharing violations.

    On Windows a rename onto a file that another thread/process has open for reading fails
    with PermissionError for that brief moment; retry for up to ~0.5 s.
    """
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.02)


class DeckStore:
    """``decks.json``: per deck the deployed layout, language, and what the deck last reported.

    Machine-written (``deploy``, the running bridge, the tray app), git-ignored. Shape::

        {"language": "nl",                      # optional, overrides bridge.toml for all decks
         "decks": {"bureau": {"layout": "office", "language": "nl",
                              "reported": {"layout": "office", "rev": "...", "app": "android",
                                           "build": {"commit": "1a2b3c4d5e", "time": "..."},
                                           "at": 1764500000.0},
                              "caps": {...}, "error": ""}}}

    Written atomically. Read-modify-write is serialised within one process; across processes
    the window is tiny and every writer re-reads first.
    """

    _locks: dict[str, threading.Lock] = {}

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = self._locks.setdefault(str(path.resolve()), threading.Lock())

    def load(self) -> dict[str, Any]:
        """The file's content; ``{}`` if missing or not valid JSON.

        Raises OSError if it exists but can't be read (after riding out Windows' brief sharing
        violations during another writer's rename). Callers must then keep what they had:
        treating it as empty would silently undo every deploy.
        """
        for i in range(25):
            try:
                text = self.path.read_text(encoding="utf-8")
                break
            except FileNotFoundError:
                return {}
            except PermissionError:
                if i == 24:
                    raise
                time.sleep(0.02)
        try:
            data = json.loads(text)
        except ValueError as e:
            logev(logging.WARNING, "decks.json is not valid JSON, ignoring it", error=str(e))
            return {}
        return data if isinstance(data, dict) else {}

    def deck(self, name: str) -> dict[str, Any]:
        d = self.load().get("decks", {}).get(name, {})
        return d if isinstance(d, dict) else {}

    def update(self, fn: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            data = self.load()
            fn(data)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
                           encoding="utf-8")
            replace_retry(tmp, self.path)

    def update_deck(self, name: str, **fields: Any) -> None:
        def fn(data: dict[str, Any]) -> None:
            d = data.setdefault("decks", {}).setdefault(name, {})
            for k, v in fields.items():
                if v is None:
                    d.pop(k, None)
                else:
                    d[k] = v
        self.update(fn)

    def mtime(self) -> float | None:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None


def assigned_layout(host: Host, dev: DeviceSpec, store: DeckStore) -> str:
    return str(store.deck(dev.name).get("layout") or dev.layout)


def deck_language(host: Host, dev: DeviceSpec, store: DeckStore,
                  override: str | None = None) -> str:
    """The language a deck's layout text and own UI text are in. First match wins:

    1. ``override``: the tray app's language (its settings.json via ``--deck-settings``), for
       every deck this bridge serves;
    2. decks.json per deck, then decks.json global (``bridge.py deploy --lang``);
    3. bridge.toml ``[devices.<name>] language``, then ``[bridge] language``;
    4. the Windows display language (J14: Dutch when Windows is Dutch, else English).
    """
    if override:
        return override
    data = store.load()
    d = data.get("decks", {}).get(dev.name, {})
    return str((d.get("language") if isinstance(d, dict) else None) or data.get("language")
               or dev.language or host.language or i18n.system_language())


def deck_config(host: Host, dev: DeviceSpec, lay: L.Layout | None, lang: str) -> Config:
    """The runtime Config for one deck: host settings + that deck's port/serial + the layout."""
    if host.legacy:
        cfg = parse_config(host.raw, host.path)
        cfg.device = dev.name
        cfg.dismiss_overlays = True  # a legacy actions.toml only ever drove the TomTom
        return cfg
    merged: dict[str, Any] = {k: dict(host.raw.get(k, {})) for k in HOST_SECTIONS}
    merged["bridge"]["port"] = dev.port
    merged["bridge"]["adb_serial"] = dev.serial
    if dev.mic_gain is not None:
        merged["voice"]["mic_gain"] = dev.mic_gain
    if lay is not None:
        merged.update(L.ha_tables(lay, lang))
    try:
        cfg = parse_config(merged, host.path)
    except ConfigError as e:
        raise ConfigError(f"layout {lay.id if lay else '?'}: {e}") from None
    cfg.device = dev.name
    cfg.dismiss_overlays = dev.dismiss_overlays
    cfg.language = lang
    if lay is not None:
        cfg.layout_id = lay.id
        cfg.layout_spec = L.spec(lay, lang)
        cfg.layout_rev = L.rev(cfg.layout_spec)
    return cfg


def load_deck_layout(host: Host, layout_id: str,
                     icons: set[str] | None = None) -> L.Layout:
    lib = L.library(host.layouts_dir)
    if layout_id not in lib:
        raise ConfigError(f"no layout {layout_id!r} in {host.layouts_dir} "
                          f"(have: {', '.join(lib) or 'none'})")
    try:
        return L.load_layout(lib[layout_id], icons=icons)
    except L.LayoutError as e:
        raise ConfigError(str(e)) from None


# --------------------------------------------------------------------------
# Token handling
# --------------------------------------------------------------------------

def _inside(p: Path, root: Path) -> bool:
    try:
        return p.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def token_path(cfg: Config) -> Path | None:
    """The resolved ``token_file`` (``None`` if none is configured)."""
    if not cfg.token_file:
        return None
    p = Path(os.path.expandvars(cfg.token_file)).expanduser()
    if not p.is_absolute() and cfg.path is not None:
        p = cfg.path.parent / p
    return p


def load_token(cfg: Config, env: Mapping[str, str] | None = None,
               forbidden_roots: tuple[Path, ...] = (PROJECT_ROOT,)) -> str:
    """Return the HA token from ``HA_TOKEN`` or ``cfg.token_file``.

    The token file must live outside the project folder so it can never be
    committed by accident.
    """
    env = os.environ if env is None else env
    tok = env.get("HA_TOKEN", "").strip()
    if tok:
        return tok
    p = token_path(cfg)
    if p is None:
        raise ConfigError("no token: set HA_TOKEN or homeassistant.token_file")
    for root in forbidden_roots:
        if _inside(p, root):
            raise ConfigError(f"token_file must live outside the project folder ({root})")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read token_file: {e.strerror}") from None
    try:  # DPAPI-encrypted (the Windows app writes it so, J26) or plain (older files)
        tok = dpapi.decode(text)
    except dpapi.DpapiError as e:
        raise ConfigError(f"cannot read token_file: {e}") from None
    if not tok:
        raise ConfigError("token_file is empty")
    if os.name == "posix":
        try:
            if p.stat().st_mode & 0o077:
                logev(logging.WARNING, "token file is readable by others; chmod 600 it")
        except OSError:
            pass
    return tok


class TokenSource:
    """The HA token, re-readable at runtime (a fixed or new token file needs no restart).

    A missing or unreadable token is not fatal: ``token`` is ``None``, ``error`` says why,
    and the state source reports ``auth`` (tray: "token invalid or missing") until the
    file changes or ``auth_retry`` passes. ``listeners`` get every newly loaded token (the
    service client and the voice controller keep a copy). The token itself never goes into
    a log line, an exception or ``status.json``; only ``hint`` (where it comes from) does.
    """

    def __init__(self, cfg: Config, env: Mapping[str, str] | None = None,
                 loader: Callable[..., str] = load_token) -> None:
        self.cfg = cfg
        self.env = os.environ if env is None else env
        self.loader = loader
        self.token: str | None = None
        self.error = ""
        self.listeners: list[Callable[[str | None], None]] = []
        self._lock = threading.Lock()
        self._sig: Any = None

    def hint(self) -> str:
        """Where the token comes from, for messages: ``HA_TOKEN`` or the token_file as set."""
        if self.env.get("HA_TOKEN", "").strip():
            return "HA_TOKEN"
        return self.cfg.token_file or "homeassistant.token_file"

    def _signature(self) -> Any:
        if self.env.get("HA_TOKEN", "").strip():
            return "env"
        p = token_path(self.cfg)
        try:
            s = p.stat() if p is not None else None
        except OSError:
            return None
        return (s.st_mtime_ns, s.st_size) if s is not None else None

    def load(self) -> str | None:
        with self._lock:
            old = self.token
            self._sig = self._signature()
            try:
                self.token, self.error = self.loader(self.cfg, self.env), ""
            except ConfigError as e:
                self.token, self.error = None, str(e)
            if self.token:
                REDACT.add(self.token)
            tok = self.token
        if tok != old:
            for fn in self.listeners:
                try:
                    fn(tok)
                except Exception:
                    log.exception("token listener failed")
        return tok

    def changed(self) -> bool:
        """True when the token file appeared, vanished or was rewritten since ``load``."""
        return self._signature() != self._sig


# --------------------------------------------------------------------------
# Mapping and cooldown
# --------------------------------------------------------------------------

class Mapper:
    def __init__(self, cfg: Config, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.clock = clock
        self._last: dict[tuple[str, str], float] = {}
        self._unknown_seen: set[str] = set()

    def update_config(self, cfg: Config) -> None:
        self.cfg = cfg

    def lookup(self, ev: Event) -> Action | None:
        """Return the action for ``ev`` or ``None`` (unknown/unmapped/cooldown)."""
        bm = self.cfg.buttons.get(ev.button)
        if bm is None:
            first = ev.button not in self._unknown_seen
            self._unknown_seen.add(ev.button)
            logev(logging.WARNING if first else logging.DEBUG, "unknown button",
                  button=ev.button, event=ev.event)
            return None
        action = bm.actions.get(ev.event)
        if action is None:
            logev(logging.DEBUG, "no action for event", button=ev.button, event=ev.event)
            return None
        if ev.event in bm.confirm and not ev.confirmed:
            logev(logging.WARNING, "not confirmed on the deck, ignored (deck app too old for "
                  "confirm?)", button=ev.button, event=ev.event)
            return None
        if bm.cooldown > 0:
            key = (ev.button, ev.event)
            now = self.clock()
            last = self._last.get(key)
            if last is not None and now - last < bm.cooldown:
                logev(logging.INFO, "cooldown, ignored", button=ev.button, event=ev.event,
                      remaining=round(bm.cooldown - (now - last), 3))
                return None
            self._last[key] = now
        return action


# --------------------------------------------------------------------------
# Home Assistant client
# --------------------------------------------------------------------------

def _tls_context(cfg: Config):
    if cfg.ha_url.startswith("https") and not cfg.ha_verify_tls:
        import ssl
        return ssl._create_unverified_context()  # noqa: S323 - user opted out
    return None


def build_request(base_url: str, token: str | None, action: Action, ev: Event) -> urllib.request.Request:
    """Build the HTTP request for ``action`` (pure; no network)."""
    if not base_url:
        raise ConfigError("homeassistant.url is not set")
    base = base_url.rstrip("/")
    headers = {"Content-Type": "application/json", "User-Agent": "navdeck-bridge/1"}
    if action.kind == "service":
        path = "/api/services/{}/{}".format(
            urllib.parse.quote(action.domain, safe=""), urllib.parse.quote(action.service, safe=""))
        # The REST API takes target fields (entity_id, area_id, ...) at the top
        # level of the service data; the config keeps them apart for clarity.
        body = {**action.data, **action.target}
        if not token:
            raise ConfigError("service calls need a token")
        headers["Authorization"] = f"Bearer {token}"
    elif action.kind == "webhook":
        # Webhooks are unauthenticated in HA; don't send the token there.
        path = "/api/webhook/" + urllib.parse.quote(action.webhook_id, safe="")
        body = dict(action.data)
        if action.include_event:
            body.setdefault("button", ev.button)
            body.setdefault("event", ev.event)
            if ev.ts is not None:
                body.setdefault("ts", ev.ts)
    else:  # pragma: no cover - parse_config prevents this
        raise ConfigError(f"unknown action kind {action.kind}")
    return urllib.request.Request(base + path, data=json.dumps(body).encode(), headers=headers,
                                  method="POST")


def _req_fields(req: urllib.request.Request) -> dict[str, Any]:
    body = json.loads(req.data or b"{}")
    return {"method": req.get_method(), "path": urllib.parse.urlsplit(req.full_url).path,
            "data": body}


class HAClient:
    def __init__(self, cfg: Config, token: str | None, dry_run: bool = False) -> None:
        self.cfg = cfg
        self.token = token
        self.dry_run = dry_run
        self._ctx = _tls_context(cfg)

    def call(self, action: Action, ev: Event) -> int | None:
        """Execute ``action``. Returns the HTTP status, or None (dry-run/error)."""
        base = self.cfg.ha_url or "http://homeassistant.invalid:8123"
        token = self.token or ("dry-run" if self.dry_run else None)
        req = build_request(base, token, action, ev)
        f = {"button": ev.button, "event": ev.event, **_req_fields(req)}
        if self.dry_run:
            logev(logging.INFO, "dry-run: would call", **f)
            return None
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=action.timeout or self.cfg.ha_timeout,
                                        context=self._ctx) as resp:
                status = resp.status
                resp.read(65536)
        except urllib.error.HTTPError as e:
            status = e.code
            e.close()
            hint = {401: "check the token", 404: "unknown service/webhook",
                    400: "bad service data"}.get(e.code, "")
            logev(logging.ERROR, "HA call failed", status=status, hint=hint,
                  ms=int((time.monotonic() - t0) * 1000), **f)
            return status
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", e)
            logev(logging.ERROR, "HA unreachable", error=str(reason),
                  ms=int((time.monotonic() - t0) * 1000), **f)
            return None
        logev(logging.INFO, "HA call ok", status=status,
              ms=int((time.monotonic() - t0) * 1000), **f)
        return status


class Dispatcher:
    """Runs HA calls on a worker thread so a slow HA never stalls the link.

    Events are processed in order. Events that waited longer than
    ``max_queue_age`` seconds (e.g. while HA was unreachable) are dropped so a
    burst of stale presses is not replayed later.
    """

    def __init__(self, mapper: Mapper, client: HAClient, max_queue_age: float = 10.0) -> None:
        self.voice: Callable[[], Any] | None = None  # push-to-talk trigger (type = "voice")
        self.backlight: Callable[[Action], Any] | None = None  # type = "backlight" (the deck)
        self.camera: Callable[[Event, Action], Any] | None = None  # type = "camera" (the deck)
        self.pc: Callable[[Event, Action], Any] | None = None  # type = "pc" (this PC)
        self.mapper = mapper
        self.client = client
        self.max_queue_age = max_queue_age
        self.q: queue.Queue[tuple[float, Event, Action] | None] = queue.Queue()
        self.thread = threading.Thread(target=self._run, name="dispatcher", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self.q.put(None)
        self.thread.join(timeout)

    def submit(self, ev: Event) -> None:
        action = self.mapper.lookup(ev)  # cooldown measured at receive time
        if action is not None and action.kind == "voice":
            if self.voice is None:
                logev(logging.WARNING, "voice button pressed, but voice is off", button=ev.button)
            else:
                self.voice()  # just sends voice_listen to the deck; no HA call to queue
            return
        if action is not None and action.kind == "backlight":
            if self.backlight is not None:
                self.backlight(action)  # a line to the deck; nothing for HA
            return
        if action is not None and action.kind == "camera":
            if self.camera is None:
                logev(logging.WARNING, "camera key pressed, but no camera control",
                      button=ev.button)
            else:
                self.camera(ev, action)  # the camera window on the deck; nothing for HA
            return
        if action is not None and action.kind == "pc":
            if self.pc is None:
                logev(logging.WARNING, "PC key pressed, but PC keys are off", button=ev.button)
            else:
                self.pc(ev, action)  # this PC's own worker (pcaction.py); nothing for HA
            return
        if action is not None:
            self.q.put((time.monotonic(), ev, action))

    def submit_action(self, ev: Event, action: Action) -> None:
        """Queue a call that doesn't come from the button mapping (a dimmer's fader)."""
        self.q.put((time.monotonic(), ev, action))

    def _run(self) -> None:
        while True:
            item = self.q.get()
            if item is None:
                return
            t_recv, ev, action = item
            age = time.monotonic() - t_recv
            if self.max_queue_age and age > self.max_queue_age:
                logev(logging.WARNING, "stale event dropped", button=ev.button, event=ev.event,
                      age=round(age, 1))
                continue
            try:
                self.client.call(action, ev)
            except Exception:  # never let one bad call kill the worker
                log.exception("dispatch error", extra={"fields": {"button": ev.button}})


# --------------------------------------------------------------------------
# Live state: HA -> tiles and button feedback (host -> deck)
# --------------------------------------------------------------------------

UNAVAILABLE_STATES = ("unavailable", "unknown", "")
CLIMATE_LABELS = {"heat": "Heat", "heat_cool": "Auto", "cool": "Cool", "dry": "Dry",
                  "fan_only": "Fan", "auto": "Auto"}

# A view is what the deck should show: {("tile", id): text, ("state", id): bool}
View = dict[tuple[str, str], Any]


def _is_unavailable(st: Mapping[str, Any] | None) -> bool:
    return st is None or str(st.get("state", "")) in UNAVAILABLE_STATES


def _fmt_climate(spec: TileSpec, st: Mapping[str, Any]) -> str:
    """Code hook (formatter = "climate"): 'Uit' when off, else '<Mode> <target>°'."""
    state = str(st.get("state"))
    if state == "off":
        return spec.state_formats.get("off", "Uit")
    label = (spec.state_labels or CLIMATE_LABELS).get(state, state)
    temp = (st.get("attributes") or {}).get("temperature")
    if state in ("dry", "fan_only") or not isinstance(temp, (int, float)):
        return label
    return f"{label} {temp:.0f}°"


# Code-level formatter hooks for tiles that a format string can't express.
FORMATTERS: dict[str, Callable[[TileSpec, Mapping[str, Any]], str]] = {
    "climate": _fmt_climate,
}


def render_tile(spec: TileSpec, st: Mapping[str, Any] | None) -> str:
    """Render one tile's text from an HA state object (or None = no data)."""
    if _is_unavailable(st):
        return spec.unavailable_text
    assert st is not None
    attrs = st.get("attributes") or {}
    state = str(st.get("state"))
    if spec.type == "weather":
        t = _num_or_none(attrs.get("temperature"))
        return spec.unavailable_text if t is None else _deg(t, spec.decimals or 0)
    try:
        if spec.formatter:
            return FORMATTERS[spec.formatter](spec, st)
        raw = attrs.get(spec.attribute) if spec.attribute else state
        if raw is None:
            return spec.unavailable_text
        value = str(raw)
        if spec.decimals is not None:
            try:
                value = f"{float(raw):.{spec.decimals}f}"
            except (TypeError, ValueError):
                pass  # non-numeric: show as-is
        ctx = {f"attr_{k}": v for k, v in attrs.items() if isinstance(k, str) and k.isidentifier()}
        ctx.update(value=value, raw=raw, state=state, suffix=spec.suffix,
                   label=spec.state_labels.get(state, state))
        fmt = spec.state_formats.get(state, spec.format)
        return fmt.format_map(ctx)
    except (KeyError, TypeError, ValueError, IndexError) as e:
        logev(logging.DEBUG, "tile format failed", entity=spec.entity, error=repr(e))
        return spec.unavailable_text


# ---- weather tiles (type = "weather", docs/layouts.md "Weather tiles") ----------------------

# HA's weather conditions -> deck/icons (Material Symbols, deck/icons/SOURCE.md). An unknown
# condition keeps the layout's own icon (or none): the temperature still shows.
WEATHER_ICONS: dict[str, str] = {
    "sunny": "sunny", "clear-night": "clear_night", "partlycloudy": "partly_cloudy_day",
    "cloudy": "cloud", "fog": "foggy", "rainy": "rainy", "pouring": "rainy_heavy",
    "snowy": "weather_snowy", "snowy-rainy": "rainy_snow", "hail": "weather_hail",
    "lightning": "thunderstorm", "lightning-rainy": "thunderstorm", "windy": "air",
    "windy-variant": "air", "exceptional": "warning",
}

HighLow = tuple[float | None, float | None]


def _num_or_none(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        return None
    try:
        f = float(v)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _deg(v: float, decimals: int = 0) -> str:
    s = f"{v:.{decimals}f}"
    if float(s) == 0:
        s = s.lstrip("-")  # never "-0°"
    return s + "°"


def today_high_low(forecast: Any, today: datetime.date | None = None) -> HighLow | None:
    """(high, low) for today from a daily ``weather.get_forecasts`` list: the entry dated
    today (local time), else the first one. None when there is nothing usable."""
    if not isinstance(forecast, list) or not forecast:
        return None
    today = today or datetime.date.today()
    pick = None
    for f in forecast:
        if not isinstance(f, Mapping):
            continue
        try:
            d = datetime.datetime.fromisoformat(str(f.get("datetime"))).astimezone().date()
        except (TypeError, ValueError):
            continue
        if d == today:
            pick = f
            break
    if pick is None:
        pick = forecast[0] if isinstance(forecast[0], Mapping) else None
    if pick is None:
        return None
    hi, lo = _num_or_none(pick.get("temperature")), _num_or_none(pick.get("templow"))
    if hi is None and lo is None:
        return None
    return hi, lo


def render_weather(spec: TileSpec, st: Mapping[str, Any] | None,
                   high_low: HighLow | None = None) -> dict[str, str]:
    """A weather tile's extras for the deck's "weather" line: the condition's ``icon`` ("" =
    keep the layout's) and ``sub``, today's "high°/low°" ("" = draw the label)."""
    if _is_unavailable(st):
        return {"icon": "", "sub": ""}
    assert st is not None
    icon = WEATHER_ICONS.get(str(st.get("state")), "")
    sub = ""
    if spec.forecast == "today" and high_low is not None:
        sub = "/".join(_deg(v) for v in high_low if v is not None)
    return {"icon": icon, "sub": sub}


class ForecastCache:
    """Today's high/low per weather entity, from HA's ``weather.get_forecasts`` (daily).

    Cheap by design: one REST call for all weather tiles at most every ``REFRESH`` seconds (HA
    answers from its integration's cache; it doesn't ask the weather service again), at once
    when the layout gains a weather entity or the day rolls over, ``RETRY`` s after a
    failure. ``fetch(entities)`` returns ``{entity: {"forecast": [daily, ...]}}`` or raises.
    """

    REFRESH = 1800.0
    RETRY = 300.0

    def __init__(self, fetch: Callable[[list[str]], Mapping[str, Any]], *,
                 clock: Callable[[], float] = time.monotonic,
                 today: Callable[[], datetime.date] = datetime.date.today) -> None:
        self.fetch = fetch
        self.clock = clock
        self.today = today
        self.data: dict[str, HighLow] = {}
        self.calls = 0
        self._ents: tuple[str, ...] = ()
        self._day: datetime.date | None = None
        self._next = 0.0
        self._warned = False

    def cached(self, entities: Iterable[str]) -> dict[str, HighLow]:
        return {e: self.data[e] for e in entities if e in self.data}

    def get(self, entities: Iterable[str]) -> dict[str, HighLow]:
        ents = tuple(sorted(set(entities)))
        if not ents:
            return {}
        now, day = self.clock(), self.today()
        if ents != self._ents or day != self._day or now >= self._next:
            self._ents, self._day = ents, day
            self.calls += 1
            try:
                got = self.fetch(list(ents))
            except Exception as e:  # never let the forecast take the tiles down
                self._next = now + self.RETRY
                if not self._warned:
                    self._warned = True
                    logev(logging.WARNING, "weather forecast failed; tiles show no high/low",
                          error=str(e) or type(e).__name__)
            else:
                self._warned = False
                self._next = now + self.REFRESH
                self.data = {}
                for e in ents:
                    r = got.get(e)
                    hl = today_high_low(r.get("forecast") if isinstance(r, Mapping) else r, day)
                    if hl is not None:
                        self.data[e] = hl
        return self.cached(ents)


def forecast_entities(cfg: "Config") -> list[str]:
    """The weather entities whose tiles show today's high/low."""
    return list(dict.fromkeys(t.entity for t in cfg.tiles.values()
                              if t.type == "weather" and t.forecast == "today"))


def _values_equal(actual: Any, expected: Any) -> bool:
    nums = (int, float)
    if (isinstance(actual, nums) and isinstance(expected, nums)
            and not isinstance(actual, bool) and not isinstance(expected, bool)):
        return abs(float(actual) - float(expected)) < 1e-6
    return actual == expected


def eval_feedback(fb: Feedback, st: Mapping[str, Any] | None) -> bool:
    """True when the button should be lit. No data / unavailable -> False."""
    if _is_unavailable(st):
        return False
    assert st is not None
    state = str(st.get("state"))
    if fb.state_in is not None and state not in fb.state_in:
        return False
    if state in fb.state_not_in:
        return False
    attrs = st.get("attributes") or {}
    return all(k in attrs and _values_equal(attrs[k], v) for k, v in fb.attributes.items())


def watched_entities(cfg: Config) -> list[str]:
    seen: dict[str, None] = {}
    for spec in cfg.tiles.values():
        seen.setdefault(spec.entity)
    for bm in cfg.buttons.values():
        if bm.feedback:
            seen.setdefault(bm.feedback.entity)
        if bm.dimmer:
            seen.setdefault(bm.dimmer.entity)
        if bm.climate:
            seen.setdefault(bm.climate.entity)
    if cfg.notify_entity:
        seen.setdefault(cfg.notify_entity)
    for cam in cfg.cameras.values():  # their triggers: seen by CameraControl.on_states
        for e in cam.entities():
            seen.setdefault(e)
    return list(seen)


def pc_mute_buttons(cfg: Config) -> dict[str, str]:
    """PC keys lit from this PC's own state: ``{button: "mic" | "speakers"}`` for the
    ``volume_mute`` / ``mic_mute`` keys (tap action) without a ``state_entity`` of their own."""
    out = {}
    for bid, bm in cfg.buttons.items():
        a = bm.actions.get("press")
        if (bm.feedback is None and a is not None and a.kind == "pc" and a.pc is not None
                and a.pc.action in PC.STATEFUL):
            out[bid] = PC.STATEFUL[a.pc.action]
    return out


def compute_view(cfg: Config, states: Mapping[str, Mapping[str, Any] | None],
                 forecasts: Mapping[str, HighLow] | None = None) -> View:
    view: View = {}
    for tid, spec in cfg.tiles.items():
        view[("tile", tid)] = render_tile(spec, states.get(spec.entity))
        if spec.type == "weather":  # the condition icon + high/low ("weather" line)
            view[("weather", tid)] = render_weather(spec, states.get(spec.entity),
                                                    (forecasts or {}).get(spec.entity))
    for bid, bm in cfg.buttons.items():
        if bm.feedback:
            view[("state", bid)] = eval_feedback(bm.feedback, states.get(bm.feedback.entity))
        if bm.dimmer:  # the fader's level and the key's "42%" (docs/protocol.md "Dimmers")
            view[("level", bid)] = DM.level_view(states.get(bm.dimmer.entity))
        if bm.climate:  # the thermostat key and its fly-out (docs/protocol.md "Thermostats")
            view[("climate", bid)] = CL.climate_view(states.get(bm.climate.entity), bm.climate,
                                                     cfg.language or None)
    return view


def dimmer_specs(cfg: Config) -> dict[str, DM.DimmerSpec]:
    return {bid: bm.dimmer for bid, bm in cfg.buttons.items() if bm.dimmer is not None}


def climate_specs(cfg: Config) -> dict[str, CL.ClimateSpec]:
    return {bid: bm.climate for bid, bm in cfg.buttons.items() if bm.climate is not None}


def dimmer_warnings(cfg: Config, states: Mapping[str, Mapping[str, Any] | None]) -> list[str]:
    """Dimmers whose light HA says can't dim (``supported_color_modes`` only ``onoff``): the
    deck falls back to a plain toggle for them; this is the message to show/log."""
    out = []
    for bid, spec in dimmer_specs(cfg).items():
        st = states.get(spec.entity)
        if st is not None and DM.is_dimmable(st.get("attributes")) is False:
            out.append(f"buttons.{bid}: {spec.entity} can't dim (HA lists only 'onoff'); "
                       "the key works as an on/off toggle. Use type = \"service\" with "
                       "light.toggle instead.")
    return out


# Link-health item pushed alongside tiles/states (protocol.md's "status" type), so the
# deck can tell "bridge up, HA fine" from "bridge up, HA unreachable" (its traffic light).
# Riding in the view means it is resynced on every (re)connect and re-sent every
# resend_interval for free. On top of that the bridge re-sends just this line every
# heartbeat_interval (Bridge.heartbeat): over adb-over-network a pulled cable does not close
# the deck's socket, so the deck relies on this to notice a dead link (it times out after 15 s).
STATUS_KEY = ("status", "ha")


def view_json(view: Mapping[tuple[str, str], Any]) -> dict[str, dict[str, Any]]:
    """A view as JSON for status.json (the Windows app's deck mirror):
    ``{"tiles": {id: text}, "states": {id: bool}, "levels": {id: {...}},
    "climates": {id: {...}}, "weather": {id: {"icon", "sub"}}}``; "climates" / "weather" only
    when there are thermostats / weather tiles."""
    out: dict[str, dict[str, Any]] = {"tiles": {}, "states": {}, "levels": {}}
    names = {"tile": "tiles", "state": "states", "level": "levels", "weather": "weather",
             "climate": "climates"}
    for key, v in view.items():
        if isinstance(key, tuple) and len(key) == 2 and key[0] in names:
            out.setdefault(names[key[0]], {})[key[1]] = v
    return out


def ha_status(ha_ok: bool | None) -> str:
    """``ok`` = last HA poll worked, ``down`` = it failed, ``off`` = not polling HA at all."""
    return "off" if ha_ok is None else ("ok" if ha_ok else "down")


# The deck's traffic light knows ok/down/off; a rejected or missing token is "down" there
# (amber), and only the host side (status.json -> tray app) tells it apart as "auth".
DECK_HA_STATUS = {"ok": "ok", "down": "down", "auth": "down"}


def view_line(key: tuple[str, str], value: Any) -> str:
    kind, ident = key
    if kind == "tile":
        msg = {"type": "tile", "id": ident, "text": value}
    elif kind == "status":
        msg = {"type": "status", "id": ident, "state": str(value)}
    elif kind == "level":
        msg = DM.level_message(ident, value)
    elif kind == "weather":
        msg = {"type": "weather", "id": ident, "icon": str(value.get("icon", "")),
               "sub": str(value.get("sub", ""))}
    elif kind == "climate":
        msg = CL.climate_message(ident, value)
    else:
        msg = {"type": "state", "id": ident, "active": bool(value)}
    # Raw UTF-8 (no \u escapes) so the deck sees a plain "°".
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n"


class HAUnreachable(Exception):
    pass


class HAAuthError(HAUnreachable):
    """HA refused the token: REST 401/403 or websocket ``auth_invalid`` (or there is none)."""


def build_state_request(base_url: str, token: str, entity: str) -> urllib.request.Request:
    url = base_url.rstrip("/") + "/api/states/" + urllib.parse.quote(entity, safe="")
    return urllib.request.Request(url, headers={"Authorization": f"Bearer {token}",
                                                "User-Agent": "navdeck-bridge/1"},
                                  method="GET")


class HAStateReader:
    """Reads entity states with GET /api/states/<entity_id> (read-only)."""

    def __init__(self, cfg: Config, token: str) -> None:
        self.cfg = cfg
        self.token = token
        self._ctx = _tls_context(cfg)
        self._missing_warned: set[str] = set()

    def fetch(self, entity: str) -> dict | None:
        req = build_state_request(self.cfg.ha_url, self.token, entity)
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.ha_timeout, context=self._ctx) as r:
                return json.loads(r.read(1 << 20))
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 404:
                if entity not in self._missing_warned:
                    self._missing_warned.add(entity)
                    logev(logging.WARNING, "entity not found in HA", entity=entity)
                return None
            if e.code in (401, 403):
                raise HAAuthError(f"HTTP {e.code} (check the token)") from None
            raise HAUnreachable(f"HTTP {e.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise HAUnreachable(str(getattr(e, "reason", e))) from None

    def fetch_all(self, entities: list[str]) -> dict[str, dict | None]:
        return {e: self.fetch(e) for e in entities}

    def forecasts(self, entities: list[str], kind: str = "daily") -> dict[str, Any]:
        """``weather.get_forecasts`` (a read-only service with a response) for ``entities``:
        ``{entity: {"forecast": [...]}}``. Raises HAUnreachable / HAAuthError."""
        url = (self.cfg.ha_url.rstrip("/") + "/api/services/weather/get_forecasts"
               "?return_response")
        req = urllib.request.Request(
            url, data=json.dumps({"entity_id": entities, "type": kind}).encode(),
            headers={"Authorization": f"Bearer {self.token}", "User-Agent":
                     "navdeck-bridge/1", "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.ha_timeout, context=self._ctx) as r:
                body = json.loads(r.read(1 << 20))
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (401, 403):
                raise HAAuthError(f"HTTP {e.code} (check the token)") from None
            raise HAUnreachable(f"HTTP {e.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise HAUnreachable(str(getattr(e, "reason", e))) from None
        resp = body.get("service_response") if isinstance(body, dict) else None
        return resp if isinstance(resp, dict) else {}


def apply_entities_event(states: dict[str, dict | None], ev: Mapping[str, Any]) -> list[str]:
    """Apply one ``subscribe_entities`` event (HA's compressed state format) to ``states``.

    ``{"a": {id: {"s", "a", "lc", "lu", ...}}}`` adds/replaces whole states (the initial
    event has every subscribed entity that exists), ``{"c": {id: {"+": {...}, "-": {"a":
    [keys]}}}}`` changes them, ``{"r": [id, ...]}`` removes them. Only ids already keys of
    ``states`` (the subscribed ones) are touched. Returns the ids that changed.
    """
    touched: list[str] = []
    for eid, c in (ev.get("a") or {}).items():
        if eid in states and isinstance(c, Mapping):
            states[eid] = {"entity_id": eid, "state": c.get("s"),
                           "attributes": dict(c.get("a") or {}),
                           "last_changed": c.get("lc"), "last_updated": c.get("lu", c.get("lc"))}
            touched.append(eid)
    for eid, d in (ev.get("c") or {}).items():
        cur = states.get(eid)
        if cur is None or not isinstance(d, Mapping):
            continue
        cur = states[eid] = {**cur, "attributes": dict(cur.get("attributes") or {})}
        plus = d.get("+") or {}
        if "s" in plus:
            cur["state"] = plus["s"]
        if isinstance(plus.get("a"), Mapping):
            cur["attributes"].update(plus["a"])
        if "lc" in plus:
            cur["last_changed"] = plus["lc"]
        if "lu" in plus or "lc" in plus:
            cur["last_updated"] = plus.get("lu", plus.get("lc"))
        for k in (d.get("-") or {}).get("a", ()):
            cur["attributes"].pop(k, None)
        touched.append(eid)
    for eid in ev.get("r") or ():
        if eid in states:
            states[eid] = None
            touched.append(eid)
    return touched


class StatePoller:
    """Keeps the deck's view in step with HA and hands the rendered view on.

    With ``state.source = "auto"`` (the default) it holds one websocket to HA and
    ``subscribe_entities`` to the layout's entities: the first event is the initial state,
    later ones are pushed the moment HA has them. While the websocket is down (or HA's proxy
    doesn't do websockets) it polls ``GET /api/states/<entity>`` every ``poll_interval``
    seconds, exactly like ``source = "poll"`` always does, and retries the websocket with
    backoff (1 s ... 60 s). A changed layout (new entities) is resubscribed on the fly.

    If HA can't be reached every tile becomes ``--`` and every button unlit (one log line
    per outage). If HA rejects the token (REST 401/403, websocket ``auth_invalid``) or there
    is none, the state is ``auth``: also ``--``, but HA is left alone apart from one retry
    every ``auth_retry`` seconds or as soon as the token file changes.

    ``notify_entity`` (if configured) is watched the same way, but it isn't part of the
    persistent view: its first-seen value is only a baseline, and every later *change*
    fires ``on_notify`` once (a one-shot push, see the ``notify`` message type in
    docs/protocol.md) rather than being resent like a tile. A reconnect, a new subscription
    or an outage re-takes the baseline, so a notification never fires on (re)connect.
    """

    TICK = 1.0  # s: how often the websocket loop looks at the layout, the token and stop
    WS_RETRY_MIN, WS_RETRY_MAX = 1.0, 60.0
    WS_PING_AFTER = 30.0  # s of websocket silence before we ping HA
    WS_PONG_TIMEOUT = 10.0  # s to wait for that pong before calling the link dead

    def __init__(self, get_cfg: Callable[[], Config], reader: HAStateReader | None,
                 on_view: Callable[[View], None],
                 on_notify: Callable[[str], None] | None = None, *,
                 tokens: TokenSource | None = None,
                 connect: Callable[..., Any] | None = None) -> None:
        self.get_cfg = get_cfg
        self.reader = reader
        self.on_view = on_view
        self.on_notify = on_notify
        self.tokens = tokens
        self.connect = connect or WebSocket.connect
        # more entities to watch besides the layout's (sun.sun for the night schedule), and
        # who wants the raw states of each update (BacklightControl.on_states)
        self.extra_entities: Callable[[], list[str]] = lambda: []
        self.on_states: Callable[[Mapping[str, Mapping[str, Any] | None]], None] | None = None
        self.ha_state: str | None = None  # ok | down | auth; None = no answer yet
        self.live = False  # True while the websocket subscription delivers
        self.ws_sessions = 0  # websocket subscriptions that delivered their initial state
        self._notify_seen = False
        self._notify_last: str | None = None
        self._auth_at = 0.0  # monotonic time of the last auth failure
        self._ws_warned = False
        self._dimmer_warned: set[str] = set()
        # today's high/low for weather tiles (weather.get_forecasts, at most every 30 min)
        self.forecasts = ForecastCache(self._fetch_forecasts)
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="state-poller", daemon=True)

    # -- state ------------------------------------------------------------------
    @property
    def ha_ok(self) -> bool | None:
        return None if self.ha_state is None else self.ha_state == "ok"

    def status(self) -> str:
        """For status.json: ``ok`` / ``down`` / ``auth``, ``off`` before the first answer."""
        return self.ha_state or "off"

    def deck_status(self) -> str:
        return DECK_HA_STATUS.get(self.ha_state or "", "off")

    def token_hint(self) -> str:
        return self.tokens.hint() if self.tokens is not None else "HA_TOKEN"

    def _set_ha(self, state: str, error: str = "", via: str = "") -> None:
        prev = self.ha_state
        if state != "ok":
            self._notify_seen = False  # re-take the baseline once HA is back
        if state == "auth":
            self._auth_at = time.monotonic()
        if state == prev:
            return
        self.ha_state = state
        if state == "ok":
            if prev in ("down", "auth"):
                logev(logging.INFO, "HA state ok again", via=via or None)
        elif state == "down":
            logev(logging.ERROR, "HA state poll failed; tiles show --", error=error)
        elif state == "auth":
            logev(logging.ERROR, "HA token invalid or missing; tiles show --",
                  error=error, check=self.token_hint(),
                  retry_s=int(self.get_cfg().auth_retry))

    def entities(self, cfg: Config) -> list[str]:
        """What to subscribe to / poll: the layout's entities, then the extra ones."""
        ents = watched_entities(cfg)
        try:
            extra = self.extra_entities()
        except Exception:
            extra = []
        return ents + [e for e in extra if e not in ents]

    # -- output -----------------------------------------------------------------
    def _fetch_forecasts(self, entities: list[str]) -> Mapping[str, Any]:
        if self.reader is None:
            return {}
        return self.reader.forecasts(entities)

    def _forecasts(self, cfg: Config) -> dict[str, HighLow]:
        """Weather tiles' high/low: refreshed (rate-limited) only while HA answers."""
        ents = forecast_entities(cfg)
        if not ents or self.reader is None or self.ha_state != "ok":
            return self.forecasts.cached(ents)
        return self.forecasts.get(ents)

    def _publish(self, cfg: Config, states: Mapping[str, Mapping[str, Any] | None]) -> View:
        view = compute_view(cfg, states, self._forecasts(cfg))
        view[STATUS_KEY] = self.deck_status()
        self.on_view(view)
        for w in dimmer_warnings(cfg, states):  # once per message, not on every update
            if w not in self._dimmer_warned:
                self._dimmer_warned.add(w)
                logev(logging.WARNING, "dimmer can't dim", detail=w)
        if self.on_states is not None:
            try:
                self.on_states(states)
            except Exception:
                log.exception("on_states error")
        if cfg.notify_entity:
            self._check_notify(states.get(cfg.notify_entity))
        return view

    def _check_notify(self, st: Mapping[str, Any] | None) -> None:
        if _is_unavailable(st):
            return
        assert st is not None
        text = str(st.get("state") or "")
        if not text:
            return
        if not self._notify_seen:
            # The first value seen just establishes the baseline -- never fires on (re)connect.
            self._notify_seen = True
            self._notify_last = text
            return
        if text != self._notify_last:
            self._notify_last = text
            if self.on_notify:
                try:
                    self.on_notify(text)
                except Exception:
                    log.exception("on_notify error")

    # -- REST polling -----------------------------------------------------------
    def poll_once(self) -> View:
        cfg = self.get_cfg()
        ents = self.entities(cfg)
        states: dict[str, dict | None] = {}
        if ents and self.reader is not None:
            try:
                states = self.reader.fetch_all(ents)
            except HAAuthError as e:
                self._set_ha("auth", str(e))
            except HAUnreachable as e:
                self._set_ha("down", str(e))
            else:
                self._set_ha("ok", via="poll")
        return self._publish(cfg, states)

    # -- websocket ----------------------------------------------------------------
    def _ws_session(self, cfg: Config, token: str) -> None:
        """One websocket connection: auth, subscribe, follow changes until it drops.

        Returns when stopped or when the layout no longer watches anything; raises
        ``HAAuthError`` on a rejected token and ``OSError``/``WSError``/``ValueError`` on
        any other failure (connect, handshake, timeout, close, bad JSON).
        """
        ws = self.connect(ws_url(cfg.ha_url), timeout=cfg.ha_timeout,
                          verify_tls=cfg.ha_verify_tls)
        try:
            # A blocking read only ever waits for the rest of a frame HA already started.
            ws.sock.settimeout(max(cfg.ha_timeout, 5.0))
            try:
                ha_authenticate(ws, token)
            except HAAuthInvalid:
                raise HAAuthError("websocket auth_invalid") from None
            self._follow(ws)
        finally:
            self.live = False
            ws.close()

    def _follow(self, ws: Any) -> None:
        msg_id = 0
        sub_id: int | None = None
        ents: list[str] | None = None
        states: dict[str, dict | None] = {}
        have_initial = False
        missing_warned: set[str] = set()
        last_cfg: Config | None = None
        last_rx = time.monotonic()
        ping_at: float | None = None
        while not self.stop_event.is_set():
            cfg = self.get_cfg()
            want = self.entities(cfg)
            if want != ents:
                if sub_id is not None:
                    msg_id += 1
                    ws.send_json({"id": msg_id, "type": "unsubscribe_events",
                                  "subscription": sub_id})
                    logev(logging.INFO, "HA layout entities changed; resubscribing",
                          entities=len(want))
                if not want:
                    return  # nothing to watch: the poll loop idles until there is
                msg_id += 1
                sub_id = msg_id
                ws.send_json({"id": sub_id, "type": "subscribe_entities", "entity_ids": want})
                ents, states, have_initial = want, {e: None for e in want}, False
                self._notify_seen = False  # the initial event is a baseline, never a notify
            if have_initial and cfg is not last_cfg:
                last_cfg = cfg  # reloaded layout, same entities: re-render now
                self._publish(cfg, states)
            now = time.monotonic()
            if not ws.readable(self.TICK):
                if ping_at is None and now - last_rx >= self.WS_PING_AFTER:
                    msg_id += 1
                    ws.send_json({"id": msg_id, "type": "ping"})
                    ping_at = now
                elif ping_at is not None and now - ping_at >= self.WS_PONG_TIMEOUT:
                    raise WSError("no pong from HA")
                continue
            msg = ws.recv_json()
            last_rx, ping_at = time.monotonic(), None
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if kind == "result" and msg.get("id") == sub_id and not msg.get("success"):
                err = msg.get("error") or {}
                raise WSError(f"subscribe_entities failed: {err.get('code')} {err.get('message')}")
            if kind != "event" or msg.get("id") != sub_id:
                continue  # pong, unsubscribe result, events of an old subscription
            ev = msg.get("event") or {}
            apply_entities_event(states, ev)
            cfg = self.get_cfg()
            if not have_initial:
                have_initial = True
                self.live = True
                self.ws_sessions += 1
                for e in want:
                    if states.get(e) is None and e not in missing_warned:
                        missing_warned.add(e)
                        logev(logging.WARNING, "entity not found in HA", entity=e)
                logev(logging.INFO, "HA live updates on (websocket)", entities=len(want))
                self._ws_warned = False
                self._set_ha("ok", via="websocket")
            last_cfg = cfg
            self._publish(cfg, states)

    # -- loop -------------------------------------------------------------------
    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _token(self) -> str | None:
        if self.tokens is None:
            return self.reader.token if self.reader is not None else None
        tok = self.tokens.token
        if self.reader is not None:
            self.reader.token = tok or ""
        return tok

    def _auth_wait(self, cfg: Config) -> bool:
        """While in ``auth``: True = keep waiting; False = retry now (reloads the token)."""
        if self.ha_state != "auth":
            return False
        changed = self.tokens is not None and self.tokens.changed()
        if not changed and time.monotonic() - self._auth_at < cfg.auth_retry:
            return True
        if self.tokens is not None:
            self.tokens.load()
        logev(logging.INFO, "retrying HA with the token",
              reason="token file changed" if changed else "auth_retry")
        self._auth_at = time.monotonic()  # a failing retry waits a full period again
        return False

    def run(self) -> None:
        backoff = Backoff(self.WS_RETRY_MIN, self.WS_RETRY_MAX)
        next_ws = 0.0
        while not self.stop_event.is_set():
            cfg = self.get_cfg()
            try:
                if self.reader is None and self.tokens is None:  # HA not configured: dashes
                    self.poll_once()
                    self.stop_event.wait(cfg.poll_interval)
                    continue
                if self._auth_wait(cfg):
                    self._publish(cfg, {})  # keep a reloaded layout showing (as --)
                    self.stop_event.wait(self.TICK)
                    continue
                token = self._token()
                if not token:
                    self._set_ha("auth", self.tokens.error if self.tokens else "no token")
                    continue
                want_ws = cfg.state_source == "auto" and bool(cfg.ha_url)
                if want_ws and time.monotonic() >= next_ws and self.entities(cfg):
                    t0 = time.monotonic()
                    sessions = self.ws_sessions
                    dropped = False
                    try:
                        self._ws_session(cfg, token)
                    except HAAuthError as e:
                        self._set_ha("auth", str(e))
                        continue
                    except (OSError, WSError, ValueError) as e:
                        dropped = self.ws_sessions > sessions  # it was live, then died
                        self._notify_seen = False  # never fire on the reconnect's values
                        err = str(e) or type(e).__name__
                        # Poll at once: it tells "HA down" (one log line, tiles --) from
                        # "websocket only" (keep polling, retry the websocket later).
                        self.poll_once()
                        if self.ha_state == "ok" and not self._ws_warned and not dropped:
                            self._ws_warned = True
                            logev(logging.WARNING, "HA websocket unavailable; polling every "
                                  f"{cfg.poll_interval:g} s until it is back", error=err)
                        else:
                            logev(logging.DEBUG, "HA websocket failed", error=err)
                    if time.monotonic() - t0 > 60:
                        backoff.reset()  # it was up a good while: retry quickly
                    next_ws = time.monotonic() + backoff.next()
                    if dropped and self.ha_state == "ok":
                        logev(logging.INFO, "HA websocket dropped; polling until it reconnects",
                              retry_in_s=round(next_ws - time.monotonic(), 1))
                    continue
                t0 = time.monotonic()
                self.poll_once()
                wait = max(0.1, cfg.poll_interval - (time.monotonic() - t0))
                if want_ws:
                    wait = min(wait, max(0.1, next_ws - time.monotonic()))
                self.stop_event.wait(wait)
            except Exception:
                log.exception("state poll error")
                self.stop_event.wait(cfg.poll_interval)


# --------------------------------------------------------------------------
# Device link (adb forward + TCP with reconnect)
# --------------------------------------------------------------------------

class Backoff:
    def __init__(self, lo: float, hi: float, rng: Callable[[], float] = random.random) -> None:
        self.lo, self.hi, self.rng = lo, hi, rng
        self.cur = lo

    def reset(self) -> None:
        self.cur = self.lo

    def next(self) -> float:
        d = self.cur
        self.cur = min(self.hi, self.cur * 2)
        return d * (0.8 + 0.4 * self.rng())  # +-20% jitter


# adb.exe is a console program: without this, every call opens (and flashes) a console
# window when the bridge itself runs without one (pythonw / the tray app).
_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


# Decks whose device link is up right now, by adb serial. ``adb kill-server`` drops every
# device the server knows, so one deck's recovery must not restart adb under a linked deck.
_ADB_LINKED: set[str] = set()
_ADB_LINKED_LOCK = threading.Lock()


def adb_link_state(serial: str, up: bool) -> None:
    with _ADB_LINKED_LOCK:
        if up:
            _ADB_LINKED.add(serial)
        else:
            _ADB_LINKED.discard(serial)


def other_deck_linked(serial: str) -> bool:
    """Is a deck other than ``serial`` linked through adb right now?"""
    with _ADB_LINKED_LOCK:
        return any(s != serial for s in _ADB_LINKED)


def tcp_probe(serial: str, timeout: float = 1.0) -> bool:
    """Does ``host:port`` accept a TCP connection within ``timeout``?

    Checked before ``adb connect`` to a network deck. While its USB network is not up, the
    PC's SYNs go unanswered (no adapter for the deck's subnet; a 169.254/16 route of another
    adapter takes them) and ``adb connect`` hangs until its own long timeout. The probe
    fails within ``timeout`` instead.
    """
    host, _, port = serial.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


class AdbOfflineRecovery:
    """Unstick a deck that the adb server keeps reporting as ``offline``.

    Over USB networking the adb server sometimes marks the deck ``offline`` and never
    recovers on its own, although the deck still answers on its adb port; only a
    restart of the adb server brings it back. So: while offline, ask adb to
    ``reconnect offline`` on every attempt; once that has not helped for
    ``restart_after_s``, restart the adb server (and ``connect`` a network serial).
    Restarts back off (doubling, up to ``max_gap_s``) so an unplugged deck does not
    restart adb every minute under other adb users. A good forward resets it all.

    ``kill-server`` drops *every* device, so it is skipped while another deck is linked
    (``other_linked``): a network serial is then ``disconnect``-ed and ``connect``-ed on its
    own, which touches no other device.

    It also keeps an absent deck from flooding the log: the same forward error is logged
    once, then at most every ``repeat_log_s`` (with how often it repeated).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 restart_after_s: float = 60.0, max_gap_s: float = 900.0,
                 other_linked: Callable[[], bool] | None = None,
                 repeat_log_s: float = 300.0) -> None:
        self.clock = clock
        self.restart_after_s = restart_after_s
        self.max_gap_s = max_gap_s
        self.other_linked = other_linked
        self.repeat_log_s = repeat_log_s
        self.since: float | None = None       # first offline failure in this run
        self.next_restart: float | None = None
        self.gap = restart_after_s
        self._err: str | None = None          # the forward error logged last
        self._err_at = 0.0
        self._err_repeats = 0                 # repeats of it not logged since
        self.connected_at: float | None = None  # when adb_forward last connected this serial

    def ok(self) -> None:
        self.since = self.next_restart = self.connected_at = None
        self.gap = self.restart_after_s
        self._err = None
        self._err_repeats = 0

    def failed(self, err: str) -> bool:
        """Log one forward failure: a new error at once, the same one again only every
        ``repeat_log_s``. Returns whether it was logged as a warning."""
        now = self.clock()
        if err != self._err or now - self._err_at >= self.repeat_log_s:
            fields: dict[str, Any] = {"error": err[:200]}
            if err == self._err:
                fields["repeated"] = self._err_repeats
            logev(logging.WARNING, "adb forward failed", **fields)
            self._err, self._err_at, self._err_repeats = err, now, 0
            return True
        self._err_repeats += 1
        logev(logging.DEBUG, "adb forward failed", error=err[:200])
        return False

    def offline(self, exe: str, serial: str, runner: Callable[..., Any]) -> str:
        """Act on one offline failure; returns what it did: "reconnect", "restart" (the adb
        server) or "reset" (only this deck, as another one is linked)."""
        now = self.clock()
        if self.since is None:
            self.since = now
            self.next_restart = now + self.restart_after_s
        if self.next_restart is not None and now >= self.next_restart:
            self.gap = min(self.max_gap_s, self.gap * 2)
            self.next_restart = now + self.gap
            if self.other_linked is not None and self.other_linked():
                logev(logging.WARNING, "adb keeps the deck offline; another deck is linked, "
                      "so resetting only this one", offline_s=round(now - self.since))
                if ":" in serial:
                    self._run(runner, [exe, "disconnect", serial], timeout=5)
                    self._run(runner, [exe, "connect", serial], timeout=ADB_CONNECT_TIMEOUT_S)
                else:
                    self._run(runner, [exe, "reconnect", "offline"])
                return "reset"
            logev(logging.WARNING, "adb keeps the deck offline; restarting the adb server",
                  offline_s=round(now - self.since))
            self._run(runner, [exe, "kill-server"])
            self._run(runner, [exe, "start-server"])
            if ":" in serial:
                self._run(runner, [exe, "connect", serial])
            return "restart"
        self._run(runner, [exe, "reconnect", "offline"])
        return "reconnect"

    @staticmethod
    def _run(runner: Callable[..., Any], cmd: list[str], timeout: float = 15) -> Any:
        try:
            return runner(cmd, capture_output=True, text=True, timeout=timeout, **_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            logev(logging.WARNING, "adb recovery step failed", step=cmd[1], error=str(e))
            return None


# Once a network deck's adb port accepts TCP, ``adb connect`` answers within a second or two;
# a longer wait means it is not really there yet, and the next round tries again.
ADB_CONNECT_TIMEOUT_S = 5.0

# A connection adb_forward made less than this long ago is left to finish its handshake,
# not dropped as "stale offline" again.
ADB_HANDSHAKE_GRACE_S = 12.0
# How long adb_forward waits, after ``adb connect``, for the deck to become ready.
ADB_READY_WAIT_S = 3.0

_ADB_RECOVERY: dict[str, AdbOfflineRecovery] = {}


def adb_wait_ready(exe: str, serial: str, runner: Callable[..., Any],
                   timeout: float = ADB_READY_WAIT_S) -> bool:
    """``adb -s <serial> wait-for-device``, at most ``timeout`` s. Returns at once when the
    deck is ready (the usual case); False when it isn't within ``timeout``."""
    try:
        r = runner([exe, "-s", serial, "wait-for-device"], capture_output=True, text=True,
                   timeout=timeout, **_NO_WINDOW)
    except subprocess.TimeoutExpired:
        logev(logging.INFO, "deck not ready yet after adb connect", serial=serial,
              waited_s=timeout)
        return False
    except OSError:
        return False
    return r is not None and r.returncode == 0

# --------------------------------------------------------------------------
# Switching the deck off (the Windows app at PC shutdown, ``bridge.py deck-off``)
# --------------------------------------------------------------------------
# The GO 5000's adb shell is root. ``reboot -p`` does NOT work there: the power-off hangs and
# the watchdog reboots the deck (live test 2026-11-30). TomTom's own power menu (*Schakel uit*)
# asks Android for an orderly shutdown instead (ACTION_REQUEST_SHUTDOWN, handled by
# com.android.server.ShutdownActivity), and so does this. The person switches the deck on
# again with its power button (about 2 s). A deck switched off on purpose is not a fault: the
# forward loop waits for it quietly (no "offline" recovery, no adb restart) until
# the deck app says hello again (after POWER_OFF_GRACE_S), and status.json says
# ``powered_off`` so the apps don't warn about it.

_POWERED_OFF: dict[str, float] = {}  # adb serial ("" = the only deck) -> time.time() it went off
_POWERED_OFF_LOCK = threading.Lock()


def mark_powered_off(serial: str, when: float | None = None) -> None:
    with _POWERED_OFF_LOCK:
        _POWERED_OFF[serial] = time.time() if when is None else when


def powered_off(serial: str) -> bool:
    with _POWERED_OFF_LOCK:
        return serial in _POWERED_OFF


# Android needs a while to shut down: adb keeps answering and the deck app may still accept a
# connection for some seconds after ``reboot -p``. A real power-on (button + boot) takes longer
# than this, so a deck counts as back on only when it says hello after this many seconds.
POWER_OFF_GRACE_S = 90.0


def deck_said_hello(serial: str, now: float | None = None,
                    grace: float = POWER_OFF_GRACE_S) -> None:
    """The deck app connected and said hello: back on, unless that is the shutdown itself."""
    with _POWERED_OFF_LOCK:
        at = _POWERED_OFF.get(serial)
    if at is not None and (time.time() if now is None else now) - at >= grace:
        clear_powered_off(serial)


# A link that says hello and then stays up this long is a deck that is on, even when the hello
# came inside POWER_OFF_GRACE_S: a NAV4 sat-nav switched off and then replugged boots on the
# USB power (hello ~55 s after the switch-off, 2026-12-02 bridge.log; it does not boot by
# itself while the cable stays in), and a dying deck app never holds a link
# this long. Without this the deck stayed "switched off" for good: once its link dropped,
# adb_forward never reconnected it.
POWER_ON_LINK_S = 30.0


def deck_link_held(serial: str, since_hello_s: float, hold: float = POWER_ON_LINK_S) -> None:
    """The link that said hello has been up ``since_hello_s``: long enough means back on."""
    if since_hello_s >= hold:
        clear_powered_off(serial)


def clear_powered_off(serial: str) -> None:
    with _POWERED_OFF_LOCK:
        if _POWERED_OFF.pop(serial, None) is not None:
            logev(logging.INFO, "deck is back on", serial=serial or None)


SHUTDOWN_INTENT = ["am", "start", "-a", "android.intent.action.ACTION_REQUEST_SHUTDOWN",
                   "--ez", "android.intent.extra.KEY_CONFIRM", "false",
                   "-f", "0x10000000"]  # FLAG_ACTIVITY_NEW_TASK


NO_ROOT_OFF = "can't be switched off from the PC without root; use its power button"


def needs_root(out: str | None) -> bool:
    """``am``'s answer when the (non-root) adb shell lacks a system permission."""
    out = out or ""
    return "Permission Denial" in out or "requires android.permission." in out


def power_off_ok(results: Mapping[str, Mapping[str, Any]], all_decks: bool) -> bool:
    """Did deck-off do its job? Switching *every* deck off skips the ones that can't be
    switched off from the PC (no root) instead of failing on them; naming such a deck fails."""
    return all(r.get("ok") or (all_decks and r.get("unsupported")) for r in results.values())


def power_off_command(cfg: Config) -> list[str] | None:
    exe = shutil.which(cfg.adb_path) or (cfg.adb_path if Path(cfg.adb_path).is_file() else None)
    if exe is None:
        return None
    return [exe] + (["-s", cfg.adb_serial] if cfg.adb_serial else []) + ["shell", *SHUTDOWN_INTENT]


def deck_power_off(cfg: Config, runner: Callable[..., Any] = subprocess.run,
                   timeout: float = 3.0) -> dict[str, Any]:
    """Ask the deck for Android's orderly shutdown (``am start`` ACTION_REQUEST_SHUTDOWN, as
    TomTom's power menu does). Marks it switched off first, so the link drop that follows is
    expected. ``am start`` returns at once; a timeout (the device went away mid-call) counts as
    sent. Returns ``{"ok", "rc", "error"}``."""
    cmd = power_off_command(cfg)
    if cmd is None:
        logev(logging.WARNING, "deck power-off: adb not found", adb=cfg.adb_path)
        return {"ok": False, "rc": None, "error": "adb not found"}
    mark_powered_off(cfg.adb_serial)
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=timeout, **_NO_WINDOW)
    except subprocess.TimeoutExpired:
        logev(logging.INFO, "deck power-off sent (adb did not return)",
              serial=cfg.adb_serial or None)
        return {"ok": True, "rc": None, "error": ""}
    except OSError as e:
        clear_powered_off(cfg.adb_serial)
        logev(logging.WARNING, "deck power-off failed", error=str(e))
        return {"ok": False, "rc": None, "error": str(e)}
    err = (r.stderr or r.stdout or "").strip()[:200]
    if needs_root(r.stdout):
        # A stock phone (the HTC Desire Z): its adb shell is uid 2000, which may not ask for
        # a shutdown (android.permission.SHUTDOWN), and `reboot -p` needs root too.
        clear_powered_off(cfg.adb_serial)
        logev(logging.INFO, "deck power-off not possible: its adb shell is not root; "
              "switch it off with its power button", serial=cfg.adb_serial or None)
        return {"ok": False, "rc": r.returncode, "unsupported": True, "error": NO_ROOT_OFF}
    if "Error" in (r.stdout or "") or "Exception" in (r.stdout or ""):
        clear_powered_off(cfg.adb_serial)  # am refused the intent (it says so on stdout)
        logev(logging.WARNING, "deck power-off refused", output=(r.stdout or "").strip()[:200])
        return {"ok": False, "rc": r.returncode, "error": (r.stdout or "").strip()[:200]}
    if r.returncode != 0 and ("not found" in err or "offline" in err or "no devices" in err):
        clear_powered_off(cfg.adb_serial)  # it never got there: still a fault to report
        logev(logging.WARNING, "deck power-off failed", rc=r.returncode, error=err)
        return {"ok": False, "rc": r.returncode, "error": err}
    # rc 0 ("Starting: Intent ..."), or the shell dropped as the deck went down: sent
    logev(logging.INFO, "deck power-off", serial=cfg.adb_serial or None, rc=r.returncode)
    return {"ok": True, "rc": r.returncode, "error": err}


# Starting up: the GO 5000 needs about two minutes from its power button to the deck app's
# hello. adb answers well before that, so "adb sees the deck, no link yet, and Android has been
# up for less than BOOT_WINDOW_S" is a deck that is starting, not a fault. Android's own uptime
# tells a boot apart from a bridge restart or a deck app that is not running (both: a long
# uptime), so those still show as problems.
BOOT_WINDOW_S = 300.0
NOTIFY_BUSY_S = 10.0  # a notify banner shows ~6 s on the deck (MainActivity.BANNER_MS)
UPTIME_EVERY_S = 10.0  # at most one ``cat /proc/uptime`` per this many seconds, only while booting


def deck_uptime(cfg: Config, runner: Callable[..., Any] = subprocess.run,
                timeout: float = 5.0) -> float | None:
    """Seconds since the deck's Android started (``/proc/uptime``), or None."""
    exe = shutil.which(cfg.adb_path) or (cfg.adb_path if Path(cfg.adb_path).is_file() else None)
    if exe is None:
        return None
    cmd = [exe] + (["-s", cfg.adb_serial] if cfg.adb_serial else []) + ["shell", "cat /proc/uptime"]
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=timeout, **_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    try:
        return float((r.stdout or "").split()[0])
    except (IndexError, ValueError):
        return None


# --------------------------------------------------------------------------
# Starting the deck app when the deck connects (J31: a "simple" deck's app isn't started at
# boot; a fully set-up deck starts it itself, and this is its safety net)
# --------------------------------------------------------------------------

DECK_COMPONENT = "com.navdeck/.MainActivity"


class AppStarter:
    """``am start`` the deck app when adb sees the deck but its app doesn't link.

    Waits ``after_s`` from the moment adb first sees the deck (a running app links within a
    second or two; a deck that starts the app itself at boot gets the time to do so), starts
    it only once Android says it finished booting (``sys.boot_completed``), and at most every
    ``every_s`` while it still doesn't link. Never for a deck switched off on purpose.
    No device lock: like the forward and the overlay guard, a plain ``adb shell`` call.
    """

    def __init__(self, cfg: Config, runner: Callable[..., Any] = subprocess.run,
                 clock: Callable[[], float] = time.monotonic, after_s: float = 6.0,
                 every_s: float = 60.0) -> None:
        self.cfg, self.runner, self.clock = cfg, runner, clock
        self.after_s, self.every_s = after_s, every_s
        self.seen_at: float | None = None
        self.started_at: float | None = None
        self.starts = 0

    def reset(self) -> None:
        """The deck went away from adb, or its app linked."""
        self.seen_at = None

    def _shell(self, command: str, timeout: float = 10.0) -> str | None:
        exe = shutil.which(self.cfg.adb_path) or (
            self.cfg.adb_path if Path(self.cfg.adb_path).is_file() else None)
        if exe is None:
            return None
        cmd = [exe] + (["-s", self.cfg.adb_serial] if self.cfg.adb_serial else []) +             ["shell", command]
        try:
            r = self.runner(cmd, capture_output=True, text=True, timeout=timeout, **_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return (r.stdout or "") + (r.stderr or "") if r.returncode == 0 else None

    def tick(self) -> bool:
        """One round with adb seeing the deck and no link. True when it ran ``am start``."""
        now = self.clock()
        if self.seen_at is None:
            self.seen_at = now
            return False
        if now - self.seen_at < self.after_s or powered_off(self.cfg.adb_serial):
            return False
        if self.started_at is not None and now - self.started_at < self.every_s:
            return False
        booted = self._shell("getprop sys.boot_completed")
        if booted is None or booted.strip() != "1":
            return False
        self.started_at = now
        out = self._shell(f"am start -n {DECK_COMPONENT}") or ""
        self.starts += 1
        ok = "Error" not in out and "Exception" not in out
        logev(logging.INFO if ok else logging.WARNING,
              "deck app started (it didn't link)" if ok else "deck app could not be started",
              serial=self.cfg.adb_serial or None, output=None if ok else out.strip()[:200])
        return ok


def adb_forward(cfg: Config, runner: Callable[..., Any] = subprocess.run,
                recovery: AdbOfflineRecovery | None = None,
                probe: Callable[[str], bool] = tcp_probe) -> bool:
    """Run ``adb [-s serial] forward tcp:<port> tcp:<device_port>``.

    A deck stuck ``offline`` is handed to :class:`AdbOfflineRecovery` (one per serial).
    A network serial the adb server does not know (the deck was unplugged, or adb restarted)
    is ``connect``-ed, but only once its adb port answers a quick TCP ``probe``: a deck
    whose USB network is not up yet then costs a second, not ``adb connect``'s timeout.
    """
    exe = shutil.which(cfg.adb_path) or (cfg.adb_path if Path(cfg.adb_path).is_file() else None)
    if exe is None:
        logev(logging.WARNING, "adb not found; skipping forward", adb=cfg.adb_path)
        return False
    cmd = [exe]
    if cfg.adb_serial:
        cmd += ["-s", cfg.adb_serial]
    cmd += ["forward", f"tcp:{cfg.port}", f"tcp:{cfg.device_port}"]
    if recovery is None:
        serial = cfg.adb_serial
        recovery = _ADB_RECOVERY.setdefault(
            serial, AdbOfflineRecovery(other_linked=lambda: other_deck_linked(serial)))
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=15, **_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        logev(logging.WARNING, "adb forward failed", error=str(e))
        return False
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        if powered_off(cfg.adb_serial):  # switched off on purpose: no recovery, no warnings
            logev(logging.DEBUG, "deck is switched off; waiting for it", error=err[:200])
            return False
        recovery.failed(err)
        network = ":" in cfg.adb_serial
        if "offline" in err and not network:
            recovery.offline(exe, cfg.adb_serial, runner)
            return False
        if "offline" not in err and "not found" not in err:
            return False
        if not network:
            return False
        if not probe(cfg.adb_serial):
            if "offline" in err:
                # The deck's network is gone (screen off, unplugged): adb keeps the old
                # connection "offline" for a while; the usual recovery handles a stuck one.
                recovery.offline(exe, cfg.adb_serial, runner)
            else:
                logev(logging.DEBUG, "deck's adb port does not answer yet", serial=cfg.adb_serial)
            return False
        # The port answers. If adb still lists the old connection as "offline" (it takes
        # ~25 s to drop it after the deck's USB network went away, e.g. screen off), drop it
        # now instead of waiting: a woken deck relinks in a second, not half a minute.
        # But not a connection this function made moments ago: a just-woken deck can take a
        # few seconds to finish adb's handshake, and that one also shows as "offline".
        # Dropping it again every round restarted the handshake each time (3-4 rounds of
        # ~4.5 s after a wake, 2026-12-01 bridge.log).
        now = recovery.clock()
        fresh = recovery.connected_at is not None and             now - recovery.connected_at < ADB_HANDSHAKE_GRACE_S
        stale = "offline" in err and not fresh
        logev(logging.INFO, "deck's adb port answers; connecting", serial=cfg.adb_serial,
              stale=stale, handshaking=fresh or None)
        if not fresh:
            if stale:
                AdbOfflineRecovery._run(runner, [exe, "disconnect", cfg.adb_serial], timeout=5)
            c = AdbOfflineRecovery._run(runner, [exe, "connect", cfg.adb_serial],
                                        timeout=ADB_CONNECT_TIMEOUT_S)
            recovery.connected_at = now
            out = ((getattr(c, "stdout", "") or "") + (getattr(c, "stderr", "") or "")).strip()
            if c is None or c.returncode != 0 or "connected" not in out.lower()                     or "cannot" in out.lower() or "failed" in out.lower():
                logev(logging.INFO, "adb connect didn't take", output=out[:200] or None)
        # wait (briefly) for the handshake, so the forward below finds a ready device
        adb_wait_ready(exe, cfg.adb_serial, runner)
        r = AdbOfflineRecovery._run(runner, cmd)  # forward again now, not a round later
        if r is None or r.returncode != 0:
            ferr = ((getattr(r, "stderr", "") or getattr(r, "stdout", "") or "")
                    if r is not None else "timeout").strip()
            logev(logging.INFO, "adb forward after connect failed", error=ferr[:200])
            if "offline" in err and not fresh:  # stuck although the port answers: escalate
                recovery.offline(exe, cfg.adb_serial, runner)
            return False
    recovery.ok()
    logev(logging.DEBUG, "adb forward ok", host_port=cfg.port, device_port=cfg.device_port)
    return True


def adb_forward_any(cfg: Config, device_port: int,
                    runner: Callable[..., Any] = subprocess.run) -> int:
    """``adb -s <serial> forward tcp:0 tcp:<device_port>``: adb picks a free host port and
    prints it. A forward this deck already has to that port is reused (one per deck, not one
    per link). Returns the host port; raises OSError if adb can't."""
    exe = shutil.which(cfg.adb_path) or (cfg.adb_path if Path(cfg.adb_path).is_file() else None)
    if exe is None:
        raise OSError(f"adb not found ({cfg.adb_path})")
    try:
        r = runner([exe, "forward", "--list"], capture_output=True, text=True, timeout=10,
                   **_NO_WINDOW)
        for line in (r.stdout or "").splitlines():
            parts = line.split()  # "<serial> tcp:<host> tcp:<device>"
            if (len(parts) == 3 and parts[0] == cfg.adb_serial and parts[2] == f"tcp:{device_port}"
                    and parts[1].startswith("tcp:") and parts[1][4:].isdigit()):
                return int(parts[1][4:])
    except (OSError, subprocess.TimeoutExpired):
        pass
    cmd = [exe] + (["-s", cfg.adb_serial] if cfg.adb_serial else []) +         ["forward", "tcp:0", f"tcp:{device_port}"]
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=15, **_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OSError(f"adb forward failed: {e}") from None
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out.isdigit():
        raise OSError(f"adb forward failed: {(r.stderr or out).strip()[:200]}")
    logev(logging.DEBUG, "adb forward ok", host_port=int(out), device_port=device_port)
    return int(out)


_NO_MIC_GAIN: set[str] = set()  # adb serials without the GO 5000's codec control


def set_mic_gain(cfg: Config, runner: Callable[..., Any] = subprocess.run) -> bool:
    """Set the codec's capture gain (``TT Mic Gain``, 0..64: the GO 5000's) over adb.

    Per deck: ``[devices.<name>] mic_gain`` overrides ``[voice] mic_gain``; -1 skips this.

    It sits at 0, which makes the mic nearly silent (around -60 dBFS at desk distance);
    48 gives about -30 dBFS without clipping. The audio HAL leaves it alone once set, so
    once per device link is enough. See apps/android/README.md "Microphone".
    """
    if cfg.adb_serial in _NO_MIC_GAIN:
        return False
    exe = shutil.which(cfg.adb_path) or (cfg.adb_path if Path(cfg.adb_path).is_file() else None)
    if exe is None:
        return False
    cmd = [exe] + (["-s", cfg.adb_serial] if cfg.adb_serial else [])
    cmd += ["shell", f"alsa_amixer cset name='TT Mic Gain' {int(cfg.voice_mic_gain)}"]
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=10, **_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        logev(logging.WARNING, "mic gain not set", error=str(e))
        return False
    out = (r.stdout or "") + (getattr(r, "stderr", "") or "")
    if "alsa_amixer" in out and ("not found" in out or "permission denied" in out):
        # Not a GO 5000 (no alsa_amixer, or a non-root shell may not run it): its mic needs
        # no help. Said once per deck, then left alone.
        _NO_MIC_GAIN.add(cfg.adb_serial)
        logev(logging.INFO, "mic gain: this deck has no alsa_amixer for its shell, "
              "leaving its mic level alone", serial=cfg.adb_serial or None)
        return False
    low = out.lower()
    if "values=" not in out and any(w in low for w in ("cannot find", "not found", "invalid",
                                                        "no such", "unknown")):
        # alsa_amixer runs, but this unit's codec has no "TT Mic Gain" (another NAV4 model,
        # or another codec): the profile's mic_gain is the family default, not a promise.
        # Said once per deck, then left alone.
        _NO_MIC_GAIN.add(cfg.adb_serial)
        logev(logging.INFO, "mic gain: this deck's codec has no 'TT Mic Gain' control, "
              "leaving its mic level alone", serial=cfg.adb_serial or None,
              output=out.strip()[:120])
        return False
    ok = r.returncode == 0 and "values=" in (r.stdout or "")
    logev(logging.INFO if ok else logging.WARNING, "mic gain set" if ok else "mic gain not set",
          gain=cfg.voice_mic_gain)
    return ok


# Matches the device's `dumpsys window windows` focus line, e.g.
#   mCurrentFocus=Window{405fa288 com.navdeck/com.navdeck.MainActivity paused=false}
# or, for the unnamed TYPE_SYSTEM_ALERT overlay this guards against:
#   mCurrentFocus=Window{405d4360  paused=false}
# (two spaces -- no component name). Group 1 is empty only for that second shape.
_FOCUS_RE = re.compile(r"mCurrentFocus=Window\{[0-9a-fA-F]+\s*([^\s]*)\s+paused=")


def power_status(br: Any) -> dict[str, Any] | None:
    """The deck's last ``power`` report for status.json, with ``live``: reported on the link
    that is up now (false = from an earlier link, e.g. before the cable was pulled)."""
    p = getattr(br, "deck_power", None)
    if p is None:
        return None
    live = bool(getattr(br, "power_live", False)) and br.connected.is_set()
    return {**p, "live": live}


class StatusFile:
    """Writes the bridge's health to a small JSON file every ``INTERVAL`` seconds.

    Read by the Windows app's host (``navdeck_host``), which goes red when ``ts`` gets
    old -- so a crashed or stopped bridge shows up too, not just a lost link.
    Same meaning as the deck's traffic light: ``link`` = a device link is up,
    ``ha`` = ``ok``/``down``/``off`` as in the protocol's ``status`` message, or ``auth``
    when HA rejects the token or there is none (then ``token_file`` says where it is read).
    Written atomically (temp file + rename) so a reader never sees half a file.
    """

    INTERVAL = 2.0

    def __init__(self, path: Path, bridge: "Bridge", get_ha: Callable[[], str],
                 decks: list[tuple[str, "Bridge", Callable[[], str], "DeckSession | None"]]
                 | None = None, token_hint: str = "") -> None:
        self.path = path
        self.token_hint = token_hint  # where the token comes from; shown with ha == "auth"
        self.bridge = bridge
        self.get_ha = get_ha
        # Every deck this process serves. The top-level fields describe the first one, so
        # tray.ps1 (which knows nothing of decks) keeps working.
        self.decks = decks if decks is not None else []
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="status-file", daemon=True)

    def snapshot(self) -> dict[str, Any]:
        snap: dict[str, Any] = {"ts": round(time.time(), 1), "pid": os.getpid(),
                                "link": self.bridge.connected.is_set(), "ha": self.get_ha(),
                                "connections": self.bridge.connections,
                                # the deck's last power/screen report, kept while the link is
                                # down ("at" = when it came): a pulled cable ends the link too
                                "power": power_status(self.bridge),
                                "screen": getattr(self.bridge, "deck_screen", None),
                                "volume": getattr(self.bridge, "deck_volume", None)}
        if hasattr(self.bridge, "view_json"):
            snap["view"] = self.bridge.view_json()
        cfg = getattr(self.bridge, "cfg", None)
        if cfg is not None:
            snap["powered_off"] = powered_off(cfg.adb_serial)
        if hasattr(self.bridge, "booting"):
            snap["booting"] = self.bridge.booting()
        hello = self.bridge.deck_hello
        if hello is not None:  # what the deck can play, for the tray app's sound pickers
            caps = hello.get("caps", {})
            snap["deck"] = {"app": hello.get("app"), "sounds": caps.get("sounds", []),
                            "sound_defaults": caps.get("sound_defaults", {}),
                            "haptics": caps.get("haptics") is True,  # it can vibrate
                            "settings": hello.get("settings", {}),
                            "build": hello_build(hello)}
        if self.decks:
            devices = {}
            for name, br, get_ha, sess in self.decks:
                d = {"link": br.connected.is_set(), "ha": get_ha(),
                     "connections": br.connections,
                     "power": power_status(br),
                     "screen": getattr(br, "deck_screen", None),
                     "volume": getattr(br, "deck_volume", None)}
                if hasattr(br, "view_json"):
                    d["view"] = br.view_json()
                if getattr(br, "cfg", None) is not None:
                    d["powered_off"] = powered_off(br.cfg.adb_serial)
                if hasattr(br, "booting"):
                    d["booting"] = br.booting()
                if sess is not None:
                    d.update(sess.status())
                if callable(getattr(br, "activity", None)):
                    d["activity"] = br.activity()
                devices[name] = d
            snap["devices"] = devices
        if self.token_hint and (snap["ha"] == "auth" or any(
                d.get("ha") == "auth" for d in snap.get("devices", {}).values())):
            snap["token_file"] = self.token_hint  # a path or "HA_TOKEN", never the token
        return snap

    def write(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(self.snapshot()), encoding="utf-8")
            replace_retry(tmp, self.path)
        except OSError as e:
            logev(logging.DEBUG, "status file write failed", error=str(e))

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=3)
        try:
            self.path.unlink()  # clean exit: tray shows "bridge not running" at once
        except OSError:
            pass

    def run(self) -> None:
        while not self.stop_event.is_set():
            self.write()
            self.stop_event.wait(self.INTERVAL)


def resolve_status_file(cfg: Config) -> Path | None:
    if not cfg.status_file:
        return None
    p = Path(os.path.expandvars(cfg.status_file)).expanduser()
    if not p.is_absolute() and cfg.path is not None:
        p = cfg.path.parent / p
    return p


class ForegroundGuard:
    """Dismisses TomTom's own full-screen system-alert overlays that steal focus
    from the deck -- in practice, ``com.tomtom.pnd.systemapp``'s "Aangesloten op
    je computer" (connected to your computer / MyDrive Connect) screen, which
    `com.tomtom.pnd.navapp` triggers on its own whenever it notices the USB/adb
    link, unrelated to anything the deck app does. Runs only for decks with
    ``dismiss_overlays = true`` in their ``[devices.<name>]`` table. It renders as two unnamed,
    full-screen ``TYPE_SYSTEM_ALERT`` windows (not an Activity, so it never shows
    up in ``dumpsys activity``) and is dismissed the same way its own on-screen
    back-arrow icon dismisses it: a back-key press. This device has no hardware
    back button, but `adb shell input keyevent 4` reaches the overlay the same
    way the icon does (confirmed on-device) -- so this polls for it and presses
    back on its behalf, rather than needing any change to the overlay itself or
    to navapp (never touch navapp/systemui -- see android/README.md).

    Detection is narrow on purpose: it only acts when the focused window has no
    component name at all (the exact, confirmed shape of this one overlay), so
    it never presses back while navapp/systemui legitimately hold focus for any
    other reason.
    """

    POLL_INTERVAL = 5.0
    MAX_PRESSES = 3  # per detected episode -- give up rather than loop forever

    def __init__(self, cfg: Config, *, enabled: bool = True,
                 runner: Callable[..., Any] = subprocess.run) -> None:
        self.cfg = cfg
        self.enabled = enabled
        self.runner = runner
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.enabled:
            return
        self.thread = threading.Thread(target=self._run, name="foreground-guard", daemon=True)
        self.thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout)

    def _adb(self, *args: str) -> Any:
        exe = shutil.which(self.cfg.adb_path) or (self.cfg.adb_path if Path(self.cfg.adb_path).is_file() else None)
        if exe is None:
            return None
        cmd = [exe]
        if self.cfg.adb_serial:
            cmd += ["-s", self.cfg.adb_serial]
        cmd += list(args)
        try:
            return self.runner(cmd, capture_output=True, text=True, timeout=10, **_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            logev(logging.DEBUG, "foreground-guard adb call failed", error=str(e))
            return None

    def _blank_overlay_focused(self) -> bool:
        r = self._adb("shell", "dumpsys", "window", "windows")
        if r is None or getattr(r, "returncode", 1) != 0:
            return False
        m = _FOCUS_RE.search(r.stdout or "")
        return m is not None and m.group(1) == ""

    def _run(self) -> None:
        while not self.stop_event.wait(self.POLL_INTERVAL):
            if not self._blank_overlay_focused():
                continue
            logev(logging.INFO, "foreground overlay detected, dismissing")
            for attempt in range(1, self.MAX_PRESSES + 1):
                self._adb("shell", "input", "keyevent", "4")  # KEYCODE_BACK
                time.sleep(1.0)
                if not self._blank_overlay_focused():
                    logev(logging.INFO, "overlay dismissed", presses=attempt)
                    break
            else:
                logev(logging.WARNING, "overlay still focused after max back-presses",
                      presses=self.MAX_PRESSES)


class Bridge:
    """Owns the device link: reads button events, pushes tile/state lines.

    Pushes go out on the same TCP connection: a full resync right after every
    (re)connect, then only changed values, plus a full re-send every
    ``resend_interval`` seconds so the deck never marks tiles stale while the
    link is healthy.
    """

    LINK_UP_AFTER = 1.0  # s a silent connection must survive to count as a device link
    ADB_RETRY_S = 2.0  # s between adb forwards while adb can't see the deck

    def __init__(self, cfg: Config, dispatcher: Dispatcher, *, use_adb: bool | None = None,
                 reload_check: Callable[[], None] | None = None,
                 forward: Callable[[Config], bool] = adb_forward,
                 session: "DeckSession | None" = None,
                 uptime: Callable[[Config], float | None] | None = None) -> None:
        self.cfg = cfg
        self.dispatcher = dispatcher
        self.use_adb = cfg.adb_forward if use_adb is None else use_adb
        self.reload_check = reload_check
        self.forward = forward
        # the deck's Android uptime, read over adb while it is starting (see BOOT_WINDOW_S);
        # only with the real adb forward, so a test's fake forward never reaches a real deck
        self.uptime = uptime if uptime is not None else (
            deck_uptime if forward is adb_forward else None)
        # J31: start the deck app when adb sees the deck but its app doesn't link; again only
        # with the real adb forward (a test passes its own starter)
        self.app_starter: AppStarter | None = AppStarter(cfg)             if forward is adb_forward and self.use_adb else None
        self.adb_ok: bool | None = None  # the last adb forward worked (None: not tried)
        self._uptime: tuple[float, float] | None = None  # (uptime, time.time() it was read)
        self.session = session  # layout handling (hello / layout / layout_ack); None = legacy
        if session is not None:
            session.bridge = self
        self.stop_event = threading.Event()
        self.connected = threading.Event()  # set while a device link is up
        self.connections = 0  # number of links that came up
        self.resyncs = 0  # full resyncs sent
        # push state
        self._view: View = {}
        self._view_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._sock_lock = threading.Lock()
        self._sent: View = {}
        self._last_full = 0.0
        self._last_beat = 0.0
        # deck settings: the last ``hello`` the deck sent (kept while offline), and the sound
        # choice to push on every (re)connect; None = don't push (deck keeps its own)
        self.deck_hello: dict[str, Any] | None = None
        self.sound_settings: dict[str, str] | None = None
        self.haptics: bool | None = None  # None = never set: not sent, the deck keeps its own
        self.voice: Any = None  # assist.VoiceController, handles the deck's audio_* lines
        self.on_link_up: Callable[[], None] | None = None
        # screen: settings + night flag to the deck (BacklightControl); its reports back
        self.backlight = BL.BacklightControl(self.send_message)
        self.deck_power: dict[str, Any] | None = None  # last "power" report, kept offline
        self.power_live = False  # this link has reported power (deck_power is current)
        self.deck_screen: dict[str, Any] | None = None  # last "screen" report
        # the deck's sound volume (0..100): its last "volume" report, else its hello's
        # settings.volume; kept offline. The deck owns and keeps it (docs/protocol.md).
        self.deck_volume: dict[str, Any] | None = None
        self.dimmers: DM.DimmerControl | None = None  # the deck's dimmer fly-outs -> HA
        self.climates: CL.ClimateControl | None = None  # the deck's thermostat fly-outs -> HA
        self.cameras: CAM.CameraControl | None = None  # camera overlays (camera.py)
        self.pc: PC.PcControl | None = None  # type = "pc" keys (pcaction.py)
        self._camera_port: int | None = None  # host port of the deck's camera port (adb)
        # what the deck is doing, for the host's quiet-moment check before it updates the
        # deck's app (status.json devices.<name>.activity, ``activity()``): wall-clock times
        self.linked_at: float | None = None  # this link came up (None while down)
        self.input_at: float | None = None   # the deck's last input line (a touch did it)
        self.notify_at: float | None = None  # the last notify banner we pushed

    def stop(self) -> None:
        self.stop_event.set()

    # -- push ---------------------------------------------------------------
    def view_json(self) -> dict[str, dict[str, Any]]:
        """What the deck is told to show right now (status.json, the app's mirror)."""
        with self._view_lock:
            return view_json(self._view)

    def set_view(self, view: View) -> None:
        """Set what the deck should show (thread-safe) and push any changes."""
        with self._view_lock:
            self._view = dict(view)
        self.flush()

    def change_view(self, fn: Callable[[View], View]) -> None:
        """Change part of the view (``fn`` gets a copy and returns the new one), then push."""
        with self._view_lock:
            self._view = fn(dict(self._view))
        self.flush()

    def flush(self, full: bool = False) -> int:
        """Send changed (or, with ``full``, all) values. Returns lines sent."""
        with self._sock_lock:
            sock = self._sock
            if sock is None:
                return 0
            with self._view_lock:
                view = dict(self._view)
            now = time.monotonic()
            periodic = (self.cfg.resend_interval > 0 and self._sent
                        and now - self._last_full >= self.cfg.resend_interval)
            if full or periodic:
                self._sent = {}
            changes = [(k, v) for k, v in view.items() if k not in self._sent or self._sent[k] != v]
            if not changes:
                return 0
            data = "".join(view_line(k, v) for k, v in changes).encode("utf-8")
            if full:
                self.resyncs += 1  # counted before the send, so a reader never sees it lag
            try:
                sock.sendall(data)
            except OSError as e:
                logev(logging.WARNING, "push failed, dropping link", error=str(e))
                self._sent = {}
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return 0
            self._sent.update(changes)
            if full or periodic or len(changes) == len(view):
                self._last_full = now
            if full:
                logev(logging.INFO, "resync sent", items=len(changes))
            for (kind, ident), v in changes:
                level = logging.DEBUG if (full or periodic) else logging.INFO
                if kind == "tile":
                    logev(level, "push tile", id=ident, text=v)
                elif kind == "weather":
                    logev(level, "push weather", id=ident, icon=v.get("icon"), sub=v.get("sub"))
                elif kind == "status":
                    logev(level, "push status", id=ident, state=v)
                else:
                    logev(level, "push state", id=ident, active=bool(v))
            return len(changes)

    def heartbeat(self, now: float | None = None) -> bool:
        """Re-send the status line if ``heartbeat_interval`` has passed. Returns True if sent."""
        iv = self.cfg.heartbeat_interval
        now = time.monotonic() if now is None else now
        if iv <= 0 or now - self._last_beat < iv:
            return False
        with self._view_lock:
            value = self._view.get(STATUS_KEY)
        if value is None:
            return False
        with self._sock_lock:
            sock = self._sock
            if sock is None:
                return False
            try:
                sock.sendall(view_line(STATUS_KEY, value).encode("utf-8"))
            except OSError as e:
                logev(logging.WARNING, "heartbeat failed, dropping link", error=str(e))
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return False
        self._last_beat = now
        return True

    def send_message(self, msg: Mapping[str, Any]) -> bool:
        """Send one host->deck message now. Not queued: False if there is no link."""
        data = message_line(msg).encode("utf-8")
        with self._sock_lock:
            sock = self._sock
            if sock is None:
                return False
            try:
                sock.sendall(data)
            except OSError as e:
                logev(logging.WARNING, "send failed", type=msg.get("type"), error=str(e))
                return False
        return True

    def _send_message(self, msg: Mapping[str, Any], what: str) -> bool:
        if not self.send_message(msg):
            if self._sock is not None:
                logev(logging.WARNING, f"{what} push failed")
            return False
        return True

    def set_sound_settings(self, sounds: Mapping[str, str] | None) -> bool:
        """Remember the deck's sound choice and push it now if linked (else on connect).

        Returns True if a ``settings`` line went out now.
        """
        self.sound_settings = dict(sounds) if sounds is not None else None
        return self.push_settings()

    def set_haptics(self, on: bool | None) -> None:
        """Remember the deck's vibrate-on-press switch. Not pushed by itself: it goes out with
        the next ``push_settings`` (the settings watcher calls ``set_sound_settings`` right
        after), so one change in the Windows app is one ``settings`` line."""
        self.haptics = on if isinstance(on, bool) else None

    def deck_language(self) -> str:
        """Language for the deck's own UI text ("" = unknown, legacy config)."""
        if self.session is not None:
            return self.session.language()
        return self.cfg.language or ""

    def push_settings(self) -> bool:
        """Send the deck its ``settings``: sounds and haptics (when the tray app chose them)
        and language. Absent fields mean "unchanged" on the deck (docs/protocol.md)."""
        msg: dict[str, Any] = dict(self.sound_settings or {})
        if self.haptics is not None:
            msg["haptics"] = self.haptics
        lang = self.deck_language()
        if lang:
            msg["language"] = lang
        if not msg:
            return False
        if not self._send_message({"type": "settings", **msg}, "settings"):
            return False
        logev(logging.INFO, "push settings", **msg)
        return True

    def play_sound(self, sound: str) -> bool:
        """Ask the deck to play one of its sounds (preview). Never touches Home Assistant."""
        if not isinstance(sound, str) or not sound:
            return False
        if not self._send_message({"type": "play_sound", "sound": sound}, "play_sound"):
            logev(logging.WARNING, "play_sound dropped, no device link", sound=sound)
            return False
        logev(logging.INFO, "push play_sound", sound=sound)
        return True

    def backlight_command(self, action: Action) -> bool:
        """A ``type = "backlight"`` key: tell the deck (``backlight_set``)."""
        msg = BL.command_message(action.level, action.toggle)
        if not self._send_message(msg, "backlight_set"):
            logev(logging.WARNING, "backlight_set dropped, no device link")
            return False
        logev(logging.INFO, "push backlight_set", level=msg.get("level"),
              toggle=msg.get("toggle", False))
        return True

    def set_volume(self, level: Any) -> bool:
        """Set the deck's volume (0..100) now: a ``settings`` message with only ``volume``.
        One-shot, not repeated on reconnect: the deck keeps it, and its own slider may change
        it later. Never touches Home Assistant."""
        lvl = volume_level(level)
        if lvl is None:
            return False
        if not self._send_message({"type": "settings", "volume": lvl}, "settings"):
            logev(logging.WARNING, "volume dropped, no device link", volume=lvl)
            return False
        logev(logging.INFO, "push volume", volume=lvl)
        return True

    def _on_report(self, msg: Mapping[str, Any]) -> None:
        """A deck ``power`` / ``screen`` report (docs/protocol.md "Backlight and power"), or
        its ``volume``."""
        if msg.get("type") == "volume":
            v = parse_volume(msg)
            if v is None:
                return
            prev = self.deck_volume
            if prev is None or prev.get("level") != v["level"]:
                logev(logging.INFO, "deck volume", level=v["level"])
            self.deck_volume = v
            return
        if msg.get("type") == "power":
            p = BL.parse_power(msg)
            prev = self.deck_power
            if prev is None or prev.get("on_battery") != p["on_battery"]:
                logev(logging.WARNING if p["on_battery"] else logging.INFO,
                      "deck on battery" if p["on_battery"] else "deck power",
                      power=BL.describe_power(p), voltage_mv=p["voltage_mv"])
            elif p["low"] and not prev.get("low"):
                logev(logging.WARNING, "deck battery low", power=BL.describe_power(p))
            self.deck_power = p
            self.power_live = True
        else:
            s = BL.parse_screen(msg)
            prev = self.deck_screen
            if prev is None or (prev.get("level"), prev.get("reason")) != (s["level"], s["reason"]):
                logev(logging.INFO, "deck screen", level=s["level"], reason=s["reason"])
            self.deck_screen = s

    def camera_key(self, ev: "Event", action: Action) -> str:
        """A ``type = "camera"`` key: open its camera window on this deck (camera.py)."""
        if self.cameras is None:
            logev(logging.WARNING, "camera key, but cameras are off (--no-state)",
                  button=ev.button)
            return "off"
        return self.cameras.open_key(ev.button, action.data)

    def deck_info(self) -> CAM.DeckInfo:
        """For the camera overlay: link up?, caps.camera, caps.screen (from the hello)."""
        caps = (self.deck_hello or {}).get("caps") or {}
        scr = caps.get("screen")
        screen = None
        if (isinstance(scr, list) and len(scr) == 2
                and all(isinstance(v, int) and 64 <= v <= 4096 for v in scr)):
            screen = (scr[0], scr[1])
        return CAM.DeckInfo(linked=self.connected.is_set() and self._sock is not None,
                            camera=caps.get("camera") is True, screen=screen)

    def camera_stream(self) -> socket.socket:
        """A connection to the deck's camera port (device 127.0.0.1:7071): ``adb forward``
        of a free host port (asked once per link), or ``camera_host_port`` without adb."""
        if not self.use_adb:
            if not self.cfg.camera_host_port:
                raise OSError("no adb and no bridge.camera_host_port")
            return socket.create_connection((self.cfg.host, self.cfg.camera_host_port),
                                            timeout=3.0)
        if self._camera_port is None:
            self._camera_port = adb_forward_any(self.cfg, CAM.DEVICE_PORT)
        try:
            return socket.create_connection((self.cfg.host, self._camera_port), timeout=3.0)
        except OSError:
            self._camera_port = None  # forward again on the next try
            raise

    def activity(self, now: float | None = None) -> dict[str, Any]:
        """When the link came up, the deck's last input, and what keeps it busy right now
        (status.json ``devices.<name>.activity``; the host's app updater reads it).

        ``busy``: ``camera`` (a camera window is open), ``voice`` (a voice question is
        running), ``notify`` (a notification banner is up, NOTIFY_BUSY_S). The deck's own
        overlays (fly-outs, confirm, banners) all close themselves within ~10 s of the last
        touch, so "no input for a minute" covers them, also on old app builds.
        """
        now = time.time() if now is None else now
        busy = []
        if self.cameras is not None and self.cameras.shows:
            busy.append("camera")
        voice = self.voice
        if voice is not None and callable(getattr(voice, "busy", None)) and voice.busy():
            busy.append("voice")
        if self.notify_at is not None and now - self.notify_at < NOTIFY_BUSY_S:
            busy.append("notify")
        return {"linked_at": self.linked_at, "input_at": self.input_at, "busy": busy}

    def push_notify(self, text: str) -> bool:
        """Send a one-shot ``notify`` message now. Not queued: dropped if no link."""
        if self._sock is None:
            logev(logging.WARNING, "notify dropped, no device link", text=text)
            return False
        if not self.send_message({"type": "notify", "text": text,
                                  "ts": int(time.time() * 1000)}):
            logev(logging.WARNING, "notify push failed", text=text)
            return False
        self.notify_at = time.time()
        logev(logging.INFO, "push notify", text=text)
        return True

    # -- link ---------------------------------------------------------------
    def probe_boot(self, now: float | None = None) -> None:
        """Read the deck's uptime while adb sees it without a link (throttled)."""
        now = time.time() if now is None else now
        if not self.adb_ok or self.uptime is None:
            self._uptime = None
            return
        if self.connected.is_set():
            return
        if self._uptime is not None and now - self._uptime[1] < UPTIME_EVERY_S:
            return
        u = self.uptime(self.cfg)
        self._uptime = (u, now) if u is not None else None

    def booting(self, now: float | None = None) -> bool:
        """adb sees the deck, no link yet, and Android started less than BOOT_WINDOW_S ago."""
        if self.connected.is_set() or not self.adb_ok or self._uptime is None:
            return False
        up, at = self._uptime
        return up + ((time.time() if now is None else now) - at) < BOOT_WINDOW_S

    def run(self) -> None:
        backoff = Backoff(self.cfg.backoff_min, self.cfg.backoff_max)
        while not self.stop_event.is_set():
            if self.use_adb:
                was_ok = self.adb_ok
                self.adb_ok = bool(self.forward(self.cfg))
                if self.adb_ok and not was_ok:
                    backoff.reset()  # adb just found the deck: its app may follow any second
                self.probe_boot()
            alive = self._session()
            if self.stop_event.is_set():
                break
            if alive:
                backoff.reset()
            if self.app_starter is not None:
                if alive or not self.adb_ok:
                    self.app_starter.reset()
                else:
                    self.app_starter.tick()
            delay = backoff.next()
            if self.use_adb and not self.adb_ok:
                # adb can't see the deck (unplugged, or its USB network still coming up). A
                # forward is cheap, so look again on a short steady beat instead of backing
                # off: a replugged deck then links within seconds.
                delay = min(delay, self.ADB_RETRY_S)
            logev(logging.INFO if alive else logging.DEBUG, "reconnecting", in_s=round(delay, 2))
            self.stop_event.wait(delay)

    def _session(self) -> bool:
        """One connection. Returns True if it was a real device link.

        With ``adb forward`` the host port accepts connections even when no
        device (or no deck binary) is attached; adb then closes them at once.
        A link therefore counts as up once a line arrives or once it has stayed
        open for LINK_UP_AFTER seconds.
        """
        addr = (self.cfg.host, self.cfg.port)
        where = f"{addr[0]}:{addr[1]}"
        try:
            sock = socket.create_connection(addr, timeout=self.cfg.connect_timeout)
        except OSError as e:
            logev(logging.DEBUG, "connect failed", addr=where, error=str(e))
            return False
        up = False
        t0 = time.monotonic()
        self._hello_mono = None  # when this link said hello (deck_link_held)
        reader = LineReader()
        with sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.settimeout(0.5)  # wake regularly to honour stop() and resend timers
            logev(logging.DEBUG, "tcp connected", addr=where)
            with self._sock_lock:
                self._sock = sock
                self._sent = {}
            self.flush(full=True)
            self.push_settings()
            self.power_live = False
            self.backlight.on_connect()
            if self.session:
                self._hook("on_connect")
            while not self.stop_event.is_set():
                if not up and time.monotonic() - t0 >= self.LINK_UP_AFTER:
                    up = self._link_up(where)
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    self.flush()  # periodic re-send, if due
                    self.heartbeat()
                    self._check_held()
                    self.backlight.check()  # the night window may have opened or closed
                    if self.session:
                        self._hook("tick")
                    continue
                except OSError as e:
                    logev(logging.WARNING, "link error", error=str(e))
                    break
                if not data:
                    break
                for line in reader.feed(data):
                    if not up:
                        up = self._link_up(where)
                    self._handle_line(line)
                self.heartbeat()  # also when the deck is chatty and recv never times out
                self._check_held()
                if self.session:
                    self._hook("tick")
            with self._sock_lock:
                self._sock = None
                self._sent = {}
        self.backlight.on_disconnect()
        if self.cameras is not None:
            self.cameras.on_disconnect()
        self._camera_port = None  # forward again next time (the deck may have rebooted)
        if self.session:
            self._hook("on_disconnect")
        self.connected.clear()
        self.linked_at = None
        if up and self.use_adb:
            adb_link_state(self.cfg.adb_serial, False)
        if up:
            logev(logging.WARNING, "device link down")
        return up

    def _check_held(self) -> None:
        """A deck marked switched off whose hello link has held: it is on (deck_link_held)."""
        at = getattr(self, "_hello_mono", None)
        if at is None or not powered_off(self.cfg.adb_serial):
            return
        since = time.monotonic() - at
        deck_link_held(self.cfg.adb_serial, since)
        if not powered_off(self.cfg.adb_serial):
            self._hello_mono = None

    def _hook(self, name: str, *args: Any) -> None:
        """Call the layout session; a bug there must never take the device link down."""
        if self.session is None:
            return
        try:
            getattr(self.session, name)(*args)
        except Exception:
            log.exception("layout session error", extra={"fields": {"hook": name}})

    def _link_up(self, where: str) -> bool:
        self.connections += 1
        self.linked_at = round(time.time(), 1)
        self.input_at = None
        self.connected.set()
        if self.use_adb:
            adb_link_state(self.cfg.adb_serial, True)
        logev(logging.INFO, "device link up", addr=where)
        if self.on_link_up is not None:
            threading.Thread(target=self.on_link_up, name="link-up", daemon=True).start()
        return True

    def _input(self) -> None:
        """A line a touch on the deck caused (a key, a fader, the microphone, the camera
        window): the deck isn't idle (``activity``)."""
        self.input_at = round(time.time(), 1)

    def _handle_line(self, line: bytes) -> None:
        try:
            ev = parse_event(line)
        except ParseError as e:
            logev(logging.WARNING, "bad event line", error=str(e),
                  line=line[:120].decode("utf-8", "replace"))
            return
        if ev is None:
            if line.startswith(b'{"type":"audio'):  # deck microphone, docs/protocol.md "Voice"
                self._input()
                if self.voice is not None:
                    try:
                        self.voice.handle(json.loads(line))
                    except (ValueError, AttributeError) as e:
                        logev(logging.WARNING, "bad voice line", error=str(e))
                return
            if line.startswith(b'{"type":"camera"'):  # docs/protocol.md "Camera overlay"
                self._input()
                try:
                    cmsg = json.loads(line)
                except ValueError:
                    cmsg = None
                if isinstance(cmsg, dict) and self.cameras is not None:
                    self.cameras.on_deck(cmsg)
                return
            report = parse_report(line)
            if report is not None:
                self._on_report(report)
                return
            dim = parse_dimmer_line(line)
            if dim is not None:
                self._input()
                if self.reload_check:
                    self.reload_check()
                if self.dimmers is None:
                    logev(logging.WARNING, "dimmer line, but no dimmer control", id=dim.get("id"))
                else:
                    what = self.dimmers.handle(dim)
                    logev(logging.DEBUG, "dimmer", id=dim.get("id"), level=dim.get("level"),
                          on=dim.get("on"), kelvin=dim.get("kelvin"), rgb=dim.get("rgb"),
                          final=dim.get("final"), result=what)
                return
            clim = parse_climate_line(line)
            if clim is not None:
                self._input()
                if self.reload_check:
                    self.reload_check()
                if self.climates is None:
                    logev(logging.WARNING, "climate line, but no climate control",
                          id=clim.get("id"))
                else:
                    what = self.climates.handle(clim)
                    logev(logging.INFO, "thermostat", id=clim.get("id"),
                          **{k: clim[k] for k in ("target", *CL.KINDS) if k in clim},
                          result=what)
                return
            hello = parse_hello(line)
            if hello is not None:
                self.deck_hello = hello  # sounds for the tray app; layouts go to the session
                deck_said_hello(self.cfg.adb_serial)
                self._hello_mono = time.monotonic()
                lvl = volume_level(hello["settings"].get("volume"))
                if lvl is not None:  # its "volume" report follows; this covers older order
                    self.deck_volume = {"level": lvl, "at": round(time.time(), 1)}
                if self.session is None:
                    logev(logging.INFO, "deck hello", app=hello.get("app"),
                          sounds=len(hello["caps"]["sounds"]))
            msg = parse_message(line)
            if msg is not None and self.session is not None:
                self._hook("on_message", msg)
            elif hello is None and line.strip():
                logev(logging.DEBUG, "non-button message ignored",
                      line=line[:120].decode("utf-8", "replace"))
            return
        self._input()
        if self.reload_check:
            self.reload_check()
        logev(logging.INFO, "event", button=ev.button, event=ev.event, dev_ts=ev.ts,
              **({"confirmed": True} if ev.confirmed else {}))
        self.dispatcher.submit(ev)


# --------------------------------------------------------------------------
# Layouts on a live link: hello / layout / layout_ack (docs/layouts.md)
# --------------------------------------------------------------------------

class DeckSession:
    """One deck's config, layout and layout handshake.

    - ``desired``: host settings + the layout assigned to this deck (decks.json, else
      bridge.toml), text resolved to the deck's language.
    - ``active``: what button presses are mapped with -- the layout the deck has confirmed
      (``layout_ack``) or reported (``hello``). It only switches to ``desired`` once the deck
      acknowledges it, so a press during a switch never fires the other layout's action.

    The bridge's link thread calls :meth:`on_connect`, :meth:`on_message`, :meth:`tick` and
    :meth:`on_disconnect`. Reloads (bridge.toml, the layout file, decks.json) are picked up by
    :meth:`refresh`, which also runs on every event and poll.
    """

    HELLO_WAIT = 2.0  # s to wait for a hello before treating the deck as an old app

    def __init__(self, host_path: Path, name: str | None = None, *,
                 icons: set[str] | None = None,
                 overrides: Callable[[Config], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.host_path = host_path
        self.icons = L.known_icons() if icons is None else icons
        self.overrides = overrides
        self.clock = clock
        self._lock = threading.RLock()
        self._stamp: tuple[Any, ...] | None = None
        self.host = load_host(host_path)
        self.name = self.host.device(name).name
        self.store = DeckStore(self.host.decks_file)
        self.lang_override: str | None = None  # the tray app's language; see deck_language()
        self.desired = self._build()
        self.active = self.desired
        self.mapper = Mapper(self.active)
        self.bridge: Bridge | None = None
        self.error = ""
        self._reset_link()

    # -- config --------------------------------------------------------------
    @property
    def legacy(self) -> bool:
        return self.host.legacy

    def _layout_path(self) -> Path | None:
        if self.host.legacy or not self.desired_id():
            return None
        return L.library(self.host.layouts_dir).get(self.desired_id())

    def desired_id(self) -> str:
        return assigned_layout(self.host, self.host.devices[self.name], self.store)

    def _mtimes(self) -> tuple[Any, ...]:
        def mt(p: Path | None) -> float | None:
            try:
                return p.stat().st_mtime if p else None
            except OSError:
                return None
        # decks.json is compared by value (assigned layout + language), not by mtime: this
        # session writes it too (reported/caps), and its own writes must neither trigger a
        # rebuild nor hide a deploy that landed in the same instant.
        try:
            dev = self.host.devices.get(self.name)
            lang = deck_language(self.host, dev, self.store, self.lang_override) if dev else ""
            return (mt(self.host_path), mt(local_config_path(self.host_path)),
                    self.desired_id(), lang, mt(self._layout_path()))
        except OSError:
            return self._stamp or ()  # decks.json unreadable right now: "no change"

    def _build(self, layout_id: str | None = None) -> Config:
        """Config for ``layout_id`` (default: the assigned layout) on this deck."""
        self._stamp = self._mtimes()
        dev = self.host.devices[self.name]
        if self.host.legacy:
            cfg = deck_config(self.host, dev, None, "")
        else:
            lid = layout_id or self.desired_id()
            if not lid:
                raise ConfigError(f"deck {self.name!r} has no layout: set devices.{self.name}"
                                  ".layout or run `bridge.py deploy <layout> --device "
                                  f"{self.name}`")
            lay = load_deck_layout(self.host, lid, self.icons)
            for w in lay.warnings:
                logev(logging.WARNING, "layout warning", layout=lid, warning=w)
            cfg = deck_config(self.host, dev, lay,
                              deck_language(self.host, dev, self.store, self.lang_override))
        if self.overrides:
            self.overrides(cfg)
        return cfg

    def current_cfg(self) -> Config:
        self.refresh()
        return self.mapper.cfg

    def set_language_override(self, lang: str | None) -> None:
        """The tray app's language (``None`` = none): re-resolves the layout text and, when
        that changes the language, re-pushes the layout and tells the deck (``settings``)."""
        with self._lock:
            if lang == self.lang_override:
                return
            self.lang_override = lang
            logev(logging.INFO, "language override", device=self.name, language=lang or None)
        self.refresh()

    def language(self) -> str:
        """The deck's language right now (layout text and the deck's own UI text)."""
        return "" if self.host.legacy else (self.desired.language or "")

    def refresh(self) -> None:
        """Pick up edits to bridge.toml, the layout file or decks.json."""
        with self._lock:
            if self._mtimes() == self._stamp:
                return
            try:
                self.host = load_host(self.host_path)
                if self.name not in self.host.devices:
                    raise ConfigError(f"deck {self.name!r} is no longer in {self.host_path.name}")
                new = self._build()
            except (ConfigError, OSError) as e:
                self._stamp = self._mtimes()
                logev(logging.ERROR, "config reload failed, keeping the old one",
                      device=self.name, error=str(e))
                return
            old, self.desired = self.desired, new
            if new.language != old.language and self.bridge is not None:
                self.bridge.push_settings()  # the deck's own text follows at once
            if self.host.legacy or (new.layout_id, new.layout_rev) == (
                    self.active.layout_id, self.active.layout_rev):
                if (new.buttons, new.tiles, new.notify_entity) != (
                        old.buttons, old.tiles, old.notify_entity):
                    logev(logging.INFO, "config reloaded", device=self.name,
                          buttons=len(new.buttons), tiles=len(new.tiles))
                self._activate(new)
            else:
                logev(logging.INFO, "layout changed", device=self.name, layout=new.layout_id,
                      rev=new.layout_rev, language=new.language)
                self._maybe_push()

    def _activate(self, cfg: Config) -> None:
        self.active = cfg
        self.mapper.update_config(cfg)
        if self.bridge is not None:
            self.bridge.cfg = cfg

    # -- link ----------------------------------------------------------------
    def _reset_link(self) -> None:
        self.hello: dict[str, Any] | None = None
        self.connected_at: float | None = None
        self.pushed: tuple[str, str] | None = None
        self.pending: Config | None = None
        self.reported: tuple[str, str] | None = None

    def on_connect(self) -> None:
        with self._lock:
            self._reset_link()
            self.connected_at = self.clock()

    def on_disconnect(self) -> None:
        with self._lock:
            self._reset_link()

    def tick(self) -> None:
        self.refresh()
        with self._lock:
            try:
                self._maybe_push()
            except OSError as e:
                logev(logging.WARNING, "layout check failed, retrying", device=self.name,
                      error=str(e))
                self.pushed = None

    def on_message(self, msg: Mapping[str, Any]) -> None:
        kind = msg.get("type")
        with self._lock:
            if kind == "hello":
                self._on_hello(msg)
            elif kind == "layout_ack":
                self._on_ack(msg)

    def _on_hello(self, msg: Mapping[str, Any]) -> None:
        self.hello = dict(msg)
        lid, rev = str(msg.get("layout") or ""), str(msg.get("rev") or "")
        self.reported = (lid, rev)
        caps = msg.get("caps") if isinstance(msg.get("caps"), dict) else None
        logev(logging.INFO, "deck hello", device=self.name, app=msg.get("app"),
              proto=msg.get("proto"), layout=lid or None, rev=rev or None)
        fields: dict[str, Any] = {"reported": {
            "layout": lid, "rev": rev, "app": msg.get("app"),
            "app_version": msg.get("app_version"), "proto": msg.get("proto"),
            "build": hello_build(msg), "at": round(time.time(), 1)}}
        if caps:
            fields["caps"] = caps  # kept while the deck is offline: the layout editor needs it
        self._store(**fields)
        if self.legacy:
            return
        if (lid, rev) == (self.desired.layout_id, self.desired.layout_rev):
            self._activate(self.desired)
        elif lid and lid != self.active.layout_id and lid in L.library(self.host.layouts_dir):
            try:  # map presses with what the deck is really showing until it takes ours
                self._activate(self._build(lid))
            except ConfigError as e:
                logev(logging.WARNING, "can't load the deck's current layout", device=self.name,
                      layout=lid, error=str(e))
        self._maybe_push()

    def _on_ack(self, msg: Mapping[str, Any]) -> None:
        key = (str(msg.get("id") or ""), str(msg.get("rev") or ""))
        if not msg.get("ok"):
            self.error = f"deck refused layout {key[0]}: {msg.get('error') or 'no reason given'}"
            logev(logging.ERROR, "layout refused by deck", device=self.name, layout=key[0],
                  rev=key[1], error=msg.get("error"))
            self._store(error=self.error)
            return
        self.reported = key
        self.error = ""
        self._store(reported={"layout": key[0], "rev": key[1],
                              "app": (self.hello or {}).get("app"),
                              "app_version": (self.hello or {}).get("app_version"),
                              "proto": (self.hello or {}).get("proto"),
                              "build": hello_build(self.hello),
                              "at": round(time.time(), 1)}, error=None)
        if self.pending is not None and key == (self.pending.layout_id, self.pending.layout_rev):
            self._activate(self.pending)
            self.pending = None
            logev(logging.INFO, "layout active", device=self.name, layout=key[0], rev=key[1])
            if self.bridge is not None:
                self.bridge.flush(full=True)

    def _maybe_push(self) -> None:
        if self.legacy or self.bridge is None or self.connected_at is None:
            return
        target = (self.desired.layout_id, self.desired.layout_rev)
        if self.reported == target:
            if (self.active.layout_id, self.active.layout_rev) != target:
                self._activate(self.desired)
            return
        if self.pushed == target:
            return  # once per connection and rev: a refused layout isn't retried in a loop
        if self.hello is None and self.clock() - self.connected_at < self.HELLO_WAIT:
            return  # give the deck a moment to say which layout it has
        caps = (self.hello or {}).get("caps") or self.store.deck(self.name).get("caps")
        self.pushed = target
        try:
            lay = load_deck_layout(self.host, target[0], self.icons)
        except ConfigError as e:
            logev(logging.ERROR, "layout not pushed", device=self.name, error=str(e))
            return
        problems = L.check_caps(lay, caps if isinstance(caps, dict) else None)
        if problems:
            self.error = f"layout {target[0]} doesn't fit this deck: {'; '.join(problems)}"
            logev(logging.ERROR, "layout not pushed", device=self.name, layout=target[0],
                  error=self.error)
            self._store(error=self.error)
            return
        msg = {"type": "layout", "id": target[0], "rev": target[1],
               "spec": self.desired.layout_spec}
        if self.bridge.send_message(msg):
            self.pending = self.desired
            logev(logging.INFO, "layout pushed", device=self.name, layout=target[0],
                  rev=target[1], language=self.desired.language,
                  old_deck=self.hello is None or None)

    def _store(self, **fields: Any) -> None:
        try:
            self.store.update_deck(self.name, **fields)
        except OSError as e:
            logev(logging.WARNING, "decks.json write failed", error=str(e))

    def status(self) -> dict[str, Any]:
        rep = self.reported or ("", "")
        return {"layout": self.desired.layout_id or None, "rev": self.desired.layout_rev or None,
                "language": self.desired.language or None,
                "reported_layout": rep[0] or None, "reported_rev": rep[1] or None,
                "active_layout": self.active.layout_id or None, "error": self.error or None,
                "build": hello_build(self.hello)}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

class DeckSettingsWatcher:
    """Feeds the tray app's choices to the deck without a bridge restart.

    - ``settings_path``: a JSON file with ``notify_sound``/``click_sound``/``haptics``/
      ``language`` and the ``backlight_*`` keys (the
      tray app's own settings.json; other keys are ignored). Re-read when its mtime changes and
      pushed as a ``settings`` message; a missing file means "deck defaults". ``language``,
      when present, overrides every deck's language (``deck_language``): the layout is
      re-pushed in it and the deck's own text follows.
    - ``play_path``: a one-shot request file ``{"sound": "...", "ts": <unix s>}`` and/or
      ``{"volume": 0..100, "ts": ...}``. The bridge reads it, deletes it and sends
      ``play_sound`` (to one deck) / a ``settings`` with only ``volume`` (to every deck);
      requests older than ``MAX_PLAY_AGE`` (e.g. left over from before a restart) are dropped.
      The volume is one-shot on purpose, not a key of ``settings_path``: the deck owns it (its
      slider), so a value re-sent on every reconnect would undo the slider.

    ``bridge`` may be one Bridge or a list (one per deck): settings go to every deck, a
    preview to the first one that is linked.
    """

    INTERVAL = 0.3
    MAX_PLAY_AGE = 10.0
    _UNREAD = object()

    def __init__(self, bridge: "Bridge | list[Bridge]", settings_path: Path | None,
                 play_path: Path | None, clock: Callable[[], float] = time.time) -> None:
        self.bridges = list(bridge) if isinstance(bridge, (list, tuple)) else [bridge]
        self.bridge = self.bridges[0]
        self.settings_path = settings_path
        self.play_path = play_path
        self.clock = clock
        self._mtime: Any = self._UNREAD  # None = file missing
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="deck-settings", daemon=True)

    def check(self) -> None:
        """One poll of both files (testable without the thread)."""
        self._check_settings()
        self._check_play()

    def _check_settings(self) -> None:
        if self.settings_path is None:
            return
        try:
            m: float | None = self.settings_path.stat().st_mtime
        except OSError:
            m = None
        if m == self._mtime:
            return
        raw: Any = {}
        if m is not None:
            try:
                raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                logev(logging.DEBUG, "deck settings unreadable, retrying", error=str(e))
                return  # mid-write: leave _mtime so the next poll reads it again
        self._mtime = m
        lang = language_from(raw)
        for b in self.bridges:
            session = getattr(b, "session", None)
            if session is not None:
                session.set_language_override(lang)
            pc = getattr(b, "pc", None)
            if pc is not None:
                pc.set_app_on(pc_keys_from(raw))  # the owner's switch, live
            set_haptics = getattr(b, "set_haptics", None)
            if set_haptics is not None:
                set_haptics(haptics_from(raw))  # before the push below, which carries it
            b.set_sound_settings(sound_settings_from(raw))
            bl = getattr(b, "backlight", None)
            if bl is not None:
                bl.set_settings(BL.settings_from(raw))

    def _check_play(self) -> None:
        if self.play_path is None:
            return
        try:
            raw = json.loads(self.play_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            return  # mid-write; next poll
        try:
            self.play_path.unlink()
        except OSError:
            pass
        if not isinstance(raw, dict):
            return
        try:
            age = self.clock() - float(raw.get("ts", 0))
        except (TypeError, ValueError):
            age = float("inf")
        if age > self.MAX_PLAY_AGE:
            logev(logging.INFO, "stale play request dropped", age_s=round(age, 1))
            return
        if "volume" in raw:  # the tray app set the deck's volume: every deck, once
            for b in self.bridges:
                b.set_volume(raw.get("volume"))
        if raw.get("deck_off"):  # the Windows app switched the deck(s) off (or asks us to)
            for b in self.bridges:
                cfg = getattr(b, "cfg", None)
                if cfg is None:
                    continue
                decks = raw.get("decks")  # the ones the app really switched off
                if isinstance(decks, list) and getattr(cfg, "device", "") not in decks:
                    continue
                if raw.get("done"):
                    mark_powered_off(cfg.adb_serial)
                else:
                    deck_power_off(cfg)
        bl = raw.get("backlight")
        if isinstance(bl, dict):  # the Windows app's "wake the screen" ({"level": null})
            lvl = bl.get("level")
            lvl = lvl if isinstance(lvl, int) and not isinstance(lvl, bool) else None
            for b in self.bridges:
                if getattr(getattr(b, "connected", None), "is_set", lambda: False)():
                    b.backlight_command(Action("backlight", level=lvl))
        cam = raw.get("camera")
        if isinstance(cam, str) and cam:  # the Windows app's "Test camera" (or bridge.py camera)
            dev = raw.get("device")
            done = 0
            for b in self.bridges:
                ctl = getattr(b, "cameras", None)
                if ctl is None or (dev and getattr(b.cfg, "device", "") != dev):
                    continue
                if ctl.trigger(cam, reason="test", manual=True) in ("shown", "extended"):
                    done += 1
            if not done:
                logev(logging.WARNING, "camera test: no linked deck can show it", camera=cam,
                      device=dev or None)
        ctest = raw.get("camera_test")
        if isinstance(ctest, dict):  # the app's camera page: Test, as set there (maybe unsaved)
            try:
                spec = CAM.parse_camera("test", {**ctest, "trigger": "binary_sensor.test"})
            except CAM.CameraConfigError as e:
                logev(logging.WARNING, "camera test: bad camera", error=str(e))
                spec = None
            done = 0
            for b in self.bridges if spec is not None else []:
                ctl = getattr(b, "cameras", None)
                if ctl is None or (raw.get("device") and
                                   getattr(b.cfg, "device", "") != raw.get("device")):
                    continue
                if ctl.trigger("test", reason="test", manual=True, spec=spec) in (
                        "shown", "extended"):
                    done += 1
            if spec is not None and not done:
                logev(logging.WARNING, "camera test: no linked deck can show it",
                      entity=spec.entity)
        key = raw.get("camera_key")
        if isinstance(key, str) and key:  # a camera key's action without a tap (tests)
            for b in self.bridges:
                if raw.get("device") and getattr(b.cfg, "device", "") != raw.get("device"):
                    continue
                bm = b.cfg.buttons.get(key) if getattr(b, "cfg", None) else None
                a = bm.actions.get("press") if bm is not None else None
                if a is None or a.kind != "camera":  # only camera keys: never an HA call
                    logev(logging.WARNING, "camera_key request: not a camera key", button=key)
                    continue
                b.camera_key(Event(key, "press"), a)
        if raw.get("sound"):
            linked = [b for b in self.bridges
                      if getattr(getattr(b, "connected", None), "is_set", lambda: False)()]
            (linked or self.bridges)[0].play_sound(raw.get("sound", ""))

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=3)

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.check()
            except Exception as e:  # never let a bad file kill the bridge
                logev(logging.WARNING, "deck settings check failed", error=str(e))
            self.stop_event.wait(self.INTERVAL)


def make_on_states(bridge: "Bridge") -> Callable[[Mapping[str, Mapping[str, Any] | None]], None]:
    """A poller's state updates: the backlight (sun.sun), then the cameras' triggers."""
    def on_states(states: Mapping[str, Mapping[str, Any] | None]) -> None:
        bridge.backlight.on_states(states)
        if bridge.cameras is not None:
            try:
                bridge.cameras.on_states(states)
            except Exception:
                log.exception("camera trigger error")
    return on_states


def make_dimmer_control(session: "DeckSession", disp: Dispatcher) -> DM.DimmerControl:
    """A deck's dimmer fly-outs: throttled light.* calls through its dispatcher (so a slow HA
    never stalls the link, and a dry run only logs them)."""
    def call(ident: str, domain: str, service: str, data: dict) -> None:
        data = dict(data)
        target = {"entity_id": data.pop("entity_id")}
        disp.submit_action(Event(ident, "dimmer"),
                           Action("service", domain=domain, service=service, data=data,
                                  target=target))

    return DM.DimmerControl(lambda: dimmer_specs(session.mapper.cfg), call)


def make_climate_control(session: "DeckSession", disp: Dispatcher) -> CL.ClimateControl:
    """A deck's thermostat fly-outs: debounced climate.* calls through its dispatcher."""
    def call(ident: str, domain: str, service: str, data: dict) -> None:
        data = dict(data)
        target = {"entity_id": data.pop("entity_id")}
        disp.submit_action(Event(ident, "thermostat"),
                           Action("service", domain=domain, service=service, data=data,
                                  target=target))

    return CL.ClimateControl(lambda: climate_specs(session.mapper.cfg), call)


def make_reloader(path: Path, mapper: Mapper) -> Callable[[], None]:
    """Reload buttons/tiles when the config file changes (checked per event and per poll)."""
    state = {"mtime": path.stat().st_mtime}
    lock = threading.Lock()

    def check() -> None:
        with lock:
            try:
                m = path.stat().st_mtime
            except OSError:
                return
            if m == state["mtime"]:
                return
            state["mtime"] = m
            try:
                new = load_config(path)
            except (ConfigError, OSError) as e:
                logev(logging.ERROR, "config reload failed, keeping old mapping", error=str(e))
                return
            mapper.update_config(new)
            logev(logging.INFO, "config reloaded", buttons=len(new.buttons), tiles=len(new.tiles))

    return check


def _cli_overrides(args: argparse.Namespace) -> Callable[[Config], None]:
    def apply(cfg: Config) -> None:
        if args.host:
            cfg.host = args.host
        if args.port:
            cfg.port = args.port
        if args.ha_url:
            cfg.ha_url = args.ha_url.rstrip("/")
        if args.poll_interval:
            cfg.poll_interval = max(0.5, args.poll_interval)
        if getattr(args, "status_file", None) is not None:
            cfg.status_file = args.status_file
    return apply


def run_main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="NavDeck: Android decks -> Home Assistant bridge",
        epilog="Commands: 'bridge.py deploy <layout> --device <deck>', 'bridge.py deploy --list', "
               "'bridge.py layouts', 'bridge.py fmt <layout>', 'bridge.py install-apk' "
               "(each has --help). "
               "See docs/layouts.md.")
    ap.add_argument("-c", "--config", type=Path, default=None,
                    help="host config (default: %%APPDATA%%\\NavDeck\\bridge.toml, else "
                         f"{DEFAULT_CONFIG.name} next to bridge.py; docs/install.md)")
    ap.add_argument("--device", action="append",
                    help="serve only this deck (friendly name or adb serial); repeatable; "
                         "default: every deck in the config")
    ap.add_argument("--dry-run", action="store_true",
                    help="never call HA services/webhooks, only log them (state polling "
                         "still reads HA if a token is available)")
    ap.add_argument("--no-state", action="store_true",
                    help="don't poll HA states (tiles show --, buttons unlit)")
    ap.add_argument("--no-adb", action="store_true", help="don't run 'adb forward'")
    ap.add_argument("--host", help="override bridge.host")
    ap.add_argument("--port", type=int, help="override the deck's host port (one deck only)")
    ap.add_argument("--ha-url", help="override homeassistant.url")
    ap.add_argument("--poll-interval", type=float, help="override state.poll_interval (seconds)")
    ap.add_argument("--status-file", help="override bridge.status_file (\"\" = off)")
    ap.add_argument("--deck-settings", type=Path,
                    help="JSON file with notify_sound/click_sound/language/backlight_* to push "
                         "to the decks (watched for changes; the tray app passes its "
                         "settings.json)")
    ap.add_argument("--play-request", type=Path,
                    help="one-shot JSON request file {sound, ts}: play that sound on the deck, "
                         "then delete the file (the tray app's Test buttons)")
    ap.add_argument("--check", action="store_true", help="validate config and token, then exit")
    ap.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    ap.add_argument("--log-format", default="text", choices=["text", "json"])
    args = ap.parse_args(argv)

    utf8_stderr()
    setup_logging(args.log_level, args.log_format)
    path = default_config_path(args.config)
    try:
        host = load_host(path)
        names = [host.device(d).name for d in args.device] if args.device else list(host.devices)
        if args.port and len(names) > 1:
            raise ConfigError("--port needs a single deck (use --device)")
        sessions = [DeckSession(path, n, overrides=_cli_overrides(args)) for n in names]
    except (ConfigError, OSError) as e:
        logev(logging.ERROR, "config error", error=str(e))
        return 2
    cfg = sessions[0].active  # host-level settings (HA, token) are the same for every deck

    token: str | None = None
    # A missing/unreadable token is fatal only for --check. A running bridge carries on
    # with HA status "auth" (tray: "token invalid or missing - check ...", tiles --) and
    # picks the token up as soon as the file is fixed: no crash/restart loop in the tray.
    tokens: TokenSource | None = None
    if not args.dry_run:
        if not cfg.ha_url:
            logev(logging.ERROR, "homeassistant.url is not set")
            return 2
        tokens = TokenSource(cfg)
        token = tokens.load()
        if token is None:
            logev(logging.ERROR, "token error", error=tokens.error, check=tokens.hint())
            if args.check:
                return 2
    elif cfg.ha_url and not args.no_state:
        try:  # dry-run: a token is optional and only used for read-only state polling
            token = load_token(cfg)
        except ConfigError as e:
            logev(logging.INFO, "dry-run without token: no state polling", reason=str(e))
        else:
            tokens = TokenSource(cfg)
            tokens.load()
    if token:
        REDACT.add(token)

    for s in sessions:
        c = s.active
        logev(logging.INFO, "config loaded", path=str(path), device=s.name,
              layout=c.layout_id or ("(inline, legacy)" if s.legacy else None),
              rev=c.layout_rev or None, language=c.language or None, port=c.port,
              buttons=len(c.buttons), tiles=len(c.tiles), ha_url=c.ha_url or None,
              dry_run=args.dry_run, token="set" if token else "none")
    if args.check:
        for s in sessions:
            c = s.active
            for bid, bm in c.buttons.items():
                for ev, a in bm.actions.items():
                    logev(logging.INFO, "mapping", device=s.name, button=bid, event=ev,
                          action=a.describe(), cooldown=bm.cooldown, label=bm.label)
                if bm.feedback:
                    fb = bm.feedback
                    logev(logging.INFO, "feedback", device=s.name, button=bid, entity=fb.entity,
                          state=list(fb.state_in) if fb.state_in is not None else None,
                          state_not=list(fb.state_not_in), attributes=dict(fb.attributes))
            for tid, t in c.tiles.items():
                logev(logging.INFO, "tile", device=s.name, id=tid, entity=t.entity,
                      preview=render_tile(t, None), formatter=t.formatter or None)
            if c.notify_entity:
                logev(logging.INFO, "notify", device=s.name, entity=c.notify_entity)
        return 0

    def ha_access(cfg: Config = cfg) -> tuple[str, str, bool]:
        tok = (tokens.token if tokens is not None else token) or ""
        return cfg.ha_url, tok, cfg.ha_verify_tls

    hub = CAM.CameraHub(ha_access)  # camera sources, shared by every deck (camera.py)
    if not args.no_state and any(s.active.cameras or any(
            a.kind == "camera" for bm in s.active.buttons.values() for a in bm.actions.values())
            for s in sessions):
        hub.preload()
    links = []
    for s in sessions:
        c = s.active
        client = HAClient(c, token, dry_run=args.dry_run)
        if tokens is not None:
            tokens.listeners.append(lambda t, client=client: setattr(client, "token", t))
        disp = Dispatcher(s.mapper, client, c.max_queue_age)
        bridge = Bridge(c, disp, use_adb=c.adb_forward and not args.no_adb,
                        reload_check=s.refresh, session=s)
        disp.backlight = bridge.backlight_command
        disp.camera = bridge.camera_key
        pc = PC.PcControl(lambda s=s: pc_mute_buttons(s.current_cfg()), dry_run=args.dry_run,
                          allowed=lambda s=s: s.current_cfg().pc_keys)
        pc.on_change = lambda pc=pc, bridge=bridge: bridge.change_view(pc.overlay)
        disp.pc = lambda ev, a, pc=pc: pc.submit(ev.button, a.pc)
        bridge.pc = pc
        bridge.dimmers = make_dimmer_control(s, disp)
        bridge.climates = make_climate_control(s, disp)
        if c.voice_enabled and tokens is not None and c.ha_url and not args.dry_run:
            from assist import VoiceController
            voice = VoiceController(c.ha_url, token or "", bridge.send_message,
                                    pipeline=c.voice_pipeline, verify_tls=c.ha_verify_tls,
                                    timeout=c.voice_timeout, tts_format=c.voice_tts_format,
                                    language=bridge.deck_language)
            bridge.voice = voice
            tokens.listeners.append(lambda t, voice=voice: setattr(voice, "token", t or ""))
            disp.voice = voice.listen
            if bridge.use_adb and c.voice_mic_gain >= 0:
                bridge.on_link_up = lambda c=c: set_mic_gain(c)
        reader = (HAStateReader(c, token or "")
                  if (tokens is not None and c.ha_url and not args.no_state) else None)
        poller = StatePoller(s.current_cfg, reader,
                             lambda v, pc=pc, bridge=bridge: bridge.set_view(pc.overlay(v)),
                             on_notify=bridge.push_notify, tokens=tokens)
        poller.extra_entities = bridge.backlight.entities  # sun.sun for the night schedule
        if not args.no_state:
            bridge.cameras = CAM.CameraControl(
                s.name, lambda s=s: s.current_cfg().cameras, bridge.send_message,
                bridge.deck_info, hub, bridge.camera_stream)
        poller.on_states = make_on_states(bridge)
        polling = reader is not None and bool(watched_entities(c))
        guard = ForegroundGuard(c, enabled=bridge.use_adb and c.dismiss_overlays)
        initial = compute_view(c, {})  # "--" until the first poll lands
        if not polling:
            initial[STATUS_KEY] = ha_status(None)  # deck shows amber: link up, no live HA data

        def get_ha(poller: StatePoller = poller, polling: bool = polling) -> str:
            return poller.status() if polling else "off"

        bridge.set_view(pc.overlay(initial))
        links.append((s, disp, bridge, poller, polling, guard, get_ha))

    status_path = resolve_status_file(cfg)
    status = None
    if status_path:
        first = links[0]
        status = StatusFile(status_path, first[2], first[6],
                            decks=[(s.name, br, gh, s) for s, _, br, _, _, _, gh in links],
                            token_hint=tokens.hint() if tokens is not None else "")
    threads = []
    for s, disp, bridge, poller, polling, guard, _ in links:
        disp.start()
        if bridge.pc is not None:
            bridge.pc.start()
        if polling:
            poller.start()
        guard.start()
        t = threading.Thread(target=bridge.run, name=f"link-{s.name}", daemon=True)
        threads.append(t)
        logev(logging.INFO, "bridge started", device=s.name,
              addr=f"{bridge.cfg.host}:{bridge.cfg.port}", adb=bridge.use_adb,
              state=(bridge.cfg.state_source if polling else "off"),
              poll_interval=bridge.cfg.poll_interval)
    if status:
        status.start()
    watcher = (DeckSettingsWatcher([br for _, _, br, *_ in links], args.deck_settings,
                                   args.play_request)
               if (args.deck_settings or args.play_request) else None)
    if watcher:
        watcher.check()  # sound choice known before the first connect
        watcher.start()
    for t in threads:
        t.start()
    try:
        while any(t.is_alive() for t in threads):
            for t in threads:
                t.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        if watcher:
            watcher.stop()
        if status:
            status.stop()
        hub.stop()
        for s, disp, bridge, poller, polling, guard, _ in links:
            guard.stop()
            poller.stop()
            bridge.stop()
        for t in threads:
            t.join(3)
        for s, disp, bridge, *_ in links:
            disp.stop()
            if bridge.pc is not None:
                bridge.pc.stop()
        logev(logging.INFO, "bridge stopped")
    return 0


# --------------------------------------------------------------------------
# Commands: deploy, layouts, fmt
# --------------------------------------------------------------------------

def _say(msg: str) -> None:
    print(msg, flush=True)


def read_status(cfg: Config, max_age: float = 3 * StatusFile.INTERVAL + 1) -> dict | None:
    """The running bridge's status file, if it is fresh (else ``None``)."""
    p = resolve_status_file(cfg)
    if p is None:
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or time.time() - float(data.get("ts", 0)) > max_age:
        return None
    return data


def push_layout_once(cfg: Config, msg: Mapping[str, Any], *, use_adb: bool,
                     forward: Callable[[Config], bool] = adb_forward,
                     hello_wait: float = DeckSession.HELLO_WAIT, timeout: float = 10.0,
                     check: Callable[[dict | None], list[str]] | None = None
                     ) -> tuple[bool, dict | None, str]:
    """Connect to the deck once, push ``msg`` (a layout message), wait for ``layout_ack``.

    Returns ``(ok, hello, error)``. Used by ``deploy`` when no bridge is running.
    ``check(caps)`` may veto the push after the hello (a non-empty list of problems).
    """
    if use_adb:
        forward(cfg)
    try:
        sock = socket.create_connection((cfg.host, cfg.port), timeout=cfg.connect_timeout)
    except OSError as e:
        return False, None, f"can't reach the deck at {cfg.host}:{cfg.port}: {e}"
    hello: dict | None = None
    reader = LineReader()
    with sock:
        sock.settimeout(0.2)

        def read_until(pred: Callable[[dict], bool], until: float) -> dict | None:
            while time.monotonic() < until:
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    return None
                if not data:
                    return None
                for line in reader.feed(data):
                    m = parse_message(line)
                    if m is not None and pred(m):
                        return m
            return None

        hello = read_until(lambda m: m.get("type") == "hello", time.monotonic() + hello_wait)
        if check is not None:
            problems = check((hello or {}).get("caps"))
            if problems:
                return False, hello, "layout doesn't fit this deck: " + "; ".join(problems)
        data = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        try:
            sock.sendall(data)
        except OSError as e:
            return False, hello, f"send failed: {e}"
        ack = read_until(lambda m: m.get("type") == "layout_ack"
                         and m.get("id") == msg["id"] and m.get("rev") == msg["rev"],
                         time.monotonic() + timeout)
    if ack is None:
        why = ("the deck sent no hello and no layout_ack: its app is probably too old for "
               "layouts" if hello is None else "the deck didn't confirm the layout")
        return False, hello, why
    if not ack.get("ok"):
        return False, hello, f"the deck refused it: {ack.get('error') or 'no reason given'}"
    return True, hello, ""


def _deploy_list(host: Host, store: DeckStore) -> int:
    lib = L.library(host.layouts_dir)
    _say(f"layouts in {host.layouts_dir}: {', '.join(lib) or 'none'}")
    for name, dev in host.devices.items():
        d = store.deck(name)
        rep = d.get("reported") or {}
        lid = assigned_layout(host, dev, store) or "-"
        lang = deck_language(host, dev, store)
        line = (f"{name:<12} serial={dev.serial or '-'} port={dev.port} layout={lid} "
                f"language={lang} deck_reports={rep.get('layout') or '-'}"
                f"{'@' + rep['rev'] if rep.get('rev') else ''}")
        if d.get("error"):
            line += f"  ERROR: {d['error']}"
        _say(line)
    return 0


def cmd_deploy(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bridge.py deploy",
                                 description="Deploy a layout to a deck (docs/layouts.md).")
    ap.add_argument("layout", nargs="?", help="layout id (file name in deck/layouts/)")
    ap.add_argument("--device", "-d", help="deck: friendly name or adb serial "
                                           "(optional with one deck)")
    ap.add_argument("--lang", help="also set the deck's language (e.g. en, nl)")
    ap.add_argument("--list", action="store_true", help="show decks and their layouts")
    ap.add_argument("--force", action="store_true",
                    help="push even if the deck says the layout doesn't fit")
    ap.add_argument("--no-adb", action="store_true", help="don't run 'adb forward'")
    ap.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for the deck")
    ap.add_argument("--status-file", type=Path, default=None,
                    help="the running bridge's status file, when it isn't bridge.status_file "
                         "(the tray app's bridge writes %%LOCALAPPDATA%%/NavDeck/status.json)")
    ap.add_argument("-c", "--config", type=Path, default=None)
    args = ap.parse_args(argv)
    utf8_stderr()
    setup_logging("WARNING")
    path = default_config_path(args.config)
    if args.list:
        try:
            host = load_host(path)
        except (ConfigError, OSError) as e:
            _say(f"config error: {e}")
            return 2
        return _deploy_list(host, DeckStore(host.decks_file))
    if not args.layout and not args.lang:
        ap.error("give a layout (and/or --lang)")
    return deploy(path, args.layout, args.device, lang=args.lang, force=args.force,
                  no_adb=args.no_adb, timeout=args.timeout, status_file=args.status_file)


def deploy(path: Path, layout_id: str | None, device: str | None, *, lang: str | None = None,
           force: bool = False, no_adb: bool = False, timeout: float = 10.0,
           status_file: Path | None = None, say: Callable[[str], None] = _say,
           push: Callable[..., tuple[bool, dict | None, str]] | None = None) -> int:
    """Deploy ``layout_id`` to ``device`` (docs/layouts.md section 4). Returns an exit code.

    Shared by ``bridge.py deploy`` and the tray app's layout editor. A running bridge (its
    status file is fresh) picks the change up itself (DeckSession.refresh); otherwise the
    layout is pushed over a one-shot connection (``push``, default push_layout_once).
    """
    push = push or push_layout_once
    try:
        host = load_host(path)
    except (ConfigError, OSError) as e:
        say(f"config error: {e}")
        return 2
    store = DeckStore(host.decks_file)
    if host.legacy:
        say(f"{path.name} is a single-file (legacy) config: it has no [devices] and no "
            "layouts to deploy. Split it into bridge.toml + deck/layouts/<name>.toml "
            "(docs/layouts.md).")
        return 2
    try:
        dev = host.device(device)
        lid = layout_id or assigned_layout(host, dev, store)
        lay = load_deck_layout(host, lid, L.known_icons())
    except ConfigError as e:
        say(f"error: {e}")
        return 2
    for w in lay.warnings:
        say(f"warning: {w}")
    stored_caps = store.deck(dev.name).get("caps")
    problems = L.check_caps(lay, stored_caps if isinstance(stored_caps, dict) else None)
    if problems and not force:
        say(f"refused: layout {lid} doesn't fit deck {dev.name}: {'; '.join(problems)} "
            "(--force to push anyway)")
        return 1

    old = store.deck(dev.name)
    store.update_deck(dev.name, layout=lid, error=None,
                      **({"language": lang} if lang else {}))
    lang = deck_language(host, dev, store)
    try:
        cfg = deck_config(host, dev, lay, lang)
        if status_file is not None:
            cfg.status_file = str(status_file)
    except ConfigError as e:
        say(f"error: {e}")
        return 2
    target = (cfg.layout_id, cfg.layout_rev)
    say(f"deck {dev.name}: layout {lid} (rev {cfg.layout_rev}, language {lang})"
        + (f", was {old.get('layout')}" if old.get("layout") and old.get("layout") != lid
          else ""))

    status = read_status(cfg)
    if status is not None:
        devs = status.get("devices")
        if not isinstance(devs, dict) or dev.name not in devs:
            say("a bridge is running but doesn't serve this deck (or predates layouts); "
                "restart it to apply the layout")
            return 1
        if not devs[dev.name].get("link"):
            say("assigned. The deck is offline; the running bridge pushes the layout when "
                "it connects.")
            return 0
        say("handing over to the running bridge...")
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            d = (read_status(cfg) or {}).get("devices", {}).get(dev.name, {})
            if (d.get("reported_layout"), d.get("reported_rev")) == target:
                say("done: the deck shows the layout.")
                return 0
            if d.get("error") and d.get("rev") == target[1]:
                say(f"failed: {d['error']}")
                return 1
            time.sleep(0.5)
        say("assigned, but the deck hasn't confirmed it yet (old deck app, or still "
             "connecting). `bridge.py deploy --list` shows what it reports.")
        return 1

    msg = L.layout_message(lid, cfg.layout_spec or {})
    check = None if force else (
        lambda caps: L.check_caps(lay, caps if isinstance(caps, dict) else None))
    ok, hello, err = push(cfg, msg, use_adb=cfg.adb_forward and not no_adb,
                       timeout=timeout, check=check)
    if hello is not None and isinstance(hello.get("caps"), dict) and hello["caps"]:
        store.update_deck(dev.name, caps=hello["caps"])
    if ok:
        store.update_deck(dev.name, reported={"layout": lid, "rev": cfg.layout_rev,
                                              "app": (hello or {}).get("app"),
                                              "app_version": (hello or {}).get("app_version"),
                                              "proto": (hello or {}).get("proto"),
                                              "at": round(time.time(), 1)})
        say("done: the deck shows the layout (no bridge running; the next bridge start "
             "uses it too).")
        return 0
    store.update_deck(dev.name, error=err)
    say(f"assigned, but not on the deck yet: {err}")
    return 1


def cmd_layouts(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bridge.py layouts",
                                 description="List and validate the layout library.")
    ap.add_argument("-c", "--config", type=Path, default=None)
    args = ap.parse_args(argv)
    utf8_stderr()
    setup_logging("WARNING")
    try:
        host = load_host(default_config_path(args.config))
    except (ConfigError, OSError) as e:
        _say(f"config error: {e}")
        return 2
    store = DeckStore(host.decks_file)
    used: dict[str, list[str]] = {}
    for name, dev in host.devices.items():
        used.setdefault(assigned_layout(host, dev, store), []).append(name)
    lib = L.library(host.layouts_dir)
    if not lib:
        _say(f"no layouts in {host.layouts_dir}")
    rc = 0
    icons = L.known_icons()
    dev0 = next(iter(host.devices.values()))
    for lid, p in lib.items():
        try:
            lay = L.load_layout(p, icons=icons)
            if not host.legacy:
                deck_config(host, dev0, lay, L.FALLBACK_LANG)  # the HA part parses too
        except (L.LayoutError, ConfigError) as e:
            _say(f"{lid:<12} INVALID: {e}")
            rc = 1
            continue
        langs = L.languages(lay.raw)
        _say(f"{lid:<12} {lay.title(L.FALLBACK_LANG)!r} {lay.rows}x{lay.cols}, "
             f"{len(lay.group('buttons'))} buttons, {len(lay.group('tiles'))} tiles, "
             f"languages: {', '.join(langs) or '-'}; on: {', '.join(used.get(lid, [])) or '-'}")
        for w in lay.warnings:
            _say(f"{'':<12} warning: {w}")
    return rc


def cmd_fmt(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bridge.py fmt",
                                 description="Rewrite layouts in canonical form (sorted, "
                                             "comments dropped; use 'notes' for free text).")
    ap.add_argument("layouts", nargs="+", help="layout ids or .toml paths")
    ap.add_argument("--check", action="store_true",
                    help="only report files that aren't canonical (exit 1 if any)")
    ap.add_argument("-c", "--config", type=Path, default=None)
    args = ap.parse_args(argv)
    utf8_stderr()
    try:
        layouts_dir = load_host(default_config_path(args.config)).layouts_dir
    except (ConfigError, OSError):
        layouts_dir = L.DEFAULT_LAYOUTS_DIR
    rc = 0
    for ref in args.layouts:
        p = Path(ref) if ref.endswith(".toml") else layouts_dir / f"{ref}.toml"
        try:
            lay = L.load_layout(p, icons=L.known_icons())
            text = L.format_layout(lay)
            old = p.read_text(encoding="utf-8")
        except (L.LayoutError, OSError) as e:
            _say(f"{p}: {e}")
            rc = 2
            continue
        if old == text:
            continue
        if args.check:
            _say(f"{p}: not canonical")
            rc = max(rc, 1)
        else:
            p.write_text(text, encoding="utf-8", newline="\n")
            _say(f"{p}: rewritten")
    return rc


def cmd_schema(argv: list[str]) -> int:
    """Write docs/layout-schema.json from layouts.json_schema() (``--check``: only compare)."""
    ap = argparse.ArgumentParser(prog="bridge.py schema",
                                 description="Write the layout JSON Schema "
                                             "(docs/layout-schema.json) from layouts.py.")
    ap.add_argument("--check", action="store_true", help="exit 1 if the file is out of date")
    args = ap.parse_args(argv)
    utf8_stderr()
    path = L.PROJECT_ROOT / "docs" / "layout-schema.json"
    text = L.schema_text()
    try:
        old = path.read_text(encoding="utf-8")
    except OSError:
        old = None
    if old == text:
        return 0
    if args.check:
        _say(f"{path}: out of date; run `python bridge/bridge.py schema`")
        return 1
    path.write_text(text, encoding="utf-8", newline="\n")
    _say(f"{path}: written")
    return 0


def host_deck_configs(host: Host) -> dict[str, Config]:
    """Per deck: the host settings (adb path) with that deck's serial and port."""
    if host.legacy:
        return {LEGACY_DEVICE: parse_config(host.raw, host.path)}
    out: dict[str, Config] = {}
    for name, dev in host.devices.items():
        cfg = parse_config({k: host.raw[k] for k in HOST_SECTIONS if k in host.raw}, host.path)
        cfg.adb_serial, cfg.port = dev.serial, dev.port
        out[name] = cfg
    return out


def decks_power_off(host: Host, device: str | None = None, *,
                    runner: Callable[..., Any] = subprocess.run,
                    timeout: float = 3.0,
                    only: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
    """Switch one deck (friendly name or serial), the decks named in ``only``, or every deck
    off, in parallel."""
    cfgs = host_deck_configs(host)
    if only is not None:
        keep = set(only)
        cfgs = {n: c for n, c in cfgs.items() if n in keep}
    elif device:
        dev = host.device(device)
        cfgs = {dev.name: cfgs[dev.name]} if dev.name in cfgs else cfgs
    results: dict[str, dict[str, Any]] = {}

    def one(name: str, cfg: Config) -> None:
        results[name] = deck_power_off(cfg, runner, timeout)

    threads = [threading.Thread(target=one, args=(n, c), daemon=True) for n, c in cfgs.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 1)
    for name in cfgs:
        results.setdefault(name, {"ok": True, "rc": None, "error": "still running"})
    return results


def cmd_deck_off(argv: list[str]) -> int:
    """``bridge.py deck-off [--device NAME] [-c CONFIG]``: power the deck(s) off (Android's
    orderly shutdown, ACTION_REQUEST_SHUTDOWN); switch on again with the power button. A deck
    whose adb shell is not root (a stock phone) can't be; it is skipped with a note."""
    ap = argparse.ArgumentParser(prog="bridge.py deck-off",
                                 description="Power the deck(s) off (Android's orderly shutdown; "
                                             "needs a root adb shell).")
    ap.add_argument("-c", "--config", type=Path, default=None)
    ap.add_argument("--device", default=None, help="friendly name or adb serial; default: all")
    ap.add_argument("--timeout", type=float, default=3.0)
    args = ap.parse_args(argv)
    try:
        host = load_host(default_config_path(args.config))
        results = decks_power_off(host, args.device, timeout=args.timeout)
    except (ConfigError, OSError) as e:
        _say(f"config error: {e}")
        return 2
    for name, r in results.items():
        _say(f"{name}: " + ("switched off" if r["ok"] else
                            "skipped: " + r["error"] if r.get("unsupported") else
                            "failed: " + (r["error"] or "?")))
    return 0 if power_off_ok(results, args.device is None) else 1


def cmd_install_apk(argv: list[str]) -> int:
    """``bridge.py install-apk``: build, install and start the deck app (deckapp.py)."""
    import deckapp
    return deckapp.cmd_install_apk(argv)


def cmd_migrate_config(argv: list[str]) -> int:
    """``bridge.py migrate-config``: copy this checkout's bridge.toml (+ bridge.local.toml,
    decks.json, layouts) to %APPDATA%\\NavDeck, as the app's host does on its first start."""
    ap = argparse.ArgumentParser(prog="bridge.py migrate-config", description=(
        "Copy bridge.toml, bridge.local.toml, decks.json and the layouts from this checkout "
        "to the user config folder (docs/install.md). Does nothing if that already has a "
        "bridge.toml. The originals stay where they are."))
    ap.add_argument("--to", type=Path, help="target folder (default %%APPDATA%%\\NavDeck, "
                    "or NAVDECK_CONFIG_DIR)")
    args = ap.parse_args(argv)
    dst = args.to or userconfig.config_dir()
    if (dst / userconfig.CONFIG_NAME).is_file():
        _say(f"{dst / userconfig.CONFIG_NAME} exists already; nothing to do")
        return 0
    src = userconfig.checkout_config()
    if src is None:
        _say(f"no bridge.toml next to {HERE}; nothing to migrate")
        return 1
    try:
        done = userconfig.migrate(src, dst)
    except (OSError, ValueError) as e:
        _say(f"error: {e}")
        return 1
    _say(f"migrated to {dst}: " + ", ".join(done))
    return 0


def cmd_camera(argv: list[str]) -> int:
    """``bridge.py camera <id>``: show a layout camera on the decks now (a test, no sensor)."""
    ap = argparse.ArgumentParser(
        prog="bridge.py camera",
        description="Show a layout's [camera.<id>] on the linked decks now, through the running "
                    "bridge's request file (ignores cooldown and quiet hours)")
    ap.add_argument("camera", help="the camera id in the layout ([camera.<id>]), or with --key "
                                   "a type = \"camera\" key's button id")
    ap.add_argument("--key", action="store_true",
                    help="run that camera key's action, as a tap would (silent, no cooldown)")
    ap.add_argument("--device", help="only this deck (friendly name)")
    ap.add_argument("--request-file", type=Path,
                    default=Path(os.environ.get("LOCALAPPDATA") or Path.home())
                    / "NavDeck" / "play_sound.json",
                    help="the running bridge's --play-request file (default: the Windows app's)")
    args = ap.parse_args(argv)
    req: dict[str, Any] = {"camera_key" if args.key else "camera": args.camera,
                           "ts": time.time()}
    if args.device:
        req["device"] = args.device
    args.request_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.request_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(req), encoding="utf-8")
    replace_retry(tmp, args.request_file)
    _say(f"asked the bridge to show camera {args.camera!r} ({args.request_file})")
    return 0


def cmd_camera_libs(argv: list[str]) -> int:
    import camdeps
    return camdeps.cmd_camera_libs(argv)


COMMANDS: dict[str, Callable[[list[str]], int]] = {
    "camera": cmd_camera,
    "camera-libs": cmd_camera_libs,
    "migrate-config": cmd_migrate_config,
    "deploy": cmd_deploy,
    "layouts": cmd_layouts,
    "fmt": cmd_fmt,
    "schema": cmd_schema,
    "install-apk": cmd_install_apk,
    "deck-off": cmd_deck_off,
}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in COMMANDS:
        return COMMANDS[argv[0]](argv[1:])
    return run_main(argv)


if __name__ == "__main__":
    sys.exit(main())
