"""The deck's sound volume: the "volume" report and settings.volume (docs/protocol.md),
status.json, the tray's one-shot request and tooltip text, and the slider in deckrender
(kept in sync with MainActivity.java / Volume.java). Fixtures and the mock deck only."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import backlight as BL  # noqa: E402
import bridge as B  # noqa: E402
import i18n  # noqa: E402
from mock_device import MockDevice  # noqa: E402
from test_bridge import HELLO, free_port, office_cfg, quiet_logs, wait_until  # noqa: E402
from navdeck_host import sounds as snd  # noqa: E402
from navdeck_host import status  # noqa: E402

try:
    import deckrender as R
except ImportError:  # Pillow missing
    R = None

JAVA_DIR = HERE.parent.parent / "apps" / "android" / "src" / "com" / "navdeck"


def java_const(text: str, name: str) -> float:
    m = re.search(rf"\b{name}\s*=\s*(0x[0-9A-Fa-f]+|[0-9.]+f?)", text)
    if m is None:
        raise AssertionError(f"{name} not found in the Java source")
    v = m.group(1).rstrip("f")
    return int(v, 16) if v.startswith("0x") else float(v)


class ParseTests(unittest.TestCase):
    def test_report(self):
        r = B.parse_report(b'{"type":"volume","level":60}')
        self.assertEqual(r, {"type": "volume", "level": 60})
        self.assertEqual(B.parse_volume(r, at=5.0), {"level": 60, "at": 5.0})
        self.assertEqual(B.parse_volume({"level": 250})["level"], 100)
        self.assertEqual(B.parse_volume({"level": -3})["level"], 0)
        self.assertIsNone(B.parse_volume({"level": "loud"}))
        self.assertIsNone(B.parse_volume({"level": True}))
        self.assertIsNone(B.parse_report(b'{"type":"volume",'))

    def test_volume_level(self):
        self.assertEqual(B.volume_level(59.6), 60)
        self.assertIsNone(B.volume_level(None))
        self.assertIsNone(B.volume_level(False))

    def test_hello_settings_volume_kept(self):
        h = B.parse_hello(json.dumps({**HELLO, "settings": {**HELLO["settings"], "volume": 45}}))
        self.assertEqual(h["settings"]["volume"], 45)


class LinkTests(unittest.TestCase):
    """Bridge <-> mock deck: the deck's report, a one-shot set, never Home Assistant."""

    def setUp(self):
        quiet_logs()
        self.port = free_port()
        self.dev = MockDevice(port=self.port, quiet=True,
                              hello={**HELLO, "settings": {**HELLO["settings"], "volume": 60}}
                              ).start()
        self.addCleanup(self.dev.close)
        cfg = office_cfg()
        cfg.port = self.port
        cfg.backoff_min, cfg.backoff_max = 0.05, 0.2
        cfg.resend_interval = 0
        cfg.heartbeat_interval = 0
        self.submitted = []
        self.disp = B.Dispatcher(B.Mapper(cfg), B.HAClient(cfg, None, dry_run=True))
        self.disp.submit = self.submitted.append  # nothing may reach Home Assistant
        self.bridge = B.Bridge(cfg, self.disp, use_adb=False)
        self.t = threading.Thread(target=self.bridge.run, daemon=True)
        self.t.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.bridge.stop()
        self.t.join(3)

    def settings_msgs(self):
        return [m for m in self.dev.received if m.get("type") == "settings"]

    def test_hello_then_report_reach_status(self):
        self.assertTrue(wait_until(lambda: self.bridge.deck_volume is not None))
        self.assertEqual(self.bridge.deck_volume["level"], 60)  # from the hello
        self.dev.send_line('{"type":"volume","level":35}')  # the deck's slider
        self.assertTrue(wait_until(lambda: self.bridge.deck_volume["level"] == 35))
        sf = B.StatusFile(Path("unused.json"), self.bridge, lambda: "ok",
                          decks=[("office", self.bridge, lambda: "ok", None)])
        snap = sf.snapshot()
        self.assertEqual(snap["volume"]["level"], 35)
        self.assertEqual(snap["devices"]["office"]["volume"]["level"], 35)
        self.assertEqual(status.deck_volume(snap), 35)
        self.assertEqual(self.submitted, [])

    def test_set_volume_is_one_shot_and_never_ha(self):
        self.assertTrue(wait_until(lambda: self.bridge.connected.is_set()))
        self.assertTrue(wait_until(lambda: self.bridge.set_volume(42)))
        self.assertTrue(wait_until(lambda: self.dev.volume == 42))
        self.assertIn({"type": "settings", "volume": 42}, self.settings_msgs())
        # the mock deck reports it back, like the real one
        self.assertTrue(wait_until(lambda: (self.bridge.deck_volume or {}).get("level") == 42))
        self.assertFalse(self.bridge.set_volume("loud"))
        # a reconnect does not repeat it (the deck keeps its level; its slider may move it)
        n = len(self.settings_msgs())
        self.dev.drop()
        self.assertTrue(wait_until(lambda: self.bridge.connections >= 2))
        self.assertFalse(any("volume" in m for m in self.settings_msgs()[n:]))
        self.assertEqual(self.submitted, [])


class WatcherTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.play = Path(d.name) / "play_sound.json"
        self.now = 1000.0
        self.vol_a, self.vol_b, self.played = [], [], []
        a = SimpleNamespace(set_sound_settings=lambda s: None, set_volume=self.vol_a.append,
                            play_sound=self.played.append)
        b = SimpleNamespace(set_sound_settings=lambda s: None, set_volume=self.vol_b.append,
                            play_sound=self.played.append)
        self.w = B.DeckSettingsWatcher([a, b], None, self.play, clock=lambda: self.now)

    def test_volume_request_goes_to_every_deck_once(self):
        snd.request_volume(self.play, 55, now=self.now - 1)
        self.w.check()
        self.w.check()
        self.assertEqual((self.vol_a, self.vol_b), ([55], [55]))
        self.assertEqual(self.played, [])
        self.assertFalse(self.play.exists())

    def test_stale_volume_request_is_dropped(self):
        snd.request_volume(self.play, 55, now=self.now - 60)
        self.w.check()
        self.assertEqual(self.vol_a, [])

    def test_request_file_clamps(self):
        snd.request_volume(self.play, 140, now=1.0)
        self.assertEqual(json.loads(self.play.read_text(encoding="utf-8")),
                         {"volume": 100, "ts": 1.0})

    def test_settings_json_volume_is_not_pushed(self):
        """settings.json is re-read on every change and on reconnect: a volume there would
        undo the deck's slider, so it is not a settings key."""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            p.write_text(json.dumps({"volume": 10}), encoding="utf-8")
            br = SimpleNamespace(set_sound_settings=lambda s: None, set_volume=self.vol_a.append)
            B.DeckSettingsWatcher(br, p, None).check()
        self.assertEqual(self.vol_a, [])


class TrayTextTests(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en")
        self.addCleanup(i18n.set_language, i18n.DEFAULT_LANG)

    def doc(self, power=None, volume=None):
        dev = {"link": True, "ha": "ok"}
        if power is not None:
            dev["power"] = {**power, "live": True}
        if volume is not None:
            dev["volume"] = {"level": volume, "at": 1.0}
        return {"ts": 1.0, "link": True, "ha": "ok", "devices": {"office": dev}}

    def test_tooltip_line(self):
        usb = {"on_battery": False, "low": False, "plugged": "usb", "status": "full",
               "level": 100}
        self.assertEqual(status.power_line(self.doc(power=usb, volume=60)),
                         "Deck: USB power, 100 %, volume 60%")
        self.assertEqual(status.power_line(self.doc(volume=60)), "Deck volume: 60%")
        self.assertEqual(status.power_line(self.doc()), "")
        i18n.set_language("nl")
        self.assertEqual(status.power_line(self.doc(volume=60)), "Volume toestel: 60%")

    def test_deck_volume(self):
        self.assertIsNone(status.deck_volume(None))
        self.assertIsNone(status.deck_volume({"volume": None}))
        self.assertEqual(status.deck_volume({"volume": {"level": 70}}), 70)
        self.assertIsNone(status.deck_volume({"volume": {"level": True}}))

    def test_strings_in_both_languages(self):
        for key in ("snd_volume", "snd_volume_hint", "snd_volume_unknown", "pw_line_volume",
                    "vol_line", "ed_fader"):
            for lang in ("en", "nl"):
                self.assertTrue(i18n.tr(key, lang, level=1), (key, lang))


class ProtocolDocTests(unittest.TestCase):
    def test_documented(self):
        doc = (HERE.parent.parent / "docs" / "protocol.md").read_text(encoding="utf-8")
        self.assertIn('{"type":"volume","level":60}', doc)
        self.assertIn('"volume"', doc)


class JavaTests(unittest.TestCase):
    """The deck side, read from the source (the Java tests run in CI's deck-app job)."""

    def setUp(self):
        self.main = (JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
        self.vol = (JAVA_DIR / "Volume.java").read_text(encoding="utf-8")
        self.sounds = (JAVA_DIR / "Sounds.java").read_text(encoding="utf-8")

    def test_default_and_click_player(self):
        self.assertEqual(java_const(self.vol, "DEFAULT"), 60)
        # quick taps: ONE prepared click player, restarted per tap (a new AudioTrack per click
        # can't open the GO 5000's codec while the last one holds it, see Sounds.java)
        self.assertNotIn("new SoundPool", self.sounds)
        self.assertIn("clickPlayer.seekTo(0);", self.sounds)

    def test_light_top_follows_row_zero(self):
        self.assertIn("float lightTop() { return keyY(0) * scale(); }", self.main)


class BrightnessTests(unittest.TestCase):
    """The sun's fader sets the deck's normal level: the deck owns it, the bridge sends a tray
    change of ``bright`` once and keeps the deck's report."""

    def setUp(self):
        self.sent = []
        self.c = BL.BacklightControl(lambda m: self.sent.append(m) or True)

    def test_bright_is_one_shot(self):
        self.c.set_settings(BL.settings_from({"backlight_bright": 70}))
        self.assertNotIn("bright", self.sent[-1], "startup: the deck keeps its own level")
        self.c.set_settings(BL.settings_from({"backlight_bright": 40}))
        self.assertEqual(self.sent[-1]["bright"], 40, "a tray change goes out once")
        self.c.on_connect()
        self.assertNotIn("bright", self.sent[-1], "never again on a reconnect")
        n = len(self.sent)
        self.c.check()
        self.assertEqual(len(self.sent), n, "nothing new: nothing sent")
        self.c.set_settings(BL.settings_from({"backlight_bright": 40, "backlight_dim": 5}))
        self.assertNotIn("bright", self.sent[-1], "other keys changed, bright didn't")

    def test_pending_bright_waits_for_a_link(self):
        linked = []
        c = BL.BacklightControl(lambda m: bool(linked) and (self.sent.append(m) or True))
        c.set_settings(BL.settings_from({}))
        c.set_settings(BL.settings_from({"backlight_bright": 30}))
        self.assertEqual(self.sent, [])
        linked.append(True)
        c.on_connect()
        self.assertEqual(self.sent[-1]["bright"], 30)

    def test_screen_report_bright(self):
        self.assertEqual(BL.parse_screen({"level": 80, "reason": "awake", "bright": 80})["bright"],
                         80)
        self.assertNotIn("bright", BL.parse_screen({"level": 80, "reason": "awake"}))
        st = {"link": True, "devices": {"office": {"screen": {"level": 50, "bright": 50}}}}
        self.assertEqual(status.deck_bright(st), 50)
        self.assertIsNone(status.deck_bright({"screen": {"level": 50}}))
        self.assertIsNone(status.deck_bright(None))

    def test_java_floor(self):
        bl = (JAVA_DIR / "Backlight.java").read_text(encoding="utf-8")
        self.assertEqual(java_const(bl, "MIN_BRIGHT"), R.MIN_BRIGHT if R else 10)
        self.assertGreater(java_const(bl, "MIN_BRIGHT"), 0)


@unittest.skipIf(R is None, "Pillow not installed")
class RenderTests(unittest.TestCase):
    def test_constants_match_the_deck_app(self):
        main = (JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
        fader = (JAVA_DIR / "Fader.java").read_text(encoding="utf-8")
        for name in ("VOLUME_ACCENT", "BRIGHT_ACCENT", "FADER_SCRIM", "FADER_TRACK",
                     "STRIP_ICON", "STRIP_ICON_STEP", "STRIP_ICON_BOTTOM"):
            self.assertEqual(java_const(main, name), getattr(R, name), name)
        for name in ("LABEL_H", "ICON_H", "TRACK_W", "RADIUS", "HIT"):
            self.assertEqual(java_const(fader, name), getattr(R, "FADER_" + name), name)
        self.assertEqual(java_const(fader, "CLOSE_MS"), 5000)
        vol = (JAVA_DIR / "Volume.java").read_text(encoding="utf-8")
        self.assertEqual(java_const(vol, "DEFAULT"), R.DEFAULT_VOLUME)
        self.assertIn('STRIP_ICONS = { "volume_up", "light_mode" }', main)
        self.assertEqual(R.STRIP_ICONS, ("volume_up", "light_mode"))
        for icon in R.STRIP_ICONS:  # shipped to the deck as assets
            self.assertTrue((R.ICONS_DIR / f"{icon}.png").is_file(), icon)

    def test_light_aligned_with_row_zero_at_any_scale(self):
        for screen in ((480, 272), (800, 480), (1024, 600)):
            geo = R.Geometry(screen[0], screen[1], 3, 5)
            self.assertAlmostEqual(geo.light_top(), geo.key_box(0, 0)[1], msg=screen)

    def test_strip_icons_go5000(self):
        geo = R.Geometry(480, 272, 3, 5)
        self.assertEqual((geo.strip_icon_cy(0), geo.strip_icon_cy(1)), (195.0, 241.0))
        self.assertEqual(geo.strip_icon_at(460, 195), 0)
        self.assertEqual(geo.strip_icon_at(460, 241), 1)
        self.assertEqual(geo.strip_icon_at(430, 195), -1)  # a key
        self.assertEqual(geo.strip_icon_at(460, 40), -1)   # the light
        self.assertTrue(geo.in_light(460, 40))

    def test_strip_scales_with_the_grid(self):
        # the strip is LIGHT_STRIP design units, so a 1920x1200 tablet is the GO 5000 x 4
        geo = R.Geometry(1920, 1200, 3, 5)
        self.assertEqual(geo.scale, 4.0)
        self.assertEqual((geo.strip_icon_cy(0), geo.strip_icon_cy(1)), (780.0, 964.0))
        self.assertEqual(geo.light_cx(), 1840.0)
        self.assertTrue(geo.in_light(1900, (8 + 20 + 12) * 4))
        self.assertFalse(geo.in_light(1900, (8 + 20 + 12) * 4 + 1))
        self.assertEqual(geo.strip_icon_at(1840, 780 + 23 * 4), 0)
        self.assertTrue(geo.in_banner(R.BANNER_HEIGHT * 4))
        f = geo.strip_fader("volume", 0.5)
        self.assertEqual((f.left, f.top, f.right, f.bottom), (1472.0, 32.0, 1760.0, 1040.0))
        self.assertEqual(f.track(), (1556.0, 136.0, 1676.0, 920.0))
        self.assertTrue(f.contains(1472 - 40, 500))
        self.assertFalse(f.contains(1472 - 41, 500))
        self.assertAlmostEqual(R.Geometry(800, 480, 3, 5).scale, 800 / 480)
        # and the GO 5000 itself is untouched: scale 1, every strip size as designed
        g1 = R.Geometry(480, 272, 3, 5)
        self.assertEqual(g1.scale, 1.0)
        self.assertEqual(g1.strip_fader("volume", 0.5).track(), (389.0, 34.0, 419.0, 230.0))
        main = (JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("Math.min(getWidth() / (gridW() + LIGHT_STRIP), getHeight() / gridH())",
                      main)
        self.assertIn("(STRIP_ICON_BOTTOM + (last - i) * STRIP_ICON_STEP) * scale()", main)
        fader = (JAVA_DIR / "Fader.java").read_text(encoding="utf-8")
        self.assertIn("return top + LABEL_H * scale;", fader)

    def test_fly_out_fader(self):
        geo = R.Geometry(480, 272, 3, 5)
        f = geo.strip_fader("volume", 0.6)
        self.assertEqual((f.left, f.top, f.right, f.bottom), (368.0, 8.0, 440.0, 260.0))
        self.assertEqual(f.percent, 60)
        self.assertTrue(f.contains(404, 130))
        self.assertFalse(f.contains(300, 130))
        for v in (0.0, 0.25, 0.5, 1.0):
            f.value = v
            self.assertAlmostEqual(f.value_at(f.fill_top()), v)
        f.value = 0.5
        self.assertTrue(f.drag(f.track()[1]))
        self.assertEqual(f.percent, 100)
        f.release()
        self.assertFalse(f.dragging)
        b = geo.strip_fader("brightness", 0.0)
        self.assertEqual(b.percent, R.MIN_BRIGHT, "never below the floor")
        b.drag(b.bottom + 50)
        self.assertEqual(b.percent, R.MIN_BRIGHT)

    def test_icons_and_open_fader_are_drawn(self):
        spec = {"rows": 3, "cols": 5, "items": []}
        geo = R.Geometry(480, 272, 3, 5)
        caps = {"screen": [480, 272]}
        img = R.render(spec, R.DeckState(), caps, zoom=1, supersample=1)
        cx = round(geo.light_cx())
        icon_px = [img.getpixel((x, y)) for x in range(cx - 8, cx + 9)
                   for y in range(180, 200)]
        self.assertTrue(any(sum(p) > 300 for p in icon_px), "speaker drawn")
        f = geo.strip_fader("volume", 1.0)
        img = R.render(spec, R.DeckState(fader=f), caps, zoom=1, supersample=1)
        r, g, b = img.getpixel((404, 140))
        self.assertGreater(b, 100, "full fader: accent fill")
        self.assertLess(sum(img.getpixel((100, 140))), 60, "scrim over the grid")
        f0 = geo.strip_fader("volume", 0.0)
        img0 = R.render(spec, R.DeckState(fader=f0), caps, zoom=1, supersample=1)
        self.assertLess(img0.getpixel((404, 140))[2], 80, "empty fader: no fill")


if __name__ == "__main__":
    unittest.main()
