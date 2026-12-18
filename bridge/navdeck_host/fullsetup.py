"""Full setup of a rooted deck, and undoing it (J31, docs/user-journey.md "5. Add the deck").

A deck runs in one of two ways:

- **simple** (the default, and the only way without root): NavDeck runs the deck app while
  the device is connected and starts it when it connects (``bridge.AppStarter``). Nothing on
  the device changes beyond the installed app.
- **full** (rooted devices, after the user said yes): the device profile's steps below. The
  mode is kept in the deck's config (``[devices.<name>] setup = "full"``, this PC's
  ``bridge.local.toml``).

A step is one thing on the device, with ``apply`` and ``restore``. Which steps a device gets
is the device profile's call (``devices.full_setup_for``), per device *family*, never per
model: every rooted device gets ``boot_start`` and ``power_off``, a TomTom NAV4 sat-nav also
``boot_screen``. A step detects what this unit has (its screen size, which splash files exist)
instead of assuming one tested model. A new device family adds its own step here, names it in
its profile, and ships what it installs in ``bridge/profiles/<family>/`` (and only
there).

Every device command goes through :class:`Adb` (an injectable ``runner``), always under the
device lock (the caller holds it). Device limits these steps respect: on a NAV4 sat-nav ``/data`` and every writable mount are
``noexec`` and ``/system`` can't change, so nothing is executed or written there; its shell has
``cat``, ``ls``, ``rm`` and ``[`` but no ``cp``, ``grep``, ``head`` or ``which``, so files are
copied with ``cat a > b`` (which keeps the owner and mode) and output is filtered on the PC.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

_NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}

PACKAGE = "com.navdeck"
BOOT_RECEIVER = f"{PACKAGE}/.BootReceiver"
SPLASH_DIR = "/data/ttcontent/common/installed"
TMP = "/data/local/tmp/navdeck_splash.png"

MODES = ("simple", "full")


class StepError(RuntimeError):
    """A step that didn't take; the message is for the activity log (plain English)."""


class Adb:
    """``adb -s <serial>`` for one device."""

    def __init__(self, exe: str, serial: str, runner: Callable[..., Any] = subprocess.run
                 ) -> None:
        self.exe, self.serial, self.runner = exe, serial, runner

    def _run(self, args: list[str], timeout: float) -> tuple[int, str]:
        cmd = [self.exe] + (["-s", self.serial] if self.serial else []) + args
        try:
            r = self.runner(cmd, capture_output=True, text=True, timeout=timeout, **_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise StepError(f"the device didn't answer ({args[0]})") from None
        except OSError as e:
            raise StepError(f"adb failed: {e}") from None
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).replace("\r", "")

    def sh(self, command: str, timeout: float = 30.0) -> str:
        rc, out = self._run(["shell", command], timeout)
        if rc != 0:
            raise StepError(f"'{command}' failed: {out.strip()[:200]}")
        return out

    def push(self, local: Path, remote: str, timeout: float = 60.0) -> None:
        rc, out = self._run(["push", str(local), remote], timeout)
        if rc != 0:
            raise StepError(f"copying {local.name} to the device failed: {out.strip()[:200]}")

    def size(self, path: str) -> int | None:
        """A file's size from ``ls -l`` (no ``stat`` on every shell), None if it's missing."""
        out = self.sh(f"ls -l {path} 2>/dev/null; true")
        for line in out.splitlines():
            # toolbox ls: "-rw-rw-r-- root sdcard_tt_rw 150581 2026-12-01 12:21 name": the
            # size is the number in front of the date
            parts = line.split()
            if not line.startswith("-"):
                continue
            for i, p in enumerate(parts[1:], 1):
                if re.match(r"\d{4}-\d\d-\d\d$", p) and parts[i - 1].isdigit():
                    return int(parts[i - 1])
        return None

    def root(self) -> bool:
        return "uid=0(" in self.sh("id")


@dataclass
class Context:
    adb: Adb
    splash_dir: Path | None   # the profile's boot screens (navdeck_<size>.png), if it has any
    say: Callable[[str], None]


class Step:
    id = ""

    def apply(self, ctx: Context) -> None:
        raise NotImplementedError

    def restore(self, ctx: Context) -> None:
        raise NotImplementedError


class BootStart(Step):
    """The deck app starts when the device starts. The app's ``BootReceiver``
    (``BOOT_COMPLETED``) ships switched off (``android:enabled="false"``); this switches it on
    with ``pm enable`` (the component's state survives app updates, not an uninstall:
    ``setupmode.reapply_after_replace``), restore with ``pm disable``. Root isn't what makes a boot start possible, but it is part of the full setup
    only: a simple deck is started when it connects. Android 3.1+ only delivers
    ``BOOT_COMPLETED`` to an app that has been started once since it was installed: the install
    does that (``am start``)."""
    id = "boot_start"

    def _set(self, ctx: Context, verb: str) -> None:
        out = ctx.adb.sh(f"pm {verb} {BOOT_RECEIVER}", timeout=60.0)
        want = "enabled" if verb == "enable" else "disabled"
        if f"new state: {want}" not in out:
            raise StepError(f"starting with the device wasn't {want}: {out.strip()[:200]}")

    def apply(self, ctx: Context) -> None:
        self._set(ctx, "enable")
        ctx.say("starts with the device: on")

    def restore(self, ctx: Context) -> None:
        self._set(ctx, "disable")
        ctx.say("starts with the device: off")


class PowerOff(Step):
    """Switching the deck off from this PC (``bridge.deck_power_off``: Android's orderly
    shutdown, which needs a root shell). Nothing changes on the device; the deck card gets
    "Turn off" and the deck goes off when Windows shuts down."""
    id = "power_off"

    def apply(self, ctx: Context) -> None:
        if not ctx.adb.root():
            raise StepError("the device's shell isn't root, so it can't be switched off from "
                            "the PC")
        ctx.say("switching off from this PC: on")

    def restore(self, ctx: Context) -> None:
        ctx.say("switching off from this PC: off")


def splash_names(ls_output: str) -> list[str]:
    """TomTom's boot-screen files in its content folder: ``splash_<w>x<h>[_par_<n>].png``
    (the GO 5000 has 480x272, 480x800, 800x480_par_1135 and 908x480). Not the ``.orig``."""
    return sorted({m.group(1) for m in re.finditer(
        r"(?<![\w.])(splash_\d+x\d+(?:_par_\d+)?\.png)(?![\w.])", ls_output)})


def screen_size(dumpsys_window: str) -> tuple[int, int] | None:
    """The panel's own size from ``dumpsys window`` ("Display: init=480x272 … raw=480x272")."""
    for key in ("raw", "init", "cur", "app"):
        m = re.search(rf"\b{key}=(\d+)x(\d+)", dumpsys_window)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def pick_splash(names: list[str], size: tuple[int, int], have: set[str]) -> list[str]:
    """The device's splash file(s) for its screen that we have an image for (``have``: the
    ``<size>`` part of the profile's ``navdeck_<size>.png``). Same orientation as the panel; a
    ``_par_`` file (non-square pixels) counts for its pixel size."""
    w, h = size
    out = []
    for n in names:
        part = n[len("splash_"):-len(".png")]
        m = re.match(r"(\d+)x(\d+)", part)
        if m and (int(m.group(1)), int(m.group(2))) == (w, h) and part in have:
            out.append(n)
    return out


class Nav4BootScreen(Step):
    """The NavDeck boot screen on a NAV4 sat-nav (J30): TomTom's boot program
    (``tt_boot_anim``) draws ``splash_<w>x<h>.png`` from its content folder on ``/data`` (no
    system change). The maker's original stays on the device as ``<file>.orig`` (copyrighted:
    never in the repo); restore copies it back and keeps the ``.orig``. Shows from the next
    start. TomTom's ``filecheck.md5`` lists the file, so a TomTom content update could put the
    original back."""
    id = "boot_screen"

    def _targets(self, ctx: Context) -> list[str]:
        names = splash_names(ctx.adb.sh(f"ls {SPLASH_DIR}"))
        size = screen_size(ctx.adb.sh("dumpsys window", timeout=30.0))
        if ctx.splash_dir is None:
            raise StepError("this kind of device has no NavDeck boot screen")
        if size is None:
            raise StepError("couldn't read the screen size")
        have = {p.stem[len("navdeck_"):] for p in ctx.splash_dir.glob("navdeck_*.png")}
        found = pick_splash(names, size, have)
        if not found:
            raise StepError(f"no boot screen for a {size[0]}x{size[1]} screen "
                            f"(the device has {', '.join(names) or 'none'})")
        return found

    def apply(self, ctx: Context) -> None:
        adb = ctx.adb
        for name in self._targets(ctx):
            assert ctx.splash_dir is not None  # _targets checked it
            ours = ctx.splash_dir / f"navdeck_{name[len('splash_'):]}"
            live, orig = f"{SPLASH_DIR}/{name}", f"{SPLASH_DIR}/{name}.orig"
            size_ours = ours.stat().st_size
            if adb.size(orig) is None:
                if adb.size(live) == size_ours:
                    # already NavDeck's, and no original kept: never overwrite the only copy
                    # we could restore from with our own picture
                    ctx.say(f"{name}: already the NavDeck boot screen (no original kept)")
                    continue
                adb.sh(f"cat {live} > {orig} && sync")
                if adb.size(orig) != adb.size(live):
                    raise StepError(f"keeping the original {name} failed")
                ctx.say(f"{name}: original kept as {name}.orig")
            if adb.size(live) == size_ours:
                ctx.say(f"{name}: already the NavDeck boot screen")
                continue
            adb.push(ours, TMP)
            try:
                adb.sh(f"cat {TMP} > {live} && sync")
            finally:
                adb.sh(f"rm {TMP}; true")
            if adb.size(live) != size_ours:
                raise StepError(f"writing {name} failed (its size differs)")
            ctx.say(f"{name}: NavDeck boot screen (shows from the next start)")

    def restore(self, ctx: Context) -> None:
        adb = ctx.adb
        done = False
        for name in splash_names(adb.sh(f"ls {SPLASH_DIR}")):
            live, orig = f"{SPLASH_DIR}/{name}", f"{SPLASH_DIR}/{name}.orig"
            o = adb.size(orig)
            if o is None:
                continue
            if adb.size(live) != o:
                adb.sh(f"cat {orig} > {live} && sync")
                if adb.size(live) != o:
                    raise StepError(f"putting the original {name} back failed")
            ctx.say(f"{name}: the original boot screen (its copy {name}.orig stays)")
            done = True
        if not done:
            ctx.say("boot screen: nothing to put back (no original kept on the device)")


STEPS: dict[str, Step] = {s.id: s for s in (Nav4BootScreen(), BootStart(), PowerOff())}


def run(mode: str, steps: list[str] | tuple[str, ...], ctx: Context) -> None:
    """``full``: apply every step in order; ``simple``: restore them, in reverse. Raises
    :class:`StepError` at the first step that fails (the steps before it stay done; running
    it again is safe: every step checks before it changes anything)."""
    if mode not in MODES:
        raise ValueError(mode)
    order = list(steps) if mode == "full" else list(reversed(steps))
    for sid in order:
        step = STEPS[sid]
        (step.apply if mode == "full" else step.restore)(ctx)
