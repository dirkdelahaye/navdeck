"""Runs bridge.py as a child process and restarts it when it exits.

Why a child process and not a thread: the bridge's ``main()`` owns its threads, signals and
logging and has no "stop" call, a crash in it can't take the host down, the status file keeps
meaning "is the bridge alive", and a restart is just kill + spawn. The child is put in a Job
object with KILL_ON_JOB_CLOSE, so it never outlives the host (even if the host is killed).
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from i18n import tr  # bridge/i18n.py

from .paths import BRIDGE_DIR

log = logging.getLogger("navdeck.app")

CREATE_NO_WINDOW = 0x08000000
LOG_MAX_BYTES = 5 * 1024 * 1024


def bridge_command(config: Path, status_file: Path, extra: Sequence[str] = (),
                   *, deck_settings: Path | None = None, play_request: Path | None = None,
                   executable: str | None = None) -> list[str]:
    """argv for the bridge child: ``python -u bridge.py ...``.

    ``deck_settings`` (the app's settings.json) and ``play_request`` let the bridge apply the
    deck sound choice live and play the Test sounds, without a restart.
    """
    exe = executable or sys.executable
    head = [exe, "-u", str(BRIDGE_DIR / "bridge.py")]
    argv = head + ["-c", str(config), "--status-file", str(status_file)]
    if deck_settings is not None:
        argv += ["--deck-settings", str(deck_settings)]
    if play_request is not None:
        argv += ["--play-request", str(play_request)]
    return argv + [*extra]


def rotate_log(path: Path, max_bytes: int = LOG_MAX_BYTES) -> bool:
    """Move ``path`` to ``path.1`` (replacing it) once it is over ``max_bytes``."""
    try:
        if path.stat().st_size <= max_bytes:
            return False
        os.replace(path, path.with_name(path.name + ".1"))
        return True
    except OSError:
        return False


class RestartDelay:
    """2 s, 4 s, 8 s ... up to 60 s between restarts; back to 2 s after a run of 60 s+."""

    def __init__(self, lo: float = 2.0, hi: float = 60.0, healthy_after: float = 60.0) -> None:
        self.lo, self.hi, self.healthy_after = lo, hi, healthy_after
        self.cur = lo

    def after_exit(self, ran_for: float) -> float:
        if ran_for >= self.healthy_after:
            self.cur = self.lo
        delay = self.cur
        self.cur = min(self.hi, self.cur * 2)
        return delay

    def reset(self) -> None:
        self.cur = self.lo


class ProcessTree:
    """Windows Job object holding the bridge child *and everything it spawns*.

    ``python.exe`` from a venv or the Store alias is a launcher that starts the real
    interpreter as a grandchild, so killing only the Popen pid would orphan the bridge.
    The child is created suspended, put in the job, then resumed, so nothing escapes.
    ``kill()`` ends the whole tree; KILL_ON_JOB_CLOSE ends it too if the app dies.
    """

    CREATE_SUSPENDED = 0x00000004

    def __init__(self) -> None:
        self.handle = None
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            ntdll = ctypes.WinDLL("ntdll")

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in (
                    "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                            ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD),
                            ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t),
                            ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t),
                            ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class EXTENDED(ctypes.Structure):
                _fields_ = [("BasicLimitInformation", BASIC),
                            ("IoInfo", IO_COUNTERS),
                            ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                    ctypes.c_void_p, wintypes.DWORD]
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            info = EXTENDED()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            # 9 = JobObjectExtendedLimitInformation
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                return
            self._k32, self._ntdll = k32, ntdll
            self.handle = job
        except Exception:  # best effort: without it the app still works
            log.debug("job object unavailable", exc_info=True)

    def creationflags(self) -> int:
        return self.CREATE_SUSPENDED if self.handle else 0

    def adopt(self, proc: Any) -> None:
        """Put the (suspended) child in the job, then let it run."""
        if not self.handle:
            return
        h = int(proc._handle)
        if not self._k32.AssignProcessToJobObject(self.handle, h):
            log.warning("could not put bridge in job object")
        self._ntdll.NtResumeProcess(h)  # must happen even if the assign failed

    def kill(self) -> None:
        if self.handle:
            self._k32.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        if self.handle:
            self._k32.CloseHandle(self.handle)
            self.handle = None


class Supervisor:
    """Keeps one bridge child running. Thread-safe ``start``/``stop``/``restart``.

    ``argv_factory`` is called on every (re)start, so new settings (config path, extra
    arguments) take effect on the next restart.
    """

    def __init__(self, argv_factory: Callable[[], list[str]], log_path: Path,
                 status_path: Path | None = None, *,
                 popen: Callable[..., Any] = subprocess.Popen,
                 clock: Callable[[], float] = time.monotonic,
                 on_change: Callable[[], None] | None = None) -> None:
        self.argv_factory = argv_factory
        self.log_path = log_path
        self.status_path = status_path
        self.popen = popen
        self.clock = clock
        self.on_change = on_change or (lambda: None)
        self.delay = RestartDelay()
        self.proc: Any = None
        self.started_at = 0.0
        self.last_exit: int | None = None
        self.next_start: float | None = None  # clock time of a pending restart
        self.wanted = False
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._tree: ProcessTree | None = None
        self.tree_factory: Callable[[], Any] = ProcessTree

    # -- public ---------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            self.wanted = True
            self.delay.reset()
            self.next_start = self.clock()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="supervisor", daemon=True)
                self._thread.start()
        self._wake.set()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            self.wanted = False
            self.next_start = None
            self._kill()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def restart(self) -> None:
        with self._lock:
            self._kill()
            self.wanted = True
            self.delay.reset()
            self.next_start = self.clock()
        self.start()

    def running(self) -> bool:
        with self._lock:
            return self.proc is not None and self.proc.poll() is None

    def describe(self) -> str | None:
        """Short reason when the bridge is *not* running, for the status detail line."""
        with self._lock:
            if self.running():
                return None
            if not self.wanted:
                return tr("sup_stopped")
            if self.next_start is not None and self.last_exit is not None:
                wait = max(0, int(round(self.next_start - self.clock())))
                return tr("sup_restarting", code=self.last_exit, wait=wait)
            return None

    # -- internals -------------------------------------------------------------
    def _spawn(self) -> None:
        argv = self.argv_factory()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        rotate_log(self.log_path)
        self._clear_status()  # a leftover from a hard kill would read as "not responding"
        with open(self.log_path, "ab") as out:
            out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting bridge ---\n"
                      .encode("utf-8"))
            out.flush()
            # NAVDECK_CAMERA_LIBS_ASK: this host downloads the camera libraries, with progress
            # on the Cameras tab (cameras.py camera_libs_auto), never the bridge itself
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1",
                       NAVDECK_CAMERA_LIBS_ASK="1")
            tree = self.tree_factory()
            flags = (CREATE_NO_WINDOW if sys.platform == "win32" else 0) | tree.creationflags()
            try:
                self.proc = self.popen(argv, stdin=subprocess.DEVNULL, stdout=out,
                                       stderr=subprocess.STDOUT, env=env,
                                       cwd=str(BRIDGE_DIR), creationflags=flags)
            except BaseException:
                tree.close()
                raise
        tree.adopt(self.proc)
        self._tree = tree
        self.started_at = self.clock()
        self.next_start = None
        log.info("bridge started pid=%s", getattr(self.proc, "pid", "?"))

    def _kill(self) -> None:
        p = self.proc
        if p is None:
            return
        if p.poll() is None:
            if self._tree is not None:
                self._tree.kill()  # the launcher *and* the real interpreter behind it
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)
            log.info("bridge stopped pid=%s", getattr(p, "pid", "?"))
        self.proc = None
        self._close_tree()
        self._clear_status()

    def _close_tree(self) -> None:
        if self._tree is not None:
            self._tree.kill()  # leftovers (e.g. the real python behind a dead launcher)
            self._tree.close()
            self._tree = None

    def _clear_status(self) -> None:
        # A killed bridge can't remove its own status.json; do it so the dot goes red now.
        if self.status_path is not None:
            try:
                self.status_path.unlink()
            except OSError:
                pass

    def step(self) -> float:
        """One supervision step; returns how long to wait before the next. Testable."""
        changed = False
        with self._lock:
            if self.proc is not None and self.proc.poll() is not None:
                rc = self.proc.returncode
                ran = self.clock() - self.started_at
                self.proc = None
                self._close_tree()
                self.last_exit = rc
                self._clear_status()
                if self.wanted:
                    d = self.delay.after_exit(ran)
                    self.next_start = self.clock() + d
                    log.warning("bridge exited code=%s after %.0f s, restart in %.0f s", rc, ran, d)
                changed = True
            if self.wanted and self.proc is None and self.next_start is not None \
                    and self.clock() >= self.next_start:
                try:
                    self._spawn()
                except OSError as e:
                    log.error("bridge start failed: %s", e)
                    self.last_exit = -1
                    self.next_start = self.clock() + self.delay.after_exit(0)
                changed = True
            wait = 1.0
            if self.proc is None and self.next_start is not None:
                wait = max(0.05, min(1.0, self.next_start - self.clock()))
        if changed:
            self.on_change()
        return wait

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self.wanted and self.proc is None:
                    return
            wait = self.step()
            self._wake.wait(wait)
            self._wake.clear()
