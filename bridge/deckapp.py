"""The deck app's build: the stamp build.sh puts in the APK, and ``bridge.py install-apk``.

Build stamp: ``apps/android/build.sh`` writes ``assets/build.txt`` into the APK::

    commit=1a2b3c4d5e          (git short SHA; "-dirty" if tracked files differed; "unknown")
    time=2026-11-30T12:00:00Z  (UTC)

The deck reports it in its hello (``"build":{"commit":…,"time":…}``, docs/protocol.md), the
bridge stores it (status.json, decks.json) and the app compares it with ``main`` (a checkout)
or with the bundled APK's stamp (an installed NavDeck, docs/install.md).

``install-apk`` does what used to be done by hand (apps/android/README.md): take the device
lock, build in WSL, ``adb push`` + ``pm install -r`` + ``am start``, wait until the deck's
hello reports the new build, release the lock (also on failure).

Stdlib only at import time (the tray app imports the helpers); ``bridge`` is imported lazily.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

STAMP_ASSET = "assets/build.txt"
UNKNOWN = "unknown"
DEVICE_APK = "/data/local/tmp/navdeck.apk"
COMPONENT = "com.navdeck/.MainActivity"
PACKAGE = "com.navdeck"
# pm install's codes for "the installed app was signed with another key" (a developer's debug
# key, the pre-1.0.0 key): an update can't replace it, only an uninstall first can
SIGNATURE_ERRORS = ("INSTALL_FAILED_UPDATE_INCOMPATIBLE", "INCONSISTENT_CERTIFICATES")


def is_signature_error(text: str) -> bool:
    """The install failed because the app on the device has another signing key."""
    return any(code in (text or "") for code in SIGNATURE_ERRORS)
LOCK_NAME = "navdeck-device.lock"
# The APK an installed NavDeck ships (docs/install.md), next to bridge/ in the program folder.
BUNDLED_APK = REPO / "deck-app" / "navdeck.apk"

# adb/git/wsl are console programs: without this every call flashes a console window.
_NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


# --------------------------------------------------------------------------
# Build stamp
# --------------------------------------------------------------------------

def parse_build_stamp(text: str | None) -> dict[str, str]:
    """``build.txt`` -> ``{"commit", "time"}`` plus ``"version"`` when the stamp has one
    (build.sh writes the repo's VERSION since 2026-12-01); missing commit = ``"unknown"``."""
    commit, when, version = "", "", ""
    for line in (text or "").splitlines():
        k, sep, v = line.partition("=")
        if not sep:
            continue
        k, v = k.strip(), v.strip()
        if k == "commit":
            commit = v
        elif k == "time":
            when = v
        elif k == "version":
            version = v
    out = {"commit": commit or UNKNOWN, "time": when}
    if version:
        out["version"] = version
    return out


def same_build(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    """The same APK: commit and build time match (the version is informational)."""
    return bool(a) and bool(b) and (a.get("commit"), a.get("time")) == (  # type: ignore[union-attr]
        b.get("commit"), b.get("time"))  # type: ignore[union-attr]


def is_older(build: Mapping[str, Any] | None, target: Mapping[str, Any] | None) -> bool | None:
    """Is the deck's ``build`` older than ``target`` (the APK NavDeck carries)?

    ``None`` = can't tell (the target has no build time). A deck without a build (an app from
    before the stamp) or without a time is older; the same APK is not; otherwise the UTC build
    times decide (ISO strings compare in time order), so a newer dev build is never replaced
    by an older bundled one.
    """
    t = str((target or {}).get("time") or "")
    if not t:
        return None
    if not isinstance(build, Mapping):
        return True
    if same_build(build, target):
        return False
    have = str(build.get("time") or "")
    return not have or have < t


def short_version(build: Mapping[str, Any] | None) -> str:
    """What a person reads as the deck's version: ``1.2.0``, else the short commit
    (``1a2b3c4``), else ``""``."""
    if not build:
        return ""
    v = str(build.get("version") or "")
    if v:
        return v
    c = str(build.get("commit") or "")
    return "" if not c or c == UNKNOWN else c[:7] + ("-dirty" if c.endswith("-dirty") else "")


def read_apk_stamp(apk: Path) -> dict[str, str] | None:
    """The stamp inside an APK, ``None`` if it has none (built by an older build.sh)."""
    try:
        with zipfile.ZipFile(apk) as z:
            return parse_build_stamp(z.read(STAMP_ASSET).decode("utf-8", "replace"))
    except KeyError:
        return None


def is_clean(commit: str | None) -> bool:
    return bool(commit) and commit != UNKNOWN and not commit.endswith("-dirty")


# What the APK is built from (build.sh). A main commit that touches none of these (docs, the
# bridge, the tray app) doesn't make the deck's app out of date.
APK_INPUTS = ("apps/android", "deck/icons", "deck/fonts")


def matches_main(build: Mapping[str, Any] | None, main_sha: str | None,
                 same_app: Callable[[str], bool | None] | None = None) -> bool | None:
    """Does the deck run ``main``'s app? ``None`` = can't tell (no main SHA, e.g. not a checkout).

    A deck without a build (older app), an unknown or a dirty build all count as differing.
    A clean build of an older commit still matches when ``same_app(commit)`` says nothing
    the APK is built from changed between it and ``main`` (see ``app_unchanged_since``).
    """
    if not main_sha:
        return None
    commit = (build or {}).get("commit")
    if isinstance(commit, str) and commit == main_sha:
        return True  # the bundled APK's own (possibly -dirty) stamp
    if not isinstance(commit, str) or not is_clean(commit) or len(commit) < 7:
        return False
    if main_sha.lower().startswith(commit.lower()):
        return True
    return bool(same_app(commit)) if same_app is not None else False


def app_unchanged_since(commit: str, repo: Path = REPO,
                        runner: Callable[..., Any] = subprocess.run) -> bool | None:
    """True if ``APK_INPUTS`` are identical in ``commit`` and ``main``; None if git can't tell."""
    try:
        r = runner(["git", "-C", str(repo), "diff", "--quiet", commit, "refs/heads/main", "--",
                    *APK_INPUTS], capture_output=True, text=True, timeout=10, **_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: True, 1: False}.get(r.returncode)


def is_checkout(repo: Path = REPO) -> bool:
    """A source checkout (can build the APK in WSL, has git ``main``), not an installed copy."""
    return (repo / ".git").exists() and (repo / "apps" / "android" / "build.sh").is_file()


def default_apk(repo: Path = REPO) -> str:
    """What ``--no-build`` installs without ``[install] apk``: the bundled APK of an installed
    NavDeck, else build.sh's default output next to the checkout."""
    bundled = repo / "deck-app" / "navdeck.apk"
    return str(bundled if bundled.is_file() else repo.parent / "deckapp-build" / "navdeck.apk")


def bundled_build(repo: Path = REPO) -> dict[str, str] | None:
    """The stamp of the bundled APK (an installed NavDeck), ``None`` without one."""
    apk = repo / "deck-app" / "navdeck.apk"
    try:
        return read_apk_stamp(apk) if apk.is_file() else None
    except (OSError, zipfile.BadZipFile):
        return None


def reference_commit(repo: Path = REPO,
                     runner: Callable[..., Any] = subprocess.run) -> str | None:
    """What a deck's build is compared with: git ``main`` in a checkout, else the bundled
    APK's commit (docs/install.md). ``None`` = can't tell."""
    if is_checkout(repo):
        return main_head(repo, runner)
    b = bundled_build(repo)
    return b["commit"] if b and b.get("commit") != UNKNOWN else None


def describe(build: Mapping[str, Any] | None) -> str:
    """``1a2b3c4d5e · 2026-11-30 12:00`` for menus/tooltips (``""`` if no build)."""
    if not build:
        return ""
    commit = str(build.get("commit") or UNKNOWN)
    when = str(build.get("time") or "").replace("T", " ").rstrip("Z")[:16]
    return f"{commit} · {when}" if when else commit


def git(repo: Path, *args: str, runner: Callable[..., Any] = subprocess.run,
        timeout: float = 10) -> str | None:
    """``git -C repo args`` stdout (stripped), ``None`` on any failure."""
    try:
        r = runner(["git", "-C", str(repo), *args], capture_output=True, text=True,
                   timeout=timeout, **_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def main_head(repo: Path = REPO, runner: Callable[..., Any] = subprocess.run) -> str | None:
    """Full SHA of ``main`` in ``repo`` (shared by all its worktrees), ``None`` if unknown."""
    return git(repo, "rev-parse", "--verify", "-q", "refs/heads/main^{commit}", runner=runner)


def worktree_commit(repo: Path = REPO, runner: Callable[..., Any] = subprocess.run) -> str:
    """What build.sh would stamp: short HEAD, ``-dirty`` if tracked files changed."""
    sha = git(repo, "rev-parse", "--short=10", "HEAD", runner=runner)
    if not sha:
        return UNKNOWN
    changes = git(repo, "status", "--porcelain", "--untracked-files=no", runner=runner)
    return f"{sha}-dirty" if changes is None or changes else sha


# --------------------------------------------------------------------------
# Device lock (one physical deck; shared with people/sessions doing it by hand)
# --------------------------------------------------------------------------

class LockBusy(RuntimeError):
    pass


class DeviceLock:
    """``mkdir <dir>`` is the lock; ``<dir>/owner`` says "<name> <ISO time> <what>"."""

    def __init__(self, path: Path, name: str, what: str,
                 now: Callable[[], _dt.datetime] = lambda: _dt.datetime.now().astimezone()):
        self.path = path
        self.name = name
        self.what = what
        self.now = now
        self.held = False

    def owner(self) -> str:
        try:
            return (self.path / "owner").read_text(encoding="utf-8").strip()
        except OSError:
            return "(no owner file)"

    def acquire(self) -> None:
        try:
            self.path.mkdir()
        except FileExistsError:
            raise LockBusy(f"device lock is taken: {self.owner()} ({self.path})") from None
        self.held = True
        stamp = self.now().isoformat(timespec="seconds")
        (self.path / "owner").write_text(f"{self.name} {stamp} {self.what}\n", encoding="utf-8")

    def release(self) -> None:
        if not self.held:
            return
        try:
            (self.path / "owner").unlink(missing_ok=True)
            self.path.rmdir()
        finally:
            self.held = False


def default_lock_dir(repo: Path = REPO, runner: Callable[..., Any] = subprocess.run) -> Path:
    """``<main checkout>/.git/navdeck-device.lock``, also from a worktree (git-common-dir);
    without a checkout (an installed NavDeck) ``%LOCALAPPDATA%/NavDeck/navdeck-device.lock``."""
    if (repo / ".git").exists():
        common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir",
                     runner=runner)
        return (Path(common) if common else repo / ".git") / LOCK_NAME
    import userconfig
    rt = userconfig.runtime_dir()
    rt.mkdir(parents=True, exist_ok=True)
    return rt / LOCK_NAME


# --------------------------------------------------------------------------
# install-apk
# --------------------------------------------------------------------------

HELLO_SETTLE_S = 8.0  # a new link's hello is in status.json by then (2 s hello + 2 s writes)


class InstallError(RuntimeError):
    pass


class StillOldBuild(InstallError):
    """``pm install`` said Success, but the deck came back with the build it had before
    (the install didn't take): installing again would only loop."""


def wsl_path(p: Path | str) -> str:
    """``C:\\x\\y`` -> ``/mnt/c/x/y``."""
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        return f"/mnt/{s[0].lower()}{s[2:]}"
    return s


def windows_path(p: str) -> str:
    """``/mnt/c/x/y`` -> ``C:/x/y`` (other paths unchanged)."""
    if len(p) >= 6 and p.startswith("/mnt/") and p[5].isalpha() and p[6:7] in ("", "/"):
        return f"{p[5].upper()}:{p[6:] or '/'}"
    return p


def build_apk(repo: Path = REPO, *, wsl_distro: str = "Debian", wsl_repo: str = "",
              timeout: float = 900, runner: Callable[..., Any] = subprocess.run,
              say: Callable[[str], None] = lambda m: None) -> str:
    """Run ``apps/android/build.sh`` of ``repo`` in WSL; returns the APK's Windows path.
    Raises InstallError. Touches no device (no lock needed): the install-apk build and the
    host's dev-checkout auto-build (J16) both use it."""
    commit = worktree_commit(repo, runner)
    wrepo = wsl_repo or wsl_path(repo)
    script = f"cd {shlex.quote(wrepo)} && sh apps/android/build.sh"
    cmd = ["wsl", "-d", wsl_distro, "--", "env", f"BUILD_COMMIT={commit}",
           "bash", "-lc", script]
    say(f"building in WSL {wsl_distro} ({wrepo}), commit {commit} …")
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=timeout, env=env, **_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise InstallError(f"build timed out after {timeout:.0f} s") from None
    except OSError as e:
        raise InstallError(f"build failed to start: {e}") from None
    if r.returncode != 0:
        tail = "\n".join(((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-15:])
        raise InstallError(f"build failed (exit {r.returncode}):\n{tail}")
    lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    if not lines or not lines[-1].endswith(".apk"):
        raise InstallError(f"build printed no APK path: {r.stdout!r}")
    apk = windows_path(lines[-1])
    say(f"built {apk}")
    return apk


@dataclass
class InstallPlan:
    serial: str
    device: str
    adb: str = "adb"
    build: bool = True
    repo: Path = REPO
    wsl_distro: str = "Debian"
    wsl_repo: str = ""            # "" = derived from repo
    apk: str = ""                 # used with --no-build (a build reports its own path)
    build_timeout: float = 900
    push_timeout: float = 180
    install_timeout: float = 120  # pm install can hang (apps/android/README.md)
    start_timeout: float = 30
    hello_timeout: float = 90     # 0 = don't wait for the hello
    poll: float = 2.0
    status_files: list[Path] = field(default_factory=list)  # where a live bridge writes
    # the installed app has another signing key and the user agreed to replace it: ``adb
    # uninstall`` first (the deck's layouts and settings live on the PC, nothing is lost)
    replace: bool = False
    uninstall_timeout: float = 60
    # run under the device lock right after the app is installed and started (before the
    # hello): the host re-applies what an uninstall reset (fullsetup boot_start)
    after_install: Callable[[], None] | None = None


class Installer:
    """The install sequence; ``runner``/``sleep``/``clock`` are injectable for tests."""

    def __init__(self, plan: InstallPlan, lock: DeviceLock, *,
                 runner: Callable[..., Any] = subprocess.run,
                 say: Callable[[str], None] = lambda m: print(m, flush=True),
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 wallclock: Callable[[], float] = time.time) -> None:
        self.plan = plan
        self.lock = lock
        self.runner = runner
        self.say = say
        self.sleep = sleep
        self.clock = clock
        self.wallclock = wallclock  # status.json's activity.linked_at is wall-clock time
        self.installed_at: float | None = None  # wall clock just before pm install

    def run(self) -> dict[str, str]:
        """Returns the build the deck reports; raises LockBusy / InstallError."""
        self.lock.acquire()
        self.say(f"device lock taken ({self.lock.path})")
        try:
            apk = self.build() if self.plan.build else self.plan.apk
            if not Path(apk).is_file():
                raise InstallError(f"APK not found: {apk}")
            stamp = read_apk_stamp(Path(apk))
            self.say(f"APK {apk}: build {describe(stamp) or '(no build stamp)'}")
            if self.plan.replace:
                self.uninstall()
            self.install(apk)
            if self.plan.after_install is not None:
                self.plan.after_install()
            if self.plan.hello_timeout > 0 and stamp:
                return self.wait_for_hello(stamp)
            return stamp or {}
        finally:
            self.lock.release()
            self.say("device lock released")

    # -- steps ---------------------------------------------------------------
    def _run(self, cmd: list[str], timeout: float, what: str) -> Any:
        env = dict(os.environ, MSYS_NO_PATHCONV="1")  # Git Bash: keep /data/... as is
        try:
            r = self.runner(cmd, capture_output=True, text=True, timeout=timeout, env=env,
                            **_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise InstallError(f"{what} timed out after {timeout:.0f} s") from None
        except OSError as e:
            raise InstallError(f"{what} failed to start: {e}") from None
        return r

    def build(self) -> str:
        p = self.plan
        return build_apk(p.repo, wsl_distro=p.wsl_distro, wsl_repo=p.wsl_repo,
                         timeout=p.build_timeout, runner=self.runner, say=self.say)

    def _adb(self, *args: str, timeout: float, what: str) -> str:
        p = self.plan
        r = self._run([p.adb, "-s", p.serial, *args], timeout, what)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        if r.returncode != 0:
            raise InstallError(f"{what} failed (exit {r.returncode}): {out}")
        return out

    def uninstall(self) -> None:
        """``adb uninstall com.navdeck``: the app signed with another key goes, with its data
        on the device (nothing NavDeck keeps there: layouts and settings are on the PC). No
        app to remove is fine."""
        p = self.plan
        self.say(f"adb uninstall {PACKAGE} (the installed app has another signing key) …")
        r = self._run([p.adb, "-s", p.serial, "uninstall", PACKAGE], p.uninstall_timeout,
                      "adb uninstall")
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        if "Success" in out:
            self.say("the old app is removed")
            return
        # Android 2.3-4.x: DELETE_FAILED_INTERNAL_ERROR; newer: "Unknown package", "not
        # installed for 0"
        if re.search(r"DELETE_FAILED_INTERNAL_ERROR|Unknown package|not installed", out):
            self.say("no NavDeck app on the device to remove")
            return
        raise InstallError(f"adb uninstall failed (exit {r.returncode}): {out}")

    def install(self, apk: str) -> None:
        p = self.plan
        self.say(f"adb push -> {p.serial}:{DEVICE_APK} …")
        self._adb("push", apk, DEVICE_APK, timeout=p.push_timeout, what="adb push")
        self.say("pm install -r …")
        self.installed_at = self.wallclock()
        try:
            out = self._adb("shell", "pm", "install", "-r", DEVICE_APK,
                            timeout=p.install_timeout, what="pm install")
        except InstallError as e:
            if "timed out" in str(e):
                raise InstallError(f"{e}: pm install hangs when the runtime is degraded; "
                                   "'adb reboot' clears it, then retry "
                                   "(apps/android/README.md)") from None
            raise
        if "Success" not in out:  # Android 4.0's adb shell doesn't pass exit codes through
            raise InstallError(f"pm install failed: {out}")
        self.say("installed; starting the deck app …")
        out = self._adb("shell", "am", "start", "-n", COMPONENT, timeout=p.start_timeout,
                        what="am start")
        if "Error" in out:
            raise InstallError(f"am start failed: {out}")

    def reported_builds(self) -> list[dict[str, Any]]:
        """Every build a live bridge currently reports for this deck (status.json/decks.json)."""
        found = []
        for path in self.plan.status_files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            dev = (data.get("devices") or {}).get(self.plan.device)  # status.json
            if isinstance(dev, dict):
                found.append(dev.get("build"))
            deck = (data.get("decks") or {}).get(self.plan.device)    # decks.json
            if isinstance(deck, dict):
                found.append((deck.get("reported") or {}).get("build"))
        return [b for b in found if isinstance(b, dict)]

    def reported_links(self) -> list[tuple[Any, float]]:
        """(build, linked_at) of this deck's current link, from a bridge that publishes its
        ``activity`` (status.json ``devices.<name>``); empty without one."""
        out = []
        for path in self.plan.status_files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            devs = data.get("devices") if isinstance(data, dict) else None
            dev = devs.get(self.plan.device) if isinstance(devs, dict) else None
            if not isinstance(dev, dict) or not dev.get("link"):
                continue
            act = dev.get("activity")
            at = act.get("linked_at") if isinstance(act, dict) else None
            if isinstance(at, (int, float)):
                out.append((dev.get("build"), float(at)))
        return out

    def wait_for_hello(self, stamp: Mapping[str, str]) -> dict[str, str]:
        want = (stamp.get("commit"), stamp.get("time"))
        self.say(f"waiting up to {self.plan.hello_timeout:.0f} s for the deck's hello to "
                 f"report {describe(stamp)} …")
        deadline = self.clock() + self.plan.hello_timeout
        while True:
            for b in self.reported_builds():
                if (b.get("commit"), b.get("time")) == want:
                    self.say(f"deck reports build {describe(b)}")
                    return dict(b)
            if self.installed_at is not None:
                for b, at in self.reported_links():
                    # a link that came up after the install, settled (its hello is in), and
                    # still the old build: the install didn't take
                    settled = self.wallclock() - at >= HELLO_SETTLE_S
                    if at >= self.installed_at and settled and not same_build(b, stamp):
                        raise StillOldBuild(
                            f"installed, but the deck came back with "
                            f"{describe(b) if isinstance(b, dict) else 'no build'}, "
                            f"not {describe(stamp)}")
            if self.clock() >= deadline:
                raise InstallError(
                    f"installed, but no hello with build {describe(stamp)} within "
                    f"{self.plan.hello_timeout:.0f} s. Is the tray bridge running (and new enough "
                    "to store the build)? Watched: "
                    + ", ".join(str(p) for p in self.plan.status_files))
            self.sleep(self.plan.poll)


def _tray_status_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "NavDeck" / "status.json"


def plan_for(host: Any, device: str | None, *, build: bool = True, apk: str | None = None,
             wsl_distro: str | None = None, wsl_repo: str | None = None,
             hello_timeout: float = 90, status_file: Path | None = None) -> InstallPlan:
    """The install plan for a deck of ``host`` (bridge.Host): its serial, ``[install]`` and
    ``[bridge] adb_path``. Raises ValueError when the deck has no adb serial."""
    dev = host.device(device)
    if not dev.serial:
        raise ValueError(f"deck {dev.name!r} has no adb serial in {host.path}")
    inst = host.raw.get("install") if isinstance(host.raw.get("install"), dict) else {}
    bcfg = host.raw.get("bridge") if isinstance(host.raw.get("bridge"), dict) else {}
    adb = str(bcfg.get("adb_path", "adb"))
    adb = shutil.which(adb) or adb
    return InstallPlan(
        serial=dev.serial, device=dev.name, adb=adb, build=build and is_checkout(),
        wsl_distro=wsl_distro or str(inst.get("wsl_distro", "Debian")),
        wsl_repo=wsl_repo or str(inst.get("wsl_repo", "")),
        apk=apk or str(inst.get("apk") or "") or default_apk(),
        hello_timeout=hello_timeout,
        status_files=[status_file or _tray_status_file(), host.decks_file])


def cmd_install_apk(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="bridge.py install-apk",
        description="Build the deck app in WSL, install it on a deck over adb, start it and "
                    "wait until the deck reports the new build. Takes the device lock "
                    f"(.git/{LOCK_NAME}, or %LOCALAPPDATA%/NavDeck without a checkout) for "
                    "the whole run. An installed NavDeck (no checkout) never builds: it "
                    "installs its bundled deck-app/navdeck.apk.")
    ap.add_argument("-c", "--config", type=Path, default=None, help="bridge.toml (default: "
                    "%%APPDATA%%/NavDeck/bridge.toml, else next to bridge.py); [install] in it "
                    "may set apk, wsl_distro, wsl_repo")
    ap.add_argument("--device", help="deck name or adb serial (default: the only deck)")
    ap.add_argument("--no-build", action="store_true",
                    help="install the APK already built (--apk, else [install] apk, else the "
                    "bundled one, else build.sh's default output)")
    ap.add_argument("--apk", help="APK to install with --no-build")
    ap.add_argument("--wsl-distro", help="WSL distribution for the build (default Debian)")
    ap.add_argument("--wsl-repo", help="this repo as WSL sees it (default: derived)")
    ap.add_argument("--replace", action="store_true",
                    help=f"adb uninstall {PACKAGE} first: for an app signed with another key "
                    "(INSTALL_FAILED_UPDATE_INCOMPATIBLE). A full setup's start with the "
                    "device is reset by this: run the full setup again from the NavDeck app")
    ap.add_argument("--no-wait", action="store_true", help="don't wait for the deck's hello")
    ap.add_argument("--hello-timeout", type=float, default=None, help="seconds (default 90)")
    ap.add_argument("--lock-dir", type=Path, help=f"device lock dir (default .git/{LOCK_NAME} "
                    "of the main checkout, else %%LOCALAPPDATA%%/NavDeck)")
    ap.add_argument("--owner", default=os.environ.get("NAVDECK_LOCK_OWNER") or
                    f"install-apk@{socket.gethostname()}",
                    help="name written into the lock's owner file")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # "…"/"·" also when redirected (cp1252 otherwise)
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass

    import bridge as B  # lazy: the tray app imports this module's helpers only
    path = B.default_config_path(args.config)
    try:
        host = B.load_host(path)
        plan = plan_for(host, args.device, build=not args.no_build, apk=args.apk,
                        wsl_distro=args.wsl_distro, wsl_repo=args.wsl_repo,
                        hello_timeout=0 if args.no_wait else (
                            args.hello_timeout if args.hello_timeout is not None else 90))
    except (B.ConfigError, OSError, ValueError) as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    plan.replace = args.replace
    dev = host.device(args.device)
    lock = DeviceLock(args.lock_dir or default_lock_dir(), args.owner,
                      f"install-apk {dev.name}")
    try:
        build = Installer(plan, lock).run()
    except LockBusy as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    except InstallError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"done: {dev.name} runs {describe(build) or 'the new APK (no build stamp)'}")
    return 0
