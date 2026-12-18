"""Thermostat keys: one HA climate entity on the deck (docs/layouts.md "Thermostats").

A layout button with ``type = "thermostat"`` shows a climate entity the way Home Assistant's
thermostat card does, Stream Deck terse: the key shows the current temperature, the setpoint
and an action pill (heating / cooling / idle, from ``hvac_action``). A tap opens a fly-out
over the grid with -/+ for the setpoint (in the entity's ``target_temp_step``, clamped to
``min_temp``..``max_temp``), the HVAC modes and, if the entity has them, its presets and fan
modes.

The bridge pushes one ``climate`` line per thermostat with everything the deck draws
(:func:`climate_view` / :func:`climate_message`), labels already in the deck's language, and
turns the deck's ``climate`` lines into ``climate.set_temperature`` / ``set_hvac_mode`` /
``set_preset_mode`` / ``set_fan_mode`` calls (:class:`ClimateControl`). Rapid -/+ presses
are debounced into one ``set_temperature`` call (docs/protocol.md "Thermostats").

Pure and standard-library only, with the clock and the timer injectable, so the debounce is
tested without sleeping (tests/test_climate.py).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from i18n import tr

log = logging.getLogger("bridge")

DEFAULT_DEBOUNCE = 1.0  # s after the last -/+ press before set_temperature goes
MIN_DEBOUNCE, MAX_DEBOUNCE = 0.2, 5.0
MAX_WAIT = 4.0          # s: a steady stream of presses still sends this often
MODE_COOLDOWN = 0.5     # s: the same mode/preset/fan choice again inside this is ignored
DEFAULT_CLOSE_AFTER = 15  # s without a touch before the deck closes the fly-out

# What a fly-out cell sends -> the HA service and its data key.
KINDS = {"hvac_mode": "set_hvac_mode", "preset_mode": "set_preset_mode",
         "fan_mode": "set_fan_mode"}

# HA's names -> catalog keys (bridge/i18n.py). Anything else is shown as HA names it.
MODE_KEYS = ("off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only")
ACTION_KEYS = ("off", "heating", "cooling", "drying", "fan", "idle", "preheating",
               "defrosting")
PRESET_KEYS = ("none", "away", "eco", "boost", "comfort", "home", "sleep", "activity")
FAN_KEYS = ("on", "off", "auto", "low", "medium", "middle", "high", "focus", "diffuse",
            "quiet", "silence")


@dataclass(frozen=True)
class ClimateSpec:
    """The HA side of a thermostat key: which entity, which choices the fly-out offers
    (None = all HA lists, () = none) and how long to wait after the last -/+ press."""
    entity: str
    hvac_modes: tuple[str, ...] | None = None
    preset_modes: tuple[str, ...] | None = None
    fan_modes: tuple[str, ...] | None = None
    debounce: float = DEFAULT_DEBOUNCE


# --------------------------------------------------------------------------------------------
# HA state -> what the deck shows
# --------------------------------------------------------------------------------------------

def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        try:
            v = float(v)  # some integrations report numbers as strings
        except (TypeError, ValueError):
            return None
    f = float(v)
    return f if math.isfinite(f) else None


def _clean(v: float | None) -> float | int | None:
    """21.0 -> 21 (the deck prints it as "21"), 21.5 stays; None stays None."""
    if v is None:
        return None
    r = round(v, 2)
    return int(r) if r == int(r) else r


def mode_label(mode: str, lang: str | None = None) -> str:
    return tr(f"clim_mode_{mode}", lang) if mode in MODE_KEYS else mode.replace("_", " ").title()


def action_label(action: str, lang: str | None = None) -> str:
    return tr(f"clim_act_{action}", lang) if action in ACTION_KEYS else action.replace("_", " ").title()


def preset_label(preset: str, lang: str | None = None) -> str:
    return (tr(f"clim_preset_{preset}", lang) if preset in PRESET_KEYS
            else preset.replace("_", " ").title())


def fan_label(fan: str, lang: str | None = None) -> str:
    k = fan.lower()
    return tr(f"clim_fan_{k}", lang) if k in FAN_KEYS else fan


def _choices(offered: Any, wanted: tuple[str, ...] | None) -> list[str]:
    """HA's list, narrowed (and ordered) by the layout's, if it set one."""
    have = [str(x) for x in offered] if isinstance(offered, (list, tuple)) else []
    if wanted is None:
        return have
    return [w for w in wanted if w in have] if have else list(wanted)


def default_step(attrs: Mapping[str, Any]) -> float:
    """HA's default when ``target_temp_step`` is absent: 0.5 for °C, 1 for °F."""
    unit = str(attrs.get("temperature_unit") or attrs.get("unit_of_measurement") or "°C")
    return 1.0 if "F" in unit else 0.5


def climate_view(st: Mapping[str, Any] | None, spec: ClimateSpec,
                 lang: str | None = None) -> dict[str, Any]:
    """The ``("climate", id)`` view value: everything the key and its fly-out draw.

    ``available``, ``current``/``target`` (numbers or None), ``low``/``high`` (a dual
    setpoint; the deck then shows the range and -/+ do nothing), ``step``/``min``/``max``,
    ``unit``, ``mode`` + ``modes`` (``[[id, label], ...]``), ``action`` + ``action_label``,
    ``preset``/``presets`` and ``fan``/``fans`` (only when the entity has them).
    """
    if st is None or str(st.get("state", "")) in ("unavailable", "unknown", ""):
        return {"available": False}
    attrs = st.get("attributes") or {}
    mode = str(st.get("state"))
    step = _num(attrs.get("target_temp_step")) or default_step(attrs)
    lo, hi = _num(attrs.get("min_temp")), _num(attrs.get("max_temp"))
    action = attrs.get("hvac_action")
    action = str(action) if action else ("off" if mode == "off" else "idle")
    v: dict[str, Any] = {
        "available": True,
        "current": _clean(_num(attrs.get("current_temperature"))),
        "target": _clean(_num(attrs.get("temperature"))),
        "step": _clean(step),
        "min": _clean(lo if lo is not None else 7.0),
        "max": _clean(hi if hi is not None else 35.0),
        "unit": str(attrs.get("temperature_unit") or "°C"),
        "mode": mode,
        "modes": [[m, mode_label(m, lang)] for m in _choices(attrs.get("hvac_modes"),
                                                               spec.hvac_modes)],
        "action": action,
        # Idle while on reads as the mode ("Warm"), not "Rust": the pill says what it is set to.
        "action_label": (mode_label(mode, lang) if action == "idle" and mode != "off"
                         else action_label(action, lang)),
    }
    if v["target"] is None:
        low, high = _num(attrs.get("target_temp_low")), _num(attrs.get("target_temp_high"))
        if low is not None and high is not None:
            v["low"], v["high"] = _clean(low), _clean(high)
    presets = _choices(attrs.get("preset_modes"), spec.preset_modes)
    if presets and spec.preset_modes != ():
        v["preset"] = str(attrs.get("preset_mode") or "")
        v["presets"] = [[p, preset_label(p, lang)] for p in presets]
    fans = _choices(attrs.get("fan_modes"), spec.fan_modes)
    if fans and spec.fan_modes != ():
        v["fan"] = str(attrs.get("fan_mode") or "")
        v["fans"] = [[f, fan_label(f, lang)] for f in fans]
    return v


def climate_message(ident: str, v: Mapping[str, Any]) -> dict[str, Any]:
    """The host -> deck ``climate`` line for one view value."""
    return {"type": "climate", "id": ident, **v}


# --------------------------------------------------------------------------------------------
# deck -> HA
# --------------------------------------------------------------------------------------------

def parse_climate_message(msg: Mapping[str, Any]) -> tuple[str, str, Any]:
    """``(id, kind, value)`` from a deck ``climate`` line; kind is ``target`` or one of
    :data:`KINDS`. ValueError if it makes no sense."""
    ident = msg.get("id")
    if not isinstance(ident, str) or not ident:
        raise ValueError("climate line without id")
    if "target" in msg:
        t = msg["target"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
            raise ValueError("climate target must be a number")
        return ident, "target", float(t)
    for k in KINDS:
        if k in msg:
            val = msg[k]
            if not isinstance(val, str) or not val:
                raise ValueError(f"climate {k} must be a non-empty string")
            return ident, k, val
    raise ValueError("climate line needs 'target', 'hvac_mode', 'preset_mode' or 'fan_mode'")


def service_call(entity: str, kind: str, value: Any) -> tuple[str, str, dict]:
    """``(domain, service, data)`` for one change."""
    if kind == "target":
        return "climate", "set_temperature", {"entity_id": entity,
                                              "temperature": _clean(float(value))}
    return "climate", KINDS[kind], {"entity_id": entity, kind: value}


class Debounce:
    """Trailing debounce per key: a value goes ``delay`` after the last offer (the latest
    wins), or at the latest ``max_wait`` after the first one of a burst."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._pending: dict[str, tuple[Any, float, float]] = {}  # key -> (value, due, first)

    def offer(self, key: str, value: Any, delay: float, max_wait: float = MAX_WAIT) -> float:
        """Hold ``value``; returns the clock time it becomes due."""
        now = self.clock()
        first = self._pending[key][2] if key in self._pending else now
        due = min(now + delay, first + max_wait)
        self._pending[key] = (value, due, first)
        return due

    def next_due(self) -> float | None:
        return min((d for _, d, _ in self._pending.values()), default=None)

    def take_due(self) -> list[tuple[str, Any]]:
        now = self.clock()
        out = []
        for k, (v, due, _) in list(self._pending.items()):
            if now >= due - 1e-9:
                del self._pending[k]
                out.append((k, v))
        return out

    def forget(self, key: str) -> None:
        self._pending.pop(key, None)


class ClimateControl:
    """Deck ``climate`` lines -> ``climate.*`` calls.

    ``call(ident, domain, service, data)`` makes (or, in a dry run, logs) one HA call; the
    bridge hands it to its dispatcher thread. ``specs()`` returns the current
    ``{button id: ClimateSpec}`` (it follows layout reloads). ``schedule(delay, fn)`` arms a
    one-shot timer (default ``threading.Timer``).

    Setpoint: each -/+ press on the deck sends the new target; the call goes ``debounce``
    seconds after the last one, with the latest value (and at least every ``MAX_WAIT`` s
    while presses keep coming). Mode, preset and fan choices go at once; the same choice
    again within ``MODE_COOLDOWN`` is ignored (a double tap).
    """

    def __init__(self, specs: Callable[[], Mapping[str, ClimateSpec]],
                 call: Callable[[str, str, str, dict], Any], *,
                 clock: Callable[[], float] = time.monotonic,
                 schedule: Callable[[float, Callable[[], None]], Any] | None = None) -> None:
        self.specs = specs
        self.call = call
        self.clock = clock
        self.schedule = schedule or _timer
        self.debounce = Debounce(clock)
        self._chosen: dict[tuple[str, str], tuple[str, float]] = {}
        self._lock = threading.Lock()
        self._armed_for: float | None = None

    def handle(self, msg: Mapping[str, Any]) -> str:
        """One deck line. Returns ``held``, ``sent``, ``cooldown``, ``unknown`` or ``bad``."""
        try:
            ident, kind, value = parse_climate_message(msg)
        except ValueError as e:
            log.warning("bad climate line: %s", e)
            return "bad"
        spec = self.specs().get(ident)
        if spec is None:
            log.warning("climate line for unknown thermostat %s", ident)
            return "unknown"
        if kind == "target":
            with self._lock:
                due = self.debounce.offer(ident, value, spec.debounce)
            self._arm(due)
            return "held"
        with self._lock:
            now = self.clock()
            last = self._chosen.get((ident, kind))
            if last is not None and last[0] == value and now - last[1] < MODE_COOLDOWN:
                return "cooldown"
            self._chosen[(ident, kind)] = (value, now)
        self._send(ident, spec, kind, value)
        return "sent"

    def flush(self) -> None:
        """Send every setpoint whose quiet time has passed (the timer calls this)."""
        with self._lock:
            self._armed_for = None
            due = self.debounce.take_due()
            nxt = self.debounce.next_due()
        specs = self.specs()
        for ident, value in due:
            spec = specs.get(ident)
            if spec is not None:
                self._send(ident, spec, "target", value)
        if nxt is not None:
            self._arm(nxt)

    def _arm(self, at: float) -> None:
        with self._lock:
            if self._armed_for is not None and self._armed_for <= at:
                return
            self._armed_for = at
        self.schedule(max(0.0, at - self.clock()), self.flush)

    def _send(self, ident: str, spec: ClimateSpec, kind: str, value: Any) -> None:
        domain, service, data = service_call(spec.entity, kind, value)
        try:
            self.call(ident, domain, service, data)
        except Exception:  # never let one bad call break the link thread
            log.exception("climate call failed")


def _timer(delay: float, fn: Callable[[], None]) -> Any:
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()
    return t
