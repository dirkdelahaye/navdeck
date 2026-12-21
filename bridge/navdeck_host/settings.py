"""Per-user settings, persisted as JSON (``%APPDATA%\\NavDeck\\settings.json``).

Start-with-Windows is deliberately *not* stored here: the registry Run value is the single
source of truth for that (the Windows app's ``Autostart``), so the switch can never disagree with what
Windows will actually do at logon.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import backlight as BL  # bridge/backlight.py
import i18n  # bridge/i18n.py

log = logging.getLogger("navdeck.app")

NOTIFY_MODES = ("off", "problems", "all")
DECK_NAME_MAX = 40


@dataclass
class Settings:
    # Windows notifications on a status change; same meaning as tray.ps1's -Notify:
    #   off      never, just the dot
    #   problems only when it turns red or amber
    #   all      every change, including back to green
    notify: str = "problems"
    # bridge config file; "" = the default (bridge.toml next to bridge.py / NavDeck.exe)
    config_path: str = ""
    # extra command-line arguments for bridge.py, e.g. "--dry-run --no-adb"
    bridge_args: str = ""
    # seconds after which status.json counts as stale (bridge hung)
    stale_after: float = 10.0
    # deck sounds, as ids the deck listed in its hello (e.g. "notifications/Altair.ogg");
    # "" = the deck's built-in default. The bridge reads these two keys from this very file
    # (--deck-settings) and pushes them to the deck on change, so saving applies them live.
    notify_sound: str = ""
    click_sound: str = ""
    # the deck vibrates briefly on every press, where it has a vibrator (the bridge reads
    # this key from this file too and sends it in the deck's "settings")
    haptics: bool = True
    # PC keys (type = "pc", bridge/pcaction.py): a deck key may start programs, press keys and
    # change the volume on this PC. Off = every such key does nothing, whatever the layout
    # says. The bridge reads this key from this file too and applies it live.
    pc_keys: bool = True
    # "en" | "nl": the Windows app's own text AND the deck's (its UI text and the layout labels).
    # The bridge reads this key from this file too (--deck-settings) and, when present, it wins
    # over the per-deck language in bridge.toml / decks.json (docs/layouts.md "Language").
    # "" = follow the Windows display language (J14), until the user picks one in Settings.
    language: str = ""
    # the deck's screen (bridge/backlight.py; the bridge reads these keys from this file too
    # and sends them to the deck as a "backlight" message, live)
    backlight_idle: bool = True             # dim after backlight_idle_min without a touch
    backlight_idle_min: float = 10.0
    backlight_dim: int = 20                 # 0..100, 0 = off
    backlight_bright: int = 100             # normal brightness, 10..100
    backlight_night: str = "off"            # off | sun (HA sun.sun) | time (window below)
    backlight_night_start: str = "22:00"
    backlight_night_end: str = "07:00"
    backlight_night_level: int = 5
    backlight_low_battery_dim: bool = True  # cap brightness while the deck's battery is low
    # toast when the deck's battery (on battery) is at or below this %
    battery_warn_pct: int = 20
    # toast "deck app out of date" (once per deck build that isn't main's); off = only the
    # Overview's "Install deck app update" shows it
    notify_build: bool = True
    # what the user calls each deck, by config id ({"desirez": "Desire Z"}): display only.
    # The id in bridge.toml stays what layouts, logs and the bridge use.
    deck_names: dict[str, str] = field(default_factory=dict)

    def validated(self) -> "Settings":
        s = Settings(**asdict(self))
        if s.notify not in NOTIFY_MODES:
            s.notify = Settings.notify
        try:
            s.stale_after = max(3.0, float(s.stale_after))
        except (TypeError, ValueError):
            s.stale_after = Settings.stale_after
        s.config_path = str(s.config_path or "").strip()
        s.bridge_args = str(s.bridge_args or "").strip()
        s.notify_sound = s.notify_sound.strip() if isinstance(s.notify_sound, str) else ""
        s.click_sound = s.click_sound.strip() if isinstance(s.click_sound, str) else ""
        s.haptics = s.haptics if isinstance(s.haptics, bool) else True
        s.pc_keys = s.pc_keys if isinstance(s.pc_keys, bool) else True
        s.language = i18n.normalize(s.language, default="") if isinstance(s.language, str) else ""
        bl = BL.settings_from(asdict(s))  # the same clamping the bridge applies
        s.backlight_idle, s.backlight_idle_min = bl.idle, bl.idle_min
        s.backlight_dim, s.backlight_bright = bl.dim, bl.bright
        s.backlight_night, s.backlight_night_level = bl.night, bl.night_level
        s.backlight_night_start, s.backlight_night_end = bl.night_start, bl.night_end
        s.backlight_low_battery_dim = bl.low_battery_dim
        s.notify_build = s.notify_build if isinstance(s.notify_build, bool) else True
        names = s.deck_names if isinstance(s.deck_names, dict) else {}
        s.deck_names = {str(k): v.strip()[:DECK_NAME_MAX] for k, v in names.items()
                        if isinstance(v, str) and v.strip() and str(k).strip()}
        try:
            s.battery_warn_pct = int(max(1, min(99, int(s.battery_warn_pct))))
        except (TypeError, ValueError):
            s.battery_warn_pct = Settings.battery_warn_pct
        return s

    def bridge_argv(self) -> list[str]:
        """``bridge_args`` split on whitespace; double/single quotes group, and backslashes
        are literal (so Windows paths work unquoted)."""
        lex = shlex.shlex(self.bridge_args, posix=True)
        lex.whitespace_split = True
        lex.escape = ""
        lex.commenters = ""
        return list(lex)


def load(path: Path) -> Settings:
    """Read settings; a missing or broken file gives the defaults (never raises)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError) as e:
        log.warning("settings unreadable, using defaults: %s", e)
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    known = {f.name for f in fields(Settings)}
    return Settings(**{k: v for k, v in raw.items() if k in known}).validated()


def save(path: Path, settings: Settings) -> None:
    """Write atomically (temp file + rename), creating the folder if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(settings.validated()), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
