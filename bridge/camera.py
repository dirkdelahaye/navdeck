"""Camera overlay: a short live camera clip in a window on the deck, when a sensor fires (or a
``type = "camera"`` key is tapped).

docs/layouts.md "Cameras" (the ``[camera.<id>]`` keys), docs/protocol.md "Camera overlay"
(the wire), docs/install.md "Camera overlay" (the libraries).

How a clip gets to the deck:

1. Each deck's state poller already follows the layout's entities over HA's websocket; the
   camera's ``trigger`` (and optional ``early``) sensors are part of that. ``CameraControl``
   sees a trigger go to ``on`` and starts a ``Show`` for that deck (unless the camera's
   cooldown or quiet hours say no).
2. ``CameraHub`` (one per bridge process, shared by all decks) holds one ``Source`` per camera
   entity: a WebRTC session with Home Assistant (``camera/webrtc/offer``, the same thing HA's
   own dashboard does, read-only), decoded by aiortc/PyAV into frames. Several decks showing
   the same camera share one session. A source stays open ``LINGER_S`` after its last user,
   and an ``early`` sensor (or ``keep_warm``) opens it before the trigger, so the picture is
   there at once.
3. The ``Show`` sends ``camera_overlay`` on the deck's normal link, then connects to the
   deck's camera port (device 127.0.0.1:7071, reached with its own ``adb forward``) and
   writes a small header and length-prefixed JPEGs, cropped and scaled to that deck's own
   screen (its hello's ``caps.screen``). Until the first live frame it sends HA's still
   snapshot. After ``duration`` seconds of live picture it sends ``camera_close``.

HA is only ever read: states, the camera's snapshot and its WebRTC stream. Nothing here
changes HA's config.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping

log = logging.getLogger("bridge")


def logev(level: int, msg: str, /, **fields: Any) -> None:
    log.log(level, msg, extra={"fields": {k: v for k, v in fields.items() if v is not None}})


DEVICE_PORT = 7071          # the deck's camera stream port (device side; docs/protocol.md)
STREAM_MAGIC = b"TDCAM1 "   # the stream's first line: magic + JSON header + "\n"
VIEWS = ("fill", "fit")
TRIGGER_ON = ("on",)        # a binary_sensor's "on"; also "detected"-style sensors below
CAMERA_KEYS = ("entity", "trigger", "early", "label", "view", "crop", "window", "duration",
               "sound", "cooldown", "quiet_hours", "keep_warm", "warm_s", "fps", "quality",
               "snapshot", "trigger_states", "notes")
# The camera window's chrome on the deck, as fractions of the screen height (the same numbers
# in apps/android CameraOverlay.java, TITLE_FRAC / BORDER_FRAC): a title bar with the badge
# and the X, and a border round the video. The bridge sizes the video to what's left.
TITLE_FRAC = 0.12
BORDER_FRAC = 0.015
WINDOW_DEFAULT = 0.9
KEY_KEYS = ("camera", "entity", "crop", "window", "duration")  # a type = "camera" key
LINGER_S = 10.0             # a source stays open this long after its last user
FIRST_FRAME_WAIT = 12.0     # s without a live frame before a show gives up (at least; with a
                            # snapshot on screen it waits up to its duration: see Show._stream)
KEEPALIVE_S = 2.0           # while connecting, the snapshot again this often (the deck's
                            # stall timer counts any frame; it can't tell a still from live)
STALL_S = 5.0               # s without a new live frame (after the first) = stalled
CONNECT_WAIT = 4.0          # s to reach the deck's camera port
SNAPSHOT_TIMEOUT = 4.0
SOURCE_RETRY_S = 1.0         # the first retry; doubles to SOURCE_RETRY_MAX_S
SOURCE_RETRY_MAX_S = 10.0
RTC_TRACK_TIMEOUT = 15.0
RTC_FRAME_TIMEOUT = 8.0     # a running stream: no frame this long = dead
RTC_FIRST_FRAME_TIMEOUT = 15.0  # a new session: HA/go2rtc may take a while to open the camera,
                                # the more so right after a (PC or HA) restart
MAX_JPEG = 512 * 1024       # the deck refuses bigger frames


class CameraConfigError(ValueError):
    pass


@dataclass(frozen=True)
class CameraSpec:
    id: str
    entity: str
    triggers: tuple[str, ...]
    early: tuple[str, ...] = ()
    label: str = ""
    view: str = "fill"
    crop: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    duration: float = 15.0
    sound: str = ""                     # "" = the deck's notification chime, "none" = silent
    cooldown: float = 60.0
    quiet: tuple[int, int] | None = None  # minutes after midnight [start, end)
    keep_warm: bool = False
    warm_s: float = 30.0
    fps: float = 10.0
    quality: int = 70
    snapshot: bool = True
    window: float = WINDOW_DEFAULT        # the camera window's share of the screen
    trigger_states: tuple[str, ...] = TRIGGER_ON

    def entities(self) -> list[str]:
        return [*self.triggers, *self.early]


_ENTITY_RE = re.compile(r"^[a-z_]+\.[A-Za-z0-9_]+$")
_QUIET_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def _entities(v: Any, where: str, *, required: bool) -> tuple[str, ...]:
    if v is None:
        if required:
            raise CameraConfigError(f"{where}: missing")
        return ()
    vals = [v] if isinstance(v, str) else v
    if not isinstance(vals, list) or not vals and required:
        raise CameraConfigError(f"{where}: an entity id or a list of them")
    out = []
    for e in vals:
        if not isinstance(e, str) or not _ENTITY_RE.match(e):
            raise CameraConfigError(f"{where}: {e!r} is not an entity id")
        out.append(e)
    return tuple(out)


def _number(tbl: Mapping[str, Any], key: str, default: float, lo: float, hi: float,
            where: str) -> float:
    v = tbl.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise CameraConfigError(f"{where}.{key}: a number from {lo:g} to {hi:g}")
    return float(v)


def parse_quiet(v: Any, where: str = "quiet_hours") -> tuple[int, int] | None:
    """``"23:00-07:00"`` -> (1380, 420); ``""`` -> None."""
    if v in (None, ""):
        return None
    m = _QUIET_RE.match(v) if isinstance(v, str) else None
    if not m:
        raise CameraConfigError(f"{where}: like \"23:00-07:00\" (or \"\" for none)")
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        raise CameraConfigError(f"{where}: hours 0-23, minutes 0-59")
    return h1 * 60 + m1, h2 * 60 + m2


def in_quiet(quiet: tuple[int, int] | None, now: datetime) -> bool:
    if quiet is None:
        return False
    start, end = quiet
    t = now.hour * 60 + now.minute
    if start == end:
        return False
    return start <= t < end if start < end else (t >= start or t < end)


def parse_camera(cid: str, tbl: Any) -> CameraSpec:
    where = f"camera.{cid}"
    if not re.match(r"^[A-Za-z0-9_-]+$", cid):
        raise CameraConfigError(f"{where}: ids use letters, digits, '_' or '-'")
    if not isinstance(tbl, Mapping):
        raise CameraConfigError(f"{where} must be a table")
    for k in tbl:
        if k not in CAMERA_KEYS:
            raise CameraConfigError(f"{where}.{k}: unknown key (have: {', '.join(CAMERA_KEYS)})")
    entity = tbl.get("entity")
    if not isinstance(entity, str) or not entity.startswith("camera.") \
            or not _ENTITY_RE.match(entity):
        raise CameraConfigError(f"{where}.entity: a camera entity id (camera.…)")
    triggers = _entities(tbl.get("trigger"), f"{where}.trigger", required=True)
    early = _entities(tbl.get("early"), f"{where}.early", required=False)
    label = tbl.get("label", cid)
    if not isinstance(label, str):
        raise CameraConfigError(f"{where}.label: text")
    view = tbl.get("view", "fill")
    if view not in VIEWS:
        raise CameraConfigError(f"{where}.view: one of {', '.join(VIEWS)}")
    crop = tbl.get("crop", [0, 0, 1, 1])
    if (not isinstance(crop, list) or len(crop) != 4
            or any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in crop)):
        raise CameraConfigError(f"{where}.crop: [left, top, right, bottom], fractions 0..1")
    l, t, r, b = (float(c) for c in crop)
    if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
        raise CameraConfigError(f"{where}.crop: 0 <= left < right <= 1, 0 <= top < bottom <= 1")
    sound = tbl.get("sound", "")
    if not isinstance(sound, str):
        raise CameraConfigError(f"{where}.sound: a deck sound id, \"\" or \"none\"")
    states = tbl.get("trigger_states", list(TRIGGER_ON))
    if (not isinstance(states, list) or not states
            or not all(isinstance(s, str) and s for s in states)):
        raise CameraConfigError(f"{where}.trigger_states: a list of states, like [\"on\"]")
    for k in ("keep_warm", "snapshot"):
        if k in tbl and not isinstance(tbl[k], bool):
            raise CameraConfigError(f"{where}.{k}: true or false")
    return CameraSpec(
        id=cid, entity=entity, triggers=triggers, early=early, label=label, view=view,
        crop=(l, t, r, b),
        duration=_number(tbl, "duration", 15, 3, 300, where),
        sound=sound,
        cooldown=_number(tbl, "cooldown", 60, 0, 86400, where),
        quiet=parse_quiet(tbl.get("quiet_hours", ""), f"{where}.quiet_hours"),
        keep_warm=bool(tbl.get("keep_warm", False)),
        warm_s=_number(tbl, "warm_s", 30, 0, 3600, where),
        fps=_number(tbl, "fps", 10, 1, 30, where),
        quality=int(_number(tbl, "quality", 70, 20, 95, where)),
        snapshot=bool(tbl.get("snapshot", True)),
        window=_number(tbl, "window", WINDOW_DEFAULT, 0.5, 1.0, where),
        trigger_states=tuple(states),
    )


def parse_cameras(raw: Any) -> dict[str, CameraSpec]:
    if raw in (None, {}):
        return {}
    if not isinstance(raw, Mapping):
        raise CameraConfigError("[camera] must be a table of tables ([camera.<id>])")
    return {cid: parse_camera(cid, tbl) for cid, tbl in raw.items()}


# --------------------------------------------------------------------------
# Picture: crop, scale, encode
# --------------------------------------------------------------------------

def geometry(sw: int, sh: int, ow: int, oh: int, view: str,
             crop: tuple[float, float, float, float]
             ) -> tuple[tuple[float, float, float, float], tuple[int, int, int, int]]:
    """Which part of a ``sw``x``sh`` source to draw where on an ``ow``x``oh`` screen.

    ``crop`` (fractions) picks the region of interest. ``fill``: the largest rectangle of
    the screen's aspect inside it, centred, fills the whole screen (nothing letterboxed, the
    region's excess edges cut). ``fit``: the whole region, letterboxed in black.
    Returns (source box l,t,r,b in px, destination x,y,w,h in px).
    """
    l, t, r, b = crop[0] * sw, crop[1] * sh, crop[2] * sw, crop[3] * sh
    rw, rh = r - l, b - t
    screen = ow / oh
    if view == "fit":
        scale = min(ow / rw, oh / rh)
        dw, dh = max(1, round(rw * scale)), max(1, round(rh * scale))
        return (l, t, r, b), ((ow - dw) // 2, (oh - dh) // 2, dw, dh)
    if rw / rh > screen:  # region wider than the screen: cut its sides
        w = rh * screen
        cx = (l + r) / 2
        return (cx - w / 2, t, cx + w / 2, b), (0, 0, ow, oh)
    h = rw / screen        # taller: cut top and bottom
    cy = (t + b) / 2
    return (l, cy - h / 2, r, cy + h / 2), (0, 0, ow, oh)


def chrome(sh: int) -> tuple[int, int]:
    """(title bar height, border) in px on a screen ``sh`` px high (CameraOverlay.chrome)."""
    return max(18, int(TITLE_FRAC * sh + 0.5)), max(2, int(BORDER_FRAC * sh + 0.5))  # Math.round


def window_video_size(sw: int, sh: int, window: float, aspect: float) -> tuple[int, int]:
    """The video's size inside the camera window on a ``sw``x``sh`` deck: the window takes
    ``window`` of the screen, minus the title bar and the border, and the video keeps
    ``aspect`` (w/h of the cropped camera picture). Even numbers (JPEG 4:2:0)."""
    title, border = chrome(sh)
    iw = sw * window - 2 * border
    ih = sh * window - title - border
    if iw / ih > aspect:
        w, h = ih * aspect, ih
    else:
        w, h = iw, iw / aspect
    return max(16, int(w) // 2 * 2), max(16, int(h) // 2 * 2)


def window_layout(sw: int, sh: int, vw: int, vh: int) -> list[int]:
    """Where the deck draws the window (CameraOverlay.layout, the same integer maths):
    [window l,t,r,b, video l,t,r,b, X l,t,r,b]. The Windows app's demo deck uses it too."""
    title, b = chrome(sh)
    max_w, max_h = sw - 2 * b, sh - title - b
    if vw <= 0 or vh <= 0:
        vw, vh = max_w, max_h
    if vw > max_w or vh > max_h:
        s = min(max_w / vw, max_h / vh)
        vw, vh = max(1, int(vw * s)), max(1, int(vh * s))
    ww, wh = vw + 2 * b, vh + title + b
    l, t = (sw - ww) // 2, (sh - wh) // 2
    xs = title - b
    return [l, t, l + ww, t + wh, l + b, t + title, l + b + vw, t + title + vh,
            l + ww - b - xs, t + b, l + ww - b, t + b + xs]


def crop_aspect(spec: CameraSpec, size: tuple[int, int] | None) -> float:
    """w/h of the cropped picture; ``size`` = the camera's (unknown: assume 16:9)."""
    sw, sh = size if size and size[0] > 0 and size[1] > 0 else (16, 9)
    l, t, r, b = spec.crop
    return (r - l) * sw / ((b - t) * sh)


def key_spec(bid: str, opts: Mapping[str, Any], cams: Mapping[str, CameraSpec]) -> CameraSpec:
    """The spec a ``type = "camera"`` key opens: its ``[camera.<id>]`` (``camera``) or its
    own ``entity``; never a sound, never a trigger. ``duration``/``crop``/``window`` on the
    key win."""
    from dataclasses import replace
    cid = opts.get("camera")
    if cid:
        base = cams.get(cid)
        if base is None:
            raise CameraConfigError(f"buttons.{bid}.camera: no [camera.{cid}] in the layout")
    else:
        base = CameraSpec(id=bid, entity=str(opts.get("entity")), triggers=(), label=bid)
    kw: dict[str, Any] = {"sound": "none"}
    if "duration" in opts:
        kw["duration"] = float(opts["duration"])
    if "crop" in opts:
        kw["crop"] = tuple(float(c) for c in opts["crop"])
    if "window" in opts:
        kw["window"] = float(opts["window"])
    return replace(base, **kw)


def check_key(opts: Mapping[str, Any], where: str) -> None:
    """A camera key's own keys (layouts and bridge config validation)."""
    has_cam, has_ent = bool(opts.get("camera")), bool(opts.get("entity"))
    if has_cam == has_ent:
        raise CameraConfigError(f"{where}: set camera = \"<id of a [camera.*]>\" or "
                                "entity = \"camera.…\" (one of them)")
    if has_cam and not (isinstance(opts["camera"], str)
                        and re.match(r"^[A-Za-z0-9_-]+$", opts["camera"])):
        raise CameraConfigError(f"{where}.camera: a camera id")
    tbl = {"entity": opts.get("entity") or "camera.x", "trigger": "binary_sensor.x"}
    tbl.update({k: opts[k] for k in ("crop", "window", "duration") if k in opts})
    parse_camera("key", tbl)  # same checks as a [camera.*] table


def render_jpeg(img: Any, ow: int, oh: int, spec: CameraSpec) -> bytes:
    """A PIL image -> the deck's JPEG (``ow``x``oh``, baseline, 4:2:0)."""
    from PIL import Image
    box, (dx, dy, dw, dh) = geometry(img.width, img.height, ow, oh, spec.view, spec.crop)
    if img.mode != "RGB":
        img = img.convert("RGB")
    part = img.resize((dw, dh), Image.Resampling.BILINEAR, box=box,
                      reducing_gap=2.0 if dw * 2 < box[2] - box[0] else None)
    if (dw, dh) != (ow, oh):
        canvas = Image.new("RGB", (ow, oh))
        canvas.paste(part, (dx, dy))
        part = canvas
    buf = io.BytesIO()
    part.save(buf, "JPEG", quality=spec.quality, optimize=False, progressive=False)
    return buf.getvalue()


def frame_line(jpeg: bytes) -> bytes:
    return struct.pack(">I", len(jpeg)) + jpeg


def stream_header(cid: str, w: int, h: int) -> bytes:
    return STREAM_MAGIC + json.dumps({"id": cid, "w": w, "h": h},
                                     separators=(",", ":")).encode() + b"\n"


END_OF_STREAM = struct.pack(">I", 0)


# --------------------------------------------------------------------------
# Sources: one per camera entity, shared by every deck
# --------------------------------------------------------------------------

class Source:
    """A camera's latest live frame. Subclasses fill it (``put``) from ``start`` until
    ``stop``; readers wait for a newer one with ``wait_newer``."""

    def __init__(self, entity: str, hub: "CameraHub | None" = None) -> None:
        self.entity = entity
        self.hub = hub
        self.cond = threading.Condition()
        self.seq = 0
        self.frame_at = 0.0          # monotonic time of the last frame
        self.started_at = 0.0
        self.first_at: float | None = None  # first frame of this run (monotonic)
        self.size: tuple[int, int] | None = None
        self.error = ""
        self.stopping = False
        self._frame: Any = None
        self._img: Any = None
        self._img_seq = -1
        self._img_lock = threading.Lock()

    def start(self) -> None:
        self.started_at = time.monotonic()

    def stop(self) -> None:
        self.stopping = True
        with self.cond:
            self.cond.notify_all()

    def live(self, now: float | None = None) -> bool:
        """A frame arrived within STALL_S."""
        now = time.monotonic() if now is None else now
        return self.seq > 0 and now - self.frame_at < STALL_S

    def put(self, frame: Any) -> None:
        now = time.monotonic()
        with self.cond:
            self._frame = frame
            self.seq += 1
            self.frame_at = now
            if self.first_at is None:
                self.first_at = now
                w, h = getattr(frame, "width", 0), getattr(frame, "height", 0)
                self.size = (w, h)
                if self.hub is not None and w and h:
                    self.hub.sizes[self.entity] = (w, h)
                logev(logging.INFO, "camera stream live", entity=self.entity, size=f"{w}x{h}",
                      ms=round((now - self.started_at) * 1000))
            self.cond.notify_all()

    def wait_newer(self, seq: int, timeout: float) -> int:
        with self.cond:
            if self.seq <= seq and not self.stopping:
                self.cond.wait(timeout)
            return self.seq

    def image(self) -> tuple[int, Any]:
        """(seq, the latest frame as a PIL image), converted once however many decks ask."""
        with self.cond:
            seq, frame = self.seq, self._frame
        with self._img_lock:
            if self._img_seq != seq:
                self._img = frame.to_image() if hasattr(frame, "to_image") else frame
                self._img_seq = seq
            return seq, self._img


class WebRTCSource(Source):
    """HA ``camera/webrtc/offer`` -> aiortc -> frames, on the hub's asyncio loop."""

    def start(self) -> None:
        super().start()
        loop = self.hub.loop()
        self._task_fut = asyncio.run_coroutine_threadsafe(self._run(), loop)

    def stop(self) -> None:
        super().stop()
        fut = getattr(self, "_task_fut", None)
        if fut is not None:
            fut.cancel()

    async def _run(self) -> None:
        retry = SOURCE_RETRY_S
        while not self.stopping:
            t0 = time.monotonic()
            try:
                await self._session()
            except asyncio.CancelledError:
                return
            except Exception as e:  # HA down, no WebRTC for this camera, a stall, ...
                self.error = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
                logev(logging.WARNING, "camera stream failed", entity=self.entity,
                      error=self.error[:200], after_ms=round((time.monotonic() - t0) * 1000))
            if self.stopping:
                return
            if self.first_at is not None:
                retry = SOURCE_RETRY_S  # it had been live: start over quickly
            self.first_at = None
            await asyncio.sleep(retry)
            retry = min(SOURCE_RETRY_MAX_S, retry * 2)

    async def _session(self) -> None:
        from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
        from aiortc.sdp import candidate_from_sdp
        loop = asyncio.get_running_loop()
        url, token, verify = self.hub.ha()
        if not url or not token:
            raise RuntimeError("no Home Assistant url/token")
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        ws = None
        sig: asyncio.Task | None = None
        try:
            pc.addTransceiver("video", direction="recvonly")
            track_fut: asyncio.Future = loop.create_future()

            @pc.on("track")
            def _on_track(track: Any) -> None:
                if track.kind == "video" and not track_fut.done():
                    track_fut.set_result(track)

            await pc.setLocalDescription(await pc.createOffer())
            ws = await loop.run_in_executor(None, _ha_websocket, url, token, verify)
            ws.send_json({"id": 1, "type": "camera/webrtc/offer", "entity_id": self.entity,
                          "offer": pc.localDescription.sdp})
            inbox: asyncio.Queue = asyncio.Queue()

            def reader() -> None:
                try:
                    while True:
                        m = ws.recv_json()
                        loop.call_soon_threadsafe(inbox.put_nowait, m)
                except Exception as e:  # closed (by us or HA)
                    loop.call_soon_threadsafe(inbox.put_nowait, e)

            threading.Thread(target=reader, name=f"camera-ws-{self.entity}", daemon=True).start()

            async def signalling() -> None:
                while True:
                    m = await inbox.get()
                    if isinstance(m, Exception):
                        raise ConnectionError(f"HA websocket closed: {m}")
                    if not isinstance(m, dict) or m.get("id") != 1:
                        continue
                    if m.get("type") == "result" and not m.get("success"):
                        err = m.get("error") or {}
                        raise RuntimeError(f"HA refused the offer: {err.get('code')} "
                                           f"{err.get('message')}")
                    ev = m.get("event") or {}
                    kind = ev.get("type")
                    if kind == "answer":
                        await pc.setRemoteDescription(
                            RTCSessionDescription(ev["answer"], "answer"))
                    elif kind == "candidate":
                        c = ev.get("candidate") or {}
                        s = c.get("candidate", "")
                        if s and pc.remoteDescription is not None:
                            cand = candidate_from_sdp(s.split(":", 1)[1]
                                                      if s.startswith("candidate:") else s)
                            cand.sdpMid = c.get("sdpMid")
                            cand.sdpMLineIndex = c.get("sdpMLineIndex", 0)
                            await pc.addIceCandidate(cand)
                    elif kind == "error":
                        raise RuntimeError(f"HA WebRTC error: {ev.get('code')} "
                                           f"{ev.get('message')}")

            sig = asyncio.create_task(signalling())
            done, _ = await asyncio.wait({sig, track_fut}, timeout=RTC_TRACK_TIMEOUT,
                                         return_when=asyncio.FIRST_COMPLETED)
            if sig in done:
                sig.result()  # raises what went wrong
            if track_fut not in done:
                raise TimeoutError("no video track from HA")
            track = track_fut.result()
            while not self.stopping:
                recv = asyncio.ensure_future(track.recv())
                # closing the peer connection fails a pending recv: read that, don't log it
                recv.add_done_callback(lambda f: f.cancelled() or f.exception())
                wait = RTC_FRAME_TIMEOUT if self.first_at is not None \
                    else RTC_FIRST_FRAME_TIMEOUT
                done, _ = await asyncio.wait({recv, sig}, timeout=wait,
                                             return_when=asyncio.FIRST_COMPLETED)
                if sig in done:
                    recv.cancel()
                    sig.result()
                    raise ConnectionError("signalling ended")
                if recv not in done:
                    recv.cancel()
                    raise TimeoutError(f"no frame for {wait:g} s")
                self.put(recv.result())
        finally:
            if sig is not None:
                sig.cancel()
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
            await pc.close()


async def _dry_offer() -> None:
    from aiortc import RTCConfiguration, RTCPeerConnection
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    try:
        pc.addTransceiver("video", direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
    finally:
        await pc.close()


def _ha_websocket(url: str, token: str, verify: bool) -> Any:
    from wsclient import WebSocket, ha_authenticate, ws_url
    ws = WebSocket.connect(ws_url(url), timeout=10.0, verify_tls=verify)
    ws.sock.settimeout(None)  # the reader thread blocks until HA says something or we close
    ha_authenticate(ws, token)
    return ws


def ha_snapshot(url: str, token: str, verify: bool, entity: str,
                timeout: float = SNAPSHOT_TIMEOUT) -> Any:
    """HA's still picture of the camera (``/api/camera_proxy/<entity>``) as a PIL image."""
    from PIL import Image
    req = urllib.request.Request(
        f"{url.rstrip('/')}/api/camera_proxy/{urllib.parse.quote(entity)}",
        headers={"Authorization": f"Bearer {token}"})
    ctx = None
    if url.startswith("https"):
        ctx = ssl.create_default_context()
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        data = r.read(8 * 1024 * 1024)
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


class CameraHub:
    """Every camera source of this bridge, opened on demand and shared between decks.

    A source runs while anyone holds it: a show (until it ends, then ``LINGER_S`` more), an
    ``early`` sensor (``warm_s``), ``keep_warm``. ``ha()`` returns (url, token, verify_tls).
    """

    TICK = 0.5

    def __init__(self, ha: Callable[[], tuple[str, str, bool]], *,
                 make_source: Callable[[str, "CameraHub"], Source] | None = None,
                 snapshot: Callable[[str], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ha = ha
        self.make_source = make_source or self._default_source
        self._snapshot = snapshot
        self.clock = clock
        self.sources: dict[str, Source] = {}
        self.sizes: dict[str, tuple[int, int]] = {}  # each camera's picture size, once seen
        self._probing: set[str] = set()
        self._holds: dict[str, dict[str, float | None]] = {}
        self._lock = threading.Lock()
        self._loop_lock = threading.Lock()  # not _lock: hold() starts sources under _lock
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None
        self._reaper: threading.Thread | None = None
        self._stop = threading.Event()
        self.libs_error: str | None = None

    @staticmethod
    def _default_source(entity: str, hub: "CameraHub") -> Source:
        import camdeps
        camdeps.ensure()  # raises CameraLibsError with what to do
        return WebRTCSource(entity, hub)

    def loop(self) -> asyncio.AbstractEventLoop:
        """The shared asyncio loop for WebRTC, started on first use."""
        with self._loop_lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._loop_thread = threading.Thread(target=self._loop.run_forever,
                                                     name="camera-rtc", daemon=True)
                self._loop_thread.start()
            return self._loop

    def hold(self, entity: str, owner: str, seconds: float | None = None) -> Source:
        """Keep ``entity``'s source open for ``owner``: until ``release`` (``seconds`` None)
        or for ``seconds`` from now. Starts it if needed. May raise camdeps.CameraLibsError."""
        with self._lock:
            src = self.sources.get(entity)
            if src is None or src.stopping:
                src = self.make_source(entity, self)
                self.sources[entity] = src
                src.start()
            holds = self._holds.setdefault(entity, {})
            until = None if seconds is None else self.clock() + seconds
            prev = holds.get(owner, 0.0)
            if prev is None and until is not None:
                pass  # an open-ended hold isn't shortened by a timed one
            elif until is None or prev is None or until > prev:
                holds[owner] = until
            self._ensure_reaper()
            return src

    def release(self, entity: str, owner: str, linger: float = LINGER_S) -> None:
        """``owner`` is done; the source may close ``linger`` s later (if nobody else holds it)."""
        with self._lock:
            holds = self._holds.get(entity)
            if holds is None or owner not in holds:
                return
            holds[owner] = self.clock() + max(0.0, linger)

    def drop(self, prefix: str) -> None:
        """Forget every hold whose owner starts with ``prefix`` (the reaper stops the rest)."""
        with self._lock:
            for holds in self._holds.values():
                for owner in [o for o in holds if o.startswith(prefix)]:
                    del holds[owner]

    def holders(self, entity: str) -> list[str]:
        with self._lock:
            return sorted(self._holds.get(entity, {}))

    def reap(self) -> list[str]:
        """Stop sources nobody holds any more. Returns the entities stopped."""
        now = self.clock()
        stopped = []
        with self._lock:
            for entity, holds in list(self._holds.items()):
                for owner, until in list(holds.items()):
                    if until is not None and until <= now:
                        del holds[owner]
                if holds:
                    continue
                del self._holds[entity]
                src = self.sources.pop(entity, None)
                if src is not None:
                    src.stop()
                    stopped.append(entity)
        for e in stopped:
            logev(logging.INFO, "camera stream closed", entity=e)
        return stopped

    def _ensure_reaper(self) -> None:
        if self._reaper is None or not self._reaper.is_alive():
            self._reaper = threading.Thread(target=self._reap_loop, name="camera-reaper",
                                            daemon=True)
            self._reaper.start()

    def _reap_loop(self) -> None:
        while not self._stop.wait(self.TICK):
            try:
                self.reap()
            except Exception:
                log.exception("camera reaper error")

    def preload(self) -> None:
        """Fetch/import the WebRTC libraries in the background (the first import takes ~1 s,
        which would otherwise come on top of the first trigger's wait)."""
        if self.make_source != self._default_source:
            return

        def run() -> None:
            try:
                import camdeps
                camdeps.ensure()
                import aiortc  # noqa: F401
                import av  # noqa: F401
                # one throwaway offer (no HA): loads the DTLS/SRTP/ICE code paths and makes a
                # certificate, so the first real trigger doesn't pay for that
                t0 = time.monotonic()
                asyncio.run_coroutine_threadsafe(_dry_offer(), self.loop()).result(30)
                logev(logging.INFO, "camera libs ready", warmup_ms=round(
                    (time.monotonic() - t0) * 1000))
                self.libs_error = None
            except Exception as e:
                self.libs_error = str(e)
                logev(logging.ERROR, "camera overlay unavailable", error=str(e))
        threading.Thread(target=run, name="camera-libs", daemon=True).start()

    def snapshot(self, entity: str) -> Any:
        if self._snapshot is not None:
            img = self._snapshot(entity)
        else:
            url, token, verify = self.ha()
            img = ha_snapshot(url, token, verify, entity)
        w, h = getattr(img, "size", (0, 0))
        if w and h and entity not in self.sizes:
            self.sizes[entity] = (w, h)
        return img

    def known_size(self, entity: str) -> tuple[int, int] | None:
        src = self.sources.get(entity)
        if src is not None and src.size and src.size[0]:
            return src.size
        return self.sizes.get(entity)

    def probe_size(self, entity: str) -> None:
        """Fetch one snapshot in the background to learn ``entity``'s picture size."""
        with self._lock:
            if entity in self.sizes or entity in self._probing:
                return
            self._probing.add(entity)

        def run() -> None:
            try:
                self.snapshot(entity)
                logev(logging.DEBUG, "camera size", entity=entity, size=self.sizes.get(entity))
            except Exception as e:
                logev(logging.DEBUG, "camera size probe failed", entity=entity, error=str(e))
            finally:
                with self._lock:
                    self._probing.discard(entity)
        threading.Thread(target=run, name="camera-size", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            for src in self.sources.values():
                src.stop()
            self.sources.clear()
            self._holds.clear()


# --------------------------------------------------------------------------
# One deck: triggers -> shows
# --------------------------------------------------------------------------

@dataclass
class DeckInfo:
    linked: bool
    camera: bool          # the deck's hello says caps.camera
    screen: tuple[int, int] | None


class Show:
    """One overlay on one deck: ``camera_overlay``, the stream, ``camera_close``."""

    def __init__(self, ctl: "CameraControl", spec: CameraSpec, reason: str,
                 screen: tuple[int, int], t0: float) -> None:
        self.ctl = ctl
        self.spec = spec
        self.reason = reason
        self.screen = screen
        self.w, self.h = window_video_size(screen[0], screen[1], spec.window,
                                           crop_aspect(spec, ctl.hub.known_size(spec.entity)))
        self.t0 = t0                      # the trigger (monotonic)
        self.owner = f"show:{ctl.name}:{spec.id}"
        self.end_at: float | None = None  # set once the first live frame is out
        self.extend_to = 0.0              # a retrigger: show at least until then
        self.deck_closed = ""             # the deck closed it (its reason)
        self.deck_first_ms: int | None = None
        self.stop_event = threading.Event()
        self.frames = 0
        self.first_ms: int | None = None       # trigger -> first picture written (any)
        self.first_live_ms: int | None = None  # trigger -> first live frame written
        self.snapshot_sent = False
        self.overlay_sent = False
        self.warm = False
        self.result = ""
        self.thread = threading.Thread(target=self.run, name=f"camera-{ctl.name}-{spec.id}",
                                       daemon=True)

    def overlay_message(self) -> dict[str, Any]:
        spec = self.spec
        return {"type": "camera_overlay", "id": spec.id, "label": spec.label,
                "duration": spec.duration, "sound": spec.sound, "port": DEVICE_PORT,
                "w": self.w, "h": self.h, "window": spec.window}

    def extend(self, now: float) -> None:
        """A new trigger while it shows: ``duration`` more from now, on the deck too (the same
        ``camera_overlay`` again extends it there, without a second chime)."""
        self.extend_to = max(self.extend_to, now + self.spec.duration)
        if self.end_at is not None:
            self.end_at = max(self.end_at, self.extend_to)
        if self.overlay_sent and not self.deck_closed:
            self.ctl.send(self.overlay_message())

    def on_deck(self, msg: Mapping[str, Any]) -> None:
        state = msg.get("state")
        if state == "shown" and isinstance(msg.get("first_frame_ms"), (int, float)):
            self.deck_first_ms = int(msg["first_frame_ms"])
        elif state in ("closed", "error"):
            self.deck_closed = str(msg.get("reason") or state)
            self.stop_event.set()

    def _ms(self) -> int:
        return round((time.monotonic() - self.t0) * 1000)

    def run(self) -> None:
        spec, ctl = self.spec, self.ctl
        sock: socket.socket | None = None
        src: Source | None = None
        try:
            try:
                src = ctl.hub.hold(spec.entity, self.owner)
            except Exception as e:  # camdeps.CameraLibsError: libraries missing
                self.result = f"no stream: {e}"
                logev(logging.ERROR, "camera can't stream", camera=spec.id, deck=ctl.name,
                      error=str(e))
                return
            self.warm = src.live()
            if not ctl.send(self.overlay_message()):
                self.result = "no device link"
                logev(logging.WARNING, "camera overlay dropped, no device link",
                      camera=spec.id, deck=ctl.name)
                return
            self.overlay_sent = True
            t_sent = time.monotonic()
            sock = self._connect()
            if sock is None:
                self.result = "deck's camera port unreachable"
                return
            sock.sendall(stream_header(spec.id, self.w, self.h))
            self._stream(sock, src, t_sent)
        except OSError as e:
            if not self.result:
                self.result = f"stream closed: {e}"
        except Exception as e:
            self.result = f"error: {e}"
            log.exception("camera show error")
        finally:
            if sock is not None:
                try:
                    sock.sendall(END_OF_STREAM)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
            if self.overlay_sent and not self.deck_closed:
                ctl.send({"type": "camera_close", "id": spec.id})
            if src is not None:
                ctl.hub.release(spec.entity, self.owner, LINGER_S)
            ctl.show_ended(self)

    def _connect(self) -> socket.socket | None:
        deadline = time.monotonic() + CONNECT_WAIT
        err = ""
        while time.monotonic() < deadline and not self.stop_event.is_set():
            try:
                s = self.ctl.open_stream()
                s.settimeout(5.0)
                return s
            except OSError as e:
                err = str(e)
                self.stop_event.wait(0.3)
        logev(logging.WARNING, "camera: deck's camera port unreachable", camera=self.spec.id,
              deck=self.ctl.name, error=err or None)
        return None

    def _send(self, sock: socket.socket, jpeg: bytes) -> None:
        if len(jpeg) > MAX_JPEG:
            return
        sock.sendall(frame_line(jpeg))
        self.frames += 1
        if self.first_ms is None:
            self.first_ms = self._ms()

    def _stream(self, sock: socket.socket, src: Source, t_sent: float) -> None:
        spec = self.spec
        min_gap = 0.75 / spec.fps  # drop only when the camera is clearly faster than fps
        seq, last_sent = 0, 0.0
        snap: dict[str, Any] = {}
        if spec.snapshot and not self.warm:
            def fetch() -> None:
                try:
                    snap["img"] = self.ctl.hub.snapshot(spec.entity)
                except Exception as e:
                    snap["err"] = str(e)
            threading.Thread(target=fetch, name="camera-snapshot", daemon=True).start()
        live_frames = 0
        snap_jpeg: bytes | None = None
        snap_at = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if self.end_at is not None and now >= self.end_at:
                self.result = "done"
                return
            # Still connecting: with the snapshot on screen, wait as long as the clip would
            # have lasted (the stream may need a retry after a cold start); without, 12 s.
            wait = max(FIRST_FRAME_WAIT, spec.duration) if snap_jpeg else FIRST_FRAME_WAIT
            if self.first_live_ms is None and now - t_sent > wait:
                self.result = f"no live picture ({src.error or 'timeout'})"
                return
            if snap_jpeg is not None and self.first_live_ms is None \
                    and now - snap_at >= KEEPALIVE_S:
                snap_at = now
                sock.sendall(frame_line(snap_jpeg))  # keeps the deck's stall timer quiet
            if self.first_live_ms is not None and not src.live(now):
                self.result = "stream stalled"
                return
            new = src.wait_newer(seq, 0.2)
            if new > seq:
                seq = new
                now = time.monotonic()
                if now - last_sent < min_gap:
                    continue
                last_sent = now
                _, img = src.image()
                self._send(sock, render_jpeg(img, self.w, self.h, spec))
                live_frames += 1
                if self.first_live_ms is None:
                    self.first_live_ms = self._ms()
                    self.end_at = max(now + spec.duration, self.extend_to)
                    if snap_jpeg is not None and not self.deck_closed:
                        # the deck counted its time from the still: restart it from now
                        # (the same camera_overlay again extends it, no chime)
                        self.ctl.send(self.overlay_message())
                    logev(logging.INFO, "camera live on deck", camera=spec.id, deck=self.ctl.name,
                          trigger_to_first_frame_ms=self.first_live_ms, warm=self.warm,
                          snapshot_first=self.snapshot_sent)
            elif "img" in snap and not self.snapshot_sent and self.first_live_ms is None:
                self.snapshot_sent = True
                snap_jpeg = render_jpeg(snap["img"], self.w, self.h, spec)
                snap_at = time.monotonic()
                self._send(sock, snap_jpeg)
                logev(logging.INFO, "camera snapshot on deck", camera=spec.id,
                      deck=self.ctl.name, trigger_to_snapshot_ms=self.first_ms)
            elif "err" in snap and not self.snapshot_sent:
                self.snapshot_sent = True  # don't retry; the live picture follows
                logev(logging.DEBUG, "camera snapshot failed", camera=spec.id, error=snap["err"])
        if not self.result:
            self.result = f"closed on the deck ({self.deck_closed})" if self.deck_closed \
                else "stopped"


class CameraControl:
    """One deck's cameras: watches the trigger sensors, starts and ends shows.

    ``get_cfg()`` -> the deck's Config (its ``cameras``); ``send(msg)`` -> bool (the deck's
    link); ``deck()`` -> DeckInfo; ``open_stream()`` -> a connected socket to the deck's
    camera port.
    """

    def __init__(self, name: str, get_cameras: Callable[[], Mapping[str, CameraSpec]],
                 send: Callable[[Mapping[str, Any]], bool], deck: Callable[[], DeckInfo],
                 hub: CameraHub, open_stream: Callable[[], socket.socket], *,
                 clock: Callable[[], float] = time.monotonic,
                 wallclock: Callable[[], datetime] = datetime.now) -> None:
        self.name = name
        self.get_cameras = get_cameras
        self.send = send
        self.deck = deck
        self.hub = hub
        self.open_stream = open_stream
        self.clock = clock
        self.wallclock = wallclock
        self._lock = threading.Lock()
        self._last: dict[str, str | None] = {}   # entity -> last state seen (baseline)
        self._seen: set[str] = set()
        self._shown_at: dict[str, float] = {}    # camera id -> monotonic of its last show
        self.shows: dict[str, Show] = {}
        self.history: list[dict[str, Any]] = []  # last few results (status.json)
        self._warm_owner = f"warm:{name}"
        self._probed = False

    # -- entities and edges ----------------------------------------------------
    def entities(self) -> list[str]:
        out: list[str] = []
        for spec in self.get_cameras().values():
            for e in spec.entities():
                if e not in out:
                    out.append(e)
        return out

    def on_states(self, states: Mapping[str, Mapping[str, Any] | None]) -> None:
        """A state update from the deck's poller. A trigger fires on a change *to* one of
        its ``trigger_states`` (never on the first value seen: no pop-up on (re)connect)."""
        cams = self.get_cameras()
        self._keep_warm(cams)
        if not self._probed and states:
            self._probed = True
            self.probe_sizes([c.entity for c in cams.values()])
        fired: list[tuple[CameraSpec, str]] = []
        early: list[CameraSpec] = []
        early_off: list[CameraSpec] = []
        with self._lock:
            for spec in cams.values():
                for e in spec.entities():
                    if e not in states:
                        continue
                    st = states.get(e)
                    val = st.get("state") if isinstance(st, Mapping) else None
                    if val in ("unavailable", "unknown"):
                        val = None
                    prev = self._last.get(e)
                    first = e not in self._seen
                    self._seen.add(e)
                    self._last[e] = val
                    on = val in spec.trigger_states
                    was_on = prev in spec.trigger_states
                    if first or not on or was_on:
                        if e in spec.early and was_on and not on:
                            early_off.append(spec)
                        continue
                    if e in spec.triggers:
                        fired.append((spec, e))
                    elif e in spec.early:
                        early.append(spec)
        for spec in early:
            self._warm(spec, None)
        for spec in early_off:
            self._warm(spec, spec.warm_s)
        for spec, e in fired:
            self.trigger(spec.id, reason=e)

    def _warm(self, spec: CameraSpec, seconds: float | None) -> None:
        owner = f"early:{self.name}:{spec.id}"
        try:
            if seconds is None:
                self.hub.hold(spec.entity, owner, None)
                logev(logging.INFO, "camera warming up", camera=spec.id, deck=self.name,
                      reason="early sensor")
            else:
                self.hub.release(spec.entity, owner, seconds)
        except Exception as e:
            logev(logging.WARNING, "camera can't warm up", camera=spec.id, error=str(e))

    def _keep_warm(self, cams: Mapping[str, CameraSpec]) -> None:
        for spec in cams.values():
            if spec.keep_warm and f"{self._warm_owner}:{spec.id}" not in \
                    self.hub.holders(spec.entity):
                try:
                    self.hub.hold(spec.entity, f"{self._warm_owner}:{spec.id}", None)
                except Exception as e:
                    logev(logging.WARNING, "camera can't keep warm", camera=spec.id,
                          error=str(e))

    # -- shows -------------------------------------------------------------------
    def trigger(self, cid: str, reason: str = "manual", manual: bool = False,
                spec: CameraSpec | None = None) -> str:
        """Show camera ``cid`` on this deck now. Returns what happened (for logs/tests)."""
        spec = spec or self.get_cameras().get(cid)
        if spec is None:
            logev(logging.WARNING, "camera trigger for an unknown camera", camera=cid,
                  deck=self.name)
            return "unknown camera"
        now = self.clock()
        with self._lock:
            cur = self.shows.get(cid)
            if cur is not None:
                cur.extend(now)
                logev(logging.INFO, "camera trigger: showing already, extended", camera=cid,
                      deck=self.name, reason=reason)
                return "extended"
            if not manual:
                if in_quiet(spec.quiet, self.wallclock()):
                    logev(logging.INFO, "camera trigger in quiet hours, not shown", camera=cid,
                          deck=self.name, reason=reason)
                    return "quiet hours"
                last = self._shown_at.get(cid)
                if last is not None and now - last < spec.cooldown:
                    logev(logging.INFO, "camera trigger in cooldown, not shown", camera=cid,
                          deck=self.name, reason=reason,
                          left_s=round(spec.cooldown - (now - last), 1))
                    return "cooldown"
            info = self.deck()
            if not info.linked:
                logev(logging.INFO, "camera trigger: deck not linked, skipped", camera=cid,
                      deck=self.name, reason=reason)
                return "not linked"
            if not info.camera:
                logev(logging.INFO, "camera trigger: deck app has no camera overlay "
                      "(caps.camera), skipped", camera=cid, deck=self.name)
                return "no caps.camera"
            screen = info.screen or (480, 272)
            self._shown_at[cid] = now
            show = Show(self, spec, reason, screen, now)
            self.shows[cid] = show
        logev(logging.INFO, "camera trigger", camera=cid, deck=self.name, reason=reason,
              entity=spec.entity, screen=f"{screen[0]}x{screen[1]}", manual=manual or None)
        show.thread.start()
        return "shown"

    def open_key(self, bid: str, opts: Mapping[str, Any]) -> str:
        """A ``type = "camera"`` key was pressed: its camera now, silent, no cooldown. Another
        camera showing on the deck is replaced; the same one starts its time again."""
        try:
            spec = key_spec(bid, opts, self.get_cameras())
        except CameraConfigError as e:
            logev(logging.WARNING, "camera key", button=bid, error=str(e))
            return "bad key"
        return self.trigger(spec.id, reason=f"key {bid}", manual=True, spec=spec)

    def probe_sizes(self, entities: list[str]) -> None:
        """Learn each camera's picture size once (HA's snapshot, in the background), so the
        first window already has the right shape."""
        for e in entities:
            self.hub.probe_size(e)

    def show_ended(self, show: Show) -> None:
        with self._lock:
            if self.shows.get(show.spec.id) is show:
                del self.shows[show.spec.id]
        took = (time.monotonic() - show.t0)
        rec = {"camera": show.spec.id, "at": round(time.time(), 1), "result": show.result,
               "frames": show.frames, "first_frame_ms": show.first_ms,
               "first_live_ms": show.first_live_ms, "deck_first_frame_ms": show.deck_first_ms,
               "warm": show.warm, "seconds": round(took, 1)}
        self.history = (self.history + [rec])[-5:]
        live_s = took - (show.first_live_ms or 0) / 1000
        logev(logging.INFO, "camera overlay ended", camera=show.spec.id, deck=self.name,
              result=show.result, frames=show.frames,
              fps=round(show.frames / live_s, 1) if show.first_live_ms and live_s > 0 else None,
              first_frame_ms=show.first_ms, first_live_ms=show.first_live_ms,
              deck_first_frame_ms=show.deck_first_ms, warm=show.warm,
              deck_closed=show.deck_closed or None)

    def on_deck(self, msg: Mapping[str, Any]) -> None:
        """The deck's ``camera`` report (shown / closed / error)."""
        cid = str(msg.get("id") or "")
        state = msg.get("state")
        with self._lock:
            show = self.shows.get(cid)
        logev(logging.INFO if state != "error" else logging.WARNING, "deck camera",
              camera=cid, deck=self.name, state=state, reason=msg.get("reason"),
              first_frame_ms=msg.get("first_frame_ms"), frames=msg.get("frames"),
              fps=msg.get("fps"))
        if show is not None:
            show.on_deck(msg)

    def on_disconnect(self) -> None:
        with self._lock:
            shows = list(self.shows.values())
        for s in shows:
            s.deck_closed = s.deck_closed or "link down"
            s.stop_event.set()

    def stop(self) -> None:
        self.on_disconnect()
        self.hub.drop(f"{self._warm_owner}:")
        self.hub.drop(f"early:{self.name}:")
