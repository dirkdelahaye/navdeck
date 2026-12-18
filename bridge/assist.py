#!/usr/bin/env python3
"""Push-to-talk voice for the deck: Home Assistant Assist over the websocket API.

The deck streams 16 kHz mono s16le PCM to the bridge (``audio_start`` / ``audio`` /
``audio_end`` lines, see docs/protocol.md "Voice"). This module runs one
``assist_pipeline/run`` per utterance (``start_stage: stt`` -> ``end_stage: tts``),
forwards the PCM as binary websocket frames, downloads the TTS answer from HA and hands
it back to the deck as ``play_audio``, with ``voice_state`` lines for the banner.

Standard library only: the websocket client (RFC 6455, client side, no extensions) is
written by hand in ``wsclient.py``, shared with the bridge's live state updates.

Run on its own to test HA without a deck:

    python assist.py --wav some-16k-mono.wav [-c actions.toml] [--out answer.mp3]
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import queue
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))
import i18n  # noqa: E402  (bridge/i18n.py)
# The websocket client is shared with the bridge's live state subscription (bridge.py);
# re-exported here so ``assist.WebSocket`` & co. keep working.
from wsclient import (  # noqa: E402,F401
    MAX_MESSAGE, OP_BIN, OP_CLOSE, OP_CONT, OP_PING, OP_PONG, OP_TEXT, WS_GUID, FrameReader,
    HAAuthInvalid, WebSocket, WSError, accept_key, encode_frame, ha_authenticate, ws_url)

log = logging.getLogger("bridge")

MAX_AUDIO_BYTES = 4 << 20  # refuse to push a TTS answer bigger than this to the deck

def _logev(level: int, msg: str, **fields: Any) -> None:
    log.log(level, msg, extra={"fields": fields})

# --------------------------------------------------------------------------
# One Assist pipeline run
# --------------------------------------------------------------------------

@dataclass
class AssistResult:
    stt_text: str = ""
    speech: str = ""  # the agent's answer as text
    tts_url: str = ""
    tts_mime: str = ""
    error: str = ""
    marks: dict[str, float] = field(default_factory=dict)  # event -> time.monotonic()

def _dig(obj: Any, *keys: str) -> Any:
    for k in keys:
        if not isinstance(obj, Mapping):
            return None
        obj = obj.get(k)
    return obj

def request_tts_url(ha_url: str, token: str, *, engine: str, message: str, language: str,
                    options: Mapping[str, Any], verify_tls: bool = True,
                    timeout: float = 15.0) -> str:
    """``POST /api/tts_get_url``: render ``message`` and return the proxy URL of the file.

    ``options`` may carry HA's ``preferred_format`` etc., which makes HA convert the engine's
    output (ffmpeg) before serving it.
    """
    body = json.dumps({"engine_id": engine, "message": message, "language": language,
                       "options": dict(options)}).encode()
    req = urllib.request.Request(ha_url.rstrip("/") + "/api/tts_get_url", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    ctx = None
    if ha_url.startswith("https:") and not verify_tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        url = json.load(resp).get("url")
    if not isinstance(url, str) or not url:
        raise ValueError("tts_get_url returned no url")
    return url

TTS_MIME = {"ogg": "audio/ogg", "wav": "audio/wav", "mp3": "audio/mpeg", "flac": "audio/flac"}
TTS_SAMPLE_RATE = 44100  # what the deck's audio HAL can open (see _render_answer)
TTS_CHANNELS = 2

class AssistRun:
    """``assist_pipeline/run`` from STT to an answer, fed with PCM while it runs.

    With ``tts_format`` set (the default, ``"ogg"``) the pipeline runs STT -> intent and the
    answer is then rendered with the pipeline's own TTS engine/language/voice through
    ``/api/tts_get_url`` in that format: ``assist_pipeline/run`` has no way to ask for a file
    format, its TTS stage always yields mp3, and the TomTom ROM has no MP3 decoder (only
    Vorbis, see apps/android/README.md "Voice"). With ``tts_format=""`` the pipeline's own TTS
    stage is used. Either way a ``tts-end`` event carries the file's URL.

    ``feed()`` / ``end()`` may be called from any thread before or after the run has
    started; audio is buffered until HA hands out its binary handler id. ``on_event``
    is called on the run's own thread for every pipeline event and finally with
    ``("done", result)``.
    """

    def __init__(self, ha_url: str, token: str, *, pipeline: str = "", sample_rate: int = 16000,
                 verify_tls: bool = True, timeout: float = 30.0, tts_format: str = "ogg",
                 on_event: Callable[[str, Any], None] | None = None,
                 connect: Callable[..., WebSocket] = WebSocket.connect,
                 tts_url: Callable[..., str] | None = None) -> None:
        self.ha_url = ha_url
        self.token = token
        self.pipeline = pipeline
        self.sample_rate = sample_rate
        self.verify_tls = verify_tls
        self.timeout = timeout
        self.tts_format = tts_format
        self.tts: dict[str, Any] = {}  # the pipeline's tts_engine / tts_language / tts_voice
        self.on_event = on_event
        self._connect = connect
        self._tts_url = tts_url or request_tts_url
        self.q: queue.Queue[bytes | None] = queue.Queue()
        self.result = AssistResult()
        self.done = threading.Event()
        self.cancelled = False
        self.thread = threading.Thread(target=self._run, name="assist-run", daemon=True)
        self.ws: WebSocket | None = None

    def start(self) -> "AssistRun":
        self.result.marks["start"] = time.monotonic()
        self.thread.start()
        return self

    def feed(self, pcm: bytes) -> None:
        self.q.put(pcm)

    def end(self) -> None:
        self.result.marks.setdefault("audio_end", time.monotonic())
        self.q.put(None)

    def cancel(self) -> None:
        self.cancelled = True
        self.q.put(None)

    def wait(self, timeout: float | None = None) -> AssistResult:
        self.done.wait(timeout)
        return self.result

    def _emit(self, kind: str, data: Any) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, data)
            except Exception:
                log.exception("assist event handler failed")

    def _run(self) -> None:
        try:
            self._run_inner()
        except (OSError, WSError, ValueError) as e:
            self.result.error = self.result.error or f"{type(e).__name__}: {e}"
        except Exception as e:  # never kill the bridge over one utterance
            log.exception("assist run crashed")
            self.result.error = self.result.error or f"{type(e).__name__}: {e}"
        finally:
            if self.ws is not None:
                self.ws.close()
            self.result.marks["done"] = time.monotonic()
            self.done.set()
            self._emit("done", self.result)

    def _run_inner(self) -> None:
        r = self.result
        ws = self.ws = self._connect(ws_url(self.ha_url), timeout=10.0, verify_tls=self.verify_tls)
        ws.sock.settimeout(self.timeout)
        try:
            ha_authenticate(ws, self.token)
        except HAAuthInvalid:
            r.error = "auth failed (check the token)"
            return
        r.marks["auth"] = time.monotonic()
        if self.tts_format:
            get: dict[str, Any] = {"id": 1, "type": "assist_pipeline/pipeline/get"}
            if self.pipeline:
                get["pipeline_id"] = self.pipeline
            ws.send_json(get)
            while True:
                msg = ws.recv_json()
                if msg.get("type") == "result" and msg.get("id") == 1:
                    break
            if not msg.get("success"):
                r.error = str(_dig(msg, "error", "message") or "unknown pipeline")
                return
            self.tts = {k: (msg.get("result") or {}).get(k)
                        for k in ("tts_engine", "tts_language", "tts_voice")}
        run: dict[str, Any] = {"id": 2, "type": "assist_pipeline/run", "start_stage": "stt",
                               "end_stage": "intent" if self.tts_format else "tts",
                               "input": {"sample_rate": self.sample_rate},
                               "timeout": int(self.timeout)}
        if self.pipeline:
            run["pipeline"] = self.pipeline
        ws.send_json(run)
        handler: int | None = None
        audio_done = False
        deadline = time.monotonic() + self.timeout
        while True:
            if self.cancelled:
                r.error = r.error or "cancelled"
                return
            if time.monotonic() > deadline:
                r.error = "timeout waiting for Home Assistant"
                return
            if handler is not None and not audio_done:
                while True:
                    try:
                        chunk = self.q.get_nowait()
                    except queue.Empty:
                        break
                    if chunk is None:
                        ws.send(OP_BIN, bytes([handler]))  # empty payload = end of audio
                        r.marks["audio_sent"] = time.monotonic()
                        audio_done = True
                        break
                    ws.send(OP_BIN, bytes([handler]) + chunk)
            if not ws.readable(0.02):
                continue
            op, payload = ws.recv()
            if op != OP_TEXT:
                continue
            msg = json.loads(payload)
            if msg.get("type") == "result":
                if not msg.get("success"):
                    r.error = str(_dig(msg, "error", "message") or "pipeline refused")
                    return
                continue
            if msg.get("type") != "event":
                continue
            ev = msg.get("event") or {}
            et = str(ev.get("type", ""))
            data = ev.get("data") or {}
            r.marks.setdefault(et, time.monotonic())
            if et == "run-start":
                handler = _dig(data, "runner_data", "stt_binary_handler_id")
                if not isinstance(handler, int):
                    r.error = "no stt_binary_handler_id from Home Assistant"
                    return
            elif et == "stt-vad-end" and not audio_done:
                # HA heard the end of speech before the deck did: stop streaming
                if handler is not None:
                    ws.send(OP_BIN, bytes([handler]))
                r.marks["audio_sent"] = time.monotonic()
                audio_done = True
            elif et == "stt-end":
                r.stt_text = str(_dig(data, "stt_output", "text") or "")
                audio_done = True  # nothing more to send for this run
            elif et == "intent-end":
                r.speech = str(_dig(data, "intent_output", "response", "speech", "plain", "speech") or "")
            elif et == "tts-end":
                r.tts_url = str(_dig(data, "tts_output", "url") or "")
                r.tts_mime = str(_dig(data, "tts_output", "mime_type") or "")
            elif et == "error":
                r.error = f"{data.get('code', 'error')}: {data.get('message', '')}".strip()
            self._emit(et, data)
            if et == "error":
                return
            if et == "run-end":
                if self.tts_format and r.speech and self.tts.get("tts_engine"):
                    self._render_answer()
                return

    def _render_answer(self) -> None:
        r = self.result
        # 44.1 kHz stereo, like the ROM's own sounds: the GO 5000's audio HAL opens the codec at
        # the track's own rate and rejects HA's default 24 kHz mono ("Unable to set PLAYBACK
        # sample rate to 24000"), so the answer played silently.
        opts: dict[str, Any] = {"preferred_format": self.tts_format,
                                "preferred_sample_rate": TTS_SAMPLE_RATE,
                                "preferred_sample_channels": TTS_CHANNELS}
        if self.tts.get("tts_voice"):
            opts["voice"] = self.tts["tts_voice"]
        try:
            url = self._tts_url(self.ha_url, self.token, engine=self.tts["tts_engine"],
                                message=r.speech, language=self.tts.get("tts_language") or "",
                                options=opts, verify_tls=self.verify_tls)
        except (OSError, ValueError) as e:
            r.error = f"tts failed: {e}"
            return
        r.tts_url = url
        r.tts_mime = TTS_MIME.get(self.tts_format, "")
        r.marks["tts-end"] = time.monotonic()
        self._emit("tts-end", {"tts_output": {"url": url, "mime_type": r.tts_mime}})

def fetch_audio(ha_url: str, token: str, url: str, *, verify_tls: bool = True,
                timeout: float = 15.0) -> bytes:
    """Download a TTS result (``/api/tts_proxy/...``) from HA."""
    # HA may hand out an absolute URL on its external/internal host name. Always fetch the
    # path from the configured base, so the token only ever goes to that host.
    u = urllib.parse.urlsplit(url)
    if not u.path.startswith("/api/"):
        raise ValueError("unexpected TTS url")
    full = ha_url.rstrip("/") + u.path + (f"?{u.query}" if u.query else "")
    req = urllib.request.Request(full, headers={"Authorization": f"Bearer {token}"})
    ctx = None
    if full.startswith("https:") and not verify_tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        data = resp.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise ValueError("TTS answer too large")
    return data

def strip_id3(data: bytes) -> bytes:
    """Drop leading ID3v2 tags from an mp3.

    HA's cloud TTS mp3 arrives with two tags back to back (the engine's and ffmpeg's).
    Android 4.0's MP3 extractor skips one and then wants a frame sync, so it refuses the
    file ("setDataSourceFD failed"). The tags only hold metadata.
    """
    i = 0
    while data[i:i + 3] == b"ID3" and len(data) >= i + 10:
        size = (data[i + 6] << 21) | (data[i + 7] << 14) | (data[i + 8] << 7) | data[i + 9]
        i += 10 + size + (10 if data[i + 5] & 0x10 else 0)  # + footer, if flagged
    return data[i:] if i < len(data) else data

def audio_format(url: str, mime: str) -> str:
    m = {"audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/wav": "wav", "audio/x-wav": "wav",
         "audio/ogg": "ogg", "audio/flac": "flac"}.get(mime.split(";")[0].strip().lower())
    if m:
        return m
    ext = Path(urllib.parse.urlsplit(url).path).suffix.lstrip(".").lower()
    return ext if ext.isalnum() and 0 < len(ext) <= 5 else "mp3"

# --------------------------------------------------------------------------
# Bridge side: deck audio <-> pipeline runs
# --------------------------------------------------------------------------

class VoiceController:
    """Connects deck ``audio_*`` lines to Assist runs and answers with ``play_audio``.

    ``send`` pushes one message (a dict) to the deck and returns False if there is no link.
    Only one utterance runs at a time; a new ``audio_start`` cancels the previous run.
    """

    def __init__(self, ha_url: str, token: str, send: Callable[[dict], bool], *,
                 pipeline: str = "", verify_tls: bool = True, timeout: float = 30.0,
                 tts_format: str = "ogg",
                 run_factory: Callable[..., AssistRun] = AssistRun,
                 fetch: Callable[..., bytes] = fetch_audio,
                 language: Callable[[], str] = lambda: i18n.DEFAULT_LANG) -> None:
        self.ha_url = ha_url
        self.token = token
        self.send = send
        self.pipeline = pipeline
        self.verify_tls = verify_tls
        self.timeout = timeout
        self.tts_format = tts_format
        self.run_factory = run_factory
        self.fetch = fetch
        self.language = language  # the deck's language, for the banner texts we compose
        self._lock = threading.Lock()
        self.run: AssistRun | None = None
        self.sid: str | None = None
        self.chunks = 0
        self.last: dict[str, Any] = {}  # summary of the last utterance (tests, status)

    def _text(self, key: str) -> str:
        try:
            lang = self.language() or i18n.DEFAULT_LANG
        except Exception:
            lang = i18n.DEFAULT_LANG
        return i18n.tr(key, lang)

    # deck -> bridge ---------------------------------------------------------
    def busy(self) -> bool:
        """A voice question is running (recording, thinking or answering)."""
        run = self.run
        return run is not None and not run.done.is_set()

    def listen(self) -> bool:
        """Ask the deck to start a push-to-talk utterance (button with type = "voice")."""
        _logev(logging.INFO, "voice listen requested")
        return self.send({"type": "voice_listen"})

    def handle(self, obj: Mapping[str, Any]) -> None:
        t = obj.get("type")
        sid = str(obj.get("sid", ""))
        if t == "audio_start":
            rate = obj.get("rate", 16000)
            if obj.get("format", "s16le") != "s16le" or obj.get("channels", 1) != 1 \
                    or not isinstance(rate, int) or not 8000 <= rate <= 48000:
                _logev(logging.WARNING, "voice: unsupported audio format", rate=rate,
                       format=obj.get("format"), channels=obj.get("channels"))
                self.send({"type": "voice_stop"})
                return
            with self._lock:
                if self.run is not None and not self.run.done.is_set():
                    self.run.cancel()
                self.sid = sid
                self.chunks = 0
                self.run = self.run_factory(
                    self.ha_url, self.token, pipeline=self.pipeline, sample_rate=rate,
                    verify_tls=self.verify_tls, timeout=self.timeout, tts_format=self.tts_format,
                    on_event=lambda et, data, s=sid: self._on_event(s, et, data))
                self.run.start()
            _logev(logging.INFO, "voice: utterance started", sid=sid, rate=rate)
            self.send({"type": "voice_state", "state": "listening",
                       "text": self._text("voice_listening")})
        elif t == "audio":
            with self._lock:
                run = self.run if sid == self.sid else None
            if run is None:
                return
            try:
                pcm = base64.b64decode(str(obj.get("data", "")), validate=True)
            except ValueError:
                _logev(logging.WARNING, "voice: bad audio frame", sid=sid)
                return
            self.chunks += 1
            run.feed(pcm)
        elif t == "audio_end":
            with self._lock:
                run = self.run if sid == self.sid else None
            if run is None:
                return
            reason = str(obj.get("reason", ""))
            if reason == "error":  # no_speech still goes to STT: the deck's detector can miss speech
                run.cancel()
                _logev(logging.INFO, "voice: utterance dropped", sid=sid, reason=reason)
                self.send({"type": "voice_state", "state": "idle"})
                return
            run.end()
            _logev(logging.INFO, "voice: audio ended", sid=sid, reason=reason, chunks=self.chunks)
            self.send({"type": "voice_state", "state": "thinking",
                       "text": self._text("voice_thinking")})

    # pipeline -> deck (assist-run thread) -------------------------------------
    def _on_event(self, sid: str, et: str, data: Any) -> None:
        if sid != self.sid:
            return
        if et == "stt-vad-end":
            self.send({"type": "voice_stop"})
        elif et == "stt-end":
            text = str(_dig(data, "stt_output", "text") or "")
            _logev(logging.INFO, "voice: heard", sid=sid, text=text)
            if text:
                self.send({"type": "voice_state", "state": "thinking", "text": f"“{text}”"})
        elif et == "tts-end":
            self._deliver(sid)
        elif et == "done":
            r: AssistResult = data
            m = r.marks
            summary = {
                "sid": sid, "heard": r.stt_text, "answer": r.speech, "error": r.error,
                "stt_s": _span(m, "audio_end", "stt-end"),
                "answer_s": _span(m, "audio_end", "played"),
                "total_s": _span(m, "start", "played"),
            }
            self.last = summary
            if r.error and r.error != "cancelled":
                _logev(logging.WARNING, "voice: failed", **summary)
                self.send({"type": "voice_state", "state": "error",
                           "text": self._text("voice_failed" if r.stt_text
                                                     else "voice_not_heard")})
            elif not r.error:
                _logev(logging.INFO, "voice: done", **summary)
                if "played" not in m:  # no TTS (e.g. empty answer): still show the text
                    self.send({"type": "voice_state", "state": "idle", "text": r.speech})

    def _deliver(self, sid: str) -> None:
        run = self.run
        if run is None:
            return
        r = run.result
        try:
            audio = self.fetch(self.ha_url, self.token, r.tts_url, verify_tls=self.verify_tls)
        except (OSError, ValueError) as e:
            _logev(logging.WARNING, "voice: tts download failed", error=str(e))
            self.send({"type": "voice_state", "state": "speaking", "text": r.speech})
            return
        fmt = audio_format(r.tts_url, r.tts_mime)
        if fmt == "mp3":
            audio = strip_id3(audio)
        self.send({"type": "voice_state", "state": "speaking", "text": r.speech})
        self.send({"type": "play_audio", "format": fmt,
                   "data": base64.b64encode(audio).decode("ascii")})
        r.marks["played"] = time.monotonic()
        _logev(logging.INFO, "voice: answer pushed", sid=sid, format=fmt, bytes=len(audio))

def _span(marks: Mapping[str, float], a: str, b: str) -> float | None:
    if a in marks and b in marks:
        return round(marks[b] - marks[a], 2)
    return None

# --------------------------------------------------------------------------
# CLI: run a WAV file through the pipeline (no deck needed)
# --------------------------------------------------------------------------

def _read_wav(path: Path) -> tuple[int, bytes]:
    import wave
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise SystemExit("need a mono 16-bit WAV")
        return w.getframerate(), w.readframes(w.getnframes())

def main(argv: list[str] | None = None) -> int:
    import bridge as br  # config + token handling live there
    ap = argparse.ArgumentParser(description="Run a WAV through HA Assist (STT -> intent -> TTS)")
    ap.add_argument("--wav", type=Path, required=True, help="mono 16-bit WAV (16 kHz ideally)")
    ap.add_argument("-c", "--config", type=Path, default=None)
    ap.add_argument("--pipeline", help="pipeline id (default: [voice] pipeline, else HA's preferred)")
    ap.add_argument("--out", type=Path, help="save the TTS answer here")
    ap.add_argument("--tts-format", default="ogg",
                    help='answer file format (default ogg; "" = the pipeline mp3)')
    ap.add_argument("--realtime", action="store_true", help="feed audio at real-time speed")
    args = ap.parse_args(argv)
    br.utf8_stderr()
    br.setup_logging("INFO")
    cfg = br.load_config(br.default_config_path(args.config))
    token = br.load_token(cfg)
    br.REDACT.add(token)
    rate, pcm = _read_wav(args.wav)
    run = AssistRun(cfg.ha_url, token, pipeline=args.pipeline or cfg.voice_pipeline,
                    sample_rate=rate, verify_tls=cfg.ha_verify_tls, tts_format=args.tts_format,
                    on_event=lambda et, d: print(f"{time.monotonic():.2f} {et}", file=sys.stderr))
    run.start()
    step = rate * 2 // 10
    for i in range(0, len(pcm), step):
        run.feed(pcm[i:i + step])
        if args.realtime:
            time.sleep(0.1)
    run.end()
    r = run.wait(60)
    print(json.dumps({"heard": r.stt_text, "answer": r.speech, "tts_url": bool(r.tts_url),
                      "error": r.error, "stt_s": _span(r.marks, "audio_end", "stt-end"),
                      "tts_s": _span(r.marks, "audio_end", "tts-end")}, ensure_ascii=False))
    if args.out and r.tts_url:
        args.out.write_bytes(fetch_audio(cfg.ha_url, token, r.tts_url, verify_tls=cfg.ha_verify_tls))
    return 0 if not r.error else 1

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
