"""Dimmer keys: a light's brightness from the deck's fly-out fader (docs/layouts.md "Dimmers").

A layout button with ``type = "dimmer"`` controls one dimmable light. On the deck a tap opens a
fly-out with a vertical fader, a % readout and an on/off button; while the finger drags, the
deck sends ``{"type":"dimmer","id":..,"level":0..100,"final":false}`` lines and, on release,
one with ``"final":true``; the power button sends ``{"type":"dimmer","id":..,"on":true|false}``
(docs/protocol.md "Dimmers"). This module turns those into Home Assistant calls without
flooding HA, and turns the light's HA state back into what the fader shows.

Lights with colour (HA's light card): a light that supports ``color_temp`` gets a second fader
for the colour temperature, one with a colour mode (hs, xy, rgb*) a column of colour presets.
The ``level`` line then also carries ``kmin``/``kmax`` (its kelvin range), ``kelvin`` (now, in
colour-temperature mode), ``rgb`` (its colour now, "#rrggbb", while on) and ``color`` (presets
make sense); the deck answers with ``{"type":"dimmer","id":..,"kelvin":2700,"final":..}``
(throttled like the brightness) and ``{"type":"dimmer","id":..,"rgb":"#ff3b30"}`` (a preset
tap), which become ``light.turn_on`` with ``color_temp_kelvin`` / ``rgb_color``.

Pure and standard-library only, with the clock and the timer injectable, so the throttling is
tested without sleeping (tests/test_dimmer.py).
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

log = logging.getLogger("bridge")

DEFAULT_THROTTLE = 0.3  # s between two brightness calls while dragging
MIN_THROTTLE, MAX_THROTTLE = 0.1, 5.0
DEFAULT_CLOSE_AFTER = 10  # s without a touch before the deck closes the fly-out
MIN_CLOSE_AFTER, MAX_CLOSE_AFTER = 3, 120
POWER_COOLDOWN = 0.5  # s: a second on/off tap inside this is ignored
DEFAULT_FILL = "#ffc107"  # HA's warm "light on" yellow
COLOR_MODES = frozenset(("hs", "xy", "rgb", "rgbw", "rgbww"))  # HA modes with a free colour
KELVIN_MIN, KELVIN_MAX = 1000, 12000  # what the bridge accepts from a deck
DEFAULT_KELVIN = (2000, 6500)  # a color_temp light that doesn't say its range
# The preset column of a colour light (docs/layouts.md "Dimmers": colors = [...] overrides it).
DEFAULT_COLORS = ("#ff3b30", "#ff9500", "#ffd60a", "#34c759", "#0a84ff", "#bf5af2")
MAX_COLORS = 6
KELVIN_KEY = "#k"  # Throttle key suffix: a dimmer's kelvin drags, apart from its brightness


@dataclass(frozen=True)
class DimmerSpec:
    """The HA side of a dimmer key: which light, and how often to call it while dragging."""
    entity: str
    throttle: float = DEFAULT_THROTTLE


# --------------------------------------------------------------------------------------------
# HA state -> what the fader shows
# --------------------------------------------------------------------------------------------

def is_dimmable(attrs: Mapping[str, Any] | None) -> bool | None:
    """True / False from ``supported_color_modes``; None = HA doesn't say (unknown).

    A light that only lists ``onoff`` can't dim; any other mode (brightness, color_temp, hs,
    xy, rgb*, white) can. Older integrations without the attribute: a ``brightness`` attribute
    means yes, otherwise unknown.
    """
    attrs = attrs or {}
    modes = attrs.get("supported_color_modes")
    if isinstance(modes, (list, tuple)) and modes:
        return any(m != "onoff" for m in modes)
    if attrs.get("brightness") is not None:
        return True
    return None


def brightness_pct(brightness: Any) -> int | None:
    """HA's 0..255 brightness -> 0..100 (as HA's own UI rounds it); None if not a number."""
    if isinstance(brightness, bool) or not isinstance(brightness, (int, float)):
        return None
    return max(0, min(100, round(float(brightness) * 100 / 255)))


def level_view(st: Mapping[str, Any] | None) -> dict[str, Any]:
    """The ``("level", id)`` view value for a light's state (None/unavailable included).

    ``value`` 0..100 (0 while off: the fader is empty, as in HA), ``on``, ``dimmable``
    (False only when HA says so; unknown counts as dimmable) and ``available``.
    """
    if st is None or str(st.get("state", "")) in ("unavailable", "unknown", ""):
        return {"value": 0, "on": False, "dimmable": True, "available": False}
    attrs = st.get("attributes") or {}
    on = str(st.get("state")) == "on"
    pct = brightness_pct(attrs.get("brightness")) if on else 0
    if on and pct is None:
        pct = 100  # on, but no brightness reported: draw it full
    dim = is_dimmable(attrs)
    return {"value": pct or 0, "on": on, "dimmable": dim is not False, "available": True,
            **light_look(attrs, on)}


def _num(v: Any) -> float | None:
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) else float(v)


def kelvin_rgb(kelvin: float) -> tuple[int, int, int]:
    """A colour temperature as RGB (Tanner Helland's fit of the black-body curve, 1000..40000
    K): what the deck paints its colour-temperature track with (Dimmer.kelvinRgb is the same
    maths) and what the demo's sample light turns to."""
    t = max(1000.0, min(40000.0, float(kelvin))) / 100
    if t <= 66:
        r = 255.0
        g = 99.4708025861 * math.log(t) - 161.1195681661
        b = 0.0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307
    else:
        r = 329.698727446 * (t - 60) ** -0.1332047592
        g = 288.1221695283 * (t - 60) ** -0.0755148492
        b = 255.0
    return tuple(max(0, min(255, int(round(c)))) for c in (r, g, b))  # type: ignore


def rgb_hex(rgb: Any) -> str | None:
    """``[255, 207, 120]`` -> ``"#ffcf78"``; None if it isn't three numbers."""
    if not isinstance(rgb, (list, tuple)) or len(rgb) != 3:
        return None
    ch = [_num(c) for c in rgb]
    if any(c is None for c in ch):
        return None
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in ch)  # type: ignore


def light_look(attrs: Mapping[str, Any], on: bool) -> dict[str, Any]:
    """The colour part of a light's ``level`` view (empty for a brightness-only light).

    ``kmin``/``kmax``: its colour-temperature range (it supports ``color_temp``); ``kelvin``:
    the temperature now (on, in ``color_temp`` mode); ``color``: it has a colour mode (the
    deck offers presets); ``rgb``: its colour now ("#rrggbb", while on: the key's icon tint)."""
    modes = attrs.get("supported_color_modes")
    modes = set(modes) if isinstance(modes, (list, tuple)) else set()
    out: dict[str, Any] = {}
    if "color_temp" in modes:
        lo = _num(attrs.get("min_color_temp_kelvin"))
        hi = _num(attrs.get("max_color_temp_kelvin"))
        if lo is None or hi is None or not lo < hi:
            lo, hi = DEFAULT_KELVIN
        out["kmin"], out["kmax"] = int(lo), int(hi)
        k = _num(attrs.get("color_temp_kelvin"))
        if on and k is not None and attrs.get("color_mode") in (None, "color_temp"):
            out["kelvin"] = int(round(k))
    if modes & COLOR_MODES:
        out["color"] = True
    if on:
        rgb = rgb_hex(attrs.get("rgb_color"))
        if rgb is not None:
            out["rgb"] = rgb
    return out


def level_message(ident: str, v: Mapping[str, Any]) -> dict[str, Any]:
    """The host -> deck ``level`` line for one view value."""
    msg: dict[str, Any] = {"type": "level", "id": ident, "value": int(v.get("value", 0)),
                           "on": bool(v.get("on")), "dimmable": bool(v.get("dimmable", True))}
    if not v.get("available", True):
        msg["available"] = False
    for k in ("kmin", "kmax", "kelvin", "rgb", "color"):
        if v.get(k) is not None:
            msg[k] = v[k]
    return msg


# --------------------------------------------------------------------------------------------
# deck -> HA
# --------------------------------------------------------------------------------------------

def parse_dimmer_message(msg: Mapping[str, Any]) -> tuple[str, int | None, bool | None, bool]:
    """``(id, level, on, final)`` from a deck ``dimmer`` line; ValueError if it makes no sense.

    Exactly one of ``level`` (0..100) and ``on`` is set. ``final`` (release) only matters for
    ``level``.
    """
    ident = msg.get("id")
    if not isinstance(ident, str) or not ident:
        raise ValueError("dimmer line without id")
    level, on = msg.get("level"), msg.get("on")
    if level is not None:
        if isinstance(level, bool) or not isinstance(level, (int, float)):
            raise ValueError("dimmer level must be a number 0..100")
        return ident, max(0, min(100, int(round(level)))), None, bool(msg.get("final", False))
    if isinstance(on, bool):
        return ident, None, on, True
    raise ValueError("dimmer line needs 'level' or 'on'")


def parse_rgb(v: Any) -> tuple[int, int, int] | None:
    """``"#ff3b30"`` -> ``(255, 59, 48)``; None if it isn't one."""
    if not isinstance(v, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", v):
        return None
    return int(v[1:3], 16), int(v[3:5], 16), int(v[5:7], 16)


def parse_color_message(msg: Mapping[str, Any]
                        ) -> tuple[str, int | None, tuple[int, int, int] | None, bool] | None:
    """``(id, kelvin, rgb, final)`` from a deck ``dimmer`` line about colour; None if it is
    about brightness or on/off; ValueError if it makes no sense. Exactly one of ``kelvin``
    (clamped to KELVIN_MIN..KELVIN_MAX) and ``rgb`` ("#rrggbb" on the wire) is set."""
    if "kelvin" not in msg and "rgb" not in msg:
        return None
    ident = msg.get("id")
    if not isinstance(ident, str) or not ident:
        raise ValueError("dimmer line without id")
    if "kelvin" in msg:
        k = _num(msg.get("kelvin"))
        if k is None:
            raise ValueError("dimmer kelvin must be a number")
        k = max(KELVIN_MIN, min(KELVIN_MAX, int(round(k))))
        return ident, k, None, bool(msg.get("final", False))
    rgb = parse_rgb(msg.get("rgb"))
    if rgb is None:
        raise ValueError('dimmer rgb must be "#rrggbb"')
    return ident, None, rgb, True


def service_call(entity: str, level: int | None, on: bool | None, *, kelvin: int | None = None,
                 rgb: tuple[int, int, int] | None = None) -> tuple[str, str, dict]:
    """``(domain, service, data)`` for one dimmer change. Level 0 turns the light off (HA does
    the same for ``brightness_pct: 0``, but saying so keeps its state change explicit). A
    colour temperature or a colour turns it on in that colour (at its last brightness)."""
    if kelvin is not None:
        return "light", "turn_on", {"entity_id": entity, "color_temp_kelvin": int(kelvin)}
    if rgb is not None:
        return "light", "turn_on", {"entity_id": entity, "rgb_color": [int(c) for c in rgb]}
    if level is not None:
        if level <= 0:
            return "light", "turn_off", {"entity_id": entity}
        return "light", "turn_on", {"entity_id": entity, "brightness_pct": int(level)}
    return "light", "turn_on" if on else "turn_off", {"entity_id": entity}


class Throttle:
    """At most one value per ``interval`` per key, latest value wins, the last one always goes.

    :meth:`offer` returns the value to send now (or None: it's held as pending); a held value
    becomes due ``interval`` after the previous send, and :meth:`next_due` says when, so the
    caller can arm a timer that calls :meth:`take_due`. A final value that arrives inside the
    window is held too (never dropped), and an identical value to the one last sent is skipped.
    """

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.interval = interval
        self.clock = clock
        self._last_at: dict[str, float] = {}
        self._last_val: dict[str, Any] = {}
        self._pending: dict[str, Any] = {}

    def offer(self, key: str, value: Any, *, interval: float | None = None) -> Any | None:
        iv = self.interval if interval is None else interval
        now = self.clock()
        last = self._last_at.get(key)
        if last is None or now - last >= iv:
            self._pending.pop(key, None)
            if key in self._last_val and self._last_val[key] == value and last is not None \
                    and now - last < 2 * iv:
                return None  # the same value again right after: nothing new to say
            self._last_at[key] = now
            self._last_val[key] = value
            return value
        self._pending[key] = (value, iv)
        return None

    def next_due(self) -> float | None:
        """Clock time when the earliest pending value may go, or None."""
        due = [self._last_at[k] + iv for k, (_, iv) in self._pending.items()]
        return min(due) if due else None

    def take_due(self) -> list[tuple[str, Any]]:
        now = self.clock()
        out = []
        for k, (v, iv) in list(self._pending.items()):
            if now - self._last_at.get(k, -1e18) >= iv - 1e-9:
                del self._pending[k]
                self._last_at[k] = now
                if self._last_val.get(k) != v:
                    self._last_val[k] = v
                    out.append((k, v))
        return out

    def forget(self, key: str) -> None:
        self._pending.pop(key, None)
        self._last_val.pop(key, None)


class DimmerControl:
    """Deck ``dimmer`` lines -> throttled ``light.*`` calls.

    ``call(ident, domain, service, data)`` makes (or, in a dry run, logs) one HA call; the
    bridge hands it to its dispatcher thread so a slow HA never stalls the link. ``specs()``
    returns the current ``{button id: DimmerSpec}`` (it follows layout reloads).
    ``schedule(delay, fn)`` arms a one-shot timer (default: ``threading.Timer``).

    Brightness while dragging: at most one call per ``throttle`` seconds, the latest value
    wins, and the value at release is always sent (once its window has passed). On/off taps:
    sent at once, but a second tap within ``POWER_COOLDOWN`` is ignored, and they cancel a
    pending brightness value (the user's last word wins).
    """

    def __init__(self, specs: Callable[[], Mapping[str, DimmerSpec]],
                 call: Callable[[str, str, str, dict], Any], *,
                 clock: Callable[[], float] = time.monotonic,
                 schedule: Callable[[float, Callable[[], None]], Any] | None = None) -> None:
        self.specs = specs
        self.call = call
        self.clock = clock
        self.schedule = schedule or _timer
        self.throttle = Throttle(DEFAULT_THROTTLE, clock)
        self._power_at: dict[str, float] = {}
        self._lock = threading.Lock()
        self._armed_for: float | None = None

    def handle(self, msg: Mapping[str, Any]) -> str:
        """One deck line. Returns what happened (for logs and tests): ``sent``, ``held``,
        ``cooldown``, ``unknown`` or ``bad``."""
        try:
            col = parse_color_message(msg)
        except ValueError as e:
            log.warning("bad dimmer line: %s", e)
            return "bad"
        if col is not None:
            return self._handle_color(*col)
        try:
            ident, level, on, final = parse_dimmer_message(msg)
        except ValueError as e:
            log.warning("bad dimmer line: %s", e)
            return "bad"
        spec = self.specs().get(ident)
        if spec is None:
            log.warning("dimmer line for unknown dimmer %s", ident)
            return "unknown"
        if level is None:
            with self._lock:
                now = self.clock()
                last = self._power_at.get(ident)
                if last is not None and now - last < POWER_COOLDOWN:
                    return "cooldown"
                self._power_at[ident] = now
                self.throttle.forget(ident)
                self.throttle.forget(ident + KELVIN_KEY)
            self._send(ident, spec, None, on)
            return "sent"
        with self._lock:
            out = self.throttle.offer(ident, level, interval=spec.throttle)
            due = self.throttle.next_due()
        if out is not None:
            self._send(ident, spec, out, None)
        if due is not None:
            self._arm(due)
        return "sent" if out is not None else "held"

    def _handle_color(self, ident: str, kelvin: int | None,
                      rgb: tuple[int, int, int] | None, final: bool) -> str:
        """A kelvin drag (throttled like the brightness, under its own key) or a preset tap
        (sent at once; it drops a pending kelvin value: the user's last word wins)."""
        spec = self.specs().get(ident)
        if spec is None:
            log.warning("dimmer line for unknown dimmer %s", ident)
            return "unknown"
        if rgb is not None:
            with self._lock:
                self.throttle.forget(ident + KELVIN_KEY)
            self._send(ident, spec, None, None, rgb=rgb)
            return "sent"
        with self._lock:
            out = self.throttle.offer(ident + KELVIN_KEY, kelvin, interval=spec.throttle)
            due = self.throttle.next_due()
        if out is not None:
            self._send(ident, spec, None, None, kelvin=out)
        if due is not None:
            self._arm(due)
        return "sent" if out is not None else "held"

    def flush(self) -> None:
        """Send every pending value whose window has passed (the timer calls this)."""
        with self._lock:
            self._armed_for = None
            due = self.throttle.take_due()
            nxt = self.throttle.next_due()
        specs = self.specs()
        for key, value in due:
            ident = key[:-len(KELVIN_KEY)] if key.endswith(KELVIN_KEY) else key
            spec = specs.get(ident)
            if spec is None:
                continue
            if key.endswith(KELVIN_KEY):
                self._send(ident, spec, None, None, kelvin=value)
            else:
                self._send(ident, spec, value, None)
        if nxt is not None:
            self._arm(nxt)

    def _arm(self, at: float) -> None:
        with self._lock:
            if self._armed_for is not None and self._armed_for <= at:
                return
            self._armed_for = at
        self.schedule(max(0.0, at - self.clock()), self.flush)

    def _send(self, ident: str, spec: DimmerSpec, level: int | None, on: bool | None, *,
              kelvin: int | None = None, rgb: tuple[int, int, int] | None = None) -> None:
        domain, service, data = service_call(spec.entity, level, on, kelvin=kelvin, rgb=rgb)
        try:
            self.call(ident, domain, service, data)
        except Exception:  # never let one bad call break the link thread
            log.exception("dimmer call failed")


def _timer(delay: float, fn: Callable[[], None]) -> Any:
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
    return t
