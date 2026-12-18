"""Deck backlight settings, the night schedule, and the deck's power reports.

The deck owns its brightness (apps/android Backlight.java: the window's brightness override,
no root needed, idle dimming works without a bridge). The bridge only tells it what to do:

- ``backlight`` (host -> deck): the tray app's settings plus ``night`` (true/false), sent on
  every connect and whenever it changes. ``night`` comes from Home Assistant's ``sun.sun``
  (``below_horizon``) or from a time window on the PC's clock; with ``sun`` mode and no sun
  state yet (HA down, no sun integration), the time window decides.
- ``backlight_set`` (host -> deck): a layout key of ``type = "backlight"`` was pressed.

The deck reports ``power`` (battery/USB) and ``screen`` (its level and why); the bridge keeps
the last of each per deck for status.json. See docs/protocol.md "Backlight and power".
Stdlib only, like bridge.py.
"""
from __future__ import annotations

import datetime as _dt
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

log = logging.getLogger("bridge")

NIGHT_MODES = ("off", "sun", "time")
SUN_ENTITY = "sun.sun"
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class BacklightSettings:
    idle: bool = True          # dim after idle_min without a touch
    idle_min: float = 10.0
    dim: int = 20              # 0..100; 0 = screen off
    bright: int = 100          # awake level (10..100)
    night: str = "off"         # off | sun | time
    night_start: str = "22:00"
    night_end: str = "07:00"
    night_level: int = 5       # 0 = off
    low_battery_dim: bool = True


def _int(v: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    return int(max(lo, min(hi, round(v))))


def _hhmm(v: Any, default: str) -> str:
    if isinstance(v, str) and _HHMM.match(v.strip()):
        h, m = v.strip().split(":")
        return f"{int(h):02d}:{m}"
    return default


def settings_from(raw: Any) -> BacklightSettings:
    """The ``backlight_*`` keys of the tray app's settings.json (missing/bad = default)."""
    raw = raw if isinstance(raw, dict) else {}
    d = BacklightSettings()
    idle_min = raw.get("backlight_idle_min", d.idle_min)
    if isinstance(idle_min, bool) or not isinstance(idle_min, (int, float)) or idle_min <= 0:
        idle_min = d.idle_min
    night = raw.get("backlight_night", d.night)
    return BacklightSettings(
        idle=raw.get("backlight_idle", d.idle) is not False,
        idle_min=float(min(max(idle_min, 0.25), 24 * 60)),
        dim=_int(raw.get("backlight_dim"), d.dim, 0, 100),
        bright=_int(raw.get("backlight_bright"), d.bright, 10, 100),
        night=night if night in NIGHT_MODES else d.night,
        night_start=_hhmm(raw.get("backlight_night_start"), d.night_start),
        night_end=_hhmm(raw.get("backlight_night_end"), d.night_end),
        night_level=_int(raw.get("backlight_night_level"), d.night_level, 0, 100),
        low_battery_dim=raw.get("backlight_low_battery_dim", d.low_battery_dim) is not False,
    )


def in_window(t: _dt.time, start: str, end: str) -> bool:
    """Is ``t`` in [start, end)? The window may wrap midnight; start == end = never."""
    def mins(s: str) -> int:
        h, m = s.split(":")
        return int(h) * 60 + int(m)
    a, b, x = mins(start), mins(end), t.hour * 60 + t.minute
    if a == b:
        return False
    return a <= x < b if a < b else (x >= a or x < b)


def is_night(s: BacklightSettings, sun_state: str | None, now: _dt.datetime) -> bool:
    if s.night == "off":
        return False
    if s.night == "sun" and sun_state in ("below_horizon", "above_horizon"):
        return sun_state == "below_horizon"
    return in_window(now.time(), s.night_start, s.night_end)  # time mode, or no sun yet


def backlight_message(s: BacklightSettings, night: bool) -> dict[str, Any]:
    return {"type": "backlight", "idle": s.idle, "idle_s": int(round(s.idle_min * 60)),
            "dim": s.dim, "bright": s.bright, "night": night, "night_level": s.night_level,
            "low_battery_dim": s.low_battery_dim}


def command_message(level: int | None, toggle: bool) -> dict[str, Any]:
    """``backlight_set`` for a key: a level, a toggle (to ``level``, default 0), or wake."""
    msg: dict[str, Any] = {"type": "backlight_set"}
    if toggle:
        msg["toggle"] = True
        msg["level"] = 0 if level is None else level
    elif level is not None:
        msg["level"] = level
    return msg


class BacklightControl:
    """Sends a deck its ``backlight`` message: on connect and whenever settings or night change.

    ``settings`` is ``None`` until the tray app's settings file has been read: then nothing is
    sent and the deck keeps what it stored (a bridge run from the command line without
    ``--deck-settings`` doesn't touch the deck's screen).

    ``bright`` (the normal level) is one-shot: the deck owns it (its sun fader sets it, it keeps
    it and reports it in its ``screen`` report), so it is only sent when the tray app's value
    changes while the bridge runs, once, not on every connect: re-sent on a reconnect it would
    undo the deck's fader. The other fields go out on every connect as before. Thread-safe: the state poller feeds
    ``on_states``, the link thread calls ``on_connect``/``check``, the settings watcher
    ``set_settings``.
    """

    def __init__(self, send: Callable[[Mapping[str, Any]], bool],
                 now: Callable[[], _dt.datetime] = _dt.datetime.now) -> None:
        self.send = send
        self.now = now
        self.settings: BacklightSettings | None = None
        self.sun_state: str | None = None
        self.sent: dict[str, Any] | None = None
        self.bright_pending: int | None = None  # a tray change of ``bright`` not yet sent
        self._lock = threading.Lock()

    def entities(self) -> list[str]:
        """Extra HA entities to watch (sun.sun while night mode is ``sun``)."""
        s = self.settings
        return [SUN_ENTITY] if s is not None and s.night == "sun" else []

    def set_settings(self, s: BacklightSettings | None) -> None:
        with self._lock:
            prev = self.settings
            if s is not None and prev is not None and s.bright != prev.bright:
                self.bright_pending = s.bright
            self.settings = s
        self.check()

    def on_states(self, states: Mapping[str, Mapping[str, Any] | None]) -> None:
        """A state update: keeps the last known sun state through an HA outage (an empty or
        unavailable update doesn't flip the night schedule)."""
        st = states.get(SUN_ENTITY)
        state = st.get("state") if isinstance(st, Mapping) else None
        if state in ("below_horizon", "above_horizon"):
            with self._lock:
                self.sun_state = state
        self.check()

    def night(self) -> bool:
        s = self.settings
        return s is not None and is_night(s, self.sun_state, self.now())

    def message(self) -> dict[str, Any] | None:
        """What a deck gets now: the settings without ``bright``, unless a tray change of it
        is pending (see the class docstring)."""
        s = self.settings
        if s is None:
            return None
        msg = backlight_message(s, self.night())
        del msg["bright"]
        if self.bright_pending is not None:
            msg["bright"] = self.bright_pending
        return msg

    def on_connect(self) -> None:
        with self._lock:
            self.sent = None
        self.check()

    def on_disconnect(self) -> None:
        with self._lock:
            self.sent = None

    def check(self) -> bool:
        """Send the message if it differs from what this link last got. True if sent."""
        with self._lock:
            msg = self.message()
            if msg is None or msg == self.sent:
                return False
            if not self.send(msg):
                return False
            if self.sent is None or self.sent.get("night") != msg["night"] or "bright" in msg:
                log.info("push backlight", extra={"fields": {
                    "night": msg["night"], "idle_s": msg["idle_s"] if msg["idle"] else None,
                    "dim": msg["dim"], "bright": msg.get("bright")}})
            if "bright" in msg:  # delivered: the deck keeps it from here on
                self.bright_pending = None
                msg = {k: v for k, v in msg.items() if k != "bright"}
            self.sent = msg
            return True


# --------------------------------------------------------------------------------------------
# Deck -> host reports
# --------------------------------------------------------------------------------------------

REPORTS = ("power", "screen")


def _opt_int(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def parse_power(obj: Mapping[str, Any], at: float | None = None) -> dict[str, Any]:
    """A deck ``power`` message, checked, plus ``at`` (host unix time it arrived)."""
    plugged = obj.get("plugged") if isinstance(obj.get("plugged"), str) else "unknown"
    status = obj.get("status") if isinstance(obj.get("status"), str) else "unknown"
    on_battery = obj.get("on_battery")
    if not isinstance(on_battery, bool):
        on_battery = plugged == "none" or status == "discharging"
    level = _opt_int(obj.get("level"))
    level = min(level, 100) if level is not None else None
    low = obj.get("low")
    return {"on_battery": on_battery, "low": low if isinstance(low, bool) else False,
            "plugged": plugged[:16], "status": status[:16], "level": level,
            "voltage_mv": _opt_int(obj.get("voltage_mv")),
            "at": round(time.time() if at is None else at, 1)}


def parse_screen(obj: Mapping[str, Any], at: float | None = None) -> dict[str, Any]:
    """A deck ``screen`` report: the level now and why, and ``bright`` (its normal level, set
    by its sun fader; absent from an older deck)."""
    reason = obj.get("reason") if isinstance(obj.get("reason"), str) else ""
    level = _opt_int(obj.get("level"))
    bright = _opt_int(obj.get("bright"))
    out: dict[str, Any] = {"level": min(level, 100) if level is not None else None,
                           "reason": reason[:16]}
    if bright is not None:
        out["bright"] = min(bright, 100)
    out["at"] = round(time.time() if at is None else at, 1)
    return out


def describe_power(p: Mapping[str, Any]) -> str:
    """Short log/tooltip text: ``usb/full 100%``."""
    lvl = p.get("level")
    return f"{p.get('plugged')}/{p.get('status')} {'?' if lvl is None else lvl}%"
