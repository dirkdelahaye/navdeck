"""Where the app keeps its files.

- settings (roams with the user):       %APPDATA%\\NavDeck\\settings.json
- runtime (logs, status.json,
  play_sound.json; local):              %LOCALAPPDATA%\\NavDeck\\
- bridge config (bridge.toml, bridge.local.toml, decks.json, layouts):
                                        %APPDATA%\\NavDeck\\ (``userconfig``, docs/install.md);
                                        migrated from a checkout or seeded on first run
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import APP_NAME

BRIDGE_DIR = Path(__file__).resolve().parent.parent  # bridge/ in a source checkout


def _env_dir(var: str, fallback: Path) -> Path:
    base = os.environ.get(var)
    return Path(base) if base else fallback


def settings_dir() -> Path:
    """%APPDATA%\\NavDeck; ``NAVDECK_CONFIG_DIR`` moves it (and the bridge config)."""
    over = os.environ.get("NAVDECK_CONFIG_DIR", "").strip()
    if over:
        return Path(over)
    return _env_dir("APPDATA", Path.home() / "AppData" / "Roaming") / APP_NAME


def runtime_dir() -> Path:
    return _env_dir("LOCALAPPDATA", Path.home() / "AppData" / "Local") / APP_NAME


def settings_file() -> Path:
    return settings_dir() / "settings.json"


def bridge_log() -> Path:
    return runtime_dir() / "bridge.log"


def app_log() -> Path:
    return runtime_dir() / "app.log"


def status_file() -> Path:
    return runtime_dir() / "status.json"


def play_request_file() -> Path:
    """One-shot "play this sound on the deck" request, consumed by the bridge (Test buttons)."""
    return runtime_dir() / "play_sound.json"


def default_config() -> Path:
    """%APPDATA%\\NavDeck\\bridge.toml, created on first use: migrated from the checkout's
    bridge.toml next to bridge.py, else seeded from bridge.example.toml. If that can't be
    written, the checkout's file (``userconfig.ensure``)."""
    if str(BRIDGE_DIR) not in sys.path:
        sys.path.insert(0, str(BRIDGE_DIR))
    import userconfig
    return userconfig.ensure(runtime_dir() / "ha_token", BRIDGE_DIR).path
