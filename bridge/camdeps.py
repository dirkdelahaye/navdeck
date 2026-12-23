"""The camera overlay's extra Python libraries: fetched on first use, pinned and hash-checked.

The camera overlay (camera.py, docs/layouts.md "Cameras") pulls the camera's live stream from
Home Assistant over WebRTC (aiortc) and decodes it (PyAV). Neither ships with NavDeck:

- PyAV's Windows wheels contain a GPL build of FFmpeg (with libx264/libx265), which an
  Apache-2.0 installer shouldn't redistribute without also shipping its source. So the
  installer leaves them out, and the bridge downloads the exact wheels below from PyPI the
  first time a layout has a ``[camera.*]`` table, the way ``pip`` would, into
  ``%LOCALAPPDATA%\\NavDeck\\pylibs\\camera-<pins>``. Nothing else changes in the Python
  install. docs/install.md "Camera overlay" and NOTICE have the details and the licences.
- Each wheel's SHA-256 is pinned: a file that doesn't match is deleted and never imported.
- A wheel is a zip that only needs unpacking (no build step, no pip): every one here is a
  binary or pure-Python wheel for CPython 3.14 on 64-bit Windows, the bundled Python.
- A Python that already has aiortc and av (``pip install -r requirements-camera.txt``, any
  OS) uses those and downloads nothing.

``python bridge.py camera-libs`` fetches them by hand (and says where they went).

In the Windows app the host fetches them (J23), once a deck's layout has a camera that Home
Assistant knows (``navdeck_host/cameras.py`` ``camera_libs_auto``) or when the user clicks
Download on the Cameras tab, which explains what it is and shows the progress. The host starts
its bridge with ``NAVDECK_CAMERA_LIBS_ASK=1``, so the two never fetch at once. A bridge run by
hand still fetches on first use.
"""
from __future__ import annotations

import hashlib
import importlib
import logging
import os
import shutil
import sys
import threading
import urllib.request
import zipfile
from pathlib import Path

log = logging.getLogger("bridge")

PY_TAG = "cp314"
PLATFORM = "win_amd64"
# (wheel, url, sha256): aiortc 1.17.0 and everything it needs, nothing more. The same pins as
# requirements-camera.txt; update both together (and NOTICE).
WHEELS: tuple[tuple[str, str, str], ...] = (
    ("aioice-0.15.1-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/af/37/66a9f0298c5e4012bc5f71ef05b541d3d33eed76999db4e78fc7507f5282/aioice-0.15.1-py3-none-any.whl",
     "f1830fde71051f2cd91405c8a306a263be55967c65da248495380f53c56aca55"),
    ("aiortc-1.17.0-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/4e/e8/023c8d0258ab3e59150c356050bd570b36874433b129405136c04e512840/aiortc-1.17.0-py3-none-any.whl",
     "b9c24008d90313de290a9876e11940f5c44bb29ae9cd256b32afa88f149bdb5a"),
    ("av-19.0.2-cp312-abi3-win_amd64.whl",
     "https://files.pythonhosted.org/packages/32/5a/743a83666ded197df8b9957e2800bef9a39d52b23be2ca211bbd14b5fb22/av-19.0.2-cp312-abi3-win_amd64.whl",
     "3ce5a1d7b916d13c16ac58f1756f0fee4af2d53f02bc1403e18550b50d375a22"),
    ("cffi-2.1.1-cp314-cp314-win_amd64.whl",
     "https://files.pythonhosted.org/packages/a7/06/1c3e01e3ba14c39f6d10bfbac52753b7e22259e38088e5cfe1d704918690/cffi-2.1.1-cp314-cp314-win_amd64.whl",
     "3222ba5d678f80a030e6afbcc33dc1ae5cb45facabb61cee2c7016b8432fde48"),
    ("cryptography-50.0.2-cp311-abi3-win_amd64.whl",
     "https://files.pythonhosted.org/packages/9a/4f/adfc442765721292fff86d314ce385d3249d22db42295c0dd057727b60f3/cryptography-50.0.2-cp311-abi3-win_amd64.whl",
     "7afa5a6602a9f29af1f3a2965f831bae7c9d5d597b7cbb716d41ab3b7d89879c"),
    ("dnspython-2.9.2-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/1e/0c/5346358b3a20275d256978c35203ddc2c8617f78c1b23795b79ba22ced6d/dnspython-2.9.2-py3-none-any.whl",
     "af15f7d385a6ae2fb35a796fde2138004c8c42c7389090e2addc83e3b3340fd8"),
    ("google_crc32c-1.9.0-cp314-cp314-win_amd64.whl",
     "https://files.pythonhosted.org/packages/d3/fd/81cefea6adae7bd92abb23d4567d199f6485a20ec0a305ca5fa04c52b9c5/google_crc32c-1.9.0-cp314-cp314-win_amd64.whl",
     "af73200fa9791ccd380f3598235dba8d82b8af0905df045b3dc60b59836e8ddd"),
    ("ifaddr-0.2.0-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/9c/1f/19ebc343cc71a7ffa78f17018535adc5cbdd87afb31d7c34874680148b32/ifaddr-0.2.0-py3-none-any.whl",
     "085e0305cfe6f16ab12d72e2024030f5d52674afad6911bb1eee207177b8a748"),
    ("pycparser-3.12-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/b6/ae/315bbeee126a769cbde43cf4908acb4b40408d8bf8bbf334dd7368d8dadf/pycparser-3.12-py3-none-any.whl",
     "a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e"),
    ("pyee-16.1.0-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/92/59/21807600b85ab28826c5096772d7ec3cca74c767ef07dc33df5ef3906098/pyee-16.1.0-py3-none-any.whl",
     "45aaa35313906a780c539bd640ffba106d86dd63d3fd46b76d718bd611682995"),
    ("pylibsrtp-1.1.0-cp311-abi3-win_amd64.whl",
     "https://files.pythonhosted.org/packages/b3/76/54faba0ff2553888bfaf43cf113fa284e74fe8072192105df3bf3e1d5bac/pylibsrtp-1.1.0-cp311-abi3-win_amd64.whl",
     "0090ad6c0e8452abd1573a6ec017770d815c16f44de682212886e43f099119db"),
    ("pyopenssl-26.4.0-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/51/ad/2cf6d3fa2fae5c79e1ed9960c0d42badd0f94d81dd12b50604cdc839e648/pyopenssl-26.4.0-py3-none-any.whl",
     "f0eb0cb2d581d3ad2b9c489468485e7f2ab6727d08401bcf9d824c3caddf3c1c"),
    ("typing_extensions-4.16.0-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl",
     "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8"),
)
# each wheel's size in bytes (Content-Length on PyPI): the download's size and its progress
SIZES: dict[str, int] = {
    "aioice-0.15.1-py3-none-any.whl": 31023,
    "aiortc-1.17.0-py3-none-any.whl": 110993,
    "av-19.0.2-cp312-abi3-win_amd64.whl": 28150949,
    "cffi-2.1.1-cp314-cp314-win_amd64.whl": 187949,
    "cryptography-50.0.2-cp311-abi3-win_amd64.whl": 3824692,
    "dnspython-2.9.2-py3-none-any.whl": 360455,
    "google_crc32c-1.9.0-cp314-cp314-win_amd64.whl": 35535,
    "ifaddr-0.2.0-py3-none-any.whl": 12314,
    "pycparser-3.12-py3-none-any.whl": 62600,
    "pyee-16.1.0-py3-none-any.whl": 17220,
    "pylibsrtp-1.1.0-cp311-abi3-win_amd64.whl": 738572,
    "pyopenssl-26.4.0-py3-none-any.whl": 56026,
    "typing_extensions-4.16.0-py3-none-any.whl": 45571,
}
MODULES = ("av", "aiortc")
ASK_ENV = "NAVDECK_CAMERA_LIBS_ASK"  # set: the app's host fetches, never this process
DOWNLOAD_TIMEOUT = 60.0

_lock = threading.Lock()


class CameraLibsError(RuntimeError):
    """The camera libraries are missing and can't be fetched here (message says what to do)."""


def pins_tag() -> str:
    """A short id of the pinned set: a new pin list unpacks into a fresh folder."""
    h = hashlib.sha256("".join(sha for _, _, sha in WHEELS).encode()).hexdigest()
    return h[:10]


def libs_dir() -> Path:
    """Where the fetched wheels are unpacked. ``NAVDECK_CAMERA_LIBS`` moves it (tests)."""
    over = os.environ.get("NAVDECK_CAMERA_LIBS", "").strip()
    if over:
        return Path(over)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "NavDeck" / "pylibs" / f"camera-{pins_tag()}"


def total_bytes(wheels=WHEELS) -> int:
    return sum(SIZES.get(name, 0) for name, _, _ in wheels)


def download_allowed() -> bool:
    """False when the Windows app's host does it (``NAVDECK_CAMERA_LIBS_ASK``)."""
    return os.environ.get(ASK_ENV, "").strip().lower() not in ("1", "true", "yes")


def _findable() -> bool:
    """Both modules can be imported (checked without importing them: av is big)."""
    import importlib.util
    try:
        return all(importlib.util.find_spec(m) is not None for m in MODULES)
    except (ImportError, ValueError):
        return False


def state() -> str:
    """``ready`` (installed in this Python, or fetched), ``missing`` (can be fetched) or
    ``unsupported`` (not this Python: pip install -r requirements-camera.txt)."""
    if _findable():
        return "ready"
    d = libs_dir()
    if all((d / m).is_dir() for m in MODULES):
        return "ready"
    return "missing" if supported_here() else "unsupported"


def supported_here() -> bool:
    """The pinned wheels fit this Python (CPython 3.14, 64-bit Windows)."""
    return (sys.platform == "win32" and sys.implementation.name == "cpython"
            and sys.version_info[:2] == (3, 14) and sys.maxsize > 2 ** 32)


def _importable() -> bool:
    try:
        for m in MODULES:
            importlib.import_module(m)
    except ImportError:
        return False
    return True


def _add_path(d: Path) -> None:
    if str(d) not in sys.path:
        sys.path.append(str(d))  # after the Python's own site-packages: those win
    importlib.invalidate_caches()


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(dest: Path, *, opener=urllib.request.urlopen, wheels=WHEELS,
          progress=None) -> Path:
    """Download, check and unpack every pinned wheel into ``dest`` (atomic: a ``.partial``
    folder renamed at the end, so a half-done fetch is never imported). Returns ``dest``.
    ``progress(done_bytes, total_bytes)`` is called as the bytes come in (a wheel already in
    the download cache counts as done)."""
    total = total_bytes(wheels) or 1
    done = 0

    def report(n: int) -> None:
        nonlocal done
        done += n
        if progress is not None:
            progress(min(done, total), total)
    cache = dest.parent / f"{dest.name}.downloads"
    work = dest.parent / f"{dest.name}.partial"
    cache.mkdir(parents=True, exist_ok=True)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for name, url, sha in wheels:
        whl = cache / name
        if not whl.exists() or sha256_of(whl) != sha:
            log.info("camera libs: downloading %s", name)
            part = whl.with_suffix(".part")
            with opener(url, timeout=DOWNLOAD_TIMEOUT) as r, open(part, "wb") as f:
                got_bytes = 0
                for chunk in iter(lambda: r.read(1 << 16), b""):
                    f.write(chunk)
                    got_bytes += len(chunk)
                    report(len(chunk))
            report(SIZES.get(name, got_bytes) - got_bytes)  # a size that differs: settle it
            got = sha256_of(part)
            if got != sha:
                part.unlink(missing_ok=True)
                raise CameraLibsError(f"{name}: SHA-256 {got}, expected {sha} (download removed)")
            os.replace(part, whl)
        else:
            report(SIZES.get(name, 0))
        with zipfile.ZipFile(whl) as z:
            for info in z.infolist():  # never outside work/ (a wheel is trusted, but still)
                target = (work / info.filename).resolve()
                if not str(target).startswith(str(work.resolve())):
                    raise CameraLibsError(f"{name}: unsafe path {info.filename!r}")
            z.extractall(work)
    if dest.exists():
        shutil.rmtree(dest)
    os.replace(work, dest)
    shutil.rmtree(cache, ignore_errors=True)
    return dest


def ensure(download: bool | None = None) -> None:
    """Make ``av`` and ``aiortc`` importable, fetching them if allowed (``None``: unless the
    app's host does that, ``download_allowed``). Raises ``CameraLibsError`` with what to
    do when that can't work here."""
    if download is None:
        download = download_allowed()
    with _lock:
        if _importable():
            return
        d = libs_dir()
        if d.is_dir():
            _add_path(d)
            if _importable():
                return
        if not supported_here():
            raise CameraLibsError(
                "the camera overlay needs aiortc and av: "
                "pip install -r bridge/requirements-camera.txt")
        if not download:
            raise CameraLibsError("camera libraries not downloaded yet: NavDeck › Layouts › "
                                  "Cameras offers it (or bridge.py camera-libs)")
        log.info("camera libs: fetching %d pinned wheels from PyPI into %s", len(WHEELS), d)
        try:
            fetch(d)
        except (OSError, zipfile.BadZipFile) as e:
            raise CameraLibsError(f"camera libraries download failed: {e}") from None
        _add_path(d)
        if not _importable():
            raise CameraLibsError(f"camera libraries in {d} don't import")
        log.info("camera libs: ready in %s", d)


def cmd_camera_libs(argv: list[str]) -> int:
    """``bridge.py camera-libs``: fetch (if needed) and report."""
    import argparse
    ap = argparse.ArgumentParser(prog="bridge.py camera-libs",
                                 description="Fetch the camera overlay's libraries "
                                             "(aiortc, av) into " + str(libs_dir()))
    ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        ensure(download=True)
    except CameraLibsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    import av
    import aiortc
    print(f"camera libraries ok: aiortc {aiortc.__version__}, av {av.__version__} "
          f"({Path(av.__file__).parent.parent})")
    return 0
