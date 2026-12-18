"""Deck backlight + power: settings, the night schedule, the backlight key action, the deck's
power/screen reports, status.json, the tray's power line and toasts. Fixtures only."""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import backlight as BL  # noqa: E402
import bridge as B  # noqa: E402
import i18n  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402
from mock_device import MockDevice  # noqa: E402
from test_bridge import cfg_from, free_port, office_cfg, quiet_logs  # noqa: E402
from test_layouts import FIXTURE_LAYOUTS  # noqa: E402
from navdeck_host import settings as settings_mod  # noqa: E402
from navdeck_host import status  # noqa: E402


def at(h: int, m: int = 0) -> dt.datetime:
    return dt.datetime(2026, 11, 30, h, m)


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        s = BL.settings_from({})
        self.assertEqual(s, BL.BacklightSettings())
        self.assertTrue(s.idle)
        self.assertEqual((s.idle_min, s.dim, s.bright, s.night), (10.0, 20, 100, "off"))

    def test_clamping_and_bad_values(self):
        s = BL.settings_from({"backlight_dim": 250, "backlight_bright": 0,
                              "backlight_idle_min": -3, "backlight_night": "always",
                              "backlight_night_start": "25:00", "backlight_night_end": "6:30",
                              "backlight_night_level": "dark", "backlight_idle": False,
                              "backlight_low_battery_dim": 0})
        self.assertEqual(s.dim, 100)
        self.assertEqual(s.bright, 10)  # never 0 while awake
        self.assertEqual(s.idle_min, 10.0)
        self.assertEqual(s.night, "off")
        self.assertEqual(s.night_start, "22:00")
        self.assertEqual(s.night_end, "06:30")
        self.assertEqual(s.night_level, 5)
        self.assertFalse(s.idle)
        self.assertTrue(s.low_battery_dim)  # only False turns it off
        self.assertEqual(BL.settings_from("nonsense"), BL.BacklightSettings())

    def test_message(self):
        s = BL.settings_from({"backlight_idle_min": 2.5, "backlight_dim": 0})
        self.assertEqual(BL.backlight_message(s, True),
                         {"type": "backlight", "idle": True, "idle_s": 150, "dim": 0,
                          "bright": 100, "night": True, "night_level": 5,
                          "low_battery_dim": True})

    def test_command(self):
        self.assertEqual(BL.command_message(0, False), {"type": "backlight_set", "level": 0})
        self.assertEqual(BL.command_message(None, True),
                         {"type": "backlight_set", "toggle": True, "level": 0})
        self.assertEqual(BL.command_message(30, True),
                         {"type": "backlight_set", "toggle": True, "level": 30})
        self.assertEqual(BL.command_message(None, False), {"type": "backlight_set"})

    def test_tray_settings_validate_like_the_bridge(self):
        s = settings_mod.Settings(backlight_dim=500, backlight_night="sun",
                                  battery_warn_pct=0).validated()
        self.assertEqual(s.backlight_dim, 100)
        self.assertEqual(s.backlight_night, "sun")
        self.assertEqual(s.battery_warn_pct, 1)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            settings_mod.save(p, settings_mod.Settings())
            raw = json.loads(p.read_text(encoding="utf-8"))
            # the bridge reads the very same file (--deck-settings)
            self.assertEqual(BL.settings_from(raw), BL.BacklightSettings())
            self.assertEqual(settings_mod.load(p), settings_mod.Settings())


class NightTests(unittest.TestCase):
    def test_window(self):
        self.assertTrue(BL.in_window(dt.time(23, 0), "22:00", "07:00"))
        self.assertTrue(BL.in_window(dt.time(3, 0), "22:00", "07:00"))
        self.assertFalse(BL.in_window(dt.time(7, 0), "22:00", "07:00"))
        self.assertTrue(BL.in_window(dt.time(22, 0), "22:00", "07:00"))
        self.assertFalse(BL.in_window(dt.time(12, 0), "22:00", "07:00"))
        self.assertTrue(BL.in_window(dt.time(13, 0), "12:00", "14:00"))
        self.assertFalse(BL.in_window(dt.time(14, 0), "12:00", "14:00"))
        self.assertFalse(BL.in_window(dt.time(13, 0), "12:00", "12:00"))

    def test_modes(self):
        off = BL.settings_from({})
        timed = BL.settings_from({"backlight_night": "time"})
        sun = BL.settings_from({"backlight_night": "sun"})
        self.assertFalse(BL.is_night(off, "below_horizon", at(23)))
        self.assertTrue(BL.is_night(timed, None, at(23)))
        self.assertFalse(BL.is_night(timed, "below_horizon", at(12)))  # time ignores the sun
        self.assertTrue(BL.is_night(sun, "below_horizon", at(12)))
        self.assertFalse(BL.is_night(sun, "above_horizon", at(23)))
        # no sun state (yet): the time window decides
        self.assertTrue(BL.is_night(sun, None, at(23)))
        self.assertFalse(BL.is_night(sun, "unavailable", at(12)))


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.linked = True
        self.now = at(12)
        self.c = BL.BacklightControl(lambda m: self.linked and (self.sent.append(m) or True),
                                     now=lambda: self.now)

    def test_nothing_without_tray_settings(self):
        self.c.on_connect()
        self.c.check()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.c.entities(), [])

    def test_connect_change_and_dedupe(self):
        self.c.set_settings(BL.settings_from({}))
        self.assertEqual(len(self.sent), 1)
        self.c.check()
        self.assertEqual(len(self.sent), 1, "unchanged: not resent")
        self.c.on_connect()
        self.assertEqual(len(self.sent), 2, "every connect gets it")
        self.c.set_settings(BL.settings_from({"backlight_dim": 0}))
        self.assertEqual(self.sent[-1]["dim"], 0)

    def test_no_link_retries_later(self):
        self.linked = False
        self.c.set_settings(BL.settings_from({}))
        self.assertEqual(self.sent, [])
        self.linked = True
        self.c.check()
        self.assertEqual(len(self.sent), 1)

    def test_time_window_flips_on_tick(self):
        self.c.set_settings(BL.settings_from({"backlight_night": "time"}))
        self.assertFalse(self.sent[-1]["night"])
        self.now = at(22, 1)
        self.c.check()
        self.assertTrue(self.sent[-1]["night"])
        self.now = at(7, 0)
        self.c.check()
        self.assertFalse(self.sent[-1]["night"])
        self.assertEqual(len(self.sent), 3)

    def test_sun(self):
        self.c.set_settings(BL.settings_from({"backlight_night": "sun"}))
        self.assertEqual(self.c.entities(), ["sun.sun"])
        self.c.on_states({"sun.sun": {"state": "below_horizon"}})
        self.assertTrue(self.sent[-1]["night"])
        # an HA outage (empty or unavailable update) keeps the last sun state
        self.c.on_states({})
        self.c.on_states({"sun.sun": {"state": "unavailable"}})
        self.c.on_states({"sun.sun": None})
        self.assertTrue(self.sent[-1]["night"])
        self.c.on_states({"sun.sun": {"state": "above_horizon"}})
        self.assertFalse(self.sent[-1]["night"])
        self.c.set_settings(BL.settings_from({}))
        self.assertEqual(self.c.entities(), [])

    def test_poller_watches_the_extra_entities(self):
        cfg = office_cfg()
        p = B.StatePoller(lambda: cfg, None, lambda v: None)
        base = B.watched_entities(cfg)
        self.assertEqual(p.entities(cfg), base)
        p.extra_entities = lambda: ["sun.sun", base[0]]
        self.assertEqual(p.entities(cfg), base + ["sun.sun"])
        got = []
        p.on_states = got.append
        p._publish(cfg, {"sun.sun": {"state": "below_horizon"}})
        self.assertEqual(got, [{"sun.sun": {"state": "below_horizon"}}])


class ReportTests(unittest.TestCase):
    def test_parse_power(self):
        p = BL.parse_power({"type": "power", "on_battery": False, "low": False, "plugged": "usb",
                            "status": "full", "level": 100, "voltage_mv": 4151, "ts": 1}, at=5)
        self.assertEqual(p, {"on_battery": False, "low": False, "plugged": "usb",
                             "status": "full", "level": 100, "voltage_mv": 4151, "at": 5})
        q = BL.parse_power({"plugged": "none", "level": -1, "voltage_mv": "x"}, at=5)
        self.assertTrue(q["on_battery"])  # derived when the deck didn't say
        self.assertIsNone(q["level"])
        self.assertIsNone(q["voltage_mv"])
        self.assertEqual(BL.parse_power({"level": 250}, at=1)["level"], 100)
        self.assertEqual(BL.describe_power(p), "usb/full 100%")

    def test_parse_screen(self):
        self.assertEqual(BL.parse_screen({"level": 20, "reason": "idle"}, at=3),
                         {"level": 20, "reason": "idle", "at": 3})

    def test_parse_report(self):
        self.assertEqual(B.parse_report(b'{"type":"power","level":5}')["level"], 5)
        self.assertEqual(B.parse_report(b'{"type":"screen","level":5}')["type"], "screen")
        self.assertIsNone(B.parse_report(b'{"type":"hello"}'))
        self.assertIsNone(B.parse_report(b'{"type":"power",'))
        self.assertIsNone(B.parse_report(b'{"button":"x","event":"press"}'))


class ActionTests(unittest.TestCase):
    def test_parse(self):
        a = B._parse_action({"type": "backlight", "level": 0}, "b")
        self.assertEqual((a.kind, a.level, a.toggle), ("backlight", 0, False))
        self.assertEqual(a.describe(), "backlight level 0")
        t = B._parse_action({"type": "backlight", "toggle": True}, "b")
        self.assertEqual((t.level, t.toggle), (None, True))
        self.assertEqual(t.describe(), "backlight toggle")
        self.assertEqual(B._parse_action({"type": "backlight"}, "b").describe(), "backlight wake")
        for bad in ({"level": 101}, {"level": "dark"}, {"level": True}, {"toggle": "yes"}):
            with self.assertRaises(B.ConfigError):
                B._parse_action({"type": "backlight", **bad}, "b")
        with self.assertRaisesRegex(B.ConfigError, "backlight"):
            B._parse_action({"type": "nope"}, "b")

    def test_dispatcher_never_calls_ha(self):
        cfg = cfg_from('[buttons.off]\ntype = "backlight"\nlevel = 0\n')

        class NoHA:
            def call(self, *a):
                raise AssertionError("backlight must never reach HA")

        d = B.Dispatcher(B.Mapper(cfg), NoHA())
        got = []
        d.backlight = got.append
        d.submit(B.Event("off", "press"))
        self.assertEqual([a.level for a in got], [0])
        self.assertTrue(d.q.empty())
        d.backlight = None
        d.submit(B.Event("off", "press"))  # no link wiring: dropped quietly
        self.assertTrue(d.q.empty())

    def test_layout_key(self):
        raw = tomllib.loads((FIXTURE_LAYOUTS / "alpha.toml").read_text(encoding="utf-8"))
        raw["buttons"]["screen"] = {"row": 2, "col": 4, "label": "Screen off", "icon": "power",
                                    "type": "backlight", "level": 0}
        lay = L.parse_layout(raw, "alpha")
        self.assertFalse([w for w in lay.warnings if "screen" in w], lay.warnings)
        self.assertEqual(L.parse_layout(tomllib.loads(L.format_layout(lay)), "alpha").raw,
                         lay.raw, "round-trips through fmt")
        cfg = E.demo_config(lay, "en")
        act = cfg.buttons["screen"].actions["press"]
        self.assertEqual((act.kind, act.level), ("backlight", 0))
        # the layout editor shows it, never calls HA
        demo = E.Demo(cfg, client_factory=None, reader_factory=None)
        res = demo.press("screen")
        self.assertEqual(res.outcome, "backlight")
        self.assertEqual(res.call, {"kind": "backlight", "level": 0, "toggle": False})
        tr = lambda k, **f: i18n.tr(k, "en", **f)  # noqa: E731
        self.assertIn("brightness 0", E.describe_call(res.call, tr))
        self.assertIn("toggle", E.describe_call({"kind": "backlight", "level": None,
                                                 "toggle": True}, tr))
        self.assertIn(("level", "int"), E.FIELDS["buttons"])
        self.assertIn("backlight", dict(E.FIELDS["buttons"])["type"])


class LinkTests(unittest.TestCase):
    """Bridge <-> mock deck: backlight on connect, backlight_set on a key, power reports."""

    def setUp(self):
        quiet_logs()
        self.port = free_port()
        self.dev = MockDevice(port=self.port, quiet=True).start()
        self.addCleanup(self.dev.close)
        cfg = office_cfg()
        cfg.port = self.port
        cfg.backoff_min, cfg.backoff_max = 0.05, 0.2
        cfg.resend_interval = 0
        cfg.buttons["screen_off"] = B.ButtonMapping({"press": B.Action("backlight", level=0)})
        self.disp = B.Dispatcher(B.Mapper(cfg), B.HAClient(cfg, None, dry_run=True))
        self.disp.start()
        self.bridge = B.Bridge(cfg, self.disp, use_adb=False)
        self.disp.backlight = self.bridge.backlight_command
        self.bridge.backlight.set_settings(BL.settings_from({"backlight_dim": 10}))
        self.t = threading.Thread(target=self.bridge.run, daemon=True)
        self.t.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.bridge.stop()
        self.t.join(3)
        self.disp.stop()

    def wait(self, pred, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def of_type(self, t):
        return [m for m in self.dev.received if m.get("type") == t]

    def test_backlight_on_connect_and_key(self):
        self.assertTrue(self.wait(lambda: self.of_type("backlight")))
        self.assertEqual(self.of_type("backlight")[0]["dim"], 10)
        self.assertTrue(self.wait(lambda: self.bridge.connected.is_set()))
        self.dev.send_event("screen_off", "press")
        self.assertTrue(self.wait(lambda: self.of_type("backlight_set")))
        self.assertEqual(self.of_type("backlight_set"), [{"type": "backlight_set", "level": 0}])
        # reconnect: the settings again (the deck may have restarted)
        self.dev.drop()
        self.assertTrue(self.wait(lambda: len(self.of_type("backlight")) == 2))

    def test_power_report_and_status(self):
        self.assertTrue(self.wait(lambda: self.bridge.connected.is_set()))
        self.dev.send_line('{"type":"power","on_battery":true,"low":false,"plugged":"none",'
                           '"status":"discharging","level":57,"voltage_mv":3900,"ts":1}')
        self.dev.send_line('{"type":"screen","level":20,"reason":"idle"}')
        self.assertTrue(self.wait(lambda: self.bridge.deck_screen is not None))
        self.assertEqual(self.bridge.deck_power["level"], 57)
        sf = B.StatusFile(Path("unused.json"), self.bridge, lambda: "ok",
                          decks=[("office", self.bridge, lambda: "ok", None)])
        snap = sf.snapshot()
        self.assertEqual(snap["power"]["level"], 57)
        self.assertTrue(snap["power"]["live"])
        self.assertEqual(snap["devices"]["office"]["screen"]["reason"], "idle")
        # link lost: the last report stays, no longer live
        self.dev.close()
        self.assertTrue(self.wait(lambda: not self.bridge.connected.is_set()))
        snap = sf.snapshot()
        self.assertFalse(snap["power"]["live"])
        self.assertEqual(snap["power"]["level"], 57)


class DeckSettingsWatcherTests(unittest.TestCase):
    def test_backlight_keys_pushed_from_the_tray_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            p.write_text(json.dumps({"backlight_dim": 33, "backlight_night": "time"}),
                         encoding="utf-8")
            got = []
            br = SimpleNamespace(set_sound_settings=lambda s: None,
                                 backlight=SimpleNamespace(set_settings=got.append))
            B.DeckSettingsWatcher(br, p, None).check()
            self.assertEqual((got[0].dim, got[0].night), (33, "time"))


def status_doc(link=True, power=None, screen=None, live=True):
    st = {"ts": 100.0, "link": link, "ha": "ok"}
    if power is not None:
        st["devices"] = {"office": {"link": link, "ha": "ok",
                                    "power": {**power, "live": live}, "screen": screen}}
    return st


USB = {"on_battery": False, "low": False, "plugged": "usb", "status": "full", "level": 100}
BATT = {"on_battery": True, "low": False, "plugged": "none", "status": "discharging", "level": 57}
LOW = {**BATT, "level": 15, "low": True}


class TrayPowerTests(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en")
        self.addCleanup(i18n.set_language, i18n.DEFAULT_LANG)

    def test_power_line(self):
        self.assertEqual(status.power_line(status_doc()), "")
        self.assertEqual(status.power_line(status_doc(power=USB,
                                                      screen={"level": 20, "reason": "idle"})),
                         "Deck: USB power, 100 %, screen 20")
        self.assertEqual(status.power_line(status_doc(power=BATT)), "⚠ Deck: on battery, 57 %")
        self.assertEqual(status.power_line(status_doc(link=False, power=USB, live=False)),
                         "Deck last seen: USB power, 100 %")

    def test_link_lost_after_a_report_says_unplugged(self):
        s = status.evaluate(status_doc(link=False, power=USB, live=False), 100, 10)
        self.assertEqual(s.state, "red")
        self.assertIn("may be unplugged", s.detail)
        self.assertEqual(status.evaluate(status_doc(link=False), 100, 10).detail,
                         i18n.tr("st_no_device"))
        tip = s.tooltip(extra="Deck last seen: USB power, 100 %\nDeck app 1a2b")
        self.assertLessEqual(len(tip), 127)

    def test_toasts_once_per_episode(self):
        w = status.PowerWarner()
        self.assertEqual(w.update(status_doc(power=USB), 20), [])
        first = w.update(status_doc(power=BATT), 20)
        self.assertEqual([t for t, _ in first], ["NavDeck: deck on battery"])
        self.assertEqual(w.update(status_doc(power=BATT), 20), [], "not every poll")
        low = w.update(status_doc(power=LOW), 20)
        self.assertEqual([t for t, _ in low], ["NavDeck: deck battery low"])
        self.assertEqual(w.update(status_doc(power=LOW), 20), [])
        # link drop and reconnect while still on battery: no repeat
        self.assertEqual(w.update(status_doc(link=False, power=LOW, live=False), 20), [])
        self.assertEqual(w.update(status_doc(power=LOW), 20), [])
        # back on USB, then unplugged again: a new episode
        self.assertEqual(w.update(status_doc(power=USB), 20), [])
        self.assertEqual(len(w.update(status_doc(power=LOW), 20)), 2)

    def test_stale_report_is_not_news(self):
        w = status.PowerWarner()
        self.assertEqual(w.update(status_doc(power=BATT, live=False), 20), [])
        self.assertEqual(w.update(status_doc(link=False, power=BATT), 20), [])

    def test_threshold(self):
        w = status.PowerWarner()
        self.assertEqual(len(w.update(status_doc(power=BATT), 60)), 2, "57 % <= 60 %")


if __name__ == "__main__":
    unittest.main()
