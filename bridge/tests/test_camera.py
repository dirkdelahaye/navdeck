"""Camera overlay (camera.py, docs/protocol.md "Camera overlay", docs/layouts.md "Cameras"):
the layout keys, crop geometry, triggers (baseline, cooldown, quiet hours, early warm-up),
one whole show against a fake deck camera port, the request file, the pinned library fetch.
No HA, no adb, no aiortc: sources are fed PIL images."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import socket
import struct
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
import camdeps  # noqa: E402
import camera as CAM  # noqa: E402
import layouts as L  # noqa: E402
from test_bridge import quiet_logs  # noqa: E402

try:
    from PIL import Image
except ImportError:  # Pillow missing: the picture tests are skipped
    Image = None

EXAMPLE = HERE.parent.parent / "deck" / "layouts" / "example.toml"


def spec(**kw) -> CAM.CameraSpec:
    tbl = {"entity": "camera.porch", "trigger": "binary_sensor.porch_person"}
    tbl.update(kw)
    return CAM.parse_camera("porch", tbl)


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        s = spec()
        self.assertEqual(s.triggers, ("binary_sensor.porch_person",))
        self.assertEqual((s.duration, s.cooldown, s.view, s.crop, s.label),
                         (15.0, 60.0, "fill", (0.0, 0.0, 1.0, 1.0), "porch"))
        self.assertIsNone(s.quiet)
        self.assertTrue(s.snapshot)

    def test_bad_values(self):
        for kw, frag in (({"entity": "sensor.x"}, "entity"),
                         ({"trigger": "nonsense"}, "trigger"),
                         ({"crop": [0, 0.5, 1, 0.4]}, "crop"),
                         ({"crop": [0, 0, 1]}, "crop"),
                         ({"view": "zoom"}, "view"),
                         ({"duration": 1}, "duration"),
                         ({"quiet_hours": "23-7"}, "quiet_hours"),
                         ({"colour": "red"}, "unknown key"),
                         ({"keep_warm": "yes"}, "keep_warm")):
            with self.subTest(kw=kw), self.assertRaises(CAM.CameraConfigError) as cm:
                spec(**kw)
            self.assertIn(frag, str(cm.exception))
        with self.assertRaises(CAM.CameraConfigError):
            CAM.parse_camera("porch", {"entity": "camera.porch"})  # no trigger

    def test_quiet_hours(self):
        q = CAM.parse_quiet("23:00-07:00")
        self.assertEqual(q, (1380, 420))
        self.assertTrue(CAM.in_quiet(q, datetime(2026, 12, 1, 23, 30)))
        self.assertTrue(CAM.in_quiet(q, datetime(2026, 12, 1, 6, 59)))
        self.assertFalse(CAM.in_quiet(q, datetime(2026, 12, 1, 7, 0)))
        self.assertFalse(CAM.in_quiet(q, datetime(2026, 12, 1, 12, 0)))
        day = CAM.parse_quiet("09:00-17:00")
        self.assertTrue(CAM.in_quiet(day, datetime(2026, 12, 1, 12, 0)))
        self.assertFalse(CAM.in_quiet(day, datetime(2026, 12, 1, 18, 0)))
        self.assertIsNone(CAM.parse_quiet(""))

    def test_layout_round_trip_and_ha_tables(self):
        raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["buttons"].pop("camera_driveway")  # its [camera.driveway] is replaced below
        raw["camera"] = {"porch": {"entity": "camera.porch", "trigger": "binary_sensor.p",
                                   "label": {"en": "Porch", "nl": "Voordeur"},
                                   "crop": [0, 0.4, 1, 1], "notes": "front door"}}
        lay = L.parse_layout(raw, "example")
        text = L.format_layout(lay)
        self.assertIn("[camera.porch]", text)
        again = L.parse_layout(tomllib.loads(text), "example")
        self.assertEqual(again.raw, lay.raw)
        self.assertEqual(L.format_layout(again), text)
        tables = L.ha_tables(lay, "nl")
        self.assertEqual(tables["camera"]["porch"]["label"], "Voordeur")
        self.assertNotIn("notes", tables["camera"]["porch"])
        cams = CAM.parse_cameras(tables["camera"])
        self.assertEqual(cams["porch"].crop, (0.0, 0.4, 1.0, 1.0))
        # the camera table never reaches the deck's layout spec (its rev stays the same)
        plain = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        plain["buttons"].pop("camera_driveway")
        plain.pop("camera")
        self.assertEqual(L.spec(lay, "nl"), L.spec(L.parse_layout(plain, "example"), "nl"))

    def test_layout_refuses_a_bad_camera(self):
        raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["camera"] = {"porch": {"entity": "camera.porch"}}
        with self.assertRaises(L.LayoutError):
            L.parse_layout(raw, "example")

    def test_watched_entities(self):
        cfg = B.Config()
        cfg.cameras = {"porch": spec(early="binary_sensor.porch_motion")}
        self.assertEqual(B.watched_entities(cfg),
                         ["binary_sensor.porch_person", "binary_sensor.porch_motion"])


class GeometryTest(unittest.TestCase):
    def test_fill_band(self):
        # the GO 5000's walkway band of a 1024x1024 fisheye: full width, screen aspect
        box, dest = CAM.geometry(1024, 1024, 480, 272, "fill", (0, 0.41, 1, 1))
        self.assertEqual(dest, (0, 0, 480, 272))
        self.assertAlmostEqual(box[2] - box[0], 1024)
        self.assertAlmostEqual((box[2] - box[0]) / (box[3] - box[1]), 480 / 272)
        # the Desire Z's 800x480 is less wide: the band keeps its height, loses a bit of side
        box, _ = CAM.geometry(1024, 1024, 800, 480, "fill", (0, 0.41, 1, 1))
        self.assertAlmostEqual((box[2] - box[0]) / (box[3] - box[1]), 800 / 480)
        self.assertAlmostEqual(box[3] - box[1], 1024 * 0.59, places=3)

    def test_fit_letterboxes(self):
        box, dest = CAM.geometry(1024, 1024, 480, 272, "fit", (0, 0, 1, 1))
        self.assertEqual(box, (0, 0, 1024, 1024))
        self.assertEqual(dest, (104, 0, 272, 272))

    @unittest.skipIf(Image is None, "Pillow missing")
    def test_render_jpeg(self):
        img = Image.new("RGB", (1024, 1024), (200, 30, 30))
        for w, h in ((480, 272), (800, 480)):
            jpg = CAM.render_jpeg(img, w, h, spec(crop=[0, 0.41, 1, 1]))
            out = Image.open(io.BytesIO(jpg))
            self.assertEqual((out.format, out.size), ("JPEG", (w, h)))
            self.assertLess(len(jpg), CAM.MAX_JPEG)


JAVA = HERE.parent.parent / "apps" / "android" / "src" / "com" / "navdeck" / "CameraOverlay.java"


class WindowTest(unittest.TestCase):
    def test_constants_match_the_deck(self):
        import re
        text = JAVA.read_text(encoding="utf-8")
        m = re.search(r"TITLE_FRAC = ([0-9.]+)f, BORDER_FRAC = ([0-9.]+)f", text)
        self.assertEqual((float(m.group(1)), float(m.group(2))),
                         (CAM.TITLE_FRAC, CAM.BORDER_FRAC))

    def test_video_fits_the_window_and_keeps_the_crop_shape(self):
        for sw, sh in ((480, 272), (800, 480)):
            title, border = CAM.chrome(sh)
            for crop in ((0, 0.41, 1, 1), (0, 0, 1, 1), (0.3, 0, 0.6, 1)):
                s = spec(crop=list(crop))
                asp = CAM.crop_aspect(s, (1024, 1024))
                w, h = CAM.window_video_size(sw, sh, 0.9, asp)
                with self.subTest(screen=(sw, sh), crop=crop):
                    self.assertLessEqual(w + 2 * border, sw * 0.9 + 1)
                    self.assertLessEqual(h + title + border, sh * 0.9 + 1)
                    self.assertAlmostEqual(w / h, asp, delta=0.03 * asp)
                    self.assertEqual((w % 2, h % 2), (0, 0))
        # the garage band on the GO 5000: big enough to see who it is
        w, h = CAM.window_video_size(480, 272, 0.9, CAM.crop_aspect(
            spec(crop=[0, 0.41, 1, 1]), (1024, 1024)))
        self.assertEqual((w, h), (352, 206))
        self.assertEqual(CAM.chrome(272), (33, 4))
        self.assertEqual(CAM.chrome(480), (58, 7))

    def test_window_is_a_layout_key(self):
        self.assertEqual(spec().window, 0.9)
        self.assertEqual(spec(window=0.7).window, 0.7)
        with self.assertRaises(CAM.CameraConfigError):
            spec(window=0.2)


class KeyTest(unittest.TestCase):
    def test_key_spec(self):
        cams = {"garage": spec(duration=20, sound="")}
        s = CAM.key_spec("cam", {"camera": "garage"}, {"garage": cams["garage"]})
        self.assertEqual((s.id, s.sound, s.duration), ("porch", "none", 20.0))
        s = CAM.key_spec("cam", {"entity": "camera.yard", "duration": 10, "window": 0.8}, {})
        self.assertEqual((s.id, s.entity, s.sound, s.duration, s.window, s.triggers),
                         ("cam", "camera.yard", "none", 10.0, 0.8, ()))
        with self.assertRaises(CAM.CameraConfigError):
            CAM.key_spec("cam", {"camera": "nope"}, {})

    def test_check_key(self):
        CAM.check_key({"camera": "garage"}, "buttons.k")
        CAM.check_key({"entity": "camera.yard", "crop": [0, 0, 1, 0.5]}, "buttons.k")
        for bad in ({}, {"camera": "g", "entity": "camera.y"}, {"entity": "light.x"},
                    {"camera": "g", "duration": 1}, {"camera": "g/x"}):
            with self.subTest(bad=bad), self.assertRaises(CAM.CameraConfigError):
                CAM.check_key(bad, "buttons.k")

    def test_layout_camera_key(self):
        raw = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["buttons"]["cam"] = {"row": 2, "col": 3, "label": "Cam", "icon": "videocam",
                                 "type": "camera", "camera": "nope"}
        with self.assertRaises(L.LayoutError):
            L.parse_layout(raw, "example")
        raw["buttons"]["cam"]["camera"] = "driveway"
        lay = L.parse_layout(raw, "example")
        tbl = L.ha_tables(lay, "en")
        cfg = B.parse_config({**tbl, "buttons": {"cam": tbl["buttons"]["cam"]}})
        a = cfg.buttons["cam"].actions["press"]
        self.assertEqual((a.kind, dict(a.data)), ("camera", {"camera": "driveway"}))
        again = L.parse_layout(tomllib.loads(L.format_layout(lay)), "example")
        self.assertEqual(again.raw, lay.raw)

    def test_dispatcher_routes_the_key_to_the_deck(self):
        got = []
        cfg = B.parse_config({"buttons": {"cam": {"type": "camera", "entity": "camera.yard"}}})
        disp = B.Dispatcher(B.Mapper(cfg), SimpleNamespace(call=lambda *a: got.append("HA")))
        disp.camera = lambda ev, action: got.append((ev.button, action.kind))
        disp.submit(B.Event("cam", "press"))
        disp.submit(B.Event("cam", "release"))
        self.assertEqual(got, [("cam", "camera")])  # press only; never an HA call

    @unittest.skipIf(Image is None, "Pillow missing")
    def test_open_key_is_silent_and_ignores_cooldown(self):
        quiet_logs()
        ctl, hub, deck, sent = make_ctl({"porch": spec(duration=3, cooldown=600)})
        ctl._shown_at["porch"] = time.monotonic()  # a notification just showed it
        self.assertEqual(ctl.open_key("cam", {"camera": "porch"}), "shown")
        show = ctl.shows["porch"]
        show.thread.join(10)
        self.assertEqual(sent[0]["sound"], "none")
        self.assertEqual(show.result, "done")
        hub.stop()


class FakeSource(CAM.Source):
    """Feeds PIL frames at ``fps`` from a thread (or not at all with fps=0)."""

    def __init__(self, entity, hub, fps=20.0, size=(1024, 1024)):
        super().__init__(entity, hub)
        self.fps = fps
        self.size_ = size
        self.started = 0

    def start(self):
        super().start()
        self.started += 1
        if self.fps:
            threading.Thread(target=self._feed, daemon=True).start()

    def _feed(self):
        img = Image.new("RGB", self.size_, (10, 120, 200))
        while not self.stopping:
            self.put(img)
            time.sleep(1 / self.fps)


class FakeDeckPort:
    """The deck's camera port: accepts one stream, parses header + frames."""

    def __init__(self):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.header = None
        self.frames: list[bytes] = []
        self.ended = False
        self.close_after: int | None = None  # simulate a tap: drop after n frames
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        conn, _ = self.server.accept()
        self.server.close()
        f = conn.makefile("rb")
        line = f.readline()
        assert line.startswith(CAM.STREAM_MAGIC)
        self.header = json.loads(line[len(CAM.STREAM_MAGIC):])
        try:
            while True:
                n = struct.unpack(">I", f.read(4))[0]
                if n == 0:
                    self.ended = True
                    break
                self.frames.append(f.read(n))
                if self.close_after is not None and len(self.frames) >= self.close_after:
                    break
        except (OSError, struct.error):
            pass
        f.close()
        conn.close()

    def connect(self):
        return socket.create_connection(("127.0.0.1", self.port), timeout=2)


def make_ctl(cams, *, fps=20.0, linked=True, caps=True, deck=None, clock=None, now=None,
             snapshot=None):
    sent: list[dict] = []
    hub = CAM.CameraHub(lambda: ("http://ha", "tok", True),
                        make_source=lambda e, h: FakeSource(e, h, fps=fps),
                        snapshot=snapshot or (lambda e: (_ for _ in ()).throw(OSError("no"))))
    deck = deck or FakeDeckPort()
    ctl = CAM.CameraControl(
        "bureau", lambda: cams, lambda m: sent.append(dict(m)) or True,
        lambda: CAM.DeckInfo(linked=linked, camera=caps, screen=(480, 272)),
        hub, deck.connect,
        **({"clock": clock} if clock else {}),
        **({"wallclock": now} if now else {}))
    return ctl, hub, deck, sent


def st(v):
    return {"state": v}


@unittest.skipIf(Image is None, "Pillow missing")
class TriggerTest(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def test_first_value_is_a_baseline(self):
        ctl, hub, _, sent = make_ctl({"porch": spec(duration=3)})
        ctl.trigger = lambda *a, **k: sent.append({"fired": a}) or "shown"
        ctl.on_states({"binary_sensor.porch_person": st("on")})  # on at (re)connect
        self.assertEqual(sent, [])
        ctl.on_states({"binary_sensor.porch_person": st("off")})
        ctl.on_states({"binary_sensor.porch_person": st("on")})
        self.assertEqual(sent, [{"fired": ("porch",)}])
        ctl.on_states({"binary_sensor.porch_person": st("on")})  # still on: no second
        self.assertEqual(len(sent), 1)
        hub.stop()

    def test_cooldown_quiet_and_links(self):
        t = [1000.0]
        ctl, hub, _, sent = make_ctl({"porch": spec(cooldown=60, quiet_hours="22:00-06:00")},
                                     clock=lambda: t[0], now=lambda: datetime(2026, 12, 1, 23))
        self.assertEqual(ctl.trigger("porch", "test"), "quiet hours")
        self.assertEqual(ctl.trigger("nope", "test"), "unknown camera")
        ctl.wallclock = lambda: datetime(2026, 12, 1, 12)
        ctl._shown_at["porch"] = 990.0
        self.assertEqual(ctl.trigger("porch", "test"), "cooldown")
        t[0] = 1051.0
        ctl.deck = lambda: CAM.DeckInfo(False, True, None)
        self.assertEqual(ctl.trigger("porch", "test"), "not linked")
        ctl.deck = lambda: CAM.DeckInfo(True, False, (480, 272))
        self.assertEqual(ctl.trigger("porch", "test"), "no caps.camera")
        self.assertEqual(sent, [])
        hub.stop()

    def test_early_sensor_warms_the_stream(self):
        t = [100.0]
        ctl, hub, _, _ = make_ctl({"porch": spec(early="binary_sensor.porch_motion", warm_s=20)})
        hub.clock = lambda: t[0]
        ctl.on_states({"binary_sensor.porch_motion": st("off")})
        self.assertEqual(hub.sources, {})
        ctl.on_states({"binary_sensor.porch_motion": st("on")})
        self.assertIn("camera.porch", hub.sources)
        self.assertEqual(hub.holders("camera.porch"), ["early:bureau:porch"])
        ctl.on_states({"binary_sensor.porch_motion": st("off")})
        t[0] = 110.0
        hub.reap()
        self.assertIn("camera.porch", hub.sources)  # warm_s not over yet
        t[0] = 121.0
        self.assertEqual(hub.reap(), ["camera.porch"])
        hub.stop()

    def test_keep_warm(self):
        ctl, hub, _, _ = make_ctl({"porch": spec(keep_warm=True)})
        ctl.on_states({})
        self.assertEqual(hub.holders("camera.porch"), ["warm:bureau:porch"])
        ctl.stop()
        hub.reap()
        self.assertEqual(hub.sources, {})
        hub.stop()


@unittest.skipIf(Image is None, "Pillow missing")
class ShowTest(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def test_whole_show(self):
        ctl, hub, deck, sent = make_ctl({"porch": spec(duration=3, fps=10, label="Porch")})
        hub.sizes["camera.porch"] = (1024, 1024)  # known (a probe or an earlier show)
        W, H = CAM.window_video_size(480, 272, 0.9, 1.0)
        self.assertEqual(ctl.trigger("porch", "binary_sensor.porch_person"), "shown")
        show = ctl.shows["porch"]
        show.thread.join(10)
        self.assertFalse(show.thread.is_alive())
        self.assertEqual(sent[0], {"type": "camera_overlay", "id": "porch", "label": "Porch",
                                   "duration": 3.0, "sound": "", "port": CAM.DEVICE_PORT,
                                   "w": W, "h": H, "window": 0.9})
        self.assertEqual(sent[-1], {"type": "camera_close", "id": "porch"})
        time.sleep(0.2)
        self.assertEqual(deck.header, {"id": "porch", "w": W, "h": H})
        self.assertTrue(deck.ended)
        # 3 s at the camera's fps cap (10, from a 20 fps source)
        self.assertGreaterEqual(len(deck.frames), 25)
        self.assertLessEqual(len(deck.frames), 35)
        img = Image.open(io.BytesIO(deck.frames[0]))
        self.assertEqual(img.size, (W, H))
        self.assertEqual(show.result, "done")
        self.assertIsNotNone(show.first_live_ms)
        self.assertEqual(ctl.shows, {})
        self.assertEqual(ctl.history[-1]["result"], "done")
        # the source lingers for a quick retrigger, then closes
        self.assertIn("camera.porch", hub.sources)
        hub.clock = lambda: time.monotonic() + CAM.LINGER_S + 1
        self.assertEqual(hub.reap(), ["camera.porch"])
        hub.stop()

    def test_retrigger_extends_and_tap_closes(self):
        ctl, hub, deck, sent = make_ctl({"porch": spec(duration=3)})
        ctl.trigger("porch", "a")
        show = ctl.shows["porch"]
        time.sleep(1.0)
        self.assertEqual(ctl.trigger("porch", "b"), "extended")
        self.assertGreater(show.extend_to, 0)
        # the deck hears about it too: the same camera_overlay again (it extends, no chime)
        self.assertEqual([m["type"] for m in sent].count("camera_overlay"), 2)
        ctl.on_deck({"type": "camera", "id": "porch", "state": "shown", "first_frame_ms": 420})
        ctl.on_deck({"type": "camera", "id": "porch", "state": "closed", "reason": "tap"})
        show.thread.join(5)
        self.assertEqual(show.deck_first_ms, 420)
        self.assertIn("tap", show.result)
        self.assertNotIn({"type": "camera_close", "id": "porch"}, sent)  # the deck closed it
        hub.stop()

    def test_snapshot_first_while_the_stream_is_cold(self):
        snap = Image.new("RGB", (1024, 1024), (90, 90, 90))
        ctl, hub, deck, _ = make_ctl({"porch": spec(duration=3)}, fps=0,
                                     snapshot=lambda e: snap)
        ctl.trigger("porch", "a")
        show = ctl.shows["porch"]
        time.sleep(0.8)
        src = hub.sources["camera.porch"]
        self.assertTrue(show.snapshot_sent)
        self.assertEqual(len(deck.frames), 1)  # the still, before any live frame
        src.fps = 10
        threading.Thread(target=src._feed, daemon=True).start()
        show.thread.join(10)
        self.assertEqual(show.result, "done")
        self.assertGreater(len(deck.frames), 10)
        hub.stop()

    def test_slow_first_stream_keeps_the_snapshot_up(self):
        """A cold start: the first live frame comes long after the snapshot (an aiortc retry).
        The deck keeps getting the still (no 'stalled'), the clip still gets its full time,
        and the deck hears the overlay again when live starts (its timer restarts)."""
        snap = Image.new("RGB", (1024, 1024), (90, 90, 90))
        ctl, hub, deck, sent = make_ctl({"porch": spec(duration=3)}, fps=0,
                                        snapshot=lambda e: snap)
        old = (CAM.FIRST_FRAME_WAIT, CAM.KEEPALIVE_S)
        CAM.FIRST_FRAME_WAIT, CAM.KEEPALIVE_S = 1.0, 0.3
        try:
            ctl.trigger("porch", "a")
            show = ctl.shows["porch"]
            time.sleep(2.0)  # past FIRST_FRAME_WAIT, inside the duration: still waiting
            self.assertTrue(show.thread.is_alive())
            stills = len(deck.frames)
            self.assertGreaterEqual(stills, 4)  # the snapshot, then again every 0.3 s
            src = hub.sources["camera.porch"]
            src.fps = 10
            threading.Thread(target=src._feed, daemon=True).start()
            show.thread.join(10)
        finally:
            CAM.FIRST_FRAME_WAIT, CAM.KEEPALIVE_S = old
        self.assertEqual(show.result, "done")
        self.assertGreater(len(deck.frames), stills + 20)  # 3 s of live after the wait
        overlays = [m for m in sent if m["type"] == "camera_overlay"]
        self.assertEqual(len(overlays), 2)  # opened, then re-sent when live started
        hub.stop()

    def test_slow_first_stream_without_snapshot_gives_up(self):
        ctl, hub, deck, sent = make_ctl({"porch": spec(duration=30, snapshot=False)}, fps=0)
        old = CAM.FIRST_FRAME_WAIT
        CAM.FIRST_FRAME_WAIT = 0.5
        try:
            ctl.trigger("porch", "a")
            ctl.shows["porch"].thread.join(5)  # nothing on screen: no point waiting 30 s
        finally:
            CAM.FIRST_FRAME_WAIT = old
        self.assertIn("no live picture", ctl.history[-1]["result"])
        hub.stop()

    def test_no_picture_gives_up(self):
        ctl, hub, deck, sent = make_ctl({"porch": spec(duration=3, snapshot=False)}, fps=0)
        old = CAM.FIRST_FRAME_WAIT
        CAM.FIRST_FRAME_WAIT = 0.5
        try:
            ctl.trigger("porch", "a")
            ctl.shows["porch"].thread.join(5)
        finally:
            CAM.FIRST_FRAME_WAIT = old
        self.assertIn("no live picture", ctl.history[-1]["result"])
        self.assertEqual(sent[-1], {"type": "camera_close", "id": "porch"})
        hub.stop()

    def test_missing_libraries_are_reported_not_raised(self):
        def boom(e, h):
            raise camdeps.CameraLibsError("pip install -r bridge/requirements-camera.txt")
        sent = []
        hub = CAM.CameraHub(lambda: ("", "", True), make_source=boom)
        ctl = CAM.CameraControl("bureau", lambda: {"porch": spec()}, sent.append,
                                lambda: CAM.DeckInfo(True, True, (480, 272)), hub,
                                lambda: None)
        ctl.trigger("porch", "a")
        ctl.shows["porch"].thread.join(5) if "porch" in ctl.shows else None
        time.sleep(0.2)
        self.assertIn("requirements-camera", ctl.history[-1]["result"])
        self.assertEqual(sent, [])  # nothing shown on the deck


class RequestFileTest(unittest.TestCase):
    def test_camera_request(self):
        calls = []
        ctl = SimpleNamespace(trigger=lambda cid, reason, manual: calls.append(
            (cid, reason, manual)) or "shown")
        br = SimpleNamespace(cameras=ctl, cfg=SimpleNamespace(device="bureau"),
                             connected=threading.Event())
        other = SimpleNamespace(cameras=ctl, cfg=SimpleNamespace(device="desirez"),
                                connected=threading.Event())
        with tempfile.TemporaryDirectory() as d:
            req = Path(d) / "play.json"
            req.write_text(json.dumps({"camera": "garage", "device": "bureau",
                                       "ts": time.time()}))
            B.DeckSettingsWatcher([br, other], None, req).check()
            self.assertFalse(req.exists())
        self.assertEqual(calls, [("garage", "test", True)])


class SourceRetryTest(unittest.TestCase):
    def test_a_failed_first_session_is_retried_quickly(self):
        """The cold start the GO 5000 hit after a bridge start: the first WebRTC session
        gets no frame in time; the source retries (1 s, then doubling) and goes live."""
        quiet_logs()
        sessions = []

        class Flaky(CAM.WebRTCSource):
            async def _session(self):
                sessions.append(time.monotonic())
                if len(sessions) == 1:
                    raise TimeoutError("no frame for 15 s")
                while not self.stopping:
                    self.put(SimpleNamespace(width=1024, height=1024))
                    await asyncio.sleep(0.05)

        hub = CAM.CameraHub(lambda: ("http://ha", "tok", True),
                            make_source=lambda e, h: Flaky(e, h))
        old = CAM.SOURCE_RETRY_S
        CAM.SOURCE_RETRY_S = 0.2
        try:
            src = hub.hold("camera.porch", "t")
            deadline = time.monotonic() + 5
            while src.seq == 0 and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            CAM.SOURCE_RETRY_S = old
        self.assertEqual(len(sessions), 2)
        self.assertGreater(src.seq, 0)
        self.assertLess(sessions[1] - sessions[0], 1.0)
        self.assertEqual(hub.sizes["camera.porch"], (1024, 1024))
        hub.stop()


class KeyRequestTest(unittest.TestCase):
    def test_camera_key_request_runs_only_camera_keys(self):
        quiet_logs()
        cfg = B.parse_config({"buttons": {
            "cam": {"type": "camera", "entity": "camera.yard"},
            "lamp": {"type": "service", "service": "light.toggle"}}})
        cfg.device = "bureau"
        got = []
        br = SimpleNamespace(cfg=cfg, connected=threading.Event(),
                             camera_key=lambda ev, a: got.append((ev.button, a.kind)))
        with tempfile.TemporaryDirectory() as d:
            req = Path(d) / "play.json"
            for key in ("cam", "lamp", "nope"):
                req.write_text(json.dumps({"camera_key": key, "ts": time.time()}))
                B.DeckSettingsWatcher([br], None, req).check()
        self.assertEqual(got, [("cam", "camera")])


class DeckInfoTest(unittest.TestCase):
    def test_from_hello(self):
        br = B.Bridge(B.Config(), SimpleNamespace(), use_adb=False)
        br.deck_hello = {"caps": {"camera": True, "screen": [800, 480]}}
        info = br.deck_info()
        self.assertEqual((info.linked, info.camera, info.screen), (False, True, (800, 480)))
        br.deck_hello = {"caps": {"screen": [0, 0]}}
        self.assertEqual((br.deck_info().camera, br.deck_info().screen), (False, None))

    def test_camera_report_line_reaches_the_control(self):
        br = B.Bridge(B.Config(), SimpleNamespace(), use_adb=False)
        got = []
        br.cameras = SimpleNamespace(on_deck=got.append)
        br._handle_line(b'{"type":"camera","id":"garage","state":"shown","first_frame_ms":300}')
        self.assertEqual(got, [{"type": "camera", "id": "garage", "state": "shown",
                                "first_frame_ms": 300}])

    def test_adb_forward_any(self):
        cfg = B.Config()
        cfg.adb_path = sys.executable  # any existing file; the runner is fake
        cfg.adb_serial = "169.254.255.1:5555"
        seen = []

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            if cmd[1:] == ["forward", "--list"]:  # other decks' forwards don't count
                return SimpleNamespace(returncode=0, stdout="169.254.255.1:5555 tcp:7070 "
                                       "tcp:7070\nOTHER tcp:40000 tcp:7071\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="51234\n", stderr="")
        self.assertEqual(B.adb_forward_any(cfg, 7071, runner=runner), 51234)
        self.assertEqual(seen[-1], ["-s", "169.254.255.1:5555", "forward", "tcp:0", "tcp:7071"])

        def runner2(cmd, **kw):  # this deck already has one: reused, no new forward
            self.assertEqual(cmd[1:], ["forward", "--list"])
            return SimpleNamespace(returncode=0, stdout="169.254.255.1:5555 tcp:45678 "
                                   "tcp:7071\n", stderr="")
        self.assertEqual(B.adb_forward_any(cfg, 7071, runner=runner2), 45678)
        with self.assertRaises(OSError):
            B.adb_forward_any(cfg, 7071, runner=lambda c, **k: SimpleNamespace(
                returncode=1, stdout="", stderr="error: device offline"))


class CamdepsTest(unittest.TestCase):
    def _wheel(self, d: Path) -> tuple[str, bytes]:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("fakepkg/__init__.py", "X = 1\n")
        return "fakepkg-1.0-py3-none-any.whl", buf.getvalue()

    def test_fetch_checks_hashes(self):
        with tempfile.TemporaryDirectory() as d:
            name, data = self._wheel(Path(d))
            good = ((name, "https://example.invalid/w", hashlib.sha256(data).hexdigest()),)

            def opener(url, timeout):
                return io.BytesIO(data)
            dest = Path(d) / "libs"
            camdeps.fetch(dest, opener=opener, wheels=good)
            self.assertTrue((dest / "fakepkg" / "__init__.py").is_file())
            bad = ((name, "https://example.invalid/w", "0" * 64),)
            dest2 = Path(d) / "libs2"
            with self.assertRaises(camdeps.CameraLibsError):
                camdeps.fetch(dest2, opener=opener, wheels=bad)
            self.assertFalse(dest2.exists())

    def test_pins_match_requirements_file(self):
        req = (HERE.parent / "requirements-camera.txt").read_text(encoding="utf-8")
        for name, url, sha in camdeps.WHEELS:
            self.assertIn(f"--hash=sha256:{sha}", req, name)
            self.assertTrue(url.startswith("https://files.pythonhosted.org/"), name)
            self.assertTrue(url.endswith("/" + name), name)


if __name__ == "__main__":
    unittest.main()
