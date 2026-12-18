"""J16: a deck's app updates itself (docs/user-journey.md "The deck app is never the user's
job"). Pure decisions, no threads or adb: ``Host`` (core.py) asks ``due`` on every 2 s status
poll and runs ``deckapp.Installer`` when it says yes, then reports back with ``finished``.

- **What to install** (``find_target``): an installed NavDeck carries ``deck-app/navdeck.apk``;
  a dev checkout uses ``[install] apk`` if set, else build.sh's default output
  ``<repo>/../deckapp-build/navdeck.apk`` (``dev_apk``). ``[install] auto_update = false`` turns
  it all off.
- **A dev checkout updates itself too** (``needs_build``, ``Builder``): when git ``main`` is newer
  than that APK's stamp (and ``[install] apk`` doesn't pin one), the host runs build.sh in WSL
  in the background (``deckapp.build_apk``): once per main commit, one at a time, never while
  the device lock is taken, only while the checkout has main checked out (a ``-dirty`` tree is
  built as it is, stamped ``-dirty``). Failures as below; installs wait while it builds.
- **When**: a deck whose hello reports an older build than that APK (``deckapp.is_older``),
  with a link, not switched off in the app (``enabled = false``), at a quiet moment
  (``quiet_moment``): just after it connected, or after a minute without input, and never
  while the bridge reports it busy (a camera window, a voice question, a notification).
- **Failures**: retried with backoff (``BACKOFF_S``); after ``NOTIFY_AFTER`` in a row it stops
  and the host shows one notification with a Retry button. A busy device lock is not a failure.
- **No loops**: a deck that comes back with its old build after an install (``StillOldBuild``),
  or reports an older build again after it was updated, stops this at once, with a message.
  Retry starts over.
"""
from __future__ import annotations

import threading
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

import deckapp

QUIET_S = 60.0          # no input this long: a quiet moment
JUST_LINKED_S = 30.0    # or this soon after the link came up, with no input since
SETTLE_S = 4.0          # but not in a link's first seconds (hello, layout push, resync)
BACKOFF_S = (120.0, 600.0)  # wait after the 1st and 2nd failure in a row
NOTIFY_AFTER = 3        # failures in a row before it stops and says so
LOCK_RETRY_S = 30.0     # the device lock is taken (an install by hand, another session)


@dataclass(frozen=True)
class Target:
    """The APK NavDeck carries and its build stamp."""
    apk: Path
    build: Mapping[str, str]

    @property
    def key(self) -> tuple[str, str]:
        return str(self.build.get("commit")), str(self.build.get("time"))

    @property
    def version(self) -> str:
        return deckapp.short_version(self.build)


def dev_apk(repo: Path) -> Path:
    """build.sh's default output for a checkout: ``<repo>/../deckapp-build/navdeck.apk``."""
    return repo.parent / "deckapp-build" / "navdeck.apk"


def find_target(repo: Path, install: Mapping[str, Any] | None,
                checkout: bool | None = None, *, dev_default: bool = True) -> Target | None:
    """The APK to keep decks on, ``None`` = no auto-update (see the module doc).
    ``dev_default=False`` leaves a checkout without ``[install] apk`` off (tests)."""
    install = install if isinstance(install, Mapping) else {}
    if install.get("auto_update") is False:
        return None
    if deckapp.is_checkout(repo) if checkout is None else checkout:
        apk = install.get("apk")
        if isinstance(apk, str) and apk:
            path = Path(apk)
        elif dev_default:
            path = dev_apk(repo)
        else:
            return None
    else:
        path = repo / "deck-app" / "navdeck.apk"
    try:
        stamp = deckapp.read_apk_stamp(path) if path.is_file() else None
    except (OSError, zipfile.BadZipFile):
        stamp = None
    if not stamp or not stamp.get("time"):
        return None  # no stamp, no way to tell older from newer
    return Target(path, stamp)


def quiet_moment(activity: Any, now: float) -> str | None:
    """``None`` when now is a safe moment to restart the deck's app, else why not:
    ``unknown`` (a bridge that doesn't publish activity), ``busy``, ``settling`` (the link is
    seconds old) or ``in_use`` (input less than a minute ago)."""
    if not isinstance(activity, Mapping):
        return "unknown"
    if activity.get("busy"):
        return "busy"
    linked = activity.get("linked_at")
    if not isinstance(linked, (int, float)):
        return "unknown"
    since_link = now - linked
    used = activity.get("input_at")
    if not isinstance(used, (int, float)) or used < linked:  # untouched since it connected
        if since_link < SETTLE_S:
            return "settling"
        if since_link <= JUST_LINKED_S or since_link >= QUIET_S:
            return None
        return "in_use"  # between the two windows: wait for the full quiet minute
    return None if now - used >= QUIET_S else "in_use"


@dataclass
class Track:
    """One deck's attempts at one target build."""
    target: tuple[str, str]
    failures: int = 0
    next_at: float = 0.0
    running: bool = False
    stopped: str = ""      # "" | "failed" (NOTIFY_AFTER in a row) | "loop"
    error: str = ""
    updated: bool = False  # this target was installed and the deck reported it
    history: list[str] = field(default_factory=list)


@dataclass
class Notice:
    """What the host tells the person: ``updated`` (one activity line), ``failed`` /
    ``loop`` (one notification with Retry)."""
    kind: str
    deck: str
    version: str = ""
    error: str = ""


class AutoUpdater:
    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.tracks: dict[str, Track] = {}
        self._lock = threading.Lock()

    def _track(self, deck: str, target: Target) -> Track:
        t = self.tracks.get(deck)
        if t is None or (t.target != target.key and not t.running):
            t = self.tracks[deck] = Track(target.key)
        return t

    def due(self, deck: str, dev: Mapping[str, Any], target: Target | None, *,
            enabled: bool = True) -> tuple[bool, Notice | None]:
        """Should this deck's update start now? Also returns a ``loop`` notice when a deck
        that was updated reports an older build again."""
        if target is None or not enabled or not isinstance(dev, Mapping):
            return False, None
        if not dev.get("link") or dev.get("powered_off") or dev.get("booting"):
            return False, None
        build = dev.get("build") if isinstance(dev.get("build"), Mapping) else None
        with self._lock:
            t = self._track(deck, target)
            if t.running or t.stopped:
                return False, None
            older = deckapp.is_older(build, target.build)
            if not older:
                if older is False and deckapp.same_build(build, target.build):
                    t.failures, t.error = 0, ""
                return False, None
            if t.updated:  # it ran the target, and now runs something older again
                t.stopped = "loop"
                t.error = (f"back on {deckapp.describe(build) or 'an old build'} after the "
                           f"update to {target.version}")
                return False, Notice("loop", deck, target.version, t.error)
            if self.clock() < t.next_at:
                return False, None
            if quiet_moment(dev.get("activity"), self.clock()) is not None:
                return False, None
            t.running = True
            return True, None

    def finished(self, deck: str, target: Target, outcome: str,
                 error: str = "") -> Notice | None:
        """After an attempt: ``ok``, ``busy`` (device lock taken), ``still_old``
        (``deckapp.StillOldBuild``) or ``failed``."""
        now = self.clock()
        with self._lock:
            t = self._track(deck, target)
            t.running = False
            if outcome == "ok":
                t.failures, t.error, t.updated = 0, "", True
                return Notice("updated", deck, target.version)
            if outcome == "busy":
                t.next_at = now + LOCK_RETRY_S
                return None
            t.error = error
            if outcome == "still_old":
                t.stopped = "loop"
                return Notice("loop", deck, target.version, error)
            t.failures += 1
            # another signing key on the device never heals by itself: stop now and say so
            # (the deck's Reinstall offers to replace the app, after the user agrees)
            if t.failures >= NOTIFY_AFTER or deckapp.is_signature_error(error):
                t.stopped = "failed"
                return Notice("failed", deck, target.version, error)
            t.next_at = now + BACKOFF_S[min(t.failures, len(BACKOFF_S)) - 1]
            return None

    def retry(self, deck: str) -> None:
        """The notification's Retry: forget the failures, try at the next quiet moment."""
        with self._lock:
            t = self.tracks.get(deck)
            if t is not None and not t.running:
                del self.tracks[deck]

    def view(self, deck: str, dev: Mapping[str, Any] | None,
             target: Target | None) -> dict[str, Any]:
        """For the deck card: ``state`` ``current`` | ``pending`` (older, waiting for a quiet
        moment or a retry) | ``updating`` | ``failed`` (stopped) | ``off`` (nothing to
        compare with), plus the last ``error``."""
        with self._lock:
            t = self.tracks.get(deck)
            if t is not None and t.running:
                return {"state": "updating", "error": ""}
            if t is not None and t.stopped:
                return {"state": "failed", "error": t.error, "why": t.stopped}
            if target is None:
                return {"state": "off", "error": ""}
            build = (dev or {}).get("build")
            older = deckapp.is_older(build if isinstance(build, Mapping) else None, target.build)
            if older:
                return {"state": "pending", "error": t.error if t else ""}
            return {"state": "current", "error": ""}


# -- a dev checkout builds its own target ----------------------------------------------------

def needs_build(target: Target | None, head: str | None,
                same_app: Callable[[str], bool | None] | None = None) -> bool:
    """Dev checkout: is git ``main`` (``head``) newer than the target APK's stamp? No main, no
    build. No target (nothing built yet) or an unknown stamp: yes. A stamp of main's commit
    (``-dirty`` too: the build of that checkout) or of an older commit whose app inputs equal
    main's (``same_app``, deckapp.app_unchanged_since) doesn't need a new build."""
    if not head:
        return False
    if target is None:
        return True
    commit = str(target.build.get("commit") or "")
    if commit.endswith("-dirty"):
        commit = commit[:-len("-dirty")]
    if not commit or commit == deckapp.UNKNOWN or len(commit) < 7:
        return True
    if head.lower().startswith(commit.lower()):
        return False
    return not (same_app(commit) if same_app is not None else False)


@dataclass
class BuildTrack:
    """The build attempts for one ``main`` commit."""
    head: str
    failures: int = 0
    next_at: float = 0.0
    running: bool = False
    done: bool = False     # built (or skipped, see Builder.finished): once per commit
    stopped: bool = False  # NOTIFY_AFTER failures in a row
    error: str = ""


class Builder:
    """When a dev checkout builds its APK: at most once per ``main`` commit, one build at a
    time, failures retried after ``BACKOFF_S`` and stopped (one notice) after ``NOTIFY_AFTER``
    in a row, like installs. A taken device lock waits ``LOCK_RETRY_S`` (not a failure). A new
    commit on main starts over."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.track: BuildTrack | None = None
        self._lock = threading.Lock()

    def _for(self, head: str) -> BuildTrack:
        t = self.track
        if t is None or (t.head != head and not t.running):
            t = self.track = BuildTrack(head)
        return t

    @property
    def running(self) -> bool:
        return self.track is not None and self.track.running

    def due(self, head: str | None, needed: bool) -> bool:
        """Should a build of ``head`` start now? Marks it running when yes."""
        if not head or not needed:
            return False
        with self._lock:
            t = self._for(head)
            if t.running or t.done or t.stopped or self.clock() < t.next_at:
                return False
            t.running = True
            return True

    def finished(self, head: str, outcome: str, error: str = "") -> Notice | None:
        """``ok``, ``skipped`` (the checkout isn't on main: nothing to build, don't retry this
        commit), ``busy`` (device lock taken) or ``failed``."""
        now = self.clock()
        with self._lock:
            t = self._for(head)
            t.running = False
            if outcome in ("ok", "skipped"):
                t.failures, t.error, t.done = 0, "", True
                return None
            if outcome == "busy":
                t.next_at = now + LOCK_RETRY_S
                return None
            t.error = error
            t.failures += 1
            if t.failures >= NOTIFY_AFTER:
                t.stopped = True
                return Notice("build_failed", "", "", error)
            t.next_at = now + BACKOFF_S[min(t.failures, len(BACKOFF_S)) - 1]
            return None

    def retry(self) -> None:
        """Retry (a deck card or the notification): build again at the next poll."""
        with self._lock:
            if self.track is not None and not self.track.running:
                self.track = None

    def state(self, head: str | None, needed: bool) -> tuple[str, str]:
        """(``building`` | ``waiting`` (due, a retry or the lock pending) | ``failed`` |
        ``""`` (nothing to do), last error)."""
        with self._lock:
            t = self.track
            if t is not None and t.running:
                return "building", ""
            if not head or not needed:
                return "", ""
            if t is not None and t.head == head:
                if t.stopped:
                    return "failed", t.error
                if t.done:
                    return "", ""
                return "waiting", t.error
            return "waiting", ""
