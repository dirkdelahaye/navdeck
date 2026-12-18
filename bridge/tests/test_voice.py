"""Push-to-talk voice: websocket framing, the Assist pipeline run, the bridge wiring.

A fake Home Assistant websocket server (stdlib, below) plays the pipeline: auth, run-start
with a binary handler id, collects the PCM, then stt-end / intent-end / tts-end / run-end.
No test talks to the real HA or reads the live actions.toml.
"""

from __future__ import annotations

import base64
import json
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import assist  # noqa: E402
import bridge  # noqa: E402

TOKEN = "test-token"


class FakeAssistServer:
    """Answers one websocket connection at a time like HA's assist_pipeline/run."""

    def __init__(self, *, token: str = TOKEN, heard: str = "hoe laat is het",
                 answer: str = "Het is \"16:01\"", fail: str = "", vad_after: int = 0) -> None:
        self.token = token
        self.heard = heard
        self.answer = answer
        self.fail = fail  # "": ok; "stt": error event instead of stt-end
        self.vad_after = vad_after  # >0: send stt-vad-end after this many audio frames
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.audio = bytearray()
        self.runs: list[dict] = []
        self.gets: list[dict] = []
        self.end_marker = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self) -> None:
        try:  # Linux: close() alone leaves the accept() thread serving; shutdown() stops it
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.srv.close()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _send(self, conn: socket.socket, obj: dict) -> None:
        conn.sendall(assist.encode_frame(assist.OP_TEXT, json.dumps(obj).encode(), mask=False))

    def _event(self, conn: socket.socket, et: str, data: dict | None = None) -> None:
        self._send(conn, {"id": 1, "type": "event", "event": {"type": et, "data": data or {}}})

    def _client(self, conn: socket.socket) -> None:
        rd = assist.FrameReader(conn)
        try:
            head = rd.read_until(b"\r\n\r\n").decode()
            key = next(ln.split(":", 1)[1].strip() for ln in head.split("\r\n")
                       if ln.lower().startswith("sec-websocket-key"))
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                          f"{assist.accept_key(key)}\r\n\r\n").encode())
            self._send(conn, {"type": "auth_required"})
            _, _, payload = rd.read_frame()
            if json.loads(payload).get("access_token") != self.token:
                self._send(conn, {"type": "auth_invalid"})
                return
            self._send(conn, {"type": "auth_ok"})
            _, _, payload = rd.read_frame()
            run = json.loads(payload)
            if run["type"] == "assist_pipeline/pipeline/get":
                self.gets.append(run)
                self._send(conn, {"id": run["id"], "type": "result", "success": True, "result": {
                    "id": "p1", "tts_engine": "tts.cloud", "tts_language": "nl-BE",
                    "tts_voice": "DenaNeural"}})
                _, _, payload = rd.read_frame()
                run = json.loads(payload)
            self.runs.append(run)
            self._send(conn, {"id": 1, "type": "result", "success": True, "result": None})
            self._event(conn, "run-start", {"runner_data": {"stt_binary_handler_id": 7}})
            self._event(conn, "stt-start")
            frames = 0
            while True:
                fin, op, payload = rd.read_frame()
                if op != assist.OP_BIN:
                    continue
                assert payload[0] == 7, payload[:1]
                if len(payload) == 1:
                    self.end_marker.set()
                    break
                self.audio += payload[1:]
                frames += 1
                if self.vad_after and frames == self.vad_after:
                    self._event(conn, "stt-vad-end")
            if self.fail == "stt":
                self._event(conn, "error", {"code": "stt-no-text-recognized", "message": "nothing"})
                return
            self._event(conn, "stt-end", {"stt_output": {"text": self.heard}})
            self._event(conn, "intent-start")
            self._event(conn, "intent-end", {"intent_output": {"response": {
                "speech": {"plain": {"speech": self.answer}}}}})
            if run["end_stage"] == "tts":  # the pipeline's own TTS (tts_format = "")
                self._event(conn, "tts-start")
                self._event(conn, "tts-end", {"tts_output": {
                    "url": "https://external.example/api/tts_proxy/abc.mp3", "mime_type": "audio/mpeg"}})
            self._event(conn, "run-end")
            time.sleep(0.2)
        except (assist.WSError, OSError, StopIteration):
            pass
        finally:
            conn.close()


TTS_CALLS: list[dict] = []


def fake_tts_url(ha_url, token, **kw):
    TTS_CALLS.append(kw)
    return "https://external.example/api/tts_proxy/xyz.ogg"


def setUpModule() -> None:
    global _orig_tts
    _orig_tts = assist.request_tts_url
    assist.request_tts_url = fake_tts_url


def tearDownModule() -> None:
    assist.request_tts_url = _orig_tts


class FrameTests(unittest.TestCase):
    def test_roundtrip_lengths_and_masking(self) -> None:
        a, b = socket.socketpair()
        try:
            rd = assist.FrameReader(b)
            for n in (0, 5, 125, 126, 300, 70000):
                payload = bytes(range(256)) * (n // 256) + bytes(range(n % 256))
                for mask in (True, False):
                    a.sendall(assist.encode_frame(assist.OP_BIN, payload, mask=mask))
                    fin, op, got = rd.read_frame()
                    self.assertTrue(fin)
                    self.assertEqual(op, assist.OP_BIN)
                    self.assertEqual(got, payload)
        finally:
            a.close()
            b.close()

    def test_ws_url(self) -> None:
        self.assertEqual(assist.ws_url("https://ha.example:8123/"), "wss://ha.example:8123/api/websocket")
        self.assertEqual(assist.ws_url("http://10.0.0.2:8123"), "ws://10.0.0.2:8123/api/websocket")

    def test_strip_id3(self) -> None:
        def tag(body: bytes) -> bytes:
            n = len(body)
            return b"ID3\x04\x00\x00" + bytes([(n >> 21) & 127, (n >> 14) & 127, (n >> 7) & 127, n & 127]) + body
        frames = b"\xff\xf3\x44\xc4" + b"\0" * 20
        self.assertEqual(assist.strip_id3(tag(b"a" * 300) + tag(b"b" * 5) + frames), frames)
        self.assertEqual(assist.strip_id3(frames), frames)
        self.assertEqual(assist.strip_id3(b"ID3"), b"ID3")  # truncated: leave alone

    def test_audio_format(self) -> None:
        self.assertEqual(assist.audio_format("/api/tts_proxy/x.mp3", "audio/mpeg"), "mp3")
        self.assertEqual(assist.audio_format("/api/tts_proxy/x.wav", ""), "wav")
        self.assertEqual(assist.audio_format("/api/tts_proxy/x", ""), "mp3")


class AssistRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ha = FakeAssistServer()

    def tearDown(self) -> None:
        self.ha.close()

    def test_full_run(self) -> None:
        events: list[str] = []
        run = assist.AssistRun(self.ha.url, TOKEN, pipeline="p1", sample_rate=16000,
                               on_event=lambda et, d: events.append(et)).start()
        pcm = bytes(range(200)) * 32
        run.feed(pcm[:3200])  # before run-start: buffered
        run.feed(pcm[3200:])
        run.end()
        r = run.wait(10)
        self.assertEqual(r.error, "")
        self.assertEqual(r.stt_text, "hoe laat is het")
        self.assertEqual(r.speech, 'Het is "16:01"')
        self.assertTrue(r.tts_url.endswith("/xyz.ogg"))
        self.assertEqual(r.tts_mime, "audio/ogg")
        self.assertEqual(bytes(self.ha.audio), pcm)
        run_msg = self.ha.runs[0]
        self.assertEqual((run_msg["start_stage"], run_msg["end_stage"]), ("stt", "intent"))
        self.assertEqual(run_msg["pipeline"], "p1")
        self.assertEqual(self.ha.gets[0]["pipeline_id"], "p1")
        tts = TTS_CALLS[-1]
        self.assertEqual((tts["engine"], tts["language"], tts["message"]),
                         ("tts.cloud", "nl-BE", 'Het is "16:01"'))
        self.assertEqual(tts["options"]["preferred_format"], "ogg")
        # the deck's audio HAL rejects HA's default 24 kHz mono: always ask for 44.1 kHz stereo
        self.assertEqual(tts["options"]["preferred_sample_rate"], 44100)
        self.assertEqual(tts["options"]["preferred_sample_channels"], 2)
        self.assertEqual(tts["options"]["voice"], "DenaNeural")
        self.assertEqual(run_msg["input"], {"sample_rate": 16000})
        self.assertEqual(events[0], "run-start")
        self.assertEqual(events[-1], "done")

    def test_pipeline_tts_stage_when_no_format(self) -> None:
        run = assist.AssistRun(self.ha.url, TOKEN, tts_format="").start()
        run.feed(b"\0\0" * 100)
        run.end()
        r = run.wait(10)
        self.assertEqual(self.ha.runs[0]["end_stage"], "tts")
        self.assertEqual(self.ha.gets, [])
        self.assertTrue(r.tts_url.endswith("/abc.mp3"))

    def test_preferred_pipeline_when_empty(self) -> None:
        run = assist.AssistRun(self.ha.url, TOKEN).start()
        run.end()
        run.wait(10)
        self.assertNotIn("pipeline", self.ha.runs[0])
        self.assertNotIn("pipeline_id", self.ha.gets[0])

    def test_bad_token(self) -> None:
        run = assist.AssistRun(self.ha.url, "wrong").start()
        r = run.wait(10)
        self.assertIn("auth failed", r.error)

    def test_pipeline_error(self) -> None:
        self.ha.fail = "stt"
        run = assist.AssistRun(self.ha.url, TOKEN).start()
        run.feed(b"\0\0" * 100)
        run.end()
        r = run.wait(10)
        self.assertIn("stt-no-text-recognized", r.error)

    def test_ha_unreachable(self) -> None:
        self.ha.close()
        run = assist.AssistRun(self.ha.url, TOKEN).start()
        r = run.wait(15)
        self.assertTrue(r.error)


class VoiceControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ha = FakeAssistServer()
        self.sent: list[dict] = []
        self.fetched: list[str] = []

        def fetch(ha_url, token, url, **kw):
            self.fetched.append(url)
            return b"OggSfake"

        self.vc = assist.VoiceController(self.ha.url, TOKEN, self._send, fetch=fetch)

    def tearDown(self) -> None:
        self.ha.close()

    def _send(self, msg: dict) -> bool:
        self.sent.append(msg)
        return True

    def _utterance(self, sid: str = "1", reason: str = "silence") -> None:
        self.vc.handle({"type": "audio_start", "sid": sid, "rate": 16000, "channels": 1,
                        "format": "s16le"})
        for _ in range(3):
            self.vc.handle({"type": "audio", "sid": sid, "seq": 0,
                            "data": base64.b64encode(b"\1\0" * 1600).decode()})
        self.vc.handle({"type": "audio_end", "sid": sid, "reason": reason})

    def _wait_done(self) -> None:
        self.assertIsNotNone(self.vc.run)
        self.vc.run.wait(10)
        time.sleep(0.05)

    def test_listen_sends_voice_listen(self) -> None:
        self.assertTrue(self.vc.listen())
        self.assertEqual(self.sent, [{"type": "voice_listen"}])

    def test_round_trip(self) -> None:
        self._utterance()
        self._wait_done()
        types = [(m["type"], m.get("state")) for m in self.sent]
        self.assertEqual(types[0], ("voice_state", "listening"))
        self.assertIn(("voice_state", "thinking"), types)
        heard = [m for m in self.sent if m.get("text") == "“hoe laat is het”"]
        self.assertEqual(len(heard), 1)
        play = [m for m in self.sent if m["type"] == "play_audio"]
        self.assertEqual(len(play), 1)
        self.assertEqual(play[0]["format"], "ogg")
        self.assertEqual(base64.b64decode(play[0]["data"]), b"OggSfake")
        speaking = [m for m in self.sent if m.get("state") == "speaking"]
        self.assertEqual(speaking[0]["text"], 'Het is "16:01"')
        self.assertEqual(len(self.ha.audio), 3 * 3200)
        self.assertEqual(self.vc.last["heard"], "hoe laat is het")
        self.assertIsNotNone(self.vc.last["answer_s"])

    def test_ha_vad_end_stops_the_deck(self) -> None:
        self.ha.vad_after = 2
        self._utterance()
        self._wait_done()
        self.assertIn({"type": "voice_stop"}, self.sent)

    def test_recorder_error_cancels(self) -> None:
        self._utterance(reason="error")
        self._wait_done()
        self.assertEqual(self.sent[-1], {"type": "voice_state", "state": "idle"})
        self.assertFalse([m for m in self.sent if m["type"] == "play_audio"])

    def test_no_speech_still_goes_to_stt(self) -> None:
        # the deck's level detector can miss quiet speech over background noise
        self._utterance(reason="no_speech")
        self._wait_done()
        self.assertEqual(len([m for m in self.sent if m["type"] == "play_audio"]), 1)

    def test_error_shows_on_deck(self) -> None:
        self.ha.fail = "stt"
        self._utterance()
        self._wait_done()
        self.assertEqual(self.sent[-1]["state"], "error")

    def test_frames_from_old_sid_ignored(self) -> None:
        self.vc.handle({"type": "audio_start", "sid": "2", "rate": 16000})
        self.vc.handle({"type": "audio", "sid": "1", "data": base64.b64encode(b"xx").decode()})
        self.assertEqual(self.vc.chunks, 0)
        self.vc.run.cancel()

    def test_unsupported_format_refused(self) -> None:
        self.vc.handle({"type": "audio_start", "sid": "1", "rate": 16000, "channels": 2})
        self.assertEqual(self.sent, [{"type": "voice_stop"}])
        self.assertIsNone(self.vc.run)


class FetchAudioTests(unittest.TestCase):
    def test_absolute_url_is_fetched_from_configured_host(self) -> None:
        seen = {}

        def fake_urlopen(req, timeout=None, context=None):
            seen["url"] = req.full_url

            class R:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self, n):
                    return b"mp3"
            return R()

        orig = assist.urllib.request.urlopen
        assist.urllib.request.urlopen = fake_urlopen
        try:
            data = assist.fetch_audio("http://ha.local:8123", TOKEN,
                                      "https://elsewhere.example/api/tts_proxy/a.mp3?x=1")
        finally:
            assist.urllib.request.urlopen = orig
        self.assertEqual(data, b"mp3")
        self.assertEqual(seen["url"], "http://ha.local:8123/api/tts_proxy/a.mp3?x=1")

    def test_non_api_url_refused(self) -> None:
        with self.assertRaises(ValueError):
            assist.fetch_audio("http://ha.local:8123", TOKEN, "http://evil.example/x.mp3")


class BridgeWiringTests(unittest.TestCase):
    def test_voice_button_config(self) -> None:
        cfg = bridge.load_config(HERE / "fixtures" / "actions.test.toml")
        self.assertEqual(cfg.buttons["hal"].actions["press"].kind, "voice")
        self.assertEqual(cfg.voice_mic_gain, 48)
        self.assertEqual(cfg.voice_pipeline, "")

    def test_bad_mic_gain(self) -> None:
        with self.assertRaises(bridge.ConfigError):
            bridge.parse_config({"voice": {"mic_gain": 99}})

    def test_voice_press_does_not_call_ha(self) -> None:
        cfg = bridge.parse_config({"buttons": {"hal": {"type": "voice"}}})
        calls: list = []

        class Client:
            def call(self, action, ev):
                calls.append(action)

        disp = bridge.Dispatcher(bridge.Mapper(cfg), Client())
        triggered: list[int] = []
        disp.voice = lambda: triggered.append(1)
        disp.submit(bridge.Event("hal", "press"))
        disp.submit(bridge.Event("hal", "release"))
        self.assertEqual(triggered, [1])
        self.assertTrue(disp.q.empty())
        self.assertEqual(calls, [])

    def test_audio_lines_go_to_voice(self) -> None:
        cfg = bridge.parse_config({})
        b = bridge.Bridge(cfg, dispatcher=None, use_adb=False)  # type: ignore[arg-type]
        got: list[dict] = []

        class V:
            def handle(self, obj):
                got.append(obj)

        b.voice = V()
        line = json.dumps({"type": "audio", "sid": "1", "seq": 0,
                           "data": base64.b64encode(b"\0" * 3200).decode()},
                          separators=(",", ":")).encode()
        self.assertGreater(len(line), 4096)  # a real 100 ms frame is bigger than the old limit
        self.assertEqual(bridge.LineReader().feed(line + b"\n"), [line])
        b._handle_line(line)
        self.assertEqual(got[0]["sid"], "1")

    def test_set_mic_gain_command(self) -> None:
        cfg = bridge.parse_config({"bridge": {"adb_path": sys.executable}})
        seen: list = []

        class R:
            returncode = 0
            stdout = "  : values=48"

        def runner(cmd, **kw):
            seen.append(cmd)
            return R()

        self.assertTrue(bridge.set_mic_gain(cfg, runner=runner))
        self.assertEqual(seen[0][-2:], ["shell", "alsa_amixer cset name='TT Mic Gain' 48"])


if __name__ == "__main__":
    unittest.main()
