"""Find adb (Android platform-tools). NavDeck doesn't ship adb (docs/install.md: the
platform-tools binaries come under Google's SDK licence), so it uses the PC's:

1. ``[bridge] adb_path`` when it is a path or a name on PATH (default ``"adb"``);
2. the Android SDK: ``%ANDROID_HOME%``, ``%ANDROID_SDK_ROOT%``,
   ``%LOCALAPPDATA%\\Android\\Sdk`` (``platform-tools\\adb.exe``);
3. winget's ``Google.PlatformTools`` package folder (in case PATH wasn't refreshed yet).

Stdlib only.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Callable, Iterable, Mapping

EXE = "adb.exe" if os.name == "nt" else "adb"


def candidates(env: Mapping[str, str]) -> Iterable[Path]:
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if env.get(var):
            yield Path(env[var]) / "platform-tools" / EXE
    local = env.get("LOCALAPPDATA")
    if local:
        yield Path(local) / "Android" / "Sdk" / "platform-tools" / EXE
        pkgs = Path(local) / "Microsoft" / "WinGet" / "Packages"
        try:
            for d in sorted(pkgs.glob("Google.PlatformTools_*"), reverse=True):
                yield d / "platform-tools" / EXE
        except OSError:
            pass


def find(configured: str = "adb", env: Mapping[str, str] | None = None,
         which: Callable[[str], str | None] = shutil.which) -> str | None:
    """The adb to use, as a full path; ``None`` if there is none."""
    env = os.environ if env is None else env
    configured = (configured or "adb").strip()
    p = Path(os.path.expandvars(configured)).expanduser()
    if p.is_absolute() or os.sep in configured or "/" in configured:
        return str(p) if p.is_file() else None  # an explicit path: only that one
    hit = which(configured)
    if hit:
        return hit
    for c in candidates(env):
        if c.is_file():
            return str(c)
    return None
