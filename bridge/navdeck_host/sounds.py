"""Deck sounds for the Settings window: what the deck can play, and the Test button.

The bridge copies the deck's ``hello`` (docs/protocol.md) into status.json as ``deck``:
``{"sounds": [...ids...], "sound_defaults": {"notify_sound": id, "click_sound": id}, ...}``.
A sound id is the deck's own name for a sound (Android: a path under /system/media/audio,
e.g. ``notifications/Altair.ogg``); "" means "the deck's default". No tkinter in here, so
it is testable on its own; the UI text lives in ``TEXT``.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import i18n  # bridge/i18n.py

KEYS = ("notify_sound", "click_sound")

# folders listed first per picker (the rest follow): chimes for notifications, ticks for taps
PREFERRED = {"notify_sound": ("notifications",), "click_sound": ("ui",)}

# All UI text for the sound pickers: bridge/i18n.py keys "snd_*", in the current language.
TEXT = i18n.Section("snd_")


@dataclass(frozen=True)
class DeckSounds:
    sounds: tuple[str, ...] = ()
    defaults: Mapping[str, str] = field(default_factory=dict)
    known: bool = False   # the deck sent a hello (even if it listed no sounds)
    linked: bool = False  # a device link is up right now
    haptics: bool = False  # the deck can vibrate (hello caps.haptics)


def from_status(st: Mapping[str, Any] | None) -> DeckSounds:
    """What the deck reported, from a parsed status.json (``None`` = no bridge)."""
    if not isinstance(st, Mapping):
        return DeckSounds()
    deck = st.get("deck")
    linked = bool(st.get("link"))
    if not isinstance(deck, Mapping):
        return DeckSounds(linked=linked)
    sounds = deck.get("sounds")
    sounds = tuple(x for x in sounds if isinstance(x, str) and x) if isinstance(sounds, list) \
        else ()
    d = deck.get("sound_defaults")
    defaults = {k: d[k] for k in KEYS if isinstance(d, Mapping) and isinstance(d.get(k), str)}
    return DeckSounds(sounds, defaults, known=True, linked=linked,
                      haptics=deck.get("haptics") is True)


def short_name(sound_id: str) -> str:
    """``notifications/F1_New_SMS.ogg`` -> ``F1_New_SMS``."""
    base = sound_id.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[0] if "." in base else base


def label(sound_id: str) -> str:
    folder = sound_id.rsplit("/", 1)[0] if "/" in sound_id else ""
    return f"{short_name(sound_id)}  ({folder})" if folder else short_name(sound_id)


def choices(deck: DeckSounds, key: str, current: str) -> list[tuple[str, str]]:
    """``[(id, label), ...]`` for one picker: the default first, then the preferred folder,
    then the rest. A saved choice the deck no longer lists stays visible (marked)."""
    dflt = deck.defaults.get(key, "")
    first = TEXT["default"] + (f" ({short_name(dflt)})" if dflt else "")
    pref = PREFERRED.get(key, ())

    def rank(sid: str) -> tuple[int, str]:
        folder = sid.split("/", 1)[0]
        return (pref.index(folder) if folder in pref else len(pref), sid.lower())

    out = [("", first)] + [(s, label(s)) for s in sorted(deck.sounds, key=rank)]
    if current and current not in deck.sounds:
        out.insert(1, (current, f"{label(current)} - {TEXT['missing']}" if deck.known
                       else label(current)))
    return out


def effective(deck: DeckSounds, key: str, sound_id: str) -> str:
    """The id the deck would actually play for this choice ("" -> its default)."""
    return sound_id or deck.defaults.get(key, "")


def request_play(path: Path, sound_id: str, now: float | None = None) -> None:
    """Ask the running bridge to play ``sound_id`` on the deck (it deletes the file)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"sound": sound_id, "ts": time.time() if now is None else now}),
                   encoding="utf-8")
    os.replace(tmp, path)


def request_volume(path: Path, level: int, now: float | None = None) -> None:
    """Ask the running bridge to set the deck's volume (0..100), once (it deletes the file).
    Same one-shot file as ``request_play``: the deck keeps the level, so it is not a key of
    settings.json (re-sent on every reconnect, it would undo the deck's own slider)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    level = max(0, min(100, int(level)))
    tmp.write_text(json.dumps({"volume": level, "ts": time.time() if now is None else now}),
                   encoding="utf-8")
    os.replace(tmp, path)
