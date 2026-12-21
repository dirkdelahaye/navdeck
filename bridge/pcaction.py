"""PC keys (``type = "pc"``): a deck key that acts on the PC the deck is plugged into.

Like a Stream Deck: open a program, a file or an app link (``discord://``), run a program
with arguments, press a hotkey, step the volume, (un)mute the speakers or the microphone,
and the media keys. Nothing here talks to Home Assistant; docs/layouts.md "PC keys".

=====================  ======================================================================
``action``             what a press does
=====================  ======================================================================
``open``               ``open = "..."``: a program, shortcut (.lnk), file, folder, URL or app
                       link, as a double-click / Win+R would (``os.startfile``)
``run``                ``run = "C:/path/app.exe"`` with optional ``args = ["--flag"]``: the
                       program itself, without a shell
``keys``               ``keys = "ctrl+shift+m"``: press a key combination (a Discord keybind)
``volume_up/down``     the volume keys (Windows shows its volume pop-up); ``steps`` = presses
``volume_mute``        mute / unmute the speakers; the key is lit while they are muted
``mic_mute``           mute / unmute the default microphone; lit while it is muted
``play_pause``         the media keys
``next_track``
``previous_track``
=====================  ======================================================================

Paths may use ``%VARIABLES%`` and ``~``. The keys and the audio need Windows; ``open`` and
``run`` work anywhere. The deck only ever sends a key's id: what it does is in the layout on
this PC, so a deck can't make the PC run anything the layout doesn't say. And the PC's owner
can switch them all off, whatever the layout says: ``[bridge] pc_keys = false`` in bridge.toml,
or the Windows app's *Settings > General > PC keys* (settings.json ``pc_keys``), applied live.

Standard library only (``ctypes`` for Windows). The platform layer sits behind
:class:`Backend`, so the tests drive :class:`PcControl` with a fake one.
"""
from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping

log = logging.getLogger("bridge")  # the bridge's logger, like dimmer.py

ACTIONS = ("open", "run", "keys", "volume_up", "volume_down", "volume_mute", "mic_mute",
           "play_pause", "next_track", "previous_track")
# Actions whose key is lit from the PC's own state (no state_entity needed).
STATEFUL = {"volume_mute": "speakers", "mic_mute": "mic"}
KEYS = ("action", "open", "run", "args", "keys", "steps")  # a pc key's own keys
MAX_STEPS = 50
POLL = 1.0  # s between looks at the mute states while a key shows one

# Media keys (virtual-key codes)
VK_MEDIA = {"volume_up": 0xAF, "volume_down": 0xAE, "play_pause": 0xB3,
            "next_track": 0xB0, "previous_track": 0xB1}

# Names for ``keys = "..."``: modifiers first, then one key.
MODIFIERS = {"ctrl": 0xA2, "control": 0xA2, "shift": 0xA0, "alt": 0xA4, "win": 0x5B,
             "windows": 0x5B}
NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "printscreen": 0x2C, "pause": 0x13, "capslock": 0x14, "numlock": 0x90,
    "scrolllock": 0x91,
    "minus": 0xBD, "plus": 0xBB, "comma": 0xBC, "period": 0xBE,
    "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62, "numpad3": 0x63, "numpad4": 0x64,
    "numpad5": 0x65, "numpad6": 0x66, "numpad7": 0x67, "numpad8": 0x68, "numpad9": 0x69,
    **{k: v for k, v in VK_MEDIA.items()},
    "volume_mute": 0xAD,
}
for _i in range(1, 25):
    NAMED_KEYS[f"f{_i}"] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    NAMED_KEYS[_c] = ord(_c.upper())
# Keys Windows wants flagged "extended" (else the numpad twin is pressed).
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x2C,
            0x90, *VK_MEDIA.values(), 0xAD}


class PcConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PcAction:
    action: str
    target: str = ""  # open: what to open; run: the program
    args: tuple[str, ...] = ()
    keys: tuple[int, ...] = ()  # keys: virtual-key codes, modifiers first
    keys_text: str = ""
    steps: int = 1

    def describe(self) -> str:
        if self.action in ("open", "run"):
            extra = (" " + " ".join(self.args)) if self.args else ""
            return f"pc {self.action} {self.target}{extra}"
        if self.action == "keys":
            return f"pc keys {self.keys_text}"
        if self.action in ("volume_up", "volume_down") and self.steps != 1:
            return f"pc {self.action} x{self.steps}"
        return f"pc {self.action}"


def parse_keys(text: Any, where: str) -> tuple[int, ...]:
    """``"ctrl+shift+m"`` -> virtual-key codes, modifiers first. One non-modifier key."""
    if not isinstance(text, str) or not text.strip():
        raise PcConfigError(f'{where}.keys must be a key combination, like "ctrl+shift+m"')
    parts = [p.strip().lower() for p in text.split("+")]
    if any(not p for p in parts):
        raise PcConfigError(f"{where}.keys: empty part in {text!r}")
    mods: list[int] = []
    main: list[int] = []
    for p in parts:
        if p in MODIFIERS:
            if MODIFIERS[p] in mods:
                raise PcConfigError(f"{where}.keys: {p!r} twice in {text!r}")
            mods.append(MODIFIERS[p])
        elif p in NAMED_KEYS:
            main.append(NAMED_KEYS[p])
        else:
            raise PcConfigError(f"{where}.keys: unknown key {p!r} (letters, digits, f1..f24, "
                                "space, enter, tab, esc, arrows, home, end, ... and ctrl, "
                                "shift, alt, win)")
    if len(main) > 1:
        raise PcConfigError(f"{where}.keys: one key besides ctrl/shift/alt/win, got {text!r}")
    return tuple(mods + main)


def parse(tbl: Mapping[str, Any], where: str) -> PcAction:
    """A ``type = "pc"`` table (a key, or its ``hold``)."""
    act = tbl.get("action")
    if act not in ACTIONS:
        raise PcConfigError(f"{where}.action must be one of {list(ACTIONS)} (got {act!r})")
    allowed = {"open": {"open"}, "run": {"run", "args"}, "keys": {"keys"},
               "volume_up": {"steps"}, "volume_down": {"steps"}}.get(act, set())
    extra = [k for k in KEYS[1:] if k in tbl and k not in allowed]
    if extra:
        raise PcConfigError(f"{where}: {', '.join(extra)} don't go with action = {act!r}")
    if act in ("open", "run"):
        target = tbl.get(act)
        if not isinstance(target, str) or not target.strip():
            what = ('a program, file, folder, URL or app link, like "discord://"'
                    if act == "open" else 'the program, like "C:/Tools/app.exe"')
            raise PcConfigError(f"{where}.{act} must be {what}")
        args = tbl.get("args", [])
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise PcConfigError(f"{where}.args must be a list of strings")
        return PcAction(act, target=target.strip(), args=tuple(args))
    if act == "keys":
        return PcAction(act, keys=parse_keys(tbl.get("keys"), where),
                        keys_text=str(tbl["keys"]).strip().lower())
    steps = tbl.get("steps", 1)
    if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= MAX_STEPS:
        raise PcConfigError(f"{where}.steps must be a whole number 1..{MAX_STEPS}")
    return PcAction(act, steps=steps)


def expand(path: str) -> str:
    """``%LOCALAPPDATA%`` / ``$HOME`` and ``~``, but leave a URL or app link alone."""
    if "://" in path or (":" in path and not _looks_like_drive(path)):
        return path  # discord://, mailto:, ms-settings:sound
    return os.path.expanduser(os.path.expandvars(path))


def _looks_like_drive(path: str) -> bool:
    return len(path) >= 2 and path[1] == ":" and path[0].isalpha()


# --------------------------------------------------------------------------------------------
# The platform layer
# --------------------------------------------------------------------------------------------

class Unsupported(RuntimeError):
    """This action can't be done on this PC (not Windows, or no such audio device)."""


class Backend:
    """What a PC can do. The base class does what works anywhere (open, run)."""

    def init_thread(self) -> None:
        """Called once on the worker thread before anything else (COM on Windows)."""

    def open(self, target: str) -> None:
        target = expand(target)
        if sys.platform == "darwin":
            cmd = ["open", target]
        else:
            cmd = ["xdg-open", target]
        _spawn(cmd, None)

    def run(self, program: str, args: tuple[str, ...]) -> None:
        program = expand(program)
        cwd = os.path.dirname(program) if os.path.isabs(program) else None
        _spawn([program, *args], cwd if cwd and os.path.isdir(cwd) else None)

    def press(self, vks: tuple[int, ...]) -> None:
        raise Unsupported("keys need Windows")

    def get_mute(self, device: str) -> bool:
        raise Unsupported("audio needs Windows")

    def set_mute(self, device: str, mute: bool) -> None:
        raise Unsupported("audio needs Windows")


def _spawn(cmd: list[str], cwd: str | None) -> None:
    """Start a program and let it go: no console, no handles shared, never waited on."""
    kw: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                          "stderr": subprocess.DEVNULL, "close_fds": True, "cwd": cwd}
    if sys.platform == "win32":
        kw["creationflags"] = (subprocess.DETACHED_PROCESS
                               | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)  # noqa: S603 - the layout's own program, no shell


class WindowsBackend(Backend):
    """user32 for keys, Core Audio (IAudioEndpointVolume) for the mutes; ctypes only."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.keybd_event.argtypes = (ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD,
                                            ctypes.c_size_t)  # BYTE is unsigned in Win32
        self.user32.keybd_event.restype = None
        self.user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
        self.user32.MapVirtualKeyW.restype = wintypes.UINT
        self.ole32 = ctypes.OleDLL("ole32")

    def init_thread(self) -> None:
        try:
            self.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        except OSError:
            pass  # already initialised on this thread (another mode): fine for our calls

    def open(self, target: str) -> None:
        os.startfile(expand(target))  # type: ignore[attr-defined]  # ShellExecute "open"

    def press(self, vks: tuple[int, ...]) -> None:
        down, up = 0x0000, 0x0002  # KEYEVENTF_KEYUP
        for vk in vks:
            self._key(vk, down)
        for vk in reversed(vks):
            self._key(vk, up)

    def _key(self, vk: int, flags: int) -> None:
        if vk in EXTENDED:
            flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
        scan = self.user32.MapVirtualKeyW(vk, 0) & 0xFF
        self.user32.keybd_event(vk, scan, flags, 0)

    # -- Core Audio ---------------------------------------------------------------------------
    def _with_volume(self, device: str, fn: Callable[[Any], Any]) -> Any:
        """Call ``fn`` with the default speakers' / microphone's IAudioEndpointVolume.
        Looked up each time (about once a second), so a new default device is followed."""
        ct = self.ct
        enum = ct.c_void_p()
        self.ole32.CoCreateInstance(ct.byref(_guid(ct, CLSID_MMDeviceEnumerator)), None,
                                    CLSCTX_ALL, ct.byref(_guid(ct, IID_IMMDeviceEnumerator)),
                                    ct.byref(enum))
        dev = ct.c_void_p()
        vol = ct.c_void_p()
        try:
            flow = 1 if device == "mic" else 0  # eCapture / eRender
            try:  # IMMDeviceEnumerator::GetDefaultAudioEndpoint(flow, eConsole, &dev)
                _vcall(ct, enum, 4, (ct.c_int, ct.c_int, ct.POINTER(ct.c_void_p)),
                       flow, 0, ct.byref(dev))
            except OSError as e:
                raise Unsupported(f"no default {'microphone' if flow else 'speakers'}") from e
            # IMMDevice::Activate(IID_IAudioEndpointVolume, CLSCTX_ALL, NULL, &vol)
            _vcall(ct, dev, 3, (ct.c_void_p, ct.c_uint, ct.c_void_p, ct.POINTER(ct.c_void_p)),
                   ct.byref(_guid(ct, IID_IAudioEndpointVolume)), CLSCTX_ALL, None,
                   ct.byref(vol))
            return fn(vol)
        finally:
            _release(ct, vol)
            _release(ct, dev)
            _release(ct, enum)

    def get_mute(self, device: str) -> bool:
        ct = self.ct
        out = ct.c_int()
        # IAudioEndpointVolume::GetMute(&out)
        self._with_volume(device, lambda vol: _vcall(ct, vol, 15, (ct.POINTER(ct.c_int),),
                                                     ct.byref(out)))
        return bool(out.value)

    def set_mute(self, device: str, mute: bool) -> None:
        ct = self.ct
        # IAudioEndpointVolume::SetMute(mute, NULL)
        self._with_volume(device, lambda vol: _vcall(ct, vol, 14, (ct.c_int, ct.c_void_p),
                                                     int(mute), None))


CLSCTX_ALL = 0x17
CLSID_MMDeviceEnumerator = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDeviceEnumerator = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_IAudioEndpointVolume = "5CDF2C82-841E-4546-9722-0CF74078229A"


def _guid(ct: Any, text: str) -> Any:
    class GUID(ct.Structure):
        _fields_ = [("Data1", ct.c_uint32), ("Data2", ct.c_uint16), ("Data3", ct.c_uint16),
                    ("Data4", ct.c_ubyte * 8)]
    a, b, c, d, e = text.split("-")
    tail = bytes.fromhex(d + e)
    return GUID(int(a, 16), int(b, 16), int(c, 16), (ct.c_ubyte * 8)(*tail))


def _vcall(ct: Any, obj: Any, index: int, argtypes: tuple, *args: Any) -> None:
    """Call COM method ``index`` of ``obj``'s vtable; a failed HRESULT raises OSError."""
    vtbl = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
    proto = ct.WINFUNCTYPE(ct.HRESULT, ct.c_void_p, *argtypes)
    proto(vtbl[index])(obj, *args)


def _release(ct: Any, obj: Any) -> None:
    if obj:
        vtbl = ct.cast(obj, ct.POINTER(ct.POINTER(ct.c_void_p)))[0]
        ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(vtbl[2])(obj)


def default_backend() -> Backend:
    if sys.platform == "win32":
        try:
            return WindowsBackend()
        except (OSError, AttributeError) as e:  # pragma: no cover - a broken Windows
            log.warning("PC keys: Windows API unavailable (%s); open/run only", e)
    return Backend()


# --------------------------------------------------------------------------------------------
# The control: one worker thread does every action and watches the mute states
# --------------------------------------------------------------------------------------------

class PcControl:
    """Runs PC keys on its own thread (COM likes one thread), and keeps the keys of
    ``volume_mute`` / ``mic_mute`` lit while that device is muted.

    ``buttons()`` gives ``{button id: device}`` for the keys that show a mute state (the
    current layout's); ``on_change()`` is called when one of them changes, and
    :meth:`overlay` adds their state to a view (``("state", id)``, as HA feedback would).
    """

    def __init__(self, buttons: Callable[[], Mapping[str, str]],
                 on_change: Callable[[], None] | None = None,
                 backend: Backend | None = None, poll: float = POLL,
                 dry_run: bool = False,
                 allowed: Callable[[], bool] | None = None) -> None:
        self.buttons = buttons
        self.on_change = on_change
        self.backend = backend if backend is not None else default_backend()
        self.poll = poll
        self.dry_run = dry_run  # log what a key would do, do nothing
        # Two switches, both must be on: bridge.toml's [bridge] pc_keys (``allowed``) and the
        # Windows app's setting (``set_app_on``). Off: presses are dropped, nothing is read.
        self.allowed = allowed or (lambda: True)
        self.app_on = True
        self.muted: dict[str, bool | None] = {}  # device -> muted (None = can't tell)
        self.done = 0  # actions finished (tests)
        self._lock = threading.Lock()
        self._q: queue.Queue[tuple[str, PcAction | None] | None] = queue.Queue()
        self._warned: set[str] = set()
        self.thread = threading.Thread(target=self._run, name="pc-keys", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._q.put(None)
        if self.thread.is_alive():
            self.thread.join(timeout)

    @property
    def enabled(self) -> bool:
        try:
            return bool(self.allowed()) and self.app_on
        except Exception:
            return False  # can't tell: stay off

    def set_app_on(self, on: bool) -> None:
        """The Windows app's "PC keys" switch (settings.json ``pc_keys``), applied live."""
        if on == self.app_on:
            return
        self.app_on = on
        log.info("PC keys " + ("on" if on else "off") + " (app setting)")
        self._q.put(("", None))  # wake the worker: re-read (or forget) the mute states

    def submit(self, button: str, action: PcAction) -> None:
        if not self.enabled:  # checked again on the worker, right before doing it
            self._refused(button, action)
            return
        self._q.put((button, action))

    def _refused(self, button: str, action: PcAction) -> None:
        log.info("PC key ignored: PC keys are off on this PC",
                 extra={"fields": {"button": button, "action": action.describe()}})

    def overlay(self, view: dict) -> dict:
        """``view`` plus ``("state", id)`` for every mute key (unlit when unknown)."""
        with self._lock:
            muted = dict(self.muted) if self.enabled else {}  # off: every key unlit
        try:
            buttons = self.buttons()
        except Exception:
            buttons = {}
        for bid, dev in buttons.items():
            view[("state", bid)] = bool(muted.get(dev))
        return view

    # -- the worker -------------------------------------------------------------------------
    def _run(self) -> None:
        try:
            self.backend.init_thread()
        except Exception:
            log.exception("PC keys: thread init failed")
        self._look()
        while True:
            wait = self.poll if self._devices() else None
            try:
                item = self._q.get(timeout=wait)
            except queue.Empty:
                self._look()
                continue
            if item is None:
                return
            button, action = item
            if action is None:  # the switch moved: look again (or forget) and redraw
                self._look()
                continue
            if not self.enabled:  # switched off while it waited
                self._refused(button, action)
                continue
            if self.dry_run:
                log.info("dry-run: PC key would", extra={"fields": {
                    "button": button, "action": action.describe()}})
                self.done += 1
                continue
            try:
                self._do(button, action)
            except Unsupported as e:
                self._warn(action.action, f"PC key can't do that here: {e}", button)
            except Exception as e:  # never let one key kill the worker
                log.error("PC key failed", extra={"fields": {
                    "button": button, "action": action.describe(),
                    "error": str(e) or type(e).__name__}})
            else:
                log.info("PC key", extra={"fields": {"button": button,
                                                     "action": action.describe()}})
            self.done += 1
            self._look()

    def _devices(self) -> set[str]:
        if not self.enabled:
            return set()  # off: the PC's audio isn't even looked at
        try:
            return set(self.buttons().values())
        except Exception:
            return set()

    def _do(self, button: str, a: PcAction) -> None:
        b = self.backend
        if a.action == "open":
            b.open(a.target)
        elif a.action == "run":
            b.run(a.target, a.args)
        elif a.action == "keys":
            b.press(a.keys)
        elif a.action in STATEFUL:
            dev = STATEFUL[a.action]
            b.set_mute(dev, not b.get_mute(dev))
        else:  # volume steps and media keys
            for _ in range(a.steps):
                b.press((VK_MEDIA[a.action],))

    def _look(self) -> None:
        """Read the mute states the layout shows; call on_change when one changed."""
        devices = self._devices()
        changed = False
        if not devices:
            with self._lock:
                if self.muted:
                    self.muted.clear()
                    changed = True
        for dev in sorted(devices):
            try:
                m: bool | None = self.backend.get_mute(dev)
            except Unsupported as e:
                m = None
                self._warn("look-" + dev, f"PC key can't show the {dev} mute: {e}", "")
            except Exception as e:
                m = None
                self._warn("look-" + dev, f"PC key: reading the {dev} mute failed: {e}", "")
            with self._lock:
                if dev not in self.muted or self.muted[dev] != m:
                    changed = True
                    self.muted[dev] = m
        if changed and self.on_change is not None:
            try:
                self.on_change()
            except Exception:
                log.exception("PC key: on_change failed")

    def _warn(self, key: str, msg: str, button: str) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        log.warning(msg, extra={"fields": {"button": button} if button else {}})
