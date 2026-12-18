"""Android devices the PC can see, for *Add a deck* (J8) and the device-prep page (J7).

- :func:`parse_adb_devices`: ``adb devices -l`` → ``[{serial, state, model?, transport}]``.
- :func:`probe`: one ready device's ``getprop``s and root (``id``) over ``adb shell``. Read
  only: nothing is installed, started or tapped, so no device lock.
- :func:`pnp_android`: what Windows itself sees on USB (SetupAPI through ``ctypes``): an ADB interface (USB class ff/42/01) with or without a driver, and phones that
  only offer file transfer (MTP/PTP: USB debugging is off).
- :func:`diagnose`: one plain state with a next step, in J7's order: ``no_tools``,
  ``no_usb``, ``debugging_off``, ``no_driver``, ``unauthorized``, ``offline``, ``ready``.
- :func:`profile_for`: the device-profile hook (J9). A known device family (TomTom's NAV4
  sat-navs) gets extra ``[devices.<name>]`` keys; everything else takes the generic path.
- :class:`RndisDiscovery`: ``adb connect`` a NAV4 sat-nav whose adb runs over the USB
  network (RNDIS) once Windows has that adapter up (J9).

Every outside call goes through an injectable ``runner`` (``subprocess.run``'s signature).
"""
from __future__ import annotations

import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Mapping

MIN_SDK = 10  # Android 2.3.3: the deck app's minSdkVersion
ADB_TIMEOUT = 8.0
_NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}

# Android version names for an API level, for a user who knows "Android 4.0", not "15"
ANDROID_RELEASE = {
    9: "2.3", 10: "2.3.3", 11: "3.0", 12: "3.1", 13: "3.2", 14: "4.0", 15: "4.0.3",
    16: "4.1", 17: "4.2", 18: "4.3", 19: "4.4", 20: "4.4W", 21: "5.0", 22: "5.1", 23: "6.0",
    24: "7.0", 25: "7.1", 26: "8.0", 27: "8.1", 28: "9", 29: "10", 30: "11", 31: "12",
    32: "12L", 33: "13", 34: "14", 35: "15", 36: "16",
}


# -- device profiles (J9 hook) -----------------------------------------------------------------

# TomTom's NAV4 sat-navs (GO, Start, Via, Rider on TomTom's Android-based software) talk adb
# over their USB network link (RNDIS): the device is 169.254.255.1, the PC gets 169.254.255.x.
RNDIS_HOST = "169.254.255.1"
RNDIS_SERIAL = f"{RNDIS_HOST}:5555"
TT_BOOT_ANIM = "/system/usr/share/tt_boot_anim"
# NAV4's own packages. Not "com.tomtom." as a whole: TomTom's phone apps (com.tomtom.gplay.*,
# com.tomtom.amigo) live on ordinary phones.
NAV4_PACKAGES = ("com.tomtom.pnd.navapp", "com.tomtom.pnd.systemapp", "com.tomtom.navapp",
                 "com.tomtom.navkit")

# What a device family's profile ships for NavDeck to install (bridge/profiles/<family>/),
# per family, never per model: runtime files live in bridge/profiles/<family>/.
PROFILES_DIR = Path(__file__).resolve().parent.parent / "profiles"

# J31: what a full setup does (navdeck_host/fullsetup.py STEPS), in order. Every rooted device
# gets GENERIC_FULL_SETUP; a profile may list its own (a new device family adds its steps in
# fullsetup.py and names them here).
GENERIC_FULL_SETUP = ("boot_start", "power_off")

NAV4_PROFILE = {"id": "tomtom-nav4", "label": "TomTom sat-nav",
                "keys": {"dismiss_overlays": True, "mic_gain": 48},
                # the NavDeck boot screen (J30), starting with the device, switching off
                "full_setup": ("boot_screen", "boot_start", "power_off"),
                # navdeck_<w>x<h>[_par_<n>].png for every NAV4 screen size; the step picks the
                # one whose splash_<size>.png the device has (detected, not assumed)
                "splash_dir": PROFILES_DIR / "tomtom-nav4" / "splash"}


def is_nav4(info: Mapping[str, Any]) -> bool:
    """A TomTom NAV4 sat-nav, by family traits (any one is enough): manufacturer TomTom,
    TomTom's boot animation, a NAV4 package, or adb over the RNDIS address."""
    maker = str(info.get("manufacturer") or "").strip().lower()
    model = str(info.get("model") or "").strip().lower()
    if maker == "tomtom" or model.startswith("tomtom"):
        return True
    if info.get("boot_anim"):
        return True
    if any(p in NAV4_PACKAGES for p in info.get("packages") or ()):
        return True
    return str(info.get("serial") or "") == RNDIS_SERIAL


def profile_for(info: Mapping[str, Any]) -> dict[str, Any] | None:
    """Extra ``[devices.<name>]`` keys for a known device family, from what :func:`probe`
    read (``manufacturer``, ``model``, ``device``, ``boot_anim``, ``packages``, ``serial``).
    ``None`` = the generic path. Keys must be ones ``bridge.parse_host`` accepts."""
    if is_nav4(info):
        # a NAV4 sat-nav (tested: the GO 5000) talks adb over its USB network link (RNDIS:
        # 169.254.255.1:5555 in adb devices), covers the screen with "connected to your
        # computer" when plugged in, and its mic is nearly silent at codec gain 0
        # (docs/adding-a-device.md)
        return {"id": NAV4_PROFILE["id"], "label": NAV4_PROFILE["label"],
                "keys": dict(NAV4_PROFILE["keys"]),
                "full_setup": tuple(NAV4_PROFILE["full_setup"]),
                "splash_dir": NAV4_PROFILE["splash_dir"]}
    return None


def full_setup_for(info: Mapping[str, Any]) -> tuple[str, ...]:
    """The full-setup steps for a device (J31), from what :func:`probe` read: none without a
    root adb shell (such a deck is always "simple"), else its profile's, else the generic
    ones."""
    if not info.get("root"):
        return ()
    prof = profile_for(info)
    if prof and prof.get("full_setup"):
        return tuple(prof["full_setup"])
    return GENERIC_FULL_SETUP


# -- adb -------------------------------------------------------------------------------------

_DEV_RE = re.compile(r"^(\S+)\s+(device|unauthorized|offline|no permissions|recovery|"
                     r"sideload|bootloader|authorizing|connecting|host)\b(.*)$")


def is_network_serial(serial: str) -> bool:
    return bool(re.match(r"^[\w.-]+:\d+$", serial))


def parse_adb_devices(text: str) -> list[dict[str, Any]]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("List of devices", "*", "adb server", "adb:")):
            continue
        m = _DEV_RE.match(line)
        if not m:
            continue
        serial, state, rest = m.group(1), m.group(2), m.group(3)
        extra = dict(kv.split(":", 1) for kv in rest.split() if ":" in kv)
        out.append({"serial": serial, "state": state.replace(" ", "_"),
                    "model": extra.get("model", "").replace("_", " ") or None,
                    "transport": "network" if is_network_serial(serial) else "usb"})
    return out


def _run(runner: Callable[..., Any], cmd: list[str], timeout: float = ADB_TIMEOUT) -> Any:
    try:
        return runner(cmd, capture_output=True, text=True, timeout=timeout, **_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None


def adb_devices(adb: str, runner: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    """``adb devices -l``; ``[]`` when adb fails (it starts its server on first use)."""
    r = _run(runner, [adb, "devices", "-l"], timeout=15.0)
    if r is None or r.returncode != 0:
        return []
    return parse_adb_devices(r.stdout or "")


_PROBE = ("echo M=$(getprop ro.product.manufacturer); echo D=$(getprop ro.product.model); "
          "echo P=$(getprop ro.product.device); echo R=$(getprop ro.build.version.release); "
          "echo S=$(getprop ro.build.version.sdk); echo I=$(id); "
          "echo W=$(wm size 2>/dev/null); "
          # NAV4 traits: TomTom's boot animation and its packages' data folders (ls -d on a
          # path works for the shell user; no pm, which starts a VM and takes seconds)
          f"echo B=$(getprop init.svc.tt_boot_anim)$(ls -d {TT_BOOT_ANIM} 2>/dev/null); "
          "echo K=$(ls -d " + " ".join(f"/data/data/{p}" for p in NAV4_PACKAGES)
          + " 2>/dev/null)")


def probe(adb: str, serial: str, runner: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """Model, Android version, root and (Android 4.3+) the screen size of a ready device."""
    r = _run(runner, [adb, "-s", serial, "shell", _PROBE])
    if r is None or r.returncode != 0:
        return {}
    vals: dict[str, str] = {}
    for line in (r.stdout or "").splitlines():
        if len(line) > 1 and line[1] == "=":
            vals[line[0]] = line[2:].strip()
    try:
        sdk: int | None = int(vals.get("S", ""))
    except ValueError:
        sdk = None
    screen = None
    m = re.search(r"(\d+)x(\d+)", vals.get("W", ""))
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        screen = {"width": max(w, h), "height": min(w, h)}  # the deck runs landscape
    return {"manufacturer": vals.get("M") or None, "model": vals.get("D") or None,
            # the API level's version name: some vendors put their own build number in
            # ro.build.version.release (the TomTom GO 5000 says "25.100…")
            "device": vals.get("P") or None,
            "android": ANDROID_RELEASE.get(sdk or -1) or vals.get("R") or None, "sdk": sdk,
            "root": "uid=0(" in vals.get("I", ""), "screen": screen,
            "boot_anim": bool(vals.get("B")),
            "packages": sorted({p.rstrip("/").rsplit("/", 1)[-1]
                                for p in vals.get("K", "").split()
                                if p.rstrip("/").rsplit("/", 1)[-1] in NAV4_PACKAGES})}


# -- a NAV4 sat-nav on the USB network (RNDIS, J9) ---------------------------------------------

_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def rndis_up_in(ipconfig_all: str) -> bool:
    """Is a Remote NDIS adapter up with a 169.254.255.x address, in ``ipconfig /all``'s
    output? Locale-free: adapter blocks start at an unindented line; inside one, any line
    naming "Remote NDIS" (the description) and any 169.254.255.x IPv4 address count. A
    disconnected adapter lists no address."""
    blocks: list[list[str]] = []
    for line in ipconfig_all.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    for b in blocks:
        text = "\n".join(b)
        if "remote ndis" in text.lower() and any(
                ip.startswith("169.254.255.") for ip in _IPV4_RE.findall(text)):
            return True
    return False


def rndis_up(runner: Callable[..., Any] = subprocess.run) -> bool:
    """``ipconfig /all`` (no PowerShell: a tenth of a second, no window) → :func:`rndis_up_in`.
    False off Windows or when ipconfig fails."""
    try:
        r = runner(["ipconfig", "/all"], capture_output=True, text=True, encoding="oem",
                   errors="replace", timeout=5.0, **_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError, LookupError):
        return False
    if r is None or r.returncode != 0:
        return False
    return rndis_up_in(r.stdout or "")


def _tcp_probe(serial: str, timeout: float = 1.0) -> bool:
    import socket
    host, _, port = serial.rpartition(":")
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


class RndisDiscovery:
    """Finds a NAV4 sat-nav that adb doesn't list yet because its adb runs over the USB
    network: when a Remote NDIS adapter is up with a 169.254.255.x address, ``adb connect
    169.254.255.1:5555`` (outbound: no firewall prompt). Throttled: the adapter check and a
    connect run at most every ``interval`` seconds, so *Add a deck*'s listing stays fast.
    A 1 s TCP probe first keeps ``adb connect`` from hanging on a link that isn't up yet
    (``bridge.tcp_probe``)."""

    def __init__(self, *, net_runner: Callable[..., Any] = subprocess.run,
                 clock: Callable[[], float] | None = None, interval: float = 10.0,
                 tcp_probe: Callable[[str], bool] | None = None) -> None:
        import time
        self.net_runner = net_runner
        self.clock = clock or time.monotonic
        self.interval = interval
        self.tcp_probe = tcp_probe or _tcp_probe
        self._next = 0.0

    def __call__(self, adb: str, found: list[Mapping[str, Any]],
                 runner: Callable[..., Any]) -> bool:
        """``True`` when it ran ``adb connect`` and it said connected (list again)."""
        if any(d.get("serial") == RNDIS_SERIAL for d in found):
            return False
        now = self.clock()
        if now < self._next:
            return False
        self._next = now + self.interval
        if not rndis_up(self.net_runner) or not self.tcp_probe(RNDIS_SERIAL):
            return False
        r = _run(runner, [adb, "connect", RNDIS_SERIAL], timeout=6.0)
        out = (getattr(r, "stdout", "") or "").lower() if r is not None else ""
        return r is not None and r.returncode == 0 and "connected" in out \
            and "cannot" not in out and "failed" not in out


def suggest_name(model: str | None, taken: set[str]) -> str:
    """A config id from the model ("HTC Desire Z" → ``desire-z``), unique among ``taken``.
    The vendor's name is dropped when the model starts with it."""
    words = re.findall(r"[A-Za-z0-9]+", model or "")
    if len(words) > 1 and words[0].lower() in ("htc", "samsung", "tomtom", "lge", "lg", "sony",
                                               "motorola", "huawei", "asus", "lenovo", "acer",
                                               "google", "amazon", "xiaomi", "nokia", "zte"):
        words = words[1:]
    base = "-".join(w.lower() for w in words)[:24].strip("-") or "deck"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def list_devices(adb: str, decks: Mapping[str, Mapping[str, Any]], *,
                 linked_unbound: str | None = None,
                 runner: Callable[..., Any] = subprocess.run,
                 discover: Callable[[str, list[dict[str, Any]], Callable[..., Any]], bool]
                 | None = None) -> list[dict[str, Any]]:
    """Every device adb sees, probed when ready, with the deck that has its serial (or
    ``linked_unbound``: the one serial-less deck, when it's linked and this is the only ready
    device: the bridge then reaches it with plain ``adb``). ``discover`` (an
    :class:`RndisDiscovery`) may connect a network device first; adb is then asked again."""
    found = adb_devices(adb, runner)
    if discover is not None and discover(adb, found, runner):
        found = adb_devices(adb, runner)
    by_serial = {str(d.get("serial")): n for n, d in decks.items() if d.get("serial")}
    ready = [d for d in found if d["state"] == "device"]
    with ThreadPoolExecutor(max_workers=4) as ex:
        probes = dict(zip([d["serial"] for d in ready],
                          ex.map(lambda d: probe(adb, d["serial"], runner), ready)))
    taken = set(decks)
    out = []
    for d in found:
        info = {**d, **{k: v for k, v in probes.get(d["serial"], {}).items()
                        if v is not None or k not in d}}
        deck = by_serial.get(d["serial"])
        if deck is None and linked_unbound and len(ready) == 1 and d in ready:
            deck = linked_unbound
        sdk = info.get("sdk")
        prof = profile_for(info) if d["state"] == "device" else None
        info.update({
            "deck": deck,
            "supported": None if sdk is None else sdk >= MIN_SDK,
            "profile": {"id": prof["id"], "label": prof["label"]} if prof else None,
            "suggested_name": suggest_name(info.get("model"), taken),
        })
        info.setdefault("android", None)
        info.setdefault("sdk", None)
        info.setdefault("root", None)
        info.setdefault("screen", None)
        out.append(info)
    return out


# -- what Windows sees on USB ------------------------------------------------------------------

ADB_IFACE = "usb\\class_ff&subclass_42&prot_01"     # the ADB interface (any vendor)
MTP_IDS = ("usb\\ms_comp_mtp", "usb\\class_06&subclass_01&prot_01")  # file transfer / PTP


def _ids(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v.lower()]
    if isinstance(v, list):
        return [str(x).lower() for x in v if x]
    return []


def classify_pnp(items: list[Mapping[str, Any]]) -> dict[str, Any]:
    """``{adb_ok, adb_no_driver, file_transfer, names}`` from Win32_PnPEntity rows."""
    out: dict[str, Any] = {"adb_ok": 0, "adb_no_driver": 0, "file_transfer": 0, "names": []}
    for it in items:
        ids = _ids(it.get("CompatibleID")) + _ids(it.get("HardwareID"))
        err = it.get("ConfigManagerErrorCode") or 0
        name = str(it.get("Name") or "")
        cls = str(it.get("PNPClass") or "")
        if any(i.startswith(ADB_IFACE) for i in ids) or cls == "AndroidUsbDeviceClass" or \
                "adb interface" in name.lower():
            if err and err != 0:
                out["adb_no_driver"] += 1
                out["names"].append(name)
            else:
                out["adb_ok"] += 1
        elif any(i.startswith(MTP_IDS) for i in ids) or cls == "WPD":
            out["file_transfer"] += 1
            out["names"].append(name)
    return out


def usb_pnp_rows() -> list[dict[str, Any]]:
    """Present USB devices from SetupAPI (``Win32_PnPEntity``'s fields we use), in a few
    milliseconds: PowerShell and pnputil take seconds, too slow for a page that looks again
    every few seconds. Raises OSError off Windows."""
    import ctypes
    from ctypes import wintypes as W

    class SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [("cbSize", W.DWORD), ("ClassGuid", ctypes.c_byte * 16),
                    ("DevInst", W.DWORD), ("Reserved", ctypes.c_void_p)]

    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    cfgmgr = ctypes.WinDLL("cfgmgr32")
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, W.LPCWSTR, W.HWND, W.DWORD]
    setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, W.DWORD,
                                               ctypes.POINTER(SP_DEVINFO_DATA)]
    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), W.DWORD, ctypes.POINTER(W.DWORD),
        ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD)]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    cfgmgr.CM_Get_DevNode_Status.argtypes = [ctypes.POINTER(W.ULONG), ctypes.POINTER(W.ULONG),
                                             W.DWORD, W.ULONG]
    DIGCF_PRESENT, DIGCF_ALLCLASSES = 0x2, 0x4
    SPDRP_DEVICEDESC, SPDRP_HARDWAREID, SPDRP_COMPATIBLEIDS = 0, 1, 2
    SPDRP_CLASS, SPDRP_FRIENDLYNAME = 7, 12
    h = setupapi.SetupDiGetClassDevsW(None, "USB", None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if not h or h == ctypes.c_void_p(-1).value:
        raise OSError("SetupDiGetClassDevs failed")

    def prop(dev: SP_DEVINFO_DATA, which: int) -> list[str]:
        buf = ctypes.create_unicode_buffer(2048)
        if not setupapi.SetupDiGetDeviceRegistryPropertyW(h, ctypes.byref(dev), which, None,
                                                          buf, ctypes.sizeof(buf), None):
            return []
        raw = ctypes.wstring_at(ctypes.addressof(buf), 2048)  # REG_MULTI_SZ: \0-separated
        return [s for s in raw.split("\0\0", 1)[0].split("\0") if s]

    rows = []
    try:
        i = 0
        while True:
            dev = SP_DEVINFO_DATA()
            dev.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(h, i, ctypes.byref(dev)):
                break
            i += 1
            status, problem = W.ULONG(), W.ULONG()
            err = 0
            if cfgmgr.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem),
                                            dev.DevInst, 0) == 0:
                err = problem.value if status.value & 0x400 else 0  # DN_HAS_PROBLEM
            name = (prop(dev, SPDRP_FRIENDLYNAME) or prop(dev, SPDRP_DEVICEDESC) or [""])[0]
            rows.append({"Name": name, "PNPClass": (prop(dev, SPDRP_CLASS) or [""])[0],
                         "ConfigManagerErrorCode": err,
                         "HardwareID": prop(dev, SPDRP_HARDWAREID),
                         "CompatibleID": prop(dev, SPDRP_COMPATIBLEIDS)})
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(h)
    return rows


def pnp_android(rows: Callable[[], list[dict[str, Any]]] = usb_pnp_rows) \
        -> dict[str, Any] | None:
    """What Windows sees on USB (``None`` off Windows or when SetupAPI fails)."""
    try:
        return classify_pnp(rows())
    except (OSError, AttributeError, ValueError):
        return None


# -- diagnosis (J7) ----------------------------------------------------------------------------

STATES = ("no_tools", "no_usb", "debugging_off", "no_driver", "unauthorized", "offline",
          "too_old", "claimed", "ready")


def diagnose(adb: str | None, devices: list[Mapping[str, Any]],
             pnp: Mapping[str, Any] | None) -> dict[str, Any]:
    """The one thing to tell the user, best news first: a device that is ready and not a deck
    yet wins over a problem with another one. ``state`` is one of :data:`STATES`; the app
    words it (``ob_diag_<state>`` / ``ob_diag_<state>_do`` in i18n.py)."""
    if not adb:
        return {"state": "no_tools", "devices": []}
    free = [d for d in devices if not d.get("deck")]
    ready = [d for d in free if d.get("state") == "device"]
    if any(d.get("supported") is not False for d in ready):
        return {"state": "ready", "devices": list(devices)}
    if ready:
        return {"state": "too_old", "devices": list(devices)}
    for st in ("unauthorized", "offline"):
        if any(d.get("state") == st for d in free):
            return {"state": st, "devices": list(devices)}
    if pnp and pnp.get("adb_no_driver"):
        return {"state": "no_driver", "devices": list(devices)}
    if pnp and pnp.get("file_transfer") and not pnp.get("adb_ok"):
        return {"state": "debugging_off", "devices": list(devices)}
    if devices and not free:
        return {"state": "claimed", "devices": list(devices)}
    return {"state": "no_usb", "devices": list(devices)}
