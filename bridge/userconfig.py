"""Where the bridge config lives: ``%APPDATA%\\NavDeck\\`` (docs/install.md).

The program folder may be read-only (an installed NavDeck), so the files the app writes live
in the user's config folder:

    %APPDATA%\\NavDeck\\bridge.toml        host settings + decks
    %APPDATA%\\NavDeck\\bridge.local.toml  this machine's private additions (adb serials)
    %APPDATA%\\NavDeck\\decks.json         deploy state (machine-written)
    %APPDATA%\\NavDeck\\layouts\\          the layout library

``NAVDECK_CONFIG_DIR`` overrides the folder (tests, a side-by-side test install).

- :func:`resolve` (``bridge.py`` by hand): the user config if it exists, else the checkout's
  ``bridge.toml`` next to ``bridge.py`` (a dev run that was never migrated).
- :func:`ensure` (the app's host): the same, but a missing user config is first *migrated*
  from the checkout (copied; the originals stay) or, with no checkout config either, *seeded*
  from ``bridge.example.toml``. If that fails the checkout's file is used and the reason
  logged.

Stdlib only (``navdeck_host.tomlpatch`` is stdlib too).
"""
from __future__ import annotations

import logging
import os
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent          # bridge/ (in a checkout or an install)
PROJECT_ROOT = HERE.parent
APP_NAME = "NavDeck"
CONFIG_NAME = "bridge.toml"
LOCAL_NAME = "bridge.local.toml"
LEGACY_NAME = "actions.toml"
DECKS_NAME = "decks.json"
LAYOUTS_NAME = "layouts"
EXAMPLE = HERE / "bridge.example.toml"
BUNDLED_LAYOUTS = PROJECT_ROOT / "deck" / "layouts"

log = logging.getLogger("navdeck.config")


def config_dir() -> Path:
    """``NAVDECK_CONFIG_DIR``, else ``%APPDATA%\\NavDeck``."""
    over = os.environ.get("NAVDECK_CONFIG_DIR", "").strip()
    if over:
        return Path(over)
    base = os.environ.get("APPDATA")
    return (Path(base) if base else Path.home() / "AppData" / "Roaming") / APP_NAME


def runtime_dir() -> Path:
    """``%LOCALAPPDATA%\\NavDeck`` (logs, status, token, device lock)."""
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / "AppData" / "Local") / APP_NAME


def user_config() -> Path:
    return config_dir() / CONFIG_NAME


def checkout_config(bridge_dir: Path | None = None) -> Path | None:
    """``bridge.toml`` (else a legacy ``actions.toml``) next to ``bridge.py``, if any."""
    bridge_dir = HERE if bridge_dir is None else bridge_dir
    for name in (CONFIG_NAME, LEGACY_NAME):
        p = bridge_dir / name
        if p.is_file():
            return p
    return None


def resolve() -> Path:
    """The config ``bridge.py`` uses without ``-c``; never writes anything."""
    user = user_config()
    if user.is_file():
        return user
    return checkout_config() or HERE / CONFIG_NAME


@dataclass
class Outcome:
    path: Path
    action: str                 # "user" | "migrated" | "seeded" | "fallback"
    copied: list[str] = field(default_factory=list)
    error: str = ""


def _abs(value: str, base: Path) -> str:
    p = Path(os.path.expandvars(value)).expanduser()
    return str(p if p.is_absolute() else (base / p).resolve())


def _patch(text: str, table: str, values: dict[str, object]) -> str:
    from navdeck_host import tomlpatch  # bridge/ is on sys.path wherever this runs
    return tomlpatch.patch(text, table, values)


def _copy_layouts(src: Path, dst: Path) -> list[str]:
    """``src/*.toml`` into ``dst`` (existing files in ``dst`` win)."""
    dst.mkdir(parents=True, exist_ok=True)
    done = []
    if src.is_dir():
        for f in sorted(src.glob("*.toml")):
            target = dst / f.name
            if not target.exists():
                shutil.copy2(f, target)
                done.append(f"layouts/{f.name}")
    return done


def migrate(src: Path, dst_dir: Path) -> list[str]:
    """Copy the checkout's config files from ``src`` (bridge.toml or actions.toml) into
    ``dst_dir``; relative paths in it are made absolute (or moved along, for the layout
    library). Returns what was copied. Raises OSError / ValueError; writes ``bridge.toml``
    last, so a half-done migration is retried next time."""
    text = src.read_text(encoding="utf-8")
    raw = tomllib.loads(text)
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for name in (LOCAL_NAME if src.name == CONFIG_NAME else f"{src.stem}.local.toml",):
        if (src.parent / name).is_file():
            shutil.copy2(src.parent / name, dst_dir / LOCAL_NAME)
            copied.append(LOCAL_NAME)
    b = raw.get("bridge") if isinstance(raw.get("bridge"), dict) else {}
    ha = raw.get("homeassistant") if isinstance(raw.get("homeassistant"), dict) else {}
    bridge_set: dict[str, object] = {}
    if b.get("layouts_dir"):
        bridge_set["layouts_dir"] = _abs(str(b["layouts_dir"]), src.parent)
    elif "devices" in raw:
        # the default library sits next to the code (deck/layouts); give the user a copy
        copied += _copy_layouts(src.parent.parent / "deck" / "layouts", dst_dir / LAYOUTS_NAME)
        bridge_set["layouts_dir"] = LAYOUTS_NAME
    decks_value = str(b.get("decks_file", ""))
    if decks_value:
        bridge_set["decks_file"] = _abs(decks_value, src.parent)
    elif (src.parent / DECKS_NAME).is_file():
        shutil.copy2(src.parent / DECKS_NAME, dst_dir / DECKS_NAME)
        copied.append(DECKS_NAME)
    if b.get("status_file") and not Path(str(b["status_file"])).expanduser().is_absolute():
        bridge_set["status_file"] = _abs(str(b["status_file"]), src.parent)
    if bridge_set:
        text = _patch(text, "bridge", bridge_set)
    tf = str(ha.get("token_file", ""))
    if tf:
        absolute = _abs(tf, src.parent)
        if absolute != str(Path(os.path.expandvars(tf)).expanduser()):
            text = _patch(text, "homeassistant", {"token_file": absolute})
    tmp = dst_dir / (CONFIG_NAME + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, dst_dir / CONFIG_NAME)
    copied.insert(0, f"{src.name} -> {CONFIG_NAME}")
    return copied


def seed(dst_dir: Path, token_file: Path) -> list[str]:
    """A fresh ``bridge.toml`` from ``bridge.example.toml`` and the bundled layouts. The
    example's sample decks are replaced by one deck, ``deck``, that takes the only adb device
    (no serial); docs/adding-a-device.md adds more."""
    from navdeck_host import tomlpatch
    text = EXAMPLE.read_text(encoding="utf-8")
    text = tomlpatch.remove_table(text, "devices")
    text = _patch(text, "homeassistant", {"token_file": str(token_file)})
    text = _patch(text, "bridge", {"layouts_dir": LAYOUTS_NAME})
    layouts = sorted(p.stem for p in BUNDLED_LAYOUTS.glob("*.toml"))
    deck = {"port": 7070}
    if layouts:
        deck["layout"] = "example" if "example" in layouts else layouts[0]
    text = _patch(text, "devices.deck", deck)
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied = _copy_layouts(BUNDLED_LAYOUTS, dst_dir / LAYOUTS_NAME)
    tmp = dst_dir / (CONFIG_NAME + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, dst_dir / CONFIG_NAME)
    return [f"{EXAMPLE.name} -> {CONFIG_NAME}", *copied]


def ensure(token_file: Path | None = None, bridge_dir: Path | None = None) -> Outcome:
    """The config the app uses, creating the user config on first run (see module doc)."""
    bridge_dir = HERE if bridge_dir is None else bridge_dir
    user = user_config()
    if user.is_file():
        return Outcome(user, "user")
    src = checkout_config(bridge_dir)
    try:
        if src is not None:
            copied = migrate(src, user.parent)
            log.info("config migrated from %s to %s: %s", src.parent, user.parent,
                     ", ".join(copied))
            return Outcome(user, "migrated", copied)
        copied = seed(user.parent, token_file or runtime_dir() / "ha_token")
        log.info("new config in %s (from %s)", user.parent, EXAMPLE.name)
        return Outcome(user, "seeded", copied)
    except (OSError, ValueError) as e:  # tomllib/tomlpatch errors are ValueErrors
        fallback = src or bridge_dir / CONFIG_NAME
        log.warning("could not create %s (%s); using %s", user, e, fallback)
        return Outcome(fallback, "fallback", error=str(e))
