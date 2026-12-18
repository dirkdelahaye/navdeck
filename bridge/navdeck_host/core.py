"""The API host's state: the bridge's supervisor, the status poll loop, settings, config,
layouts, the demo deck and the event queue. No HTTP in here (that is ``server.py``), so every
endpoint's logic is testable as plain method calls.

Thread model: the HTTP server is threaded; every public method here is safe to call from any
thread. The poll loop (``Host.run_poller``) runs on its own thread every 2 s.
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import re
import ssl
import threading
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, Mapping

import dpapi
import i18n
from i18n import tr
from . import API_VERSION, tomlpatch
from . import paths as app_paths, settings as settings_mod
from . import autoupdate, sounds as sounds_mod, status as status_mod
from .cameras import CameraMixin, setup_error
from .onboarding import OnboardingMixin
from .setupmode import SetupMixin
from .supervisor import Supervisor, bridge_command

log = logging.getLogger("navdeck.host")

POLL_S = 2.0
QUIET_AFTER_START = 15.0   # s: no status toasts while the bridge (re)starts on purpose
MAIN_HEAD_EVERY = 60.0
EVENTS_KEPT = 200
LOG_LINES_MAX = 2000
LOG_TAIL_BYTES = 2 * 1024 * 1024
HA_CACHE_S = 30.0
JOBS_KEPT = 20
HISTORY_KEPT = 50  # deploys and deck app installs in history.json
TARGET_EVERY = 30.0  # s: how often the auto-update target (APK + [install]) is re-read
POWER_OFF_GRACE_S = 90.0  # bridge.POWER_OFF_GRACE_S: Android takes a while to shut down


# J28: a deck whose link dropped while it was on battery, within this long of its last power
# report, most likely went to standby (which turns USB off): "Asleep: press its power button"
ASLEEP_WINDOW = 600.0


def deck_asleep(d: Mapping[str, Any], st: Mapping[str, Any]) -> bool:
    """J28: not linked, not starting, its last power report (from the link that just ended)
    said "on battery", and that report is recent. Anything else stays "Not connected"."""
    if d.get("link", st.get("link")) or d.get("booting") or d.get("powered_off"):
        return False
    p = d.get("power") if isinstance(d.get("power"), dict) else None
    if not p or not p.get("on_battery"):
        return False
    try:
        age = float(st.get("ts", 0)) - float(p.get("at", 0))
    except (TypeError, ValueError):
        return False
    return 0 <= age <= ASLEEP_WINDOW


class ApiError(Exception):
    """An error the client should see: HTTP ``status`` + a stable ``code`` + a message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def bad(message: str, code: str = "bad_request") -> ApiError:
    return ApiError(400, code, message)


# --------------------------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------------------------

@dataclass
class Paths:
    """Every file the host touches; tests point these at a temp folder."""
    runtime_dir: Path
    settings_file: Path
    default_config: Path
    icons_dir: Path

    @classmethod
    def default(cls) -> "Paths":
        import layouts as L
        return cls(app_paths.runtime_dir(), app_paths.settings_file(),
                   app_paths.default_config(), L.DEFAULT_ICONS_DIR)

    @property
    def status_file(self) -> Path:
        return self.runtime_dir / "status.json"

    @property
    def play_request(self) -> Path:
        return self.runtime_dir / "play_sound.json"

    @property
    def bridge_log(self) -> Path:
        return self.runtime_dir / "bridge.log"

    @property
    def host_log(self) -> Path:
        return self.runtime_dir / "host.log"

    @property
    def app_log(self) -> Path:
        return self.runtime_dir / "winui.log"  # the Windows app (apps/windows Log.cs)

    @property
    def api_file(self) -> Path:
        return self.runtime_dir / "api.json"

    @property
    def history_file(self) -> Path:
        return self.runtime_dir / "history.json"

    @property
    def default_token_file(self) -> Path:
        return self.runtime_dir / "ha_token"


# --------------------------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------------------------

def pid_alive(pid: Any) -> bool:
    """Is process ``pid`` running? Never ``os.kill(pid, 0)`` on Windows: that terminates it."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.OpenProcess(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5  # access denied: it exists
    try:
        code = ctypes.c_uint32()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    for i in range(25):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 24:
                raise
            time.sleep(0.02)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_LOG_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)\s+([A-Z]+)\s+(.*)$")
_APP_LOG_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:,\d+)?)\s+([A-Z]+)\s+(.*)$")
_KV_RE = re.compile(r"\s([A-Za-z_][A-Za-z0-9_]*)=(\"(?:[^\"\\]|\\.)*\"|\S*)")
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def parse_log_line(line: str) -> dict[str, Any]:
    """One ``bridge.py`` TextFormatter line (``ts LEVEL msg k=v ...``) or an app.log line, as
    ``{ts, level, msg, fields}``; anything else (a traceback line, a banner) is ``level ""``."""
    m = _LOG_RE.match(line) or _APP_LOG_RE.match(line)
    if not m:
        return {"ts": "", "level": "", "msg": line, "fields": {}}
    ts, level, rest = m.groups()
    fields_: dict[str, Any] = {}
    padded = " " + rest
    first = _KV_RE.search(padded)
    msg = rest
    if first:
        msg = padded[: first.start()].strip()
        for k, v in _KV_RE.findall(padded[first.start():]):
            if v.startswith('"'):
                try:
                    v = json.loads(v)
                except ValueError:
                    pass
            fields_[k] = v
    return {"ts": ts, "level": level, "msg": msg, "fields": fields_}


def tail_lines(path: Path, max_bytes: int = LOG_TAIL_BYTES) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]  # probably cut in the middle
    return lines


# --------------------------------------------------------------------------------------------
# bridge.toml tables the app edits
# --------------------------------------------------------------------------------------------

# key -> (type, check) ; check returns an error message or None
def _num(lo: float, hi: float) -> Callable[[Any], str | None]:
    def check(v: Any) -> str | None:
        return None if lo <= v <= hi else f"must be {lo:g}..{hi:g}"
    return check


def _choice(*opts: str) -> Callable[[Any], str | None]:
    def check(v: Any) -> str | None:
        return None if v in opts else "must be one of " + ", ".join(repr(o) for o in opts)
    return check


def _url(v: Any) -> str | None:
    return None if re.match(r"^https?://[^\s/]+", v) else "must start with http:// or https://"


def _adb_path(v: Any) -> str | None:
    return None if v.strip() and v.isprintable() else "must be adb.exe's path (or 'adb')"


CONFIG_TABLES: dict[str, dict[str, tuple[type | tuple[type, ...], Callable | None]]] = {
    "bridge": {
        "adb_path": (str, _adb_path),  # docs/install.md: adb isn't bundled
    },
    "homeassistant": {
        "url": (str, _url),
        "timeout": ((int, float), _num(1, 120)),
        "verify_tls": (bool, None),
    },
    "voice": {
        "enabled": (bool, None),
        "pipeline": (str, None),
        "timeout": ((int, float), _num(5, 300)),
        "tts_format": (str, _choice("", "ogg", "wav", "mp3", "flac")),
        "mic_gain": (int, _num(-1, 64)),
    },
    "state": {
        "source": (str, _choice("auto", "websocket", "poll")),
        "poll_interval": ((int, float), _num(0.5, 600)),
        "auth_retry": ((int, float), _num(5, 86400)),
        "resend_interval": ((int, float), _num(0, 3600)),
        "heartbeat_interval": ((int, float), _num(0, 14)),
    },
}


def check_config_values(table: str, values: Mapping[str, Any]) -> dict[str, Any]:
    spec = CONFIG_TABLES[table]
    out: dict[str, Any] = {}
    for k, v in values.items():
        if k not in spec:
            raise bad(f"{table}.{k} can't be set here", "unknown_key")
        typ, check = spec[k]
        if v is None:
            out[k] = None  # remove: the bridge's default applies
            continue
        if isinstance(v, bool) and typ is not bool:
            raise bad(f"{table}.{k}: wrong type", "bad_value")
        if not isinstance(v, typ):
            raise bad(f"{table}.{k}: wrong type", "bad_value")
        if check is not None:
            msg = check(v)
            if msg:
                raise bad(f"{table}.{k} {msg}", "bad_value")
        out[k] = v
    return out


# --------------------------------------------------------------------------------------------
# events (toasts and change notices for the app, long-polled)
# --------------------------------------------------------------------------------------------

class EventQueue:
    def __init__(self, keep: int = EVENTS_KEPT) -> None:
        self.keep = keep
        self.items: list[dict[str, Any]] = []
        self.seq = 0
        self.cond = threading.Condition()

    def push(self, kind: str, **data: Any) -> dict[str, Any]:
        with self.cond:
            self.seq += 1
            # The event's own fields win: data carrying an "id" (a layout's, a job's) once
            # replaced the sequence number with a string and broke every later /events poll.
            ev = {**{k: v for k, v in data.items() if k not in ("id", "kind", "ts")},
                  "id": self.seq, "kind": kind, "ts": time.time()}
            self.items.append(ev)
            del self.items[:-self.keep]
            self.cond.notify_all()
            return ev

    def after(self, after: int, wait: float = 0.0) -> tuple[list[dict[str, Any]], int]:
        deadline = time.monotonic() + max(0.0, min(wait, 60.0))
        with self.cond:
            while True:
                got = [e for e in self.items if e["id"] > after]
                left = deadline - time.monotonic()
                if got or left <= 0:
                    return got, self.seq
                self.cond.wait(left)


# --------------------------------------------------------------------------------------------
# the host
# --------------------------------------------------------------------------------------------

@dataclass
class Job:
    id: str
    kind: str
    state: str = "running"  # running | done | failed
    lines: list[str] = field(default_factory=list)
    code: int | None = None
    started: float = field(default_factory=time.time)
    progress: dict[str, int] | None = None  # {done, total} bytes (the camera libraries)


class Host(OnboardingMixin, CameraMixin, SetupMixin):
    """Everything behind the API. ``mode``: ``own`` runs the bridge, ``attach`` only reads its
    files (a bridge someone else runs, e.g. started by hand), ``auto`` attaches when a
    fresh status.json from a live process exists at startup and runs its own otherwise."""

    def __init__(self, paths: Paths | None = None, *, mode: str = "auto",
                 supervisor: Any = None,
                 clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic,
                 main_head: Callable[[], str | None] | None = None,
                 same_app: Callable[[str], bool | None] | None = None,
                 urlopen: Callable[..., Any] = urllib.request.urlopen,
                 adb_runner: Callable[..., Any] | None = None,
                 dev_build: bool = False) -> None:
        if mode not in ("auto", "own", "attach"):
            raise ValueError(f"bad mode {mode!r}")
        self.paths = paths or Paths.default()
        self.clock, self.monotonic = clock, monotonic
        self.urlopen = urlopen
        self.adb_runner = adb_runner  # None = subprocess.run (tests pass a fake)
        self.installer_factory: Callable[..., Any] | None = None  # tests: a fake Installer
        self.lock_dir: Path | None = None  # tests: a temp device lock
        self.shutting_down = False    # Windows is ending the session: no more toasts
        self.switched_off_at: float | None = None  # this host switched the deck(s) off
        self._lock = threading.RLock()
        self._req_lock = threading.Lock()
        self.settings = settings_mod.load(self.paths.settings_file)
        i18n.set_language(i18n.effective(self.settings.language))
        self.events = EventQueue()
        self.debouncer = status_mod.Debouncer(lambda: self.settings.notify)
        self.build_warner = status_mod.BuildWarner()
        self.power_warner = status_mod.PowerWarner()
        self.current = status_mod.Status("red", tr("st_starting"))
        self.build = status_mod.BuildView("", "", False)
        self.quiet_until = 0.0
        self.started_at = monotonic()
        self._main_head_fn = main_head
        self._same_app_fn = same_app
        self._main_head: tuple[float, str | None] = (-MAIN_HEAD_EVERY, None)
        self._ha_cache: dict[str, tuple[float, Any]] = {}
        # HA's area/device/entity registries + states, read once per HA_CACHE_S over the
        # websocket (read-only list commands). Tests pass a fake: () -> dict.
        self.ha_registry_reader: Callable[[], dict[str, Any]] | None = None
        self.jobs: dict[str, Job] = {}
        self.demo: Any = None  # DemoSession
        # J16: decks on an older app build get the one NavDeck carries (autoupdate.py)
        self.updater = autoupdate.AutoUpdater(clock)
        self._target: tuple[float, autoupdate.Target | None] = (-TARGET_EVERY, None)
        self.update_target_fn: Callable[[], autoupdate.Target | None] | None = None  # tests
        # a dev checkout builds its own target when main moves on (autoupdate.Builder). Off
        # unless asked for (__main__ does), so tests never start a WSL build or find a real APK
        self.dev_build = dev_build
        self.builder = autoupdate.Builder(monotonic)
        self._install: Mapping[str, Any] = {}  # [install], read with the target
        self._lock_path: Path | None = None  # the device lock, found once
        self.build_fn: Callable[[Callable[[str], None]], str] | None = None  # tests: fake build
        self.checkout_head_fn: Callable[[], str | None] | None = None  # tests: checkout HEAD
        self.dev_checkout_fn: Callable[[], bool] | None = None  # tests: is this a checkout
        self._stop = threading.Event()
        self.mode = self._resolve_mode(mode)
        self.supervisor = supervisor
        if self.mode == "own" and self.supervisor is None:
            self.supervisor = Supervisor(self._bridge_argv, self.paths.bridge_log,
                                         self.paths.status_file)

    # -- bridge ------------------------------------------------------------------------------
    def _resolve_mode(self, mode: str) -> str:
        if mode != "auto":
            return mode
        st = status_mod.read_status_file(self.paths.status_file)
        if isinstance(st, dict):
            try:
                fresh = self.clock() - float(st.get("ts", 0)) <= self.settings.stale_after
            except (TypeError, ValueError):
                fresh = False
            if fresh and pid_alive(st.get("pid")) and st.get("pid") != os.getpid():
                log.info("a bridge is already running (pid %s): attach mode", st.get("pid"))
                return "attach"
        return "own"

    def config_path(self) -> Path:
        return Path(self.settings.config_path) if self.settings.config_path \
            else self.paths.default_config

    def _bridge_argv(self) -> list[str]:
        return bridge_command(self.config_path(), self.paths.status_file,
                              self.settings.bridge_argv(),
                              deck_settings=self.paths.settings_file,
                              play_request=self.paths.play_request)

    def start(self) -> None:
        self.paths.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.use_found_adb()
        if self.mode == "own":  # only when this host runs the bridge, which reads both forms
            self.encrypt_token_file()
        self.quiet_until = self.monotonic() + QUIET_AFTER_START
        if self.mode == "own" and self.supervisor is not None:
            self.supervisor.start()

    def stop(self) -> None:
        self._stop.set()
        if self.mode == "own" and self.supervisor is not None:
            self.supervisor.stop()
        if self.demo is not None:
            self.demo.close()

    def restart_bridge(self) -> dict[str, Any]:
        if self.mode != "own" or self.supervisor is None:
            raise ApiError(409, "attached", tr("app_attached"))
        self.quiet_until = self.monotonic() + QUIET_AFTER_START
        self.supervisor.restart()
        self.events.push("bridge", what="restart")
        return {"ok": True}

    # -- status ------------------------------------------------------------------------------
    def read_status(self) -> dict[str, Any] | None:
        st = status_mod.read_status_file(self.paths.status_file)
        return st if isinstance(st, dict) else None

    def main_head(self) -> str | None:
        if self._main_head_fn is not None:
            return self._main_head_fn()
        at, sha = self._main_head
        if self.monotonic() - at >= MAIN_HEAD_EVERY:
            import deckapp
            sha = deckapp.reference_commit(app_paths.BRIDGE_DIR.parent)
            self._main_head = (self.monotonic(), sha)
        return sha

    def same_app(self, commit: str) -> bool | None:
        if self._same_app_fn is not None:
            return self._same_app_fn(commit)
        key = (commit, self._main_head[1])
        cache = self.__dict__.setdefault("_same_app_cache", {})
        if key not in cache:
            import deckapp
            cache.clear()
            cache[key] = deckapp.app_unchanged_since(commit, app_paths.BRIDGE_DIR.parent)
        return cache[key]

    def evaluate(self) -> status_mod.Status | None:
        s = status_mod.poll(self.paths.status_file, self.settings.stale_after, self.clock)
        why = self.supervisor.describe() if (self.mode == "own" and self.supervisor) else None
        if why and (s is None or s.state == "red"):
            s = status_mod.Status("red", why)
        off = self.deck_switched_off()  # also clears the mark once a link is back
        if s is not None and s.state == "red" and off and s.kind != "booting":
            s = status_mod.Status("red", tr("app_deck_off_detail"), kind="off")
        return s

    def deck_switched_off(self, st: Mapping[str, Any] | None = None) -> bool:
        """No link, and the deck was switched off on purpose (by this host, or the bridge
        says ``powered_off``). Cleared as soon as a link is back."""
        st = self.read_status() if st is None else st
        if self.switched_off_at is not None and \
                self.clock() - self.switched_off_at < POWER_OFF_GRACE_S:
            return not status_mod.any_link(st)  # still shutting down: a link now is not news
        if status_mod.any_link(st):
            self.switched_off_at = None
            return False
        if self.switched_off_at is not None:
            return True
        if not st:
            return False
        devs = st.get("devices") if isinstance(st.get("devices"), dict) else {}
        flags = [d.get("powered_off") for d in devs.values() if isinstance(d, dict)] or \
            [st.get("powered_off")]
        return bool(flags) and all(bool(f) for f in flags)

    def poll_once(self) -> None:
        """One 2 s tick: status colour (debounced), build and power warnings, as events."""
        s = self.evaluate()
        if self.shutting_down:
            return
        with self._lock:
            if s is not None:
                changed, notify = self.debouncer.update(s)
                if s.state == self.debouncer.shown:
                    old = self.current
                    self.current = s
                    if changed or s.detail != old.detail:
                        self.events.push("status", state=s.state, title=s.title,
                                         detail=s.detail, kind_=s.kind)
                if notify and s.kind not in ("off", "booting") and \
                        (s.kind == "auth" or self.monotonic() >= self.quiet_until):
                    action = "replace_token" if s.kind == "auth" else "show_deck"
                    self.events.push("toast", title=s.title, body=s.detail, action=action,
                                     severity=s.state)
            st = self.read_status()
            main = self.main_head()
            v = status_mod.build_view(st, main, self.same_app)
            self.build = v
            # no "out of date" toast any more (J16): an installed NavDeck updates the deck by
            # itself; a dev checkout keeps a quiet hint on the deck card (``app_hint``)
            for title, body in self.power_warner.update(st, self.settings.battery_warn_pct):
                if self.settings.notify != "off":
                    self.events.push("toast", title=title, body=body, action="show_deck",
                                     severity="amber")
        try:
            self.auto_update(st)
        except Exception:
            log.exception("deck update check failed")

    def run_poller(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("status poll failed")
            self._stop.wait(POLL_S)

    def status(self) -> dict[str, Any]:
        st = self.read_status()
        with self._lock:
            cur = self.current
            build = self.build
        bridge: dict[str, Any] = {"mode": self.mode, "running": False, "pid": None,
                                  "uptime_s": None, "why": None}
        if self.mode == "own" and self.supervisor is not None:
            sup = self.supervisor
            bridge["running"] = bool(sup.running())
            bridge["pid"] = getattr(getattr(sup, "proc", None), "pid", None)
            if bridge["running"]:
                bridge["uptime_s"] = round(self.monotonic() - getattr(sup, "started_at", 0), 1) \
                    if isinstance(getattr(sup, "started_at", None), (int, float)) else None
            bridge["why"] = sup.describe()
        elif st is not None:
            bridge["running"] = pid_alive(st.get("pid"))
            bridge["pid"] = st.get("pid")
        p, scr = status_mod.deck_power(st)
        return {
            "state": cur.state, "title": cur.title, "detail": cur.detail, "kind": cur.kind,
            "language": i18n.language(),
            "bridge": bridge,
            "build": {"line": build.line, "tooltip": build.tooltip, "differs": build.differs,
                      "text": build.text},
            "power_line": status_mod.power_line(st),
            "power": p, "screen": scr,
            "volume": status_mod.deck_volume(st),
            "brightness": status_mod.deck_bright(st),
            "decks": self._with_setup(self._with_versions(self._deck_entries(st), st)),
            "raw": st,
        }

    def _deck_entries(self, st: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        if not st:
            return []
        devices = st.get("devices")
        names = self.settings.deck_names
        out = []
        if isinstance(devices, dict) and devices:
            for name, d in devices.items():
                if isinstance(d, dict):
                    out.append(self._deck_entry(name, d, st, names.get(name, "")))
            # disabled decks (enabled = false) aren't in status.json: the bridge skips them
            tables = self.deck_tables(cached=True)
            for name in self._disabled(tables):
                if name not in devices:
                    out.append({"name": name, "label": names.get(name, ""), "link": False,
                                "disabled": True})
            order = list(tables)
            out.sort(key=lambda e: order.index(e["name"]) if e["name"] in order else len(order))
        else:
            out.append(self._deck_entry("", st, st, ""))
        return out

    @staticmethod
    def _deck_entry(name: str, d: Mapping[str, Any], st: Mapping[str, Any],
                    label: str = "") -> dict[str, Any]:
        vol = d.get("volume")
        return {
            # "name" is the config id (layouts, logs, the bridge); "label" what the user
            # calls it (settings.json deck_names), "" = show the id
            "name": name, "label": label, "link": bool(d.get("link", st.get("link"))),
            "ha": d.get("ha", st.get("ha")),
            "booting": bool(d.get("booting")),  # adb sees it, Android just started, no link yet
            "asleep": deck_asleep(d, st),  # J28: dropped off on battery just after a link
            "layout": d.get("layout"), "rev": d.get("rev"),
            "language": d.get("language"),
            "reported_layout": d.get("reported_layout"),
            "reported_rev": d.get("reported_rev"), "error": d.get("error"),
            "power": d.get("power") if isinstance(d.get("power"), dict) else None,
            "screen": d.get("screen") if isinstance(d.get("screen"), dict) else None,
            "volume": vol.get("level") if isinstance(vol, dict) else None,
            "build": d.get("build") if isinstance(d.get("build"), dict) else
            ((d.get("deck") or {}).get("build") if isinstance(d.get("deck"), dict) else None),
        }

    # -- J16: the deck's app updates itself ---------------------------------------------------
    def update_target(self) -> autoupdate.Target | None:
        """The APK decks are kept on (autoupdate.find_target), re-read every TARGET_EVERY s."""
        if self.update_target_fn is not None:
            return self.update_target_fn()
        at, target = self._target
        if self.monotonic() - at < TARGET_EVERY:
            return target
        install: Any = None
        try:
            import bridge as B
            install = B._read_toml(self.config_path()).get("install")
        except Exception:  # noqa: BLE001 - no config yet: the bundled APK still counts
            pass
        self._install = install if isinstance(install, Mapping) else {}
        target = autoupdate.find_target(app_paths.BRIDGE_DIR.parent, install,
                                        dev_default=self.dev_build)
        self._target = (self.monotonic(), target)
        return target

    def _is_checkout(self) -> bool:
        if self.dev_checkout_fn is not None:
            return self.dev_checkout_fn()
        import deckapp
        return deckapp.is_checkout(app_paths.BRIDGE_DIR.parent)

    def builds_itself(self) -> bool:
        """A dev checkout that builds its APK (autoupdate.Builder): asked for, a checkout,
        ``[install] auto_update`` not false and no ``[install] apk`` pinning one. Call after
        ``update_target`` (which reads ``[install]``)."""
        inst = self._install
        return (self.dev_build and self._is_checkout() and inst.get("auto_update") is not False
                and not (isinstance(inst.get("apk"), str) and inst.get("apk")))

    def _build_state(self, target: autoupdate.Target | None) -> tuple[str, str]:
        """The dev checkout's build: (Builder.state, error); ("", "") when it doesn't build."""
        if self.builder.running:
            return "building", ""
        if not self.builds_itself():
            return "", ""
        head = self.main_head()
        return self.builder.state(head, autoupdate.needs_build(target, head, self.same_app))

    def dev_build_check(self, *, run: Callable[[Callable[[], None]], None] | None = None
                        ) -> bool:
        """One poll's check: start a build of main when it's newer than the target (dev
        checkout). True while a build runs (installs wait for it)."""
        if self.builder.running:
            return True
        target = self.update_target()
        if not self.builds_itself():
            return False
        head = self.main_head()
        if not self.builder.due(head, autoupdate.needs_build(target, head, self.same_app)):
            return False
        assert head is not None
        import deckapp
        if self._lock_path is None:
            self._lock_path = self.lock_dir or deckapp.default_lock_dir()
        if self._lock_path.exists():  # an install (by hand, another session): later
            self.builder.finished(head, "busy")
            return False
        job = Job(uuid.uuid4().hex[:12], "build")
        with self._lock:
            self.jobs[job.id] = job
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-JOBS_KEPT]:
                self.jobs.pop(old.id, None)
        inst = self._install
        repo = app_paths.BRIDGE_DIR.parent
        log.info("building the deck app for main %s", head[:10])

        def work() -> None:
            outcome, error = "failed", ""
            try:
                at = (self.checkout_head_fn() if self.checkout_head_fn is not None
                      else deckapp.git(repo, "rev-parse", "HEAD"))
                if not at or at.lower() != head.lower():
                    # the checkout has another branch (or commit) out: its tree isn't main's
                    outcome = "skipped"
                    job.lines.append(f"not built: the checkout isn't on main ({head[:10]})")
                elif self.build_fn is not None:
                    self.build_fn(job.lines.append)
                    outcome = "ok"
                else:
                    deckapp.build_apk(repo, wsl_distro=str(inst.get("wsl_distro", "Debian")),
                                      wsl_repo=str(inst.get("wsl_repo", "")),
                                      say=job.lines.append)
                    outcome = "ok"
            except Exception as e:  # noqa: BLE001 - InstallError and anything unexpected
                error = str(e)
                job.lines.append(f"error: {error}")
            self._target = (-TARGET_EVERY, None)  # re-read the new APK at the next poll
            notice = self.builder.finished(head, outcome, error)
            if notice is not None:
                self._update_notice(notice)
            job.code = 0 if outcome != "failed" else 1
            job.state = "failed" if outcome == "failed" else "done"
            if outcome != "skipped":
                self.record_history("build", outcome == "ok", job.lines, commit=head[:10])
            self.events.push("job", job=job.id, state=job.state)

        (run or (lambda fn: threading.Thread(target=fn, name="build", daemon=True).start()))(
            work)
        return True

    def _with_versions(self, entries: list[dict[str, Any]],
                       st: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """Each deck's ``version`` (what it runs, for its details), its ``update`` state
        (autoupdate.AutoUpdater.view) and, in a dev checkout, ``app_hint``: it doesn't run
        main's app. A checkout that builds its own APK (``builds_itself``) shows a deck that
        waits for that build as ``pending``/``updating``/``failed`` instead of the hint."""
        import deckapp
        try:
            target = self.update_target()
        except Exception:  # noqa: BLE001 - never break the status call
            target = None
        devices = (st or {}).get("devices")
        devices = devices if isinstance(devices, dict) else {}
        checkout = self._is_checkout()
        main = self.main_head() if checkout else None
        try:
            building, build_error = self._build_state(target)
        except Exception:  # noqa: BLE001 - never break the status call
            building, build_error = "", ""
        for e in entries:
            build = e.get("build") if isinstance(e.get("build"), dict) else None
            e["version"] = deckapp.short_version(build) or None
            name = e.get("name") or ""
            if e.get("disabled") or not name:
                e["update"] = {"state": "off", "error": ""}
            else:
                e["update"] = self.updater.view(name, devices.get(name), target)
            e["app_hint"] = bool(checkout and e.get("link") and
                                 deckapp.matches_main(build, main, self.same_app) is False)
            if building and e["app_hint"] and e["update"]["state"] in ("current", "off",
                                                                         "pending"):
                # main is newer than the deck: the checkout builds it, then the update runs
                if building == "failed":
                    e["update"] = {"state": "failed", "error": build_error, "why": "build"}
                else:
                    e["update"] = {"state": "updating" if building == "building" else
                                   "pending", "error": build_error}
            if e["update"]["state"] in ("pending", "updating"):
                e["app_hint"] = False  # it's being taken care of
        return entries

    def auto_update(self, st: Mapping[str, Any] | None, *,
                    run: Callable[[Callable[[], None]], None] | None = None) -> None:
        """One poll's check: build main's APK in a dev checkout when it's newer
        (``dev_build_check``), else start an update for each deck that is due
        (AutoUpdater.due)."""
        if self.shutting_down:
            return
        if self.dev_build_check(run=run):
            return  # installs wait for the build (the deck would restart twice)
        if not st or not isinstance(st.get("devices"), dict):
            return
        target = self.update_target()
        if target is None:
            return
        tables = self.deck_tables(cached=True)
        for name, dev in st["devices"].items():
            if not isinstance(dev, dict):
                continue
            enabled = (tables.get(name) or {}).get("enabled") is not False
            go, notice = self.updater.due(name, dev, target, enabled=enabled)
            if notice is not None:
                self._update_notice(notice)
            if go:
                self._start_update(name, target, run=run)

    def _start_update(self, name: str, target: autoupdate.Target, *,
                      run: Callable[[Callable[[], None]], None] | None = None) -> None:
        import deckapp
        try:
            plan = deckapp.plan_for(self.load_host(), name, build=False, apk=str(target.apk),
                                    status_file=self.paths.status_file)
        except Exception as e:  # noqa: BLE001 - a deck without a serial, a broken config
            notice = self.updater.finished(name, target, "failed", str(e))
            if notice is not None:
                self._update_notice(notice)
            return
        job = Job(uuid.uuid4().hex[:12], "update")
        with self._lock:
            self.jobs[job.id] = job
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-JOBS_KEPT]:
                self.jobs.pop(old.id, None)
        lock = deckapp.DeviceLock(self.lock_dir or deckapp.default_lock_dir(),
                                  "NavDeck auto-update", f"install-apk {plan.device}")
        factory = self.installer_factory or deckapp.Installer
        installer = factory(plan, lock, say=job.lines.append)
        # the deck's app restarts: its link drops for a moment, which is no news
        self.quiet_until = max(self.quiet_until, self.monotonic() + plan.hello_timeout + 30)
        log.info("updating deck %s to %s (%s)", name, target.version,
                 deckapp.describe(target.build))

        def work() -> None:
            outcome, error = "failed", ""
            try:
                installer.run()
                outcome = "ok"
            except deckapp.LockBusy as e:
                outcome, error = "busy", str(e)
            except deckapp.StillOldBuild as e:
                outcome, error = "still_old", str(e)
            except Exception as e:  # noqa: BLE001 - InstallError and anything unexpected
                error = str(e)
            if error:
                job.lines.append(f"error: {error}")
            notice = self.updater.finished(name, target, outcome, error)
            if notice is not None:
                line = self._update_notice(notice)
                if line:
                    job.lines.append(line)
            job.code = 0 if outcome == "ok" else 1
            job.state = "done" if outcome == "ok" else "failed"
            if outcome != "busy":  # waiting for the lock isn't an attempt worth a line
                self.record_history("update", outcome == "ok", job.lines, deck=name,
                                    version=target.version)
            self.events.push("job", job=job.id, state=job.state)

        (run or (lambda fn: threading.Thread(target=fn, name="update", daemon=True).start()))(
            work)

    def _update_notice(self, n: autoupdate.Notice) -> str:
        """One activity line for an update, one notification (with Retry) for a failure
        that repeats or a deck that keeps its old build. Returns the line."""
        label = self.settings.deck_names.get(n.deck) or n.deck or "Deck"
        if n.kind == "build_failed":
            line = tr("upd_build_fail_body")
            reason = n.error.strip().splitlines()[0][:200] if n.error.strip() else ""
            log.warning("%s (%s)", line, n.error)
            if self.settings.notify != "off" and not self.shutting_down:
                self.events.push("toast", title=tr("upd_build_fail_title"),
                                 body=f"{line} {reason}".strip(), action="show_deck",
                                 severity="red")
            return line
        if n.kind == "updated":
            line = tr("upd_done", deck=label, version=n.version)
            log.info("%s", line)
            self.events.push("deck_updated", deck=n.deck, version=n.version, text=line)
            return line
        key = "upd_loop_body" if n.kind == "loop" else \
            "upd_fail_signature_body" if autoupdate.deckapp.is_signature_error(n.error) else "upd_fail_body"
        line = tr(key, deck=label)
        reason = n.error.strip().splitlines()[0][:200] if n.error.strip() else ""
        log.warning("%s (%s)", line, n.error)
        if self.settings.notify != "off" and not self.shutting_down:
            self.events.push("toast", title=tr("upd_fail_title", deck=label),
                             body=f"{line} {reason}".strip(), action="retry_update",
                             deck=n.deck, severity="red")
        return line

    def update_retry(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """The notification's Retry: try again at the next quiet moment, failures
        forgotten."""
        deck = body.get("deck") if isinstance(body, Mapping) else None
        if not isinstance(deck, str) or not deck:
            raise bad("deck is required")
        if deck not in self.deck_tables():
            raise ApiError(404, "no_deck", f"no deck {deck!r}")
        self.updater.retry(deck)
        self.builder.retry()  # a dev checkout's build that stopped: build again
        self.events.push("deck_update_retry", deck=deck)
        return {"ok": True}

    # -- settings ----------------------------------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            out = asdict(self.settings)
        out["config_default"] = str(self.paths.default_config)
        return out

    def put_settings(self, body: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(body, Mapping):
            raise bad("expected a JSON object")
        known = {f.name for f in fields(settings_mod.Settings)}
        unknown = [k for k in body if k not in known]
        if unknown:
            raise bad("unknown setting(s): " + ", ".join(sorted(unknown)), "unknown_key")
        with self._lock:
            old = self.settings
            merged = {**asdict(old), **{k: v for k, v in body.items() if k in known}}
            try:
                new = settings_mod.Settings(**merged).validated()
            except (TypeError, ValueError) as e:
                raise bad(f"bad setting: {e}", "bad_value") from None
            try:
                settings_mod.save(self.paths.settings_file, new)
            except OSError as e:
                raise ApiError(500, "save_failed", tr("err_settings_save", error=e)) from None
            self.settings = new
        if new.language != old.language:
            i18n.set_language(i18n.effective(new.language))
            s = self.evaluate()
            with self._lock:
                if s is not None and s.state == self.current.state:
                    self.current = s
            self.events.push("language", language=i18n.language())
        if (new.config_path, new.bridge_args) != (old.config_path, old.bridge_args) \
                and self.mode == "own" and self.supervisor is not None:
            self.quiet_until = self.monotonic() + QUIET_AFTER_START
            self.supervisor.restart()
        self.events.push("settings")
        return self.get_settings()

    # -- sounds and one-shot deck requests -----------------------------------------------
    def sounds(self) -> dict[str, Any]:
        st = self.read_status()
        deck = sounds_mod.from_status(st)
        text = sounds_mod.TEXT
        if not deck.known:
            note = text["no_list"]
        elif not deck.sounds:
            note = text["old_deck"]
        else:
            note = ""
        out = {"known": deck.known, "linked": deck.linked, "note": note, "pickers": {},
               # the switch shows only for a deck that can vibrate (the NAV4 can't)
               "haptics": {"available": deck.haptics, "on": self.settings.haptics}}
        for key in sounds_mod.KEYS:
            cur = getattr(self.settings, key)
            out["pickers"][key] = {
                "current": cur,
                "effective": sounds_mod.effective(deck, key, cur),
                "choices": [{"id": i, "label": lb}
                            for i, lb in sounds_mod.choices(deck, key, cur)],
            }
        return out

    def _linked(self) -> bool:
        st = self.read_status()
        return bool(st and st.get("link"))

    def deck_request(self, **values: Any) -> dict[str, Any]:
        """Merge one-shot keys into play_sound.json (the bridge consumes and deletes it).
        A request the bridge hasn't read yet is merged, not overwritten."""
        if not self._linked():
            raise ApiError(409, "no_link", tr("snd_not_linked"))
        return self._merge_request(values)

    def _merge_request(self, values: Mapping[str, Any]) -> dict[str, Any]:
        p = self.paths.play_request
        with self._req_lock:
            cur = read_json(p)
            cur = cur if isinstance(cur, dict) else {}
            try:
                if self.clock() - float(cur.get("ts", 0)) > 10:
                    cur = {}
            except (TypeError, ValueError):
                cur = {}
            cur.update(values)
            cur["ts"] = self.clock()
            atomic_write(p, json.dumps(cur))
        return {"ok": True, "request": {k: v for k, v in cur.items() if k != "ts"}}

    def play_sound(self, body: Mapping[str, Any]) -> dict[str, Any]:
        sid = body.get("sound")
        if not isinstance(sid, str):
            raise bad("sound: a sound id (\"\" = the deck's default for 'key')")
        key = body.get("key", "notify_sound")
        if key not in sounds_mod.KEYS:
            raise bad("key must be notify_sound or click_sound")
        sid = sounds_mod.effective(sounds_mod.from_status(self.read_status()), key, sid)
        if not sid:
            raise bad("the deck reported no default sound", "no_sound")
        return self.deck_request(sound=sid)

    def set_volume(self, body: Mapping[str, Any]) -> dict[str, Any]:
        lvl = body.get("level")
        if isinstance(lvl, bool) or not isinstance(lvl, int):
            raise bad("level: 0..100")
        return self.deck_request(volume=max(0, min(100, lvl)))

    def set_brightness(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """The deck's normal brightness: settings.json backlight_bright (sent live)."""
        lvl = body.get("level")
        if isinstance(lvl, bool) or not isinstance(lvl, int):
            raise bad("level: 10..100")
        self.put_settings({"backlight_bright": max(10, min(100, lvl))})
        return {"ok": True, "level": self.settings.backlight_bright}

    def deck_off(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Power the deck(s) off (Android's orderly shutdown; a deck without a root adb shell is
        skipped, see ``bridge.power_off_ok``), now, from this process: at PC
        shutdown there is no time to go through the bridge. Then tells the running bridge
        (one-shot request) so it waits for the deck quietly instead of recovering adb.
        ``shutdown: true`` = Windows is ending the session: no more toasts from here on."""
        import bridge as B
        if body.get("shutdown"):
            self.shutting_down = True
        device = body.get("deck") if isinstance(body.get("deck"), str) and body.get("deck") else None
        timeout = float(body.get("timeout", 2.0))
        timeout = max(0.5, min(5.0, timeout))
        host = self.load_host()
        # only_full (J31, PC shutdown): just the decks in full setup; none = nothing to do
        only = self.full_decks() if body.get("only_full") and device is None else None
        if only is not None and not only:
            return {"ok": True, "results": {}}
        try:
            kw = {"runner": self.adb_runner} if self.adb_runner is not None else {}
            results = B.decks_power_off(host, device, timeout=timeout, only=only, **kw)
        except B.ConfigError as e:
            raise ApiError(404, "not_found", str(e)) from None
        # Every deck that was asked, as before; only a deck that can't be switched off at all
        # (no root: the phone) is left out, so it isn't shown or waited for as "off".
        off = [n for n, r in results.items() if not r.get("unsupported")]
        if off:
            self.switched_off_at = self.clock()
        try:
            self._merge_request({"deck_off": True, "done": True, "decks": off})
        except OSError:
            pass
        ok = B.power_off_ok(results, device is None)
        log.info("deck off (%s): %s", "shutdown" if self.shutting_down else "by hand",
                 {n: r.get("ok") for n, r in results.items()})
        self.events.push("deck_off", ok=ok)
        return {"ok": ok, "results": results}

    def wake(self) -> dict[str, Any]:
        return self.deck_request(backlight={"level": None})

    # -- bridge.toml -------------------------------------------------------------------------
    def _config_text(self) -> str:
        p = self.config_path()
        try:
            return p.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ApiError(404, "no_config", tr("err_config_missing", path=p)) from None

    def get_config(self, table: str) -> dict[str, Any]:
        if table not in CONFIG_TABLES:
            raise ApiError(404, "not_found", f"no config table {table!r}")
        text = self._config_text()
        try:
            raw = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ApiError(422, "bad_config", f"{self.config_path().name}: {e}") from None
        tbl = raw.get(table) if isinstance(raw.get(table), dict) else {}
        out: dict[str, Any] = {"path": str(self.config_path()),
                               "values": {k: tbl[k] for k in CONFIG_TABLES[table] if k in tbl}}
        if table == "homeassistant":
            out["token"] = self._token_info(tbl)
        if table == "bridge":
            out["adb"] = self.find_adb(str(tbl.get("adb_path", "adb")))
        return out

    def find_adb(self, configured: str | None = None) -> str | None:
        """The adb the bridge will use (``adbfind``); ``None`` = not found."""
        import adbfind
        if configured is None:
            try:
                raw = tomllib.loads(self._config_text())
                b = raw.get("bridge") if isinstance(raw.get("bridge"), dict) else {}
                configured = str(b.get("adb_path", "adb"))
            except (ApiError, tomllib.TOMLDecodeError):
                configured = "adb"
        return adbfind.find(configured)

    def use_found_adb(self) -> None:
        """adb found outside PATH (the Android SDK, winget's folder): put its folder on PATH
        for the bridge and install-apk, which run ``adb`` by name."""
        import adbfind
        import shutil
        if shutil.which("adb"):
            return
        found = adbfind.find("adb")
        if found:
            os.environ["PATH"] = str(Path(found).parent) + os.pathsep + os.environ.get("PATH", "")
            log.info("adb not on PATH; using %s", found)
        else:
            log.warning("adb not found (PATH, Android SDK, winget); docs/install.md says how "
                        "to get it")

    def _token_path(self, tbl: Mapping[str, Any]) -> Path | None:
        tf = tbl.get("token_file")
        if not isinstance(tf, str) or not tf:
            return None
        p = Path(os.path.expandvars(tf)).expanduser()
        return p if p.is_absolute() else self.config_path().parent / p

    def _token_info(self, tbl: Mapping[str, Any]) -> dict[str, Any]:
        """Where the token comes from; never the token itself."""
        if os.environ.get("HA_TOKEN", "").strip():
            return {"source": "env", "path": None, "present": True}
        p = self._token_path(tbl)
        present = encrypted = False
        if p is not None:
            try:
                text = p.read_text(encoding="utf-8")
                present, encrypted = bool(text.strip()), dpapi.is_encrypted(text)
            except OSError:
                present = False
        return {"source": "file" if p else "none", "path": str(p) if p else None,
                "present": present, "encrypted": encrypted}

    def put_config(self, table: str, body: Mapping[str, Any]) -> dict[str, Any]:
        if table not in CONFIG_TABLES:
            raise ApiError(404, "not_found", f"no config table {table!r}")
        if not isinstance(body, Mapping):
            raise bad("expected a JSON object")
        values = dict(body.get("values", body))
        token = values.pop("token", None) if table == "homeassistant" else None
        checked = check_config_values(table, values)
        text = self._config_text()
        if token is not None:
            text = self._write_token(text, token)
        if checked:
            try:
                text = tomlpatch.patch(text, table, checked)
            except tomlpatch.PatchError as e:
                raise ApiError(422, "patch_failed", str(e)) from None
        atomic_write(self.config_path(), text)
        self.events.push("config", table=table)
        if self.mode == "own" and self.supervisor is not None:
            self.quiet_until = self.monotonic() + QUIET_AFTER_START
            self.supervisor.restart()  # the bridge reads bridge.toml only at start
        return self.get_config(table)

    def _write_token(self, text: str, token: Any) -> str:
        """Write the token to its file (outside the project), never to JSON or a log. Sets
        homeassistant.token_file to the default per-user file if none is configured."""
        if not isinstance(token, str) or not token.strip() or any(c.isspace() for c in
                                                                    token.strip()):
            raise bad("token: one line of text without spaces", "bad_value")
        raw = tomllib.loads(text)
        tbl = raw.get("homeassistant") if isinstance(raw.get("homeassistant"), dict) else {}
        p = self._token_path(tbl)
        if p is None:
            p = self.paths.default_token_file
            text = tomlpatch.patch(text, "homeassistant", {"token_file": str(p)})
        import bridge as B
        if B._inside(p, B.PROJECT_ROOT):
            raise ApiError(422, "token_in_project",
                           f"The token file must live outside the project folder ({p}).")
        p.parent.mkdir(parents=True, exist_ok=True)
        try:  # encrypted for this Windows user (J26); plain off Windows
            atomic_write(p, dpapi.encode(token))
        except dpapi.DpapiError as e:
            log.warning("DPAPI failed (%s); token stored as plain text", e)
            atomic_write(p, token.strip() + "\n")
        log.info("HA token replaced (file %s)", p)
        return text

    def _ha(self) -> tuple[str, str, Any, float]:
        """(url, token, ssl context, timeout) from the bridge's config, or ApiError."""
        import bridge as B
        try:
            cfg = B.parse_config({k: v for k, v in tomllib.loads(self._config_text()).items()
                                  if k in B.HOST_SECTIONS}, self.config_path())
        except (B.ConfigError, tomllib.TOMLDecodeError) as e:
            raise ApiError(422, "bad_config", str(e)) from None
        if not cfg.ha_url:
            raise ApiError(422, "no_url", "homeassistant.url is not set")
        try:
            token = B.load_token(cfg)
        except B.ConfigError as e:
            raise ApiError(422, "no_token", str(e)) from None
        return cfg.ha_url.rstrip("/"), token, B._tls_context(cfg), float(cfg.ha_timeout)

    def _ha_get(self, path: str, ha: tuple[str, str, Any, float] | None = None) -> Any:
        url, token, ctx, timeout = ha or self._ha()
        req = urllib.request.Request(url + path, headers={"Authorization": f"Bearer {token}",
                                                          "Accept": "application/json"})
        try:
            with self.urlopen(req, timeout=timeout, context=ctx) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ApiError(502, "ha_auth", "Home Assistant rejects the token.") from None
            raise ApiError(502, "ha_http", f"Home Assistant answered HTTP {e.code}.") from None
        except (urllib.error.URLError, OSError, ValueError, ssl.SSLError) as e:
            reason = getattr(e, "reason", e)
            raise ApiError(502, "ha_unreachable",
                           f"Home Assistant unreachable: {reason}") from None

    def ha_test(self, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The saved URL and token, or ``{url, token}`` from the body before they are saved
        (Setup checks a pasted token at once). ``name`` is HA's location name."""
        t0 = time.monotonic()
        try:
            ha = self.ha_override(body or {})
            res = self._ha_get("/api/", ha)
        except ApiError as e:
            return {"ok": False, "code": e.code, "message": e.message}
        cfg = None
        try:
            cfg = self._ha_get("/api/config", ha)
        except ApiError:
            pass
        cfg = cfg if isinstance(cfg, dict) else {}
        return {"ok": True, "message": (res or {}).get("message", "") if isinstance(res, dict)
                else "", "version": cfg.get("version"), "name": cfg.get("location_name"),
                "ms": round((time.monotonic() - t0) * 1000)}

    def _ha_cached(self, path: str) -> Any:
        hit = self._ha_cache.get(path)
        if hit and self.monotonic() - hit[0] < HA_CACHE_S:
            return hit[1]
        data = self._ha_get(path)
        self._ha_cache[path] = (self.monotonic(), data)
        return data

    def ha_entities(self, q: str = "", limit: int = 50) -> list[dict[str, Any]]:
        data = self._ha_cached("/api/states")
        q = q.lower().strip()
        out = []
        for s in data if isinstance(data, list) else []:
            eid = s.get("entity_id", "")
            name = (s.get("attributes") or {}).get("friendly_name", "")
            if q and q not in eid.lower() and q not in str(name).lower():
                continue
            out.append({"entity_id": eid, "name": name, "state": s.get("state")})
            if len(out) >= limit:
                break
        return out

    def ha_services(self, q: str = "", limit: int = 50) -> list[dict[str, Any]]:
        data = self._ha_cached("/api/services")
        q = q.lower().strip()
        out = []
        for d in data if isinstance(data, list) else []:
            for svc, info in (d.get("services") or {}).items():
                sid = f"{d.get('domain')}.{svc}"
                name = (info or {}).get("name", "") if isinstance(info, dict) else ""
                if q and q not in sid.lower() and q not in str(name).lower():
                    continue
                out.append({"service": sid, "name": name})
                if len(out) >= limit:
                    return out
        return out

    # -- files -------------------------------------------------------------------------------
    def get_paths(self) -> dict[str, Any]:
        cfg = self.config_path()
        lay_dir = None
        try:
            import bridge as B
            lay_dir = str(B.load_host(cfg).layouts_dir)
        except Exception:  # noqa: BLE001 - a broken config still lists the rest
            pass
        import deckapp
        repo = app_paths.BRIDGE_DIR.parent
        ver = None
        try:
            ver = (repo / "VERSION").read_text(encoding="utf-8").strip() or None
        except OSError:
            pass
        return {"version": ver, "checkout": deckapp.is_checkout(repo),
                "bundled_apk": deckapp.bundled_build(repo), "adb": self.find_adb(),
                "config_dir": str(cfg.parent),
                "runtime_dir": str(self.paths.runtime_dir),
                "settings": str(self.paths.settings_file), "status": str(self.paths.status_file),
                "bridge_log": str(self.paths.bridge_log), "host_log": str(self.paths.host_log),
                "app_log": str(self.paths.app_log), "config": str(cfg),
                "config_exists": cfg.exists(), "layouts_dir": lay_dir}

    def logs(self, name: str = "bridge", lines: int = 200, level: str = "",
             q: str = "") -> dict[str, Any]:
        p = {"bridge": self.paths.bridge_log, "host": self.paths.host_log,
             "app": self.paths.app_log}.get(name)
        if p is None:
            raise bad("name: bridge, host or app")
        lines = max(1, min(LOG_LINES_MAX, int(lines)))
        level = level.upper()
        if level and level not in LEVELS:
            raise bad("level: DEBUG, INFO, WARNING or ERROR")
        min_i = LEVELS.index(level) if level else 0
        q = q.lower()
        out: list[dict[str, Any]] = []
        last_level = ""
        for raw_line in tail_lines(p):
            e = parse_log_line(raw_line)
            if e["level"]:
                last_level = e["level"]
            lvl = e["level"] or last_level  # a traceback line belongs to its record
            if level and (lvl not in LEVELS or LEVELS.index(lvl) < min_i):
                continue
            if q and q not in raw_line.lower():
                continue
            out.append(e)
        return {"path": str(p), "entries": out[-lines:]}

    # -- decks and icons ---------------------------------------------------------------------
    def load_host(self) -> Any:
        import bridge as B
        try:
            return B.load_host(self.config_path())
        except (B.ConfigError, OSError) as e:
            raise ApiError(422, "bad_config", str(e)) from None

    def decks(self) -> list[dict[str, Any]]:
        import bridge as B
        import layout_editor as E
        host = self.load_host()
        st = self.read_status() or {}
        devices = st.get("devices") if isinstance(st.get("devices"), dict) else {}
        store = B.DeckStore(host.decks_file)
        out = []
        for name, d in host.devices.items():
            try:
                layout = B.assigned_layout(host, d, store)
            except Exception:  # noqa: BLE001
                layout = d.layout or None
            live = devices.get(name) if isinstance(devices, dict) else None
            out.append({"name": name, "serial": d.serial, "port": d.port, "layout": layout,
                        "language": d.language or None, "caps": E.deck_caps(host, name),
                        "status": self._deck_entry(name, live, st) if isinstance(live, dict)
                        else None})
        return out

    # -- enable, disable, delete a deck -----------------------------------------------------
    def local_config_path(self) -> Path:
        import bridge as B
        return B.local_config_path(self.config_path())

    def deck_tables(self, cached: bool = False) -> dict[str, dict[str, Any]]:
        """``[devices.*]`` of bridge.toml with bridge.local.toml laid over it, in config
        order, read raw (so a config whose decks are all disabled still lists them). ``{}``
        when it can't be read. ``cached``: reuse the last read while both files are unchanged
        (the status poll asks every 2 s)."""
        import bridge as B
        paths = (self.config_path(), self.local_config_path())
        try:
            key = tuple(p.stat().st_mtime_ns if p.is_file() else 0 for p in paths)
        except OSError:
            key = None
        hit = getattr(self, "_deck_tables_cache", None)
        if cached and key is not None and hit and hit[0] == (paths, key):
            return hit[1]
        try:
            raw = B._read_toml(paths[0])
            if paths[1].is_file():
                raw = B.merge_local(raw, B._read_toml(paths[1]))
        except (B.ConfigError, OSError):
            return {}
        devs = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
        tables = {n: d for n, d in devs.items() if isinstance(d, dict)}
        self._deck_tables_cache = ((paths, key), tables)
        return tables

    @staticmethod
    def _disabled(tables: Mapping[str, Mapping[str, Any]]) -> list[str]:
        return [n for n, d in tables.items() if d.get("enabled") is False]

    def _deck_or_404(self, name: str) -> dict[str, dict[str, Any]]:
        tables = self.deck_tables()
        if name not in tables:
            raise ApiError(404, "no_deck", f"no deck {name!r}")
        return tables

    @staticmethod
    def _last_enabled(tables: Mapping[str, Mapping[str, Any]], name: str, force: Any) -> None:
        """Refuse to switch off or remove the last enabled deck unless ``force`` is true:
        then the bridge has no deck left to serve and won't start."""
        others = [n for n, d in tables.items() if n != name and d.get("enabled") is not False]
        if not others and force is not True:
            raise ApiError(409, "last_deck", tr("app_last_deck_warn", name=name))

    def _config_changed(self, what: str, name: str) -> dict[str, Any]:
        self._deck_tables_cache = None
        self.events.push("config", table="devices", what=what, deck=name)
        restarted = False
        if self.mode == "own" and self.supervisor is not None:
            self.quiet_until = self.monotonic() + QUIET_AFTER_START
            self.supervisor.restart()  # the bridge reads its config only at start
            restarted = True
        return {"ok": True, "restarted": restarted}

    def set_deck_enabled(self, name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """``enabled = false`` goes in bridge.local.toml (this machine's, git-ignored), so the
        shared bridge.toml stays as it is; enabling removes the key from both files."""
        if not isinstance(body, Mapping) or not isinstance(body.get("enabled"), bool):
            raise bad("expected {\"enabled\": true|false}")
        enabled = body["enabled"]
        tables = self._deck_or_404(name)
        if not enabled:
            self._last_enabled(tables, name, body.get("force"))
        table = f"devices.{name}"
        local = self.local_config_path()
        try:
            text = local.read_text(encoding="utf-8") if local.is_file() else \
                "# This machine only (git-ignored): additions to bridge.toml.\n"
            new_local = tomlpatch.patch(text, table, {"enabled": None if enabled else False})
            main = self._config_text()
            new_main = tomlpatch.patch(main, table, {"enabled": None}) if enabled else main
        except tomlpatch.PatchError as e:
            raise ApiError(422, "patch_failed", str(e)) from None
        if new_local != text or not local.is_file():
            atomic_write(local, new_local)
        if new_main != main:
            atomic_write(self.config_path(), new_main)
        log.info("deck %s %s", name, "enabled" if enabled else "disabled")
        return self._config_changed("enable" if enabled else "disable", name)

    def delete_deck(self, name: str, body: Mapping[str, Any] | None) -> dict[str, Any]:
        """Remove ``[devices.<name>]`` from bridge.toml and bridge.local.toml (comments and
        other decks stay), and its display name. Its layout stays in the library."""
        tables = self._deck_or_404(name)
        self._last_enabled(tables, name, (body or {}).get("force"))
        table = f"devices.{name}"
        local = self.local_config_path()
        try:
            main = self._config_text()
            new_main = tomlpatch.remove_table(main, table)
            text = local.read_text(encoding="utf-8") if local.is_file() else ""
            new_local = tomlpatch.remove_table(text, table) if text else text
        except tomlpatch.PatchError as e:
            raise ApiError(422, "patch_failed", str(e)) from None
        if new_main != main:
            atomic_write(self.config_path(), new_main)
        if new_local != text:
            atomic_write(local, new_local)
        if name in self.settings.deck_names:
            names = {k: v for k, v in self.settings.deck_names.items() if k != name}
            self.put_settings({"deck_names": names})
        log.info("deck %s deleted from the config", name)
        return self._config_changed("delete", name)

    def icons(self) -> list[str]:
        import layouts as L
        return sorted(L.known_icons(self.paths.icons_dir))

    def icon_png(self, name: str) -> bytes:
        if not re.match(r"^[A-Za-z0-9_-]+$", name):
            raise ApiError(404, "not_found", "no such icon")
        p = self.paths.icons_dir / f"{name}.png"
        try:
            return p.read_bytes()
        except OSError:
            raise ApiError(404, "not_found", "no such icon") from None

    # -- layouts -----------------------------------------------------------------------------
    def _layouts_dir(self) -> Path:
        return self.load_host().layouts_dir

    def layouts(self) -> list[dict[str, Any]]:
        import layout_editor as E
        import layouts as L
        host = self.load_host()
        out = []
        for lid, p in sorted(L.library(host.layouts_dir).items()):
            title = lid
            try:
                raw = tomllib.loads(p.read_text(encoding="utf-8"))
                t = (raw.get("layout") or {}).get("title", lid)
                title = L.resolve_text(t, i18n.language()) if t else lid
            except (OSError, tomllib.TOMLDecodeError):
                pass
            out.append({"id": lid, "title": title if isinstance(title, str) else lid,
                        "path": str(p), "decks": E.decks_using(host, lid)})
        return out

    def cameras(self) -> list[dict[str, Any]]:
        """Every ``[camera.<id>]`` in the layouts that decks use (docs/layouts.md "Cameras"):
        id, label, layout, decks. For the Activity page's "Test camera"."""
        import layout_editor as E
        import layouts as L
        host = self.load_host()
        out: dict[str, dict[str, Any]] = {}
        for lid, p in sorted(L.library(host.layouts_dir).items()):
            decks = E.decks_using(host, lid)
            if not decks:
                continue
            try:
                raw = tomllib.loads(p.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            cams = raw.get("camera")
            if not isinstance(cams, dict):
                continue
            for cid, tbl in cams.items():
                if not isinstance(tbl, dict):
                    continue
                label = L.resolve_text(tbl.get("label", cid), i18n.language())
                c = out.setdefault(cid, {"id": cid, "label": label if isinstance(label, str)
                                         else cid, "layouts": [], "decks": []})
                c["layouts"].append(lid)
                c["decks"] += [d for d in decks if d not in c["decks"]]
        return list(out.values())

    def test_camera(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Show a camera on the linked decks now (the bridge's request file; ignores cooldown
        and quiet hours)."""
        cid = body.get("camera")
        if not isinstance(cid, str) or not re.match(r"^[A-Za-z0-9_-]+$", cid):
            raise bad("camera: a camera id from the layout")
        dev = body.get("device")
        values: dict[str, Any] = {"camera": cid}
        if isinstance(dev, str) and dev:
            values["device"] = dev
        return self.deck_request(**values)

    def layout(self, lid: str) -> dict[str, Any]:
        import layout_editor as E
        import layouts as L
        p = L.library(self._layouts_dir()).get(lid)
        if p is None:
            raise ApiError(404, "not_found", f"no layout {lid!r}")
        try:
            doc = E.EditorDoc.load(p)
        except L.LayoutError as e:
            raise ApiError(422, "bad_layout", str(e)) from None
        return {"id": lid, "path": str(p), "raw": doc.raw,
                "decks": E.decks_using(self.load_host(), lid)}

    @staticmethod
    def _doc(body: Mapping[str, Any]) -> Any:
        import layout_editor as E
        import layouts as L
        lid, raw = body.get("id"), body.get("raw")
        if not isinstance(lid, str) or not L._ID_RE.match(lid):
            raise bad("id: letters, digits, '_' or '-'")
        if not isinstance(raw, dict):
            raise bad("raw: the layout table as JSON")
        return E.EditorDoc(lid, raw)

    def layout_edit(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Apply editor operations to a raw layout and return the new raw (stateless).

        ops: ``{"op": "set_item", "group", "id", "values" (form text) | "table", "old_id"}``,
        ``{"op": "delete", "id"}``, ``{"op": "move", "id", "row", "col"}``,
        ``{"op": "set_grid", "rows", "cols"}``, ``{"op": "set_field", "key", "value"}``,
        ``{"op": "unique_id", "base"}`` (returns ``unique_id``).
        The simple editor (J12, key_types): ``{"op": "place", "entity", "type", "row", "col",
        "label"?, "old_id"?}`` (a new key in NavDeck's standard look; returns ``placed``, its
        id), ``{"op": "set_type", "id", "type"}`` (same entity, cell and label),
        ``{"op": "set_label", "id", "label", "lang"?}`` (only the label; a translated one
        keeps its other languages), ``{"op": "set_entity", "id", "entity"}`` (another entity
        for a key, key_types.rebind; returns ``placed``, its id, which follows the entity when
        it was made from the old one). The camera page (J13, camera_setup):
        ``{"op": "set_camera", "camera": {...}}`` (returns ``camera``, its id) and
        ``{"op": "remove_camera", "id"}``.
        """
        import camera_setup as CS
        import layout_editor as E
        import layouts as L
        doc = self._doc(body)
        ops = body.get("ops") or []
        if not isinstance(ops, list):
            raise bad("ops: a list")
        result: dict[str, Any] = {}
        try:
            for op in ops:
                if not isinstance(op, dict):
                    raise bad("every op is an object")
                kind = op.get("op")
                if kind == "set_item":
                    group, iid = op.get("group"), op.get("id")
                    old = op.get("old_id")
                    base = {}
                    if old:
                        f = doc.find(old)
                        base = dict(f[1]) if f else {}
                    if isinstance(op.get("table"), dict):
                        tbl = op["table"]
                    else:
                        tbl = E.apply_form(group, base, {k: str(v) for k, v in
                                                         (op.get("values") or {}).items()})
                    doc.set_item(group, iid, tbl, old_id=old)
                elif kind == "delete":
                    doc.delete(str(op.get("id")))
                elif kind == "move":
                    doc.move(str(op.get("id")), int(op.get("row")), int(op.get("col")))
                elif kind == "set_grid":
                    r, c = int(op.get("rows")), int(op.get("cols"))
                    if not (1 <= r <= L.MAX_GRID and 1 <= c <= L.MAX_GRID):
                        raise bad(f"rows/cols: 1..{L.MAX_GRID}")
                    doc.set_grid(r, c)
                elif kind == "set_field":
                    doc.set_layout_field(str(op.get("key")), op.get("value"))
                elif kind == "unique_id":
                    result["unique_id"] = doc.unique_id(str(op.get("base") or "item"))
                elif kind == "place":
                    result["placed"] = self._place(doc, op)
                elif kind == "set_type":
                    self._set_type(doc, str(op.get("id")), str(op.get("type")))
                elif kind == "set_entity":
                    result["placed"] = self._set_entity(doc, str(op.get("id")),
                                                        str(op.get("entity")))
                elif kind == "set_camera":  # J13: the camera page (camera_setup)
                    cam = op.get("camera")
                    if not isinstance(cam, dict):
                        raise bad("camera: the camera as the page has it")
                    eid = cam.get("entity")
                    row = self._entity_row(eid)[0] if isinstance(eid, str) else None
                    result["camera"] = CS.apply(doc, cam, entity_row=row)
                elif kind == "remove_camera":
                    CS.remove(doc, str(op.get("id")))
                elif kind == "set_label":
                    self._set_label(doc, str(op.get("id")), op.get("label"),
                                    str(op.get("lang") or i18n.language()))
                else:
                    raise bad(f"unknown op {kind!r}")
        except L.LayoutError as e:
            raise ApiError(422, "bad_edit", str(e)) from None
        except CS.SetupError as e:
            raise ApiError(422, "bad_edit", setup_error(e)) from None
        except (TypeError, ValueError, KeyError) as e:
            raise bad(f"bad op: {e}") from None
        return {"id": doc.id, "raw": doc.raw, **result}

    def item_form(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """The editor's text fields for one item (``layout_editor.FIELDS``)."""
        import layout_editor as E
        doc = self._doc(body)
        iid = body.get("item")
        f = doc.find(str(iid))
        if f is None:
            raise ApiError(404, "not_found", f"no item {iid!r}")
        g, t = f
        return {"group": g, "kind": E.GROUP_KIND[g], "fields": E.FIELDS[g],
                "values": E.form_values(g, t)}

    def layout_check(self, body: Mapping[str, Any]) -> dict[str, Any]:
        import layout_editor as E
        import layouts as L
        doc = self._doc(body)
        lang = i18n.normalize(body.get("lang") or i18n.language())
        host = None
        try:
            host = self.load_host()
        except ApiError:
            pass
        caps = E.deck_caps(host, body.get("deck") if isinstance(body.get("deck"), str) else None)
        v = E.validate(doc, set(self.icons()))
        try:
            import deckrender as R
            label_problems = R.label_problems
        except ImportError:  # no Pillow: no label-fit checks
            label_problems = None
        unknown = set()
        dwarn: list[str] = []
        if self.demo is not None and self.demo.layout_id == doc.id:
            unknown, dwarn = self.demo.unknown(), self.demo.dimmer_warnings()
        issues = list(v.errors) + list(v.warnings) + E.checks(
            doc, v.layout if not v.errors else None, caps, unknown_entities=unknown,
            label_problems=label_problems, dimmer_warnings=dwarn, tr=tr)
        specs = {}
        if v.layout is not None and not v.errors:
            specs = {lg: L.spec(v.layout, lg) for lg in E.LANGS}
        return {
            "ok": v.ok,
            "issues": [{"level": i.level, "message": i.message, "item": i.item,
                        "cell": list(i.cell) if i.cell else None} for i in issues],
            "specs": specs,
            "loose_spec": E.loose_spec(doc, lang),
            "text": v.text, "caps": caps,
            "decks": E.decks_using(host, doc.id) if host else [],
        }

    def layout_save(self, body: Mapping[str, Any]) -> dict[str, Any]:
        import layouts as L
        doc = self._doc(body)
        lay_dir = self._layouts_dir()
        path = lay_dir / f"{doc.id}.toml"
        if body.get("new") and path.exists():
            raise ApiError(409, "exists", f"there is already a layout {doc.id!r}")
        try:
            doc.save(path, set(self.icons()))
        except L.LayoutError as e:
            raise ApiError(422, "bad_layout", str(e)) from None
        self.events.push("layout_saved", layout=doc.id)
        return {"ok": True, "path": str(path), "raw": doc.raw}

    def layout_new(self, body: Mapping[str, Any]) -> dict[str, Any]:
        import layout_editor as E
        import layouts as L
        lid = body.get("id")
        if not isinstance(lid, str) or not L._ID_RE.match(lid):
            raise bad("id: letters, digits, '_' or '-'")
        if (self._layouts_dir() / f"{lid}.toml").exists():
            raise ApiError(409, "exists", f"there is already a layout {lid!r}")
        if isinstance(body.get("copy_of"), str):
            src = self.layout(body["copy_of"])
            doc = E.EditorDoc(lid, src["raw"])
        else:
            doc = E.EditorDoc.new(lid, int(body.get("rows", 3)), int(body.get("cols", 5)),
                                  str(body.get("title") or lid))
        return {"id": lid, "raw": doc.raw}

    # -- J11/J29: starter layout, layout text -----------------------------------------------
    def _read_registry_ws(self) -> dict[str, Any]:
        """HA's registries and states over the websocket: four read-only list commands."""
        import bridge as B
        from wsclient import HAAuthInvalid, WebSocket, WSError, ha_authenticate, ws_url
        try:
            cfg = B.parse_config({k: v for k, v in tomllib.loads(self._config_text()).items()
                                  if k in B.HOST_SECTIONS}, self.config_path())
        except (B.ConfigError, tomllib.TOMLDecodeError) as e:
            raise ApiError(422, "bad_config", str(e)) from None
        if not cfg.ha_url:
            raise ApiError(422, "no_url", "homeassistant.url is not set")
        try:
            token = B.load_token(cfg)
        except B.ConfigError as e:
            raise ApiError(422, "no_token", str(e)) from None
        cmds = {1: ("areas", "config/area_registry/list"),
                2: ("devices", "config/device_registry/list"),
                3: ("entities", "config/entity_registry/list"),
                4: ("states", "get_states")}
        out: dict[str, Any] = {}
        ws = None
        try:
            ws = WebSocket.connect(ws_url(cfg.ha_url), timeout=float(cfg.ha_timeout),
                                   verify_tls=cfg.ha_verify_tls)
            ha_authenticate(ws, token)
            for i, (_, typ) in cmds.items():
                ws.send_json({"id": i, "type": typ})
            deadline = time.monotonic() + max(10.0, float(cfg.ha_timeout))
            while len(out) < len(cmds) and time.monotonic() < deadline:
                msg = ws.recv_json()
                i = msg.get("id") if isinstance(msg, dict) else None
                if i in cmds and msg.get("type") == "result":
                    out[cmds[i][0]] = msg.get("result") if msg.get("success") else []
        except HAAuthInvalid:
            raise ApiError(502, "ha_auth", "Home Assistant rejects the token.") from None
        except (WSError, OSError, ValueError, ssl.SSLError) as e:
            raise ApiError(502, "ha_unreachable", f"Home Assistant unreachable: {e}") from None
        finally:
            if ws is not None:
                try:
                    ws.close()
                except OSError:
                    pass
        return out

    def ha_registry(self) -> Any:
        """``layout_ai.HAData`` (cached HA_CACHE_S)."""
        import layout_ai as A
        hit = self._ha_cache.get("ws:registry")
        if hit and self.monotonic() - hit[0] < HA_CACHE_S:
            return hit[1]
        data = A.HAData.from_json((self.ha_registry_reader or self._read_registry_ws)())
        self._ha_cache["ws:registry"] = (self.monotonic(), data)
        return data

    def ha_areas(self) -> list[dict[str, Any]]:
        """HA's areas with how many things a starter layout could use in each."""
        import layout_ai as A
        ha = self.ha_registry()
        counts: dict[str, int] = {}
        for r in ha.entity_rows():
            if r["area_id"] and A.kind_of(r) not in (None, "weather"):
                counts[r["area_id"]] = counts.get(r["area_id"], 0) + 1
        return [{"id": aid, "name": name, "count": counts.get(aid, 0)}
                for aid, name in sorted(ha.area_names().items(), key=lambda x: x[1].lower())]

    def deck_grid(self, deck: str | None) -> tuple[int, int, dict[str, Any] | None]:
        """(rows, cols, caps) for a starter layout: what the deck said in its hello
        (``caps.max_rows``/``max_cols``, stored in decks.json), else a new layout's 3 x 5."""
        import bridge as B
        import layout_ai as A
        caps = None
        if deck:
            try:
                host = self.load_host()
                c = B.DeckStore(host.decks_file).deck(deck).get("caps")
                caps = c if isinstance(c, dict) and c else None
            except (ApiError, OSError, B.ConfigError):
                caps = None
        mr = caps.get("max_rows") if caps else None
        mc = caps.get("max_cols") if caps else None
        if isinstance(mr, int) and isinstance(mc, int) and mr >= 1 and mc >= 1:
            return min(mr, 12), min(mc, 12), caps
        return A.DEFAULT_ROWS, A.DEFAULT_COLS, caps

    def layout_starter(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """J11: a starter layout for HA areas, sized to the deck. Not saved: the client shows
        the candidates, the user ticks, names and saves (``layouts/save`` with ``new``)."""
        import layout_ai as A
        import layouts as L
        areas = body.get("areas")
        if not isinstance(areas, list) or not areas or not all(isinstance(a, str) for a in areas):
            raise bad("areas: a list of HA area ids")
        deck = body.get("deck") if isinstance(body.get("deck"), str) else None
        rows, cols, _caps = self.deck_grid(deck)
        if body.get("rows") is not None or body.get("cols") is not None:
            try:
                rows, cols = int(body.get("rows", rows)), int(body.get("cols", cols))
            except (TypeError, ValueError):
                raise bad("rows/cols: whole numbers") from None
            if not (1 <= rows <= L.MAX_GRID and 1 <= cols <= L.MAX_GRID):
                raise bad(f"rows/cols: 1..{L.MAX_GRID}")
        pick = body.get("pick")
        if pick is not None and (not isinstance(pick, list)
                                 or not all(isinstance(x, str) for x in pick)):
            raise bad("pick: a list of candidate ids")
        title = body.get("title") if isinstance(body.get("title"), str) else ""
        lid = body.get("id") if isinstance(body.get("id"), str) and body.get("id") else None
        ha = self.ha_registry()
        if not title:
            names = ha.area_names()
            title = ", ".join(names.get(a, a) for a in areas)
        if lid is None:  # from the name, and one that's free
            base = re.sub(r"[^a-z0-9_]+", "_", title.lower()).strip("_")[:40] or "starter"
            lid, n = base, 2
            while (self._layouts_dir() / f"{lid}.toml").exists():
                lid, n = f"{base}_{n}", n + 1
        if not L._ID_RE.match(lid):
            raise bad("id: letters, digits, '_' or '-'")
        try:
            raw, cands = A.starter(ha, areas, rows, cols, title=title, layout_id=lid, pick=pick)
        except L.LayoutError as e:  # a bug: say so rather than hand out a broken layout
            raise ApiError(500, "internal", f"starter layout: {e}") from None
        return {"id": lid, "rows": rows, "cols": cols, "title": title,
                "exists": (self._layouts_dir() / f"{lid}.toml").exists(),
                "candidates": [c.to_json() for c in cands], "raw": raw,
                "text": A.starter_text(raw, lid)}

    def _ha_entity_ids(self) -> set[str] | None:
        """Every entity id HA has (REST states, cached), or None when HA can't be asked."""
        try:
            data = self._ha_cached("/api/states")
        except ApiError:
            return None
        return {s.get("entity_id") for s in data if isinstance(s, dict)} if isinstance(
            data, list) else None

    def layout_text(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """J29: check a layout text (the editor's text tab: Validate, Use). Line-precise
        problems in plain words; ``raw`` to apply once ``ok``."""
        import layout_ai as A
        import layout_editor as E
        import layouts as L
        lid, text = body.get("id"), body.get("text")
        if not isinstance(lid, str) or not L._ID_RE.match(lid):
            raise bad("id: letters, digits, '_' or '-'")
        if not isinstance(text, str):
            raise bad("text: the layout as text")
        deck = body.get("deck") if isinstance(body.get("deck"), str) and body.get("deck") \
            else None
        caps = None
        if deck:
            try:
                caps = E.deck_caps(self.load_host(), deck)
            except ApiError:
                caps = None
        icons = set(self.icons())

        def validate(layout_id: str, raw: dict[str, Any]) -> tuple[list[tuple[str, str]],
                                                                  str | None]:
            v = E.validate(E.EditorDoc(layout_id, raw), icons)
            return [(i.item or "", i.message) for i in v.errors], v.text

        entities = self._ha_entity_ids() if body.get("entities", True) else None
        res = A.check_text(text, lid, icons=icons, caps=caps, entities=entities,
                           validate=validate, tr=tr)
        return {**res.to_json(), "ha_checked": entities is not None}

    # -- J12: the simple editor (key_types) ------------------------------------------------
    def _entity_row(self, eid: str) -> tuple[dict[str, Any], bool]:
        """(HA row, known) for an entity: the registry's, or a bare one when HA can't be asked
        or doesn't know it (the key still works once HA has it)."""
        import layout_ai as A
        if not isinstance(eid, str) or not A._ENTITY_RE.match(eid):
            raise bad("entity: an entity id such as light.kitchen")
        try:
            for r in self.ha_registry().entity_rows(extra=True):
                if r["entity_id"] == eid:
                    return r, True
        except ApiError:
            pass
        return {"entity_id": eid, "name": eid.split(".", 1)[1].replace("_", " ").capitalize(),
                "domain": eid.split(".", 1)[0], "area_id": None, "area": "", "attributes": {},
                "state": None, "extra": False}, False

    def deck_entities(self, show_all: bool = False, key_type: str | None = None,
                      domain: str | None = None) -> dict[str, Any]:
        """J12's entity list: what HA exposes, by area (no area last), with the icon and type
        NavDeck would use. Without ``show_all``, only what makes sense on a deck
        (key_types.deck_worthy); ``more`` = how many "Show all" adds. With ``key_type`` or
        ``domain`` (another entity for a key of that type, or a hand-made key about that
        domain), each says whether it ``fits`` that key (key_types.fits_key)."""
        import key_types as K
        rows = self.ha_registry().entity_rows(extra=True)
        asking = key_type is not None or domain is not None
        if key_type is not None and key_type not in K.TYPES:
            raise bad(f"type: one of {', '.join(K.TYPES)}")
        out, more = [], 0
        for r in rows:
            worthy = K.deck_worthy(r)
            if not worthy:
                more += 1
                if not show_all:
                    continue
            e = {"entity_id": r["entity_id"], "name": r["name"], "area": r["area"],
                 "domain": r["domain"], "icon": K.icon_for(r), "type": K.suggest(r),
                 "more": not worthy}
            if asking:
                e["fits"] = K.fits_key(key_type, domain, r)
            out.append(e)
        out.sort(key=lambda e: (e["area"] == "", e["area"].lower(), e["name"].lower(),
                                e["entity_id"]))
        return {"entities": out, "more": more}

    @staticmethod
    def _new_id(doc: Any, eid: str, keep: str | None = None) -> str:
        base = re.sub(r"[^a-z0-9_]+", "_", eid.split(".", 1)[1]).strip("_") or "key"
        return base if base == keep or base not in doc.ids() else doc.unique_id(base)

    def _place(self, doc: Any, op: Mapping[str, Any]) -> str:
        import key_types as K
        import layouts as L
        typ = str(op.get("type") or "")
        row, _known = self._entity_row(str(op.get("entity")))
        if not typ:
            typ = K.suggest(row, doc.rows, doc.cols)
        if typ not in K.TYPES:
            raise bad(f"type: one of {', '.join(K.TYPES)}")
        if not K.fits(typ, doc.rows, doc.cols):
            raise L.LayoutError(tr("se_no_room", type=tr("kt_" + typ)))
        r, c = int(op.get("row")), int(op.get("col"))
        if not (0 <= r < doc.rows and 0 <= c < doc.cols):
            raise L.LayoutError(f"row {r}, col {c} is outside the {doc.rows}x{doc.cols} grid")
        label = op.get("label")
        group, tbl = K.make_key(typ, row, label if isinstance(label, str) and label else None)
        tbl = {"row": r, "col": c, **tbl}
        old = op.get("old_id") if isinstance(op.get("old_id"), str) else None
        if old is not None and doc.find(old) is None:
            old = None
        if old is None and doc.at(r, c) is not None:
            raise L.LayoutError(tr("se_cell_taken"))
        if old is not None:
            og, ot = doc.find(old)
            # same entity, other type: same id; another entity: an id of its own
            iid = old if K.entity_of(og, ot) == row["entity_id"] else \
                self._new_id(doc, row["entity_id"], keep=old)
        else:
            iid = self._new_id(doc, row["entity_id"])
        doc.set_item(group, iid, tbl, old_id=old)
        return iid

    def _set_type(self, doc: Any, iid: str, typ: str) -> None:
        """Same entity, cell, label and notes; the rest is the type's standard look."""
        import key_types as K
        import layouts as L
        found = doc.find(iid)
        if found is None:
            raise L.LayoutError(f"no item {iid!r}")
        g, t = found
        eid = K.entity_of(g, t)
        if eid is None:
            raise L.LayoutError(tr("se_no_entity"))
        if typ not in K.TYPES:
            raise bad(f"type: one of {', '.join(K.TYPES)}")
        if not K.fits(typ, doc.rows, doc.cols):
            raise L.LayoutError(tr("se_no_room", type=tr("kt_" + typ)))
        row, _known = self._entity_row(eid)
        group, tbl = K.make_key(typ, row)
        new = {k: t[k] for k in ("row", "col") if k in t}
        new.update(tbl)
        for k in ("label", "notes"):
            if k in t:
                new[k] = t[k]
        doc.set_item(group, iid, new, old_id=iid)

    def _set_entity(self, doc: Any, iid: str, eid: str) -> str:
        """Another entity for a key (key_types.rebind): same cell; its type when that still
        fits; a label and settings made by hand stay. The id follows the entity only when it
        was made from the old one (kitchen_light, kitchen_light_2), else it stays."""
        import key_types as K
        import layouts as L
        found = doc.find(iid)
        if found is None:
            raise L.LayoutError(f"no item {iid!r}")
        g, t = found
        old_eid = K.entity_of(g, t)
        if old_eid is None:
            raise L.LayoutError(tr("se_no_entity"))
        new_row, _known = self._entity_row(eid)
        if new_row["entity_id"] == old_eid:
            return iid
        old_row, _known = self._entity_row(old_eid)
        group, tbl, _typ = K.rebind(g, t, old_row, new_row, doc.rows, doc.cols)
        old_base = re.sub(r"[^a-z0-9_]+", "_", old_eid.split(".", 1)[1]).strip("_") or "key"
        new_id = iid
        if re.fullmatch(re.escape(old_base) + r"(_\d+)?", iid):
            new_id = self._new_id(doc, new_row["entity_id"], keep=iid)
        doc.set_item(group, new_id, tbl, old_id=iid)
        return new_id

    @staticmethod
    def _set_label(doc: Any, iid: str, label: Any, lang: str) -> None:
        import layouts as L
        found = doc.find(iid)
        if found is None:
            raise L.LayoutError(f"no item {iid!r}")
        if not isinstance(label, str):
            raise bad("label: text")
        t = found[1]
        label = label.strip()
        cur = t.get("label")
        if isinstance(cur, dict) and cur:
            cur = dict(cur)
            cur[lang if lang in i18n.LANGS else "en"] = label
            t["label"] = cur
        elif label:
            t["label"] = label
        else:
            t.pop("label", None)
        doc._touch()

    def layout_key(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """J12: one key in the simple editor. With ``item``: that key (its entity, its type or
        None when it's made by hand, its label). With ``entity``: a new key for it. Either
        way the key types that fit, the suggestion first, each with ``item_spec`` and
        ``view`` (a one-key spec the server route draws as a tiny preview)."""
        import key_types as K
        import layout_editor as E
        import layouts as L
        doc = self._doc(body)
        lang = i18n.normalize(body.get("lang") or i18n.language())
        item = body.get("item") if isinstance(body.get("item"), str) else None
        group, current, label, eid = None, None, None, None
        if item is not None:
            found = doc.find(item)
            if found is None:
                raise ApiError(404, "not_found", f"no item {item!r}")
            group, tbl = found
            eid = K.entity_of(group, tbl)
            current = K.classify(group, tbl)
            lab = L.resolve_text(tbl.get("label", ""), lang)
            label = lab if isinstance(lab, str) else ""
        else:
            eid = body.get("entity")
        if eid is None:  # a picker, a webhook key, ...: only the text can change it
            return {"item": item, "group": group, "entity": None, "type": None,
                    "label": label or "", "types": [], "known": False}
        row, known = self._entity_row(str(eid))
        opts = K.options(row, doc.rows, doc.cols)
        if current is not None and current not in opts:
            opts.insert(0, current)
        if label is None:
            label = K.label_for(row)
        types = []
        for t in opts:
            g, tbl = K.make_key(t, row, label)
            mini = E.EditorDoc("preview", {"layout": {"rows": 1, "cols": 1},
                                           g: {"k": {"row": 0, "col": 0, **tbl}}})
            view: dict[str, Any] = {}
            if t == "value" and row.get("state") not in (None, ""):
                st = str(row["state"])
                labels = tbl.get("state_labels") or {}
                if st in labels:  # format = "{label}"
                    text = L.resolve_text(labels[st], lang)
                else:
                    suffix = L.resolve_text(tbl.get("suffix", ""), lang)
                    text = f"{st}{suffix if isinstance(suffix, str) else ''}"
                view = {"tiles": {"k": text}}
            elif t in ("toggle", "dimmer", "cover", "media"):
                view = {"states": {"k": True}}  # the "on" look: that's what the colours are for
            types.append({"id": t, "name": tr("kt_" + t), "hint": tr("kt_" + t + "_d"),
                          "group": g, "item_spec": E.loose_spec(mini, lang), "view": view})
        return {"item": item, "group": group, "entity": row["entity_id"], "name": row["name"],
                "area": row["area"], "domain": row["domain"], "known": known,
                "type": current, "suggested": opts[0], "label": label, "types": types}

    # -- deploy jobs -------------------------------------------------------------------------
    def deploy(self, body: Mapping[str, Any], *, push: Any = None,
               run: Callable[[Callable[[], None]], None] | None = None) -> dict[str, Any]:
        import layout_editor as E
        lid, deck = body.get("layout"), body.get("deck")
        if not isinstance(lid, str) or not isinstance(deck, str):
            raise bad("layout and deck are required")
        job = Job(uuid.uuid4().hex[:12], "deploy")
        with self._lock:
            self.jobs[job.id] = job
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-JOBS_KEPT]:
                self.jobs.pop(old.id, None)

        def work() -> None:
            try:
                rc = E.deploy(self.config_path(), lid, deck, status_file=self.paths.status_file,
                              say=job.lines.append, push=push)
            except Exception as e:  # noqa: BLE001 - shown to the user
                job.lines.append(f"deploy failed: {e}")
                rc = 1
            job.code = rc
            job.state = "done" if rc == 0 else "failed"
            self.record_history("deploy", rc == 0, job.lines, layout=lid, deck=deck)
            self.events.push("job", job=job.id, state=job.state)

        (run or (lambda fn: threading.Thread(target=fn, name="deploy", daemon=True).start()))(
            work)
        return self.job(job.id)

    # -- deck app install / update (bridge.py install-apk) ----------------------------------
    def install(self, body: Mapping[str, Any], *,
                run: Callable[[Callable[[], None]], None] | None = None) -> dict[str, Any]:
        """Build the deck app in WSL (or take the APK already built), install it on a deck,
        start it and wait for its hello with the new build: ``deckapp.Installer``, the same
        steps and device lock as ``bridge.py install-apk``. A job; its lines are the log.

        ``replace: true`` (the user agreed, after an install failed because the app on the
        device has another signing key): ``adb uninstall com.navdeck`` first, and after the
        install re-apply what the uninstall reset on a deck in full setup
        (``reapply_after_replace``)."""
        import deckapp
        deck = body.get("deck") if isinstance(body.get("deck"), str) and body.get("deck") else None
        build = body.get("build", True) is not False
        replace = body.get("replace", False)
        if not isinstance(replace, bool):
            raise bad("replace: true or false", "bad_value")
        tables = self.deck_tables()
        name = deck or (next(iter(tables)) if len(tables) == 1 else None)
        if name and name in tables and not tables[name].get("serial"):
            self.claim_linked_deck(name)  # a fresh install's deck linked to its device
        host = self.load_host()
        try:
            plan = deckapp.plan_for(host, deck, build=build,
                                    status_file=self.paths.status_file)
        except Exception as e:  # noqa: BLE001 - ConfigError (unknown deck), ValueError (no serial)
            raise ApiError(422, "bad_deck", str(e)) from None
        job = Job(uuid.uuid4().hex[:12], "install")
        with self._lock:
            self.jobs[job.id] = job
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-JOBS_KEPT]:
                self.jobs.pop(old.id, None)
        lock = deckapp.DeviceLock(self.lock_dir or deckapp.default_lock_dir(), "NavDeck app",
                                  f"install-apk {plan.device}")
        if replace:
            plan.replace = True
            dev_name, adb, serial = plan.device, plan.adb, plan.serial
            plan.after_install = lambda: self.reapply_after_replace(
                dev_name, adb, serial, job.lines.append)
        factory = self.installer_factory or deckapp.Installer
        installer = factory(plan, lock, say=job.lines.append)

        def work() -> None:
            ok = False
            try:
                got = installer.run()
                job.lines.append(f"done: {plan.device} runs "
                                 f"{deckapp.describe(got) or 'the new APK (no build stamp)'}")
                ok = True
            except deckapp.LockBusy as e:
                job.lines.append(str(e))
            except deckapp.InstallError as e:
                job.lines.append(f"error: {e}")
            except Exception as e:  # noqa: BLE001 - shown to the user
                job.lines.append(f"error: {e}")
            job.code = 0 if ok else 1
            job.state = "done" if ok else "failed"
            extra = {"replace": True} if replace else {}
            self.record_history("install", ok, job.lines, deck=plan.device, build=build,
                                **extra)
            self.events.push("job", job=job.id, state=job.state)

        (run or (lambda fn: threading.Thread(target=fn, name="install", daemon=True).start()))(
            work)
        return self.job(job.id)

    # -- history -----------------------------------------------------------------------------
    def record_history(self, kind: str, ok: bool, lines: list[str], **info: Any) -> None:
        with self._lock:
            cur = read_json(self.paths.history_file)
            items = cur if isinstance(cur, list) else []
            items.append({"ts": self.clock(), "kind": kind, "ok": ok, **info,
                          "lines": list(lines)[-8:]})
            try:
                atomic_write(self.paths.history_file, json.dumps(items[-HISTORY_KEPT:]))
            except OSError as e:
                log.warning("history not written: %s", e)

    def history(self) -> list[dict[str, Any]]:
        cur = read_json(self.paths.history_file)
        items = [i for i in cur if isinstance(i, dict)] if isinstance(cur, list) else []
        return list(reversed(items))

    def job(self, jid: str) -> dict[str, Any]:
        j = self.jobs.get(jid)
        if j is None:
            raise ApiError(404, "not_found", "no such job")
        out = {"id": j.id, "kind": j.kind, "state": j.state, "lines": list(j.lines),
               "code": j.code}
        if j.progress is not None:
            out["progress"] = dict(j.progress)
        return out

    # -- demo --------------------------------------------------------------------------------
    def demo_load(self, body: Mapping[str, Any], **factories: Any) -> dict[str, Any]:
        from .demo import DemoSession
        doc = self._doc(body)
        lang = i18n.normalize(body.get("lang") or i18n.language())
        host = None
        try:
            host = self.load_host()
        except ApiError:
            pass
        with self._lock:
            old = self.demo
            if old is not None and old.layout_id == doc.id:
                old.update(doc, lang, host, set(self.icons()))
                return old.state()
            if old is not None:
                old.close()
            self.demo = DemoSession(doc, lang, host, set(self.icons()), **factories)
            return self.demo.state()

    def _need_demo(self) -> Any:
        if self.demo is None:
            raise ApiError(409, "no_demo", "load a layout into the demo first (POST demo/load)")
        return self.demo


# --------------------------------------------------------------------------------------------
# discovery file
# --------------------------------------------------------------------------------------------

def write_api_file(path: Path, url: str, token: str, pid: int,
                   alive: Callable[[Any], bool] = pid_alive) -> bool:
    """``%LOCALAPPDATA%\\NavDeck\\api.json``: per-user; how a client finds the host. A second
    host (a test copy of the app next to the running one) leaves a live host's file alone.
    Returns whether it wrote."""
    cur = read_json(path)
    if isinstance(cur, dict) and cur.get("pid") not in (None, pid) and alive(cur.get("pid")):
        return False
    atomic_write(path, json.dumps({"version": API_VERSION, "url": url, "token": token,
                                   "pid": pid}))
    return True


def remove_api_file(path: Path, pid: int) -> None:
    cur = read_json(path)
    if isinstance(cur, dict) and cur.get("pid") == pid:
        try:
            path.unlink()
        except OSError:
            pass


def png_data_uri(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")
