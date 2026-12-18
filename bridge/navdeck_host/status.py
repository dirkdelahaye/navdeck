"""Bridge health -> red/amber/green, and when to show a Windows notification.

Same rules as the deck's own traffic light (and the old ``tray.ps1``):
  red    bridge not running (status.json missing or stale), or running with no device link
  amber  device link up, Home Assistant unreachable or not polled
  green  device link up and Home Assistant ok
A rejected or missing HA token (``ha: "auth"``) has its own text, naming the token file, and
its own one-time notification (see ``Debouncer``), whatever the colour.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

import deckapp  # bridge/deckapp.py: build stamp helpers
from i18n import tr  # bridge/i18n.py: the shared EN/NL catalog

DOT = "·"

STATES = ("red", "amber", "green")


@dataclass(frozen=True)
class Status:
    state: str   # red | amber | green
    detail: str
    kind: str = ""  # "auth": HA rejects the token or there is none (one notification)

    @property
    def title(self) -> str:
        if self.kind == "booting":
            return tr("title_booting")
        return tr("title_" + self.state)  # current language, so a toggle shows at once

    def tooltip(self, limit: int = 127, extra: str = "") -> str:
        """Tray tooltip text (Windows caps NOTIFYICONDATA.szTip at 128 chars incl. NUL);
        ``extra`` (the deck app build) goes on a second line."""
        tip = f"{self.title} - {self.detail}" + (f"\n{extra}" if extra else "")
        return tip if len(tip) <= limit else tip[: limit - 1] + "…"


def evaluate(st: Mapping[str, Any] | None, now: float, stale_after: float) -> Status:
    """Status from a parsed status.json (``None`` = file missing)."""
    if st is None:
        return Status("red", tr("st_not_running"))
    try:
        age = now - float(st.get("ts", 0))
    except (TypeError, ValueError):
        age = float("inf")
    if age > stale_after:
        return Status("red", tr("st_not_responding", age=int(min(age, 9999))))
    st = connected_view(st)
    ha = st.get("ha")
    if ha == "auth":  # before the link check: no deck link won't fix a bad token
        return Status("amber" if st.get("link") else "red",
                      tr("st_ha_auth", path=st.get("token_file") or "HA_TOKEN"), kind="auth")
    if not st.get("link") and booting(st):  # before "off": that is how a deck comes back
        return Status("amber", tr("st_booting"), kind="booting")
    if not st.get("link") and switched_off(st):
        return Status("red", tr("app_deck_off_detail"), kind="off")  # on purpose: no warning
    if not st.get("link"):
        p, _ = deck_power(st)
        if p is not None:  # a deck was here and reported: the cable is the likely cause
            return Status("red", tr("st_no_device_unplugged", power=power_text(p)))
        return Status("red", tr("st_no_device"))
    if ha == "ok":
        return Status("green", tr("st_ha_ok", dot=DOT))
    if ha == "down":
        return Status("amber", tr("st_ha_down", dot=DOT))
    return Status("amber", tr("st_ha_off", dot=DOT))


HA_WORST = ("auth", "down", "off", "ok")  # worst first; anything unknown counts as "off"


def connected_view(st: Mapping[str, Any]) -> Mapping[str, Any]:
    """With several decks, judge only the ones that are connected: a deck that is simply
    unplugged (one USB cable, two decks) is not a fault, so the status is green when every
    connected deck is healthy. ``link`` = any deck linked, ``ha`` = the worst of theirs.
    With no deck linked, or a single-deck status.json, nothing changes."""
    devices = st.get("devices")
    if not isinstance(devices, dict) or not devices:
        return st
    linked = [d for d in devices.values() if isinstance(d, dict) and d.get("link")]
    if not linked:
        return {**st, "link": False}
    has = [d.get("ha", st.get("ha")) for d in linked]
    worst = min((h if h in HA_WORST else "off" for h in has), key=HA_WORST.index)
    return {**st, "link": True, "ha": worst}


def any_link(st: Mapping[str, Any] | None) -> bool:
    """Some deck has a link (any of ``devices``, else the top-level field)."""
    return bool(st) and bool(connected_view(st).get("link"))


def switched_off(st: Mapping[str, Any]) -> bool:
    """Every deck was switched off on purpose (``bridge.py deck-off`` / the Windows app at
    PC shutdown): status.json ``powered_off``, per deck or top level."""
    devices = st.get("devices")
    flags = [d.get("powered_off") for d in devices.values() if isinstance(d, dict)]         if isinstance(devices, dict) and devices else [st.get("powered_off")]
    return bool(flags) and all(bool(f) for f in flags)


def booting(st: Mapping[str, Any]) -> bool:
    """A deck is starting up (status.json ``booting``, per deck or top level): adb sees it,
    no link yet, and its Android has only just started."""
    devices = st.get("devices")
    if isinstance(devices, dict) and devices:
        return any(isinstance(d, dict) and bool(d.get("booting")) for d in devices.values())
    return bool(st.get("booting"))


_KEEP = object()  # read_status_file: "file is mid-write, keep the previous state"


def read_status_file(path: Path) -> Mapping[str, Any] | None | object:
    """Parsed status.json, ``None`` if missing, or ``_KEEP`` if unreadable right now."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return _KEEP
    return data if isinstance(data, dict) else _KEEP


def poll(path: Path, stale_after: float, now: Callable[[], float] = time.time) -> Status | None:
    """One read of the status file; ``None`` means keep showing what's shown."""
    st = read_status_file(path)
    if st is _KEEP:
        return None
    return evaluate(st, now(), stale_after)  # type: ignore[arg-type]


def wants_notification(mode: str, state: str) -> bool:
    return mode == "all" or (mode == "problems" and state != "green")


class Debouncer:
    """Decides what the icon shows and when to notify, like tray.ps1's Update-Tray.

    The first status is shown at once (and never notified: that's just startup). After
    that, a *different* state has to be seen on two polls in a row before the icon
    switches, so a quick reconnect doesn't flash or pop up a notification. The detail
    text of the current state updates immediately.

    A token problem (``kind == "auth"``) is the exception: it is notified once as soon as
    it is seen, at startup too (a missing token is a startup problem), unless notifications
    are off; then not again until it has been fixed. It replaces the colour-change
    notification, so it never comes twice.
    """

    def __init__(self, get_mode: Callable[[], str]) -> None:
        self.get_mode = get_mode
        self.shown: str | None = None
        self.candidate: str | None = None
        self.auth_notified = False

    def update(self, s: Status) -> tuple[bool, bool]:
        """Feed one poll. Returns ``(icon_changed, notify)``."""
        changed, notify = self._update(s)
        if s.kind != "auth":
            self.auth_notified = False
            return changed, notify
        notify = not self.auth_notified and self.get_mode() != "off"
        self.auth_notified = True
        return changed, notify

    def _update(self, s: Status) -> tuple[bool, bool]:
        if s.state == self.shown:
            self.candidate = None
            return False, False
        if self.shown is not None and s.state != self.candidate:
            self.candidate = s.state  # wait one more poll
            return False, False
        first = self.shown is None
        self.shown = s.state
        self.candidate = None
        return True, (not first and wants_notification(self.get_mode(), s.state))


# --------------------------------------------------------------------------
# Which deck app build the deck runs (hello "build", docs/protocol.md)
# --------------------------------------------------------------------------

_NO_HELLO = object()


def deck_build(st: Mapping[str, Any] | None) -> Mapping[str, Any] | None | object:
    """The build the (first) deck reported: a dict, ``None`` if its hello had no build (an
    older app), or ``_NO_HELLO`` if no deck has said hello yet (nothing to judge)."""
    if not st:
        return _NO_HELLO
    devices = st.get("devices")
    if isinstance(devices, dict):
        for d in devices.values():
            if isinstance(d, dict) and isinstance(d.get("build"), dict):
                return d["build"]
    deck = st.get("deck")
    if not isinstance(deck, dict):
        return _NO_HELLO
    b = deck.get("build")
    return b if isinstance(b, dict) else None


@dataclass(frozen=True)
class BuildView:
    line: str              # menu line ("" = nothing to show)
    tooltip: str           # tooltip's second line
    differs: bool          # soft warning: not main's commit (dirty/unknown/older count)
    key: tuple = ()        # what a warning is about; warned once per key
    text: str = ""         # the build, for the notification


def build_view(st: Mapping[str, Any] | None, main_sha: str | None,
               same_app: Any = None) -> BuildView:
    b = deck_build(st)
    if b is _NO_HELLO:
        return BuildView("", "", False)
    if b is None:
        line, text = tr("build_line_none"), deckapp.UNKNOWN
    else:
        text = deckapp.describe(b)  # type: ignore[arg-type]
        line = tr("build_line", build=text)
    differs = deckapp.matches_main(b, main_sha, same_app) is False  # type: ignore[arg-type]
    tip = f"⚠ {tr('build_differs')}: {text}" if differs else line
    key = ((b or {}).get("commit"), (b or {}).get("time"), main_sha)  # type: ignore[union-attr]
    return BuildView(line, tip, differs, key, text)


class BuildWarner:
    """One notification per (deck build, main) pair: not repeated every poll or reconnect,
    but again if the deck gets another build or main moves and they still differ."""

    def __init__(self) -> None:
        self.warned: set[tuple] = set()

    def update(self, v: BuildView) -> bool:
        if not v.differs or v.key in self.warned:
            return False
        self.warned.add(v.key)
        return True


# --------------------------------------------------------------------------
# The deck's power (its "power" report, docs/protocol.md "Backlight and power")
# --------------------------------------------------------------------------
# The deck lives on the PC's USB port, which is also its only link: pull the cable and the
# link goes too. So the PC mostly learns "unplugged" as "link lost"; the deck warns on its own
# screen. What the apps can say: the last report while linked, and "may be unplugged" once the
# link is gone after a deck had reported.

def deck_power(st: Mapping[str, Any] | None) -> tuple[Mapping[str, Any] | None,
                                                      Mapping[str, Any] | None]:
    """(power, screen) of the first deck that reported, else top-level; ``None`` = unknown."""
    if not st:
        return None, None
    devices = st.get("devices")
    if isinstance(devices, dict):
        for d in devices.values():
            if isinstance(d, dict) and isinstance(d.get("power"), dict):
                scr = d.get("screen")
                return d["power"], scr if isinstance(scr, dict) else None
    p, scr = st.get("power"), st.get("screen")
    return (p if isinstance(p, dict) else None), (scr if isinstance(scr, dict) else None)


def power_text(p: Mapping[str, Any]) -> str:
    lvl = p.get("level")
    level = "?" if not isinstance(lvl, int) else f"{lvl} %"
    return tr("pw_battery" if p.get("on_battery") else "pw_usb", level=level)


def deck_volume(st: Mapping[str, Any] | None) -> int | None:
    """The deck's sound volume (0..100) from status.json: the first deck that reported one,
    else the top level; ``None`` = unknown (no bridge, or a deck app without a volume)."""
    if not st:
        return None
    cands: list[Any] = []
    devices = st.get("devices")
    if isinstance(devices, dict):
        cands += [d.get("volume") for d in devices.values() if isinstance(d, dict)]
    cands.append(st.get("volume"))
    for v in cands:
        if isinstance(v, dict) and isinstance(v.get("level"), int)                 and not isinstance(v.get("level"), bool):
            return max(0, min(100, v["level"]))
    return None


def deck_bright(st: Mapping[str, Any] | None) -> int | None:
    """The deck's normal screen level (10..100, its sun fader) from its last ``screen``
    report in status.json; ``None`` = unknown."""
    _p, scr = deck_power(st)
    if scr is None and st:  # no power report yet: the screen report alone
        devices = st.get("devices")
        cands = [d.get("screen") for d in devices.values() if isinstance(d, dict)] \
            if isinstance(devices, dict) else []
        cands.append(st.get("screen"))
        scr = next((c for c in cands if isinstance(c, dict)), None)
    b = (scr or {}).get("bright")
    return b if isinstance(b, int) and not isinstance(b, bool) else None


def power_line(st: Mapping[str, Any] | None) -> str:
    """The tooltip's deck line: power, screen and volume ("" = nothing known)."""
    p, scr = deck_power(st)
    vol = deck_volume(st)
    if p is None:
        return tr("vol_line", level=vol) if vol is not None else ""
    if not (st or {}).get("link") or not p.get("live", True):
        return tr("pw_line_lost", power=power_text(p))
    line = tr("pw_line", power=power_text(p))
    if p.get("on_battery"):
        line = "⚠ " + line
    if scr and isinstance(scr.get("level"), int):
        line += ", " + tr("pw_line_screen", level=scr["level"])
    if vol is not None:
        line += ", " + tr("pw_line_volume", level=vol)
    return line


class PowerWarner:
    """One toast when the deck goes on battery, one when it drops to ``threshold`` % or
    below, per episode: not again on every poll or after a reconnect while it's still on
    battery, but again after it has been back on USB power. Only live reports count (a report
    from before the link dropped is history, not news)."""

    def __init__(self) -> None:
        self.battery = False
        self.low = False

    def update(self, st: Mapping[str, Any] | None, threshold: int) -> list[tuple[str, str]]:
        p, _ = deck_power(st)
        if p is None or not (st or {}).get("link") or not p.get("live", True):
            return []
        if not p.get("on_battery"):
            self.battery = self.low = False
            return []
        out: list[tuple[str, str]] = []
        lvl = p.get("level")
        level = "?" if not isinstance(lvl, int) else f"{lvl} %"
        if not self.battery:
            self.battery = True
            out.append((tr("pw_on_battery_title"), tr("pw_on_battery_body", level=level)))
        if isinstance(lvl, int) and lvl <= threshold and not self.low:
            self.low = True
            out.append((tr("pw_low_title"), tr("pw_low_body", level=level)))
        return out
