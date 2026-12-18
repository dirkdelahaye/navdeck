"""Tests for the NavDeck -> Home Assistant bridge.

Run from the bridge/ folder:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import io
import json
import logging
import os
import socket
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
from fake_ha import FakeHA  # noqa: E402
from mock_device import MockDevice  # noqa: E402

TEST_TOKEN = "unit-test-token-0123456789"

BASIC_TOML = """
[bridge]
backoff_min = 0.05
backoff_max = 0.2
[homeassistant]
url = "http://ha.example:8123/"
[buttons.b1]
type = "service"
service = "light.toggle"
data = { entity_id = "light.kitchen" }
cooldown = 1.0
[buttons.b2.press]
type = "service"
domain = "cover"
service = "open_cover"
data = { entity_id = ["cover.a", "cover.b"] }
[buttons.b2.release]
type = "service"
service = "cover.stop_cover"
[buttons.w]
type = "webhook"
webhook_id = "deck hook/1"
data = { source = "tomtom" }
"""


def cfg_from(text: str) -> B.Config:
    import tomllib
    return B.parse_config(tomllib.loads(text))


def quiet_logs():
    B.setup_logging("CRITICAL")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ParseTests(unittest.TestCase):
    def test_valid(self):
        ev = B.parse_event(b'{"button":"b1","event":"press","ts":1700000000123}\n')
        self.assertEqual(ev, B.Event("b1", "press", 1700000000123))

    def test_release_and_default_event(self):
        self.assertEqual(B.parse_event('{"button":"b1","event":"release"}').event, "release")
        self.assertEqual(B.parse_event('{"button":"b1"}').event, "press")

    def test_numeric_button_id_becomes_string(self):
        self.assertEqual(B.parse_event('{"button":3,"event":"press"}').button, "3")

    def test_blank_and_non_button_messages(self):
        self.assertIsNone(B.parse_event(b"   \r\n"))
        self.assertIsNone(B.parse_event('{"type":"hello","version":1}'))

    def test_malformed(self):
        for bad in (b"not json", b"[1,2]", b'{"button":""}', b'{"button":"b1","event":"tap"}',
                    b'{"button":"b1","ts":"x"}', b'{"button":true}', b"\xff\xfe"):
            with self.subTest(bad=bad), self.assertRaises(B.ParseError):
                B.parse_event(bad)


class LineReaderTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def test_split_across_chunks_and_crlf(self):
        r = B.LineReader()
        self.assertEqual(r.feed(b'{"button":"a"'), [])
        self.assertEqual(r.feed(b'}\r\n{"button":"b"}\n{"bu'), [b'{"button":"a"}', b'{"button":"b"}'])
        self.assertEqual(r.feed(b'tton":"c"}\n'), [b'{"button":"c"}'])

    def test_overlong_line_dropped(self):
        r = B.LineReader(max_line=16)
        self.assertEqual(r.feed(b"x" * 40), [])
        self.assertEqual(r.feed(b"yyy\nok\n"), [b"ok"])


class ConfigTests(unittest.TestCase):
    def test_parse(self):
        cfg = cfg_from(BASIC_TOML)
        self.assertEqual(cfg.ha_url, "http://ha.example:8123")
        b1 = cfg.buttons["b1"]
        self.assertEqual(b1.cooldown, 1.0)
        self.assertEqual(b1.actions["press"], B.Action("service", "light", "toggle",
                                                       {"entity_id": "light.kitchen"}))
        self.assertNotIn("release", b1.actions)
        b2 = cfg.buttons["b2"]
        self.assertEqual((b2.actions["press"].domain, b2.actions["press"].service), ("cover", "open_cover"))
        self.assertEqual(b2.actions["release"].service, "stop_cover")
        self.assertEqual(cfg.buttons["w"].actions["press"].webhook_id, "deck hook/1")

    def test_errors(self):
        cases = {
            "no type": '[buttons.x]\nservice = "light.toggle"\n',
            "bad type": '[buttons.x]\ntype = "mqtt"\n',
            "no dot": '[buttons.x]\ntype = "service"\nservice = "toggle"\n',
            "no webhook id": '[buttons.x]\ntype = "webhook"\n',
            "token in config": '[homeassistant]\ntoken = "abc"\n',
            "bad url": '[homeassistant]\nurl = "ftp://x"\n',
            "neg cooldown": '[buttons.x]\ntype = "webhook"\nwebhook_id = "a"\ncooldown = -1\n',
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(B.ConfigError):
                cfg_from(text)

    def test_shipped_configs_load(self):
        # never the live actions.toml: layouts are per-device user configuration
        for path in (HERE.parent / "actions.example.toml", HERE / "fixtures" / "actions.test.toml"):
            with self.subTest(path.name):
                cfg = B.load_config(path)
                self.assertGreater(len(cfg.buttons), 0)
                self.assertGreater(cfg.heartbeat_interval, 0)
                self.assertLess(cfg.heartbeat_interval, 15)  # deck drops a link silent 15 s

    def test_heartbeat_interval(self):
        self.assertEqual(cfg_from("").heartbeat_interval, 5.0)
        self.assertEqual(cfg_from("[state]\nheartbeat_interval = 2\n").heartbeat_interval, 2.0)


class TokenTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_env_wins(self):
        cfg = B.Config(token_file=str(self.dir / "nope"))
        self.assertEqual(B.load_token(cfg, {"HA_TOKEN": " abc \n"}), "abc")

    def test_file_outside_project(self):
        p = self.dir / "ha_token"
        p.write_text(TEST_TOKEN + "\n")
        cfg = B.Config(token_file=str(p))
        self.assertEqual(B.load_token(cfg, {}, forbidden_roots=(self.dir / "project",)), TEST_TOKEN)

    def test_file_inside_project_refused(self):
        proj = self.dir / "project"
        proj.mkdir()
        p = proj / "ha_token"
        p.write_text(TEST_TOKEN)
        cfg = B.Config(token_file=str(p))
        with self.assertRaisesRegex(B.ConfigError, "outside the project"):
            B.load_token(cfg, {}, forbidden_roots=(proj,))

    def test_missing(self):
        with self.assertRaises(B.ConfigError):
            B.load_token(B.Config(), {})
        with self.assertRaises(B.ConfigError):
            B.load_token(B.Config(token_file=str(self.dir / "missing")), {}, forbidden_roots=())


class MapperTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.now = 100.0
        self.mapper = B.Mapper(cfg_from(BASIC_TOML), clock=lambda: self.now)

    def test_lookup(self):
        a = self.mapper.lookup(B.Event("b2", "press"))
        self.assertEqual(a.service, "open_cover")
        self.assertEqual(self.mapper.lookup(B.Event("b2", "release")).service, "stop_cover")

    def test_unknown_and_unmapped(self):
        self.assertIsNone(self.mapper.lookup(B.Event("nope", "press")))
        self.assertIsNone(self.mapper.lookup(B.Event("b1", "release")))

    def test_cooldown(self):
        ev = B.Event("b1", "press")
        self.assertIsNotNone(self.mapper.lookup(ev))
        self.now += 0.5
        self.assertIsNone(self.mapper.lookup(ev))
        self.now += 0.6
        self.assertIsNotNone(self.mapper.lookup(ev))

    def test_unknown_button_logged_once_at_warning(self):
        buf = io.StringIO()
        B.setup_logging("INFO")
        B.log.handlers[0].stream = buf
        self.mapper.lookup(B.Event("zz", "press"))
        self.mapper.lookup(B.Event("zz", "press"))
        self.assertEqual(buf.getvalue().count("unknown button"), 1)


class RequestBuildTests(unittest.TestCase):
    def test_service(self):
        a = B.Action("service", "light", "toggle", {"entity_id": "light.kitchen"})
        req = B.build_request("http://ha:8123/", TEST_TOKEN, a, B.Event("b1", "press", 5))
        self.assertEqual(req.full_url, "http://ha:8123/api/services/light/toggle")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), f"Bearer {TEST_TOKEN}")
        self.assertEqual(req.get_header("Content-type"), "application/json")
        self.assertEqual(json.loads(req.data), {"entity_id": "light.kitchen"})

    def test_service_requires_token(self):
        with self.assertRaises(B.ConfigError):
            B.build_request("http://ha", None, B.Action("service", "a", "b"), B.Event("x", "press"))

    def test_webhook(self):
        a = B.Action("webhook", webhook_id="deck hook/1", data={"source": "tomtom"})
        req = B.build_request("http://ha", TEST_TOKEN, a, B.Event("w", "release", 7))
        self.assertEqual(req.full_url, "http://ha/api/webhook/deck%20hook%2F1")
        self.assertIsNone(req.get_header("Authorization"))  # token not sent to webhooks
        self.assertEqual(json.loads(req.data),
                         {"source": "tomtom", "button": "w", "event": "release", "ts": 7})

    def test_webhook_without_event_fields(self):
        a = B.Action("webhook", webhook_id="h", include_event=False)
        req = B.build_request("http://ha", None, a, B.Event("w", "press"))
        self.assertEqual(json.loads(req.data), {})


class HAClientTests(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA(token=TEST_TOKEN).start()
        self.addCleanup(self.ha.close)
        self.cfg = cfg_from(BASIC_TOML)
        self.cfg.ha_url = self.ha.url
        self.logbuf = io.StringIO()
        B.setup_logging("DEBUG")
        B.log.handlers[0].stream = self.logbuf
        B.REDACT.add(TEST_TOKEN)
        self.addCleanup(B.REDACT.secrets.discard, TEST_TOKEN)

    def test_service_call(self):
        st = B.HAClient(self.cfg, TEST_TOKEN).call(self.cfg.buttons["b2"].actions["press"],
                                                   B.Event("b2", "press"))
        self.assertEqual(st, 200)
        r = self.ha.requests[0]
        self.assertEqual(r["path"], "/api/services/cover/open_cover")
        self.assertEqual(r["auth"], f"Bearer {TEST_TOKEN}")
        self.assertEqual(r["body"], {"entity_id": ["cover.a", "cover.b"]})

    def test_webhook_call(self):
        st = B.HAClient(self.cfg, TEST_TOKEN).call(self.cfg.buttons["w"].actions["press"],
                                                   B.Event("w", "press", 1))
        self.assertEqual(st, 200)
        self.assertEqual(self.ha.requests[0]["path"], "/api/webhook/deck%20hook%2F1")
        self.assertIsNone(self.ha.requests[0]["auth"])

    def test_bad_token_reports_401(self):
        st = B.HAClient(self.cfg, "wrong-token-xyz").call(self.cfg.buttons["b1"].actions["press"],
                                                         B.Event("b1", "press"))
        self.assertEqual(st, 401)
        self.assertIn("check the token", self.logbuf.getvalue())

    def test_unreachable(self):
        self.cfg.ha_url = f"http://127.0.0.1:{free_port()}"
        self.cfg.ha_timeout = 1
        st = B.HAClient(self.cfg, TEST_TOKEN).call(self.cfg.buttons["b1"].actions["press"],
                                                   B.Event("b1", "press"))
        self.assertIsNone(st)
        self.assertIn("HA unreachable", self.logbuf.getvalue())

    def test_dry_run_sends_nothing(self):
        st = B.HAClient(self.cfg, None, dry_run=True).call(self.cfg.buttons["b1"].actions["press"],
                                                           B.Event("b1", "press"))
        self.assertIsNone(st)
        time.sleep(0.1)
        self.assertEqual(self.ha.requests, [])
        self.assertIn("dry-run: would call", self.logbuf.getvalue())
        self.assertIn("/api/services/light/toggle", self.logbuf.getvalue())

    def test_token_never_logged(self):
        client = B.HAClient(self.cfg, TEST_TOKEN)
        client.call(self.cfg.buttons["b1"].actions["press"], B.Event("b1", "press"))
        B.log.info("leak attempt %s", TEST_TOKEN, extra={"fields": {"t": TEST_TOKEN}})
        self.assertNotIn(TEST_TOKEN, self.logbuf.getvalue())


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def test_stale_events_dropped(self):
        calls = []
        slow = threading.Event()

        class SlowClient:
            def call(self, action, ev):
                calls.append(ev.button)
                slow.wait(0.3)

        cfg = cfg_from(BASIC_TOML.replace("cooldown = 1.0", "cooldown = 0"))
        d = B.Dispatcher(B.Mapper(cfg), SlowClient(), max_queue_age=0.1)
        d.start()
        for _ in range(3):
            d.submit(B.Event("b1", "press"))
        time.sleep(0.8)
        d.stop()
        self.assertEqual(calls, ["b1"])  # the two queued behind the slow call went stale

    def test_worker_survives_exceptions(self):
        calls = []

        class Flaky:
            def call(self, action, ev):
                calls.append(ev.event)
                if len(calls) == 1:
                    raise RuntimeError("boom")

        d = B.Dispatcher(B.Mapper(cfg_from(BASIC_TOML)), Flaky())
        d.start()
        d.submit(B.Event("b2", "press"))
        d.submit(B.Event("b2", "release"))
        d.stop()
        self.assertEqual(calls, ["press", "release"])


class DeckBootTests(unittest.TestCase):
    """A deck that is starting (adb answers, no link yet, Android just started): fake adb only."""

    def setUp(self):
        quiet_logs()
        self.cfg = B.Config(adb_path=sys.executable, adb_serial="SER1")

    def bridge(self, uptime):
        return B.Bridge(self.cfg, B.Dispatcher(B.Mapper(self.cfg),
                                               B.HAClient(self.cfg, None, dry_run=True)),
                        use_adb=True, forward=lambda c: True, uptime=uptime)

    def test_deck_uptime_reads_proc_uptime(self):
        seen = []

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            return SimpleNamespace(returncode=0, stdout="73.41 120.02\n", stderr="")

        self.assertEqual(B.deck_uptime(self.cfg, runner), 73.41)
        self.assertEqual(seen, [["-s", "SER1", "shell", "cat /proc/uptime"]])
        bad = SimpleNamespace(returncode=1, stdout="", stderr="error: device offline")
        self.assertIsNone(B.deck_uptime(self.cfg, lambda c, **k: bad))
        junk = SimpleNamespace(returncode=0, stdout="", stderr="")
        self.assertIsNone(B.deck_uptime(self.cfg, lambda c, **k: junk))

        def timeout(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        self.assertIsNone(B.deck_uptime(self.cfg, timeout))

    def test_a_fake_forward_never_reads_a_real_deck(self):
        br = B.Bridge(self.cfg, B.Dispatcher(B.Mapper(self.cfg),
                                             B.HAClient(self.cfg, None, dry_run=True)),
                      use_adb=True, forward=lambda c: True)
        self.assertIsNone(br.uptime)
        br.adb_ok = True
        br.probe_boot(now=0)
        self.assertFalse(br.booting(now=0))

    def test_booting_until_the_link_or_the_window_ends(self):
        calls = []
        br = self.bridge(lambda c: calls.append(1) or 40.0)
        self.assertFalse(br.booting(now=0))  # adb not tried yet
        br.adb_ok = True
        br.probe_boot(now=1000)
        self.assertTrue(br.booting(now=1000))
        br.probe_boot(now=1005)  # throttled: one cat /proc/uptime per UPTIME_EVERY_S
        self.assertEqual(len(calls), 1)
        self.assertTrue(br.booting(now=1000 + B.BOOT_WINDOW_S - 41))
        self.assertFalse(br.booting(now=1000 + B.BOOT_WINDOW_S - 39))  # too long: a fault
        br.connected.set()  # the deck app linked up: started
        self.assertFalse(br.booting(now=1001))
        br.connected.clear()
        br.adb_ok = False  # adb lost it again (switched off): not booting
        br.probe_boot(now=1020)
        self.assertFalse(br.booting(now=1020))

    def test_a_long_running_deck_is_not_booting(self):
        br = self.bridge(lambda c: 86400.0)  # bridge restart, or a deck app that does not run
        br.adb_ok = True
        br.probe_boot(now=0)
        self.assertFalse(br.booting(now=0))

    def test_unknown_uptime_is_not_booting(self):
        br = self.bridge(lambda c: None)
        br.adb_ok = True
        br.probe_boot(now=0)
        self.assertFalse(br.booting(now=0))

    def test_status_file_says_booting(self):
        with tempfile.TemporaryDirectory() as d:
            br = self.bridge(lambda c: 30.0)
            sf = B.StatusFile(Path(d) / "status.json", br, lambda: "ok",
                              decks=[("bureau", br, lambda: "ok", None)])
            sf.write()
            st = json.loads((Path(d) / "status.json").read_text())
            self.assertFalse(st["booting"])
            self.assertFalse(st["devices"]["bureau"]["booting"])
            br.adb_ok = True
            br.probe_boot()
            sf.write()
            st = json.loads((Path(d) / "status.json").read_text())
            self.assertTrue(st["booting"])
            self.assertTrue(st["devices"]["bureau"]["booting"])


class DeckPowerOffTests(unittest.TestCase):
    """Switching the deck off (adb shell reboot -p): fake runners only, never a real adb."""

    SERIAL = "169.254.255.1:5555"

    def setUp(self):
        quiet_logs()
        B._POWERED_OFF.clear()
        self.addCleanup(B._POWERED_OFF.clear)
        self.cfg = B.Config(adb_path=sys.executable, adb_serial=self.SERIAL)

    def test_command_and_mark(self):
        seen = []

        def runner(cmd, **kw):
            seen.append((cmd[1:], kw.get("timeout")))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        r = B.deck_power_off(self.cfg, runner, timeout=2.0)
        self.assertTrue(r["ok"])
        self.assertEqual(seen, [(["-s", self.SERIAL, "shell", "am", "start", "-a",
                                  "android.intent.action.ACTION_REQUEST_SHUTDOWN", "--ez",
                                  "android.intent.extra.KEY_CONFIRM", "false",
                                  "-f", "0x10000000"], 2.0)])
        self.assertNotIn("reboot", str(seen))  # hangs on the GO 5000; the watchdog reboots it
        self.assertTrue(B.powered_off(self.SERIAL))

    def test_timeout_counts_as_sent(self):
        def runner(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])

        self.assertTrue(B.deck_power_off(self.cfg, runner)["ok"])
        self.assertTrue(B.powered_off(self.SERIAL))

    def test_shell_dropping_counts_as_sent(self):
        r = B.deck_power_off(self.cfg, lambda c, **k: SimpleNamespace(
            returncode=255, stdout="", stderr="error: closed"))
        self.assertTrue(r["ok"])

    def test_am_refusing_is_a_failure(self):
        r = B.deck_power_off(self.cfg, lambda c, **k: SimpleNamespace(
            returncode=0, stderr="",
            stdout="Starting: Intent { act=... }\nError: Activity not started, unknown action"))
        self.assertFalse(r["ok"])
        self.assertFalse(B.powered_off(self.SERIAL))

    def test_unreachable_deck_is_a_failure(self):
        r = B.deck_power_off(self.cfg, lambda c, **k: SimpleNamespace(
            returncode=1, stdout="", stderr="adb.EXE: device offline"))
        self.assertFalse(r["ok"])
        self.assertFalse(B.powered_off(self.SERIAL))
        self.assertFalse(B.deck_power_off(B.Config(adb_path="no-adb-xyz"))["ok"])

    def test_forward_waits_quietly_then_clears(self):
        seen = []
        offline = True

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            if offline:
                return SimpleNamespace(returncode=1, stdout="", stderr="adb.EXE: device offline")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        t = [0.0]
        rec = B.AdbOfflineRecovery(clock=lambda: t[0], restart_after_s=60)
        B.mark_powered_off(self.SERIAL)
        for t[0] in (0, 61, 200, 400):
            self.assertFalse(B.adb_forward(self.cfg, runner, rec))
        # only forwards: no reconnect, no kill-server, no connect
        self.assertTrue(all(c[2] == "forward" for c in seen), seen)
        offline = False
        # adb answering again is not "back on": Android is still shutting down
        self.assertTrue(B.adb_forward(self.cfg, runner, rec))
        self.assertTrue(B.powered_off(self.SERIAL))
        at = B._POWERED_OFF[self.SERIAL]
        B.deck_said_hello(self.SERIAL, now=at + 10)  # the dying deck app still answering
        self.assertTrue(B.powered_off(self.SERIAL))
        B.deck_said_hello(self.SERIAL, now=at + B.POWER_OFF_GRACE_S + 1)  # switched on again
        self.assertFalse(B.powered_off(self.SERIAL))

    def test_quick_power_on_counts_as_on_once_the_link_holds(self):
        # A NAV4 switched off and replugged soon after boots on the USB power: its hello
        # comes inside the grace. The mark stays while the link is young, and goes once it has held.
        B.mark_powered_off(self.SERIAL)
        at = B._POWERED_OFF[self.SERIAL]
        B.deck_said_hello(self.SERIAL, now=at + 55)
        self.assertTrue(B.powered_off(self.SERIAL))
        B.deck_link_held(self.SERIAL, since_hello_s=5)
        self.assertTrue(B.powered_off(self.SERIAL))
        B.deck_link_held(self.SERIAL, since_hello_s=B.POWER_ON_LINK_S)
        self.assertFalse(B.powered_off(self.SERIAL))

    def test_play_request_marks_or_switches_off(self):
        with tempfile.TemporaryDirectory() as d:
            play = Path(d) / "play_sound.json"
            ran = []
            br = SimpleNamespace(cfg=self.cfg, set_sound_settings=lambda s: None,
                                 set_volume=lambda v: None)
            w = B.DeckSettingsWatcher(br, Path(d) / "settings.json", play,
                                      clock=lambda: 1000.0)
            play.write_text(json.dumps({"deck_off": True, "done": True, "ts": 999.0}))
            orig = B.deck_power_off
            B.deck_power_off = lambda cfg, *a, **k: ran.append(cfg.adb_serial) or {"ok": True}
            try:
                w.check()
                self.assertTrue(B.powered_off(self.SERIAL))
                self.assertEqual(ran, [])  # done: the app already ran it
                B._POWERED_OFF.clear()
                play.write_text(json.dumps({"deck_off": True, "ts": 999.0}))
                w.check()
                self.assertEqual(ran, [self.SERIAL])
            finally:
                B.deck_power_off = orig

    def test_status_file_says_powered_off(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = B.Config(adb_serial=self.SERIAL)
            bridge = B.Bridge(cfg, B.Dispatcher(B.Mapper(cfg), B.HAClient(cfg, None, dry_run=True)),
                              use_adb=False)
            sf = B.StatusFile(Path(d) / "status.json", bridge, lambda: "ok")
            sf.write()
            self.assertFalse(json.loads((Path(d) / "status.json").read_text())["powered_off"])
            B.mark_powered_off(self.SERIAL)
            sf.write()
            self.assertTrue(json.loads((Path(d) / "status.json").read_text())["powered_off"])

    def test_cli_and_every_deck(self):
        from test_layouts import FixtureHost
        fx = FixtureHost({"bureau": {"serial": "S1", "port": 7070},
                          "keuken": {"serial": "S2", "port": 7071}},
                         extra_bridge=f"adb_path = {json.dumps(sys.executable)}")
        self.addCleanup(fx.close)
        seen = []

        def runner(cmd, **kw):
            seen.append(cmd[2])
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        host = B.load_host(fx.path)
        res = B.decks_power_off(host, runner=runner)
        self.assertEqual(set(res), {"bureau", "keuken"})
        self.assertEqual(sorted(seen), ["S1", "S2"])
        seen.clear()
        self.assertEqual(set(B.decks_power_off(host, "keuken", runner=runner)), {"keuken"})
        self.assertEqual(seen, ["S2"])


class NoRootDeckTests(unittest.TestCase):
    """A stock phone (the HTC Desire Z): adb shell is uid 2000, no alsa_amixer, no shutdown."""
    SERIAL = "PHONE0001"
    DENIED = ("Starting: Intent { act=android.intent.action.ACTION_REQUEST_SHUTDOWN } "
              "java.lang.SecurityException: Permission Denial: starting Intent { ... } from null "
              "(pid=1, uid=2000) requires android.permission.SHUTDOWN")

    def setUp(self):
        quiet_logs()
        B._POWERED_OFF.clear()
        B._NO_MIC_GAIN.clear()
        self.addCleanup(B._POWERED_OFF.clear)
        self.addCleanup(B._NO_MIC_GAIN.clear)
        self.cfg = B.Config(adb_path=sys.executable, adb_serial=self.SERIAL)

    def test_power_off_is_unsupported_not_a_crash(self):
        r = B.deck_power_off(self.cfg, lambda c, **k: SimpleNamespace(
            returncode=0, stderr="", stdout=self.DENIED))
        self.assertFalse(r["ok"])
        self.assertTrue(r["unsupported"])
        self.assertIn("power button", r["error"])
        self.assertFalse(B.powered_off(self.SERIAL))  # it stays on: no quiet waiting for it

    def test_every_deck_off_skips_the_phone(self):
        res = {"bureau": {"ok": True}, "phone": {"ok": False, "unsupported": True}}
        self.assertTrue(B.power_off_ok(res, all_decks=True))
        self.assertFalse(B.power_off_ok({"phone": res["phone"]}, all_decks=False))
        self.assertFalse(B.power_off_ok({**res, "bureau": {"ok": False}}, all_decks=True))

    def test_play_request_marks_only_the_decks_switched_off(self):
        with tempfile.TemporaryDirectory() as d:
            play = Path(d) / "play_sound.json"
            cfg = B.Config(adb_path=sys.executable, adb_serial=self.SERIAL)
            cfg.device = "phone"
            br = SimpleNamespace(cfg=cfg, set_sound_settings=lambda s: None,
                                 set_volume=lambda v: None)
            w = B.DeckSettingsWatcher(br, Path(d) / "settings.json", play,
                                      clock=lambda: 1000.0)
            play.write_text(json.dumps({"deck_off": True, "done": True, "decks": ["bureau"],
                                        "ts": 999.0}))
            w.check()
            self.assertFalse(B.powered_off(self.SERIAL))

    def test_mic_gain_skipped_once_said(self):
        calls = []

        def runner(cmd, **kw):
            calls.append(cmd)
            return SimpleNamespace(returncode=0, stderr="",
                                   stdout="alsa_amixer: permission denied")

        self.assertFalse(B.set_mic_gain(self.cfg, runner))
        self.assertFalse(B.set_mic_gain(self.cfg, runner))
        self.assertEqual(len(calls), 1)  # not retried on every link

    def test_mic_gain_left_alone_without_that_codec_control(self):
        # another NAV4 model: alsa_amixer runs, but its codec has no "TT Mic Gain"
        calls = []

        def runner(cmd, **kw):
            calls.append(cmd)
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="amixer: Cannot find the given element from control default")

        self.assertFalse(B.set_mic_gain(self.cfg, runner))
        self.assertFalse(B.set_mic_gain(self.cfg, runner))
        self.assertEqual(len(calls), 1)


class DeviceCapabilityTests(unittest.TestCase):
    """Per-device keys in [devices.<name>] (docs/adding-a-device.md)."""

    def setUp(self):
        quiet_logs()

    def host(self, decks, extra=""):
        from test_layouts import FixtureHost
        fx = FixtureHost(decks)
        self.addCleanup(fx.close)
        if extra:
            fx.path.write_text(fx.path.read_text(encoding="utf-8") + extra, encoding="utf-8")
        return B.load_host(fx.path)

    def cfg(self, host, name):
        return B.deck_config(host, host.devices[name], None, "en")

    def test_defaults_are_a_plain_android_deck(self):
        host = self.host({"a": {"serial": "S1", "port": 7070}})
        dev = host.devices["a"]
        self.assertIsNone(dev.mic_gain)
        self.assertFalse(dev.dismiss_overlays)
        cfg = self.cfg(host, "a")
        self.assertFalse(cfg.dismiss_overlays)   # no ForegroundGuard on an unknown device
        self.assertEqual(cfg.voice_mic_gain, 48)  # [voice] mic_gain's default

    def test_per_device_keys(self):
        host = self.host({"tt": {"serial": "S1", "port": 7070, "dismiss_overlays": True,
                                 "mic_gain": 40},
                          "phone": {"serial": "S2", "port": 7071, "mic_gain": -1}},
                         extra="[voice]\nmic_gain = 30\n")
        self.assertTrue(self.cfg(host, "tt").dismiss_overlays)
        self.assertEqual(self.cfg(host, "tt").voice_mic_gain, 40)
        self.assertFalse(self.cfg(host, "phone").dismiss_overlays)
        self.assertEqual(self.cfg(host, "phone").voice_mic_gain, -1)

    def test_global_mic_gain_when_the_deck_has_none(self):
        host = self.host({"a": {"serial": "S1", "port": 7070}}, extra="[voice]\nmic_gain = 30\n")
        self.assertEqual(self.cfg(host, "a").voice_mic_gain, 30)

    def test_bad_values(self):
        for bad in ({"mic_gain": 65}, {"mic_gain": True}, {"mic_gain": "40"},
                    {"dismiss_overlays": "yes"}):
            with self.subTest(bad=bad):
                with self.assertRaises(B.ConfigError):
                    self.host({"a": {"serial": "S1", "port": 7070, **bad}})

    def test_the_example_config_keeps_the_tomtom_behaviour(self):
        raw = B._read_toml(B.HERE / "bridge.example.toml")
        devs = raw["devices"]
        self.assertIs(devs["bureau"].get("dismiss_overlays"), True)
        self.assertNotIn("dismiss_overlays", devs["keuken"])


class LocalConfigTests(unittest.TestCase):
    """bridge.local.toml: private additions (a phone's adb serial) kept out of git."""

    def setUp(self):
        quiet_logs()

    def test_local_file_adds_the_serial(self):
        from test_layouts import FixtureHost
        fx = FixtureHost({"bureau": {"serial": "S1", "port": 7070},
                          "phone": {"port": 7071, "layout": "alpha"}})
        self.addCleanup(fx.close)
        with self.assertRaisesRegex(B.ConfigError, "bridge.local.toml"):
            B.load_host(fx.path)
        B.local_config_path(fx.path).write_text(
            '[devices.phone]\nserial = "S2"\n[bridge]\nbackoff_max = 3\n', encoding="utf-8")
        host = B.load_host(fx.path)
        self.assertEqual(host.devices["phone"].serial, "S2")
        self.assertEqual(host.devices["phone"].port, 7071)   # the rest from bridge.toml
        self.assertEqual(host.devices["bureau"].serial, "S1")
        self.assertEqual(host.raw["bridge"]["backoff_max"], 3)
        self.assertEqual(host.raw["bridge"]["host"], "127.0.0.1")
        self.assertEqual(host.device("S2").name, "phone")

    def test_disabled_deck_is_skipped(self):
        # one cable, two decks: a deck switched off in the app is never reached
        from test_layouts import FixtureHost
        fx = FixtureHost({"bureau": {"serial": "S1", "port": 7070},
                          "phone": {"port": 7071, "layout": "alpha", "enabled": False}})
        self.addCleanup(fx.close)
        host = B.load_host(fx.path)  # no serial needed for a disabled deck
        self.assertEqual(list(host.devices), ["bureau"])
        self.assertEqual(host.disabled, ("phone",))
        B.local_config_path(fx.path).write_text(
            '[devices.bureau]\nenabled = false\n[devices.phone]\nenabled = true\n'
            'serial = "S2"\n', encoding="utf-8")  # the local file wins, both ways
        host = B.load_host(fx.path)
        self.assertEqual((list(host.devices), host.disabled), (["phone"], ("bureau",)))

    def test_every_deck_disabled_or_bad_flag(self):
        from test_layouts import FixtureHost
        fx = FixtureHost({"bureau": {"serial": "S1", "enabled": False}})
        self.addCleanup(fx.close)
        with self.assertRaisesRegex(B.ConfigError, "every deck"):
            B.load_host(fx.path)
        fx2 = FixtureHost({"bureau": {"serial": "S1", "enabled": "no"}})
        self.addCleanup(fx2.close)
        with self.assertRaisesRegex(B.ConfigError, "enabled must be true or false"):
            B.load_host(fx2.path)

    def test_merge_leaves_the_input_alone(self):
        raw = {"devices": {"a": {"port": 1}}, "bridge": {"x": 1}}
        out = B.merge_local(raw, {"devices": {"a": {"serial": "s"}, "b": {"port": 2}}})
        self.assertEqual(out["devices"], {"a": {"port": 1, "serial": "s"}, "b": {"port": 2}})
        self.assertEqual(raw, {"devices": {"a": {"port": 1}}, "bridge": {"x": 1}})


class AdbTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def test_forward_command(self):
        seen = []

        def runner(cmd, **kw):
            seen.append(cmd)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        cfg = B.Config(adb_path=sys.executable, adb_serial="ABC123", port=17070, device_port=7070)
        self.assertTrue(B.adb_forward(cfg, runner))
        self.assertEqual(seen[0][1:], ["-s", "ABC123", "forward", "tcp:17070", "tcp:7070"])

    def test_forward_failure_is_not_fatal(self):
        cfg = B.Config(adb_path=sys.executable)
        bad = lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="no devices")  # noqa: E731
        self.assertFalse(B.adb_forward(cfg, bad))
        self.assertFalse(B.adb_forward(B.Config(adb_path="definitely-not-adb-xyz")))

    def test_offline_recovery_escalates(self):
        seen = []
        t = [0.0]

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            if "forward" in cmd:
                return SimpleNamespace(returncode=1, stdout="", stderr="adb.EXE: device offline")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        rec = B.AdbOfflineRecovery(clock=lambda: t[0], restart_after_s=60, max_gap_s=240)
        dead = lambda s: False  # noqa: E731  (the deck's port doesn't answer)
        cfg = B.Config(adb_path=sys.executable, adb_serial="169.254.255.1:5555")
        self.assertFalse(B.adb_forward(cfg, runner, rec, probe=dead))
        self.assertEqual(seen[-1], ["reconnect", "offline"])
        t[0] = 30
        B.adb_forward(cfg, runner, rec, probe=dead)
        self.assertNotIn(["kill-server"], seen)
        t[0] = 61
        seen.clear()
        B.adb_forward(cfg, runner, rec, probe=dead)
        self.assertEqual(seen[1:], [["kill-server"], ["start-server"],
                                    ["connect", "169.254.255.1:5555"]])
        # backs off: the next restart waits twice as long
        t[0] = 150
        self.assertEqual(rec.offline(sys.executable, cfg.adb_serial, runner), "reconnect")
        t[0] = 182
        self.assertEqual(rec.offline(sys.executable, cfg.adb_serial, runner), "restart")

    def test_offline_recovery_resets_on_success(self):
        t = [0.0]
        ok = lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="", stderr="")  # noqa: E731
        rec = B.AdbOfflineRecovery(clock=lambda: t[0], restart_after_s=60)
        rec.offline("adb", "", ok)
        cfg = B.Config(adb_path=sys.executable)
        self.assertTrue(B.adb_forward(cfg, ok, rec))
        self.assertIsNone(rec.since)
        t[0] = 100  # a fresh offline spell starts its own 60 s clock
        self.assertEqual(rec.offline("adb", "", ok), "reconnect")

    def test_other_failures_do_not_trigger_recovery(self):
        seen = []

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            return SimpleNamespace(returncode=1, stdout="", stderr="no devices/emulators found")

        B.adb_forward(B.Config(adb_path=sys.executable), runner, B.AdbOfflineRecovery())
        self.assertEqual(len(seen), 1)

    def test_unknown_network_serial_is_connected(self):
        seen = []

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            return SimpleNamespace(returncode=1, stdout="",
                                   stderr="adb.EXE: device '10.0.0.5:5555' not found")

        cfg = B.Config(adb_path=sys.executable, adb_serial="10.0.0.5:5555")
        B.adb_forward(cfg, runner, B.AdbOfflineRecovery(), probe=lambda s: True)
        self.assertIn(["connect", "10.0.0.5:5555"], seen)

    # -- fast reconnect of a replugged network deck (the GO 5000 over USB networking) --

    NET = "169.254.255.1:5555"

    def _net_runner(self, seen, known):
        """adb that knows the network deck once ``known[0]`` is set (by a ``connect``)."""
        def runner(cmd, **kw):
            seen.append((cmd[1:], kw.get("timeout")))
            if cmd[1] == "connect":
                known[0] = True
                return SimpleNamespace(returncode=0, stdout=f"connected to {self.NET}", stderr="")
            if "forward" in cmd and not known[0]:
                return SimpleNamespace(returncode=1, stdout="",
                                       stderr=f"adb.EXE: device '{self.NET}' not found")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return runner

    def test_unplugged_network_deck_is_not_connected_blindly(self):
        # Its USB network is not up: adb connect would hang for its whole timeout. A quick
        # TCP probe fails instead, and no connect is run.
        seen, known, probed = [], [False], []
        cfg = B.Config(adb_path=sys.executable, adb_serial=self.NET)
        runner = self._net_runner(seen, known)
        for _ in range(3):
            self.assertFalse(B.adb_forward(cfg, runner, B.AdbOfflineRecovery(),
                                           probe=lambda s: probed.append(s) or False))
        self.assertEqual(probed, [self.NET] * 3)
        self.assertTrue(all(c[0][2] == "forward" for c in seen), seen)

    def test_replugged_network_deck_links_in_the_same_round(self):
        # The port answers: connect (with a short timeout), then forward again at once.
        seen, known = [], [False]
        cfg = B.Config(adb_path=sys.executable, adb_serial=self.NET, port=7070,
                       device_port=7070)
        runner = self._net_runner(seen, known)
        self.assertTrue(B.adb_forward(cfg, runner, B.AdbOfflineRecovery(), probe=lambda s: True))
        cmds = [c[0] for c in seen]
        self.assertEqual(cmds, [["-s", self.NET, "forward", "tcp:7070", "tcp:7070"],
                                ["connect", self.NET],
                                ["-s", self.NET, "wait-for-device"],
                                ["-s", self.NET, "forward", "tcp:7070", "tcp:7070"]])
        self.assertEqual(seen[2][1], B.ADB_READY_WAIT_S)
        self.assertEqual(seen[1][1], B.ADB_CONNECT_TIMEOUT_S)
        self.assertLessEqual(B.ADB_CONNECT_TIMEOUT_S, 5)

    def test_usb_serial_is_never_probed(self):
        probed = []
        runner = lambda cmd, **kw: SimpleNamespace(  # noqa: E731
            returncode=1, stdout="", stderr="adb.EXE: device 'HT0ABC' not found")
        cfg = B.Config(adb_path=sys.executable, adb_serial="HT0ABC")
        self.assertFalse(B.adb_forward(cfg, runner, B.AdbOfflineRecovery(),
                                       probe=lambda s: probed.append(s) or True))
        self.assertEqual(probed, [])

    def test_tcp_probe(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            self.assertTrue(B.tcp_probe(f"127.0.0.1:{port}", timeout=1))
        finally:
            srv.close()
        t0 = time.monotonic()
        self.assertFalse(B.tcp_probe(f"127.0.0.1:{port}", timeout=1))  # closed now
        self.assertLess(time.monotonic() - t0, 5)
        self.assertFalse(B.tcp_probe("no-port", timeout=1))

    def test_woken_network_deck_drops_stale_offline_at_once(self):
        """Screen off, then on: adb still lists the old connection "offline" for ~25 s while the
        deck's port already answers. Drop and reconnect it now, not when adb gives up."""
        seen = []
        state = {"forward": "offline"}

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            if "forward" in cmd:
                if state["forward"] == "offline":
                    return SimpleNamespace(returncode=1, stdout="", stderr="adb.EXE: device offline")
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if cmd[1] == "connect":
                state["forward"] = "ok"
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        rec = B.AdbOfflineRecovery(clock=lambda: 0.0)
        cfg = B.Config(adb_path=sys.executable, adb_serial=self.NET)
        self.assertTrue(B.adb_forward(cfg, runner, rec, probe=lambda s: True))
        self.assertEqual([c[0] if c[0] != "-s" else c[2] for c in seen],
                         ["forward", "disconnect", "connect", "wait-for-device", "forward"])
        self.assertNotIn(["reconnect", "offline"], seen)
        # still offline while the port is silent: the usual recovery, no disconnect
        seen.clear(); state["forward"] = "offline"
        self.assertFalse(B.adb_forward(cfg, runner, B.AdbOfflineRecovery(clock=lambda: 0.0),
                                       probe=lambda s: False))
        self.assertEqual(seen[-1], ["reconnect", "offline"])
        self.assertNotIn(["disconnect", self.NET], seen)

    def test_woken_deck_handshake_is_not_dropped_again(self):
        """Right after a wake, the connection adb_forward just made can stay "offline" for a
        few seconds while adb's handshake finishes. The next rounds must not disconnect it
        again (that restarted the handshake every round: 3-4 rounds, ~14 s, in the
        2026-12-01 bridge.log); they wait for it, and drop it only after the grace."""
        seen = []
        t = [0.0]
        ready = [False]

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            if "forward" in cmd:
                if not ready[0]:
                    return SimpleNamespace(returncode=1, stdout="", stderr="adb.EXE: device offline")
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if cmd[1] == "connect":
                return SimpleNamespace(returncode=0, stdout=f"connected to {self.NET}", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        rec = B.AdbOfflineRecovery(clock=lambda: t[0])
        cfg = B.Config(adb_path=sys.executable, adb_serial=self.NET)
        self.assertFalse(B.adb_forward(cfg, runner, rec, probe=lambda s: True))
        self.assertIn(["disconnect", self.NET], seen)
        for at in (4.5, 9.0):  # the next rounds, still handshaking
            t[0] = at
            seen.clear()
            self.assertFalse(B.adb_forward(cfg, runner, rec, probe=lambda s: True))
            self.assertNotIn(["disconnect", self.NET], seen)
            self.assertNotIn(["connect", self.NET], seen)
            self.assertNotIn(["reconnect", "offline"], seen)
            self.assertIn(["-s", self.NET, "wait-for-device"], seen)
        t[0] = 11.0
        ready[0] = True
        self.assertTrue(B.adb_forward(cfg, runner, rec, probe=lambda s: True))
        # a connection that never finishes is dropped and made again after the grace
        ready[0] = False
        rec.connected_at = 0.0
        t[0] = B.ADB_HANDSHAKE_GRACE_S + 1
        seen.clear()
        B.adb_forward(cfg, runner, rec, probe=lambda s: True)
        self.assertIn(["disconnect", self.NET], seen)
        self.assertIn(["connect", self.NET], seen)

    def test_restart_skips_kill_server_while_another_deck_is_linked(self):
        seen = []
        t = [0.0]
        other = [True]

        def runner(cmd, **kw):
            seen.append(cmd[1:])
            if "forward" in cmd:
                return SimpleNamespace(returncode=1, stdout="", stderr="adb.EXE: device offline")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        rec = B.AdbOfflineRecovery(clock=lambda: t[0], restart_after_s=60,
                                   other_linked=lambda: other[0])
        cfg = B.Config(adb_path=sys.executable, adb_serial=self.NET)
        B.adb_forward(cfg, runner, rec, probe=lambda s: False)
        t[0] = 61
        seen.clear()
        B.adb_forward(cfg, runner, rec, probe=lambda s: False)
        self.assertNotIn(["kill-server"], seen)
        self.assertEqual(seen[1:], [["disconnect", self.NET], ["connect", self.NET]])
        # a USB deck only gets ``reconnect offline``
        self.assertEqual(B.AdbOfflineRecovery(clock=lambda: 1000, restart_after_s=0,
                                              other_linked=lambda: True)
                         .offline("adb", "HT0ABC", runner), "reset")
        self.assertEqual(seen[-1], ["reconnect", "offline"])
        # nobody else linked: the adb server restart as before
        other[0] = False
        t[0] = 200
        seen.clear()
        B.adb_forward(cfg, runner, rec, probe=lambda s: False)
        self.assertIn(["kill-server"], seen)

    def test_default_recovery_knows_which_decks_are_linked(self):
        self.addCleanup(B._ADB_LINKED.clear)
        self.addCleanup(B._ADB_RECOVERY.pop, self.NET, None)
        B._ADB_LINKED.clear()
        self.assertFalse(B.other_deck_linked(self.NET))
        B.adb_link_state("HT0ABC", True)
        B.adb_link_state(self.NET, True)
        self.assertTrue(B.other_deck_linked(self.NET))
        self.assertTrue(B.other_deck_linked("HT0ABC"))
        B.adb_link_state("HT0ABC", False)
        self.assertFalse(B.other_deck_linked(self.NET))
        # adb_forward's own per-serial recovery asks that registry
        ok = lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="", stderr="")  # noqa: E731
        B._ADB_RECOVERY.pop(self.NET, None)
        B.adb_forward(B.Config(adb_path=sys.executable, adb_serial=self.NET), ok)
        rec = B._ADB_RECOVERY[self.NET]
        self.assertFalse(rec.other_linked())
        B.adb_link_state("HT0ABC", True)
        self.assertTrue(rec.other_linked())

    def test_absent_deck_does_not_flood_the_log(self):
        t = [0.0]
        rec = B.AdbOfflineRecovery(clock=lambda: t[0], repeat_log_s=300)
        err = "adb.EXE: device 'HT0ABC' not found"
        logged = []
        for t[0] in range(0, 600, 2):  # 10 minutes of retries every 2 s
            logged.append(rec.failed(err))
        self.assertEqual(sum(logged), 2)  # at 0 s and at 300 s
        self.assertTrue(rec.failed("adb.EXE: device offline"))  # a new error: at once
        rec.ok()
        self.assertTrue(rec.failed(err))  # a new outage: at once

    def test_forward_logs_a_repeated_failure_once(self):
        runner = lambda cmd, **kw: SimpleNamespace(  # noqa: E731
            returncode=1, stdout="", stderr="adb.EXE: device 'HT0ABC' not found")
        cfg = B.Config(adb_path=sys.executable, adb_serial="HT0ABC")
        rec = B.AdbOfflineRecovery()
        logger = logging.getLogger("bridge")
        with self.assertLogs(logger, level="DEBUG") as cm:
            for _ in range(5):
                B.adb_forward(cfg, runner, rec)
        warns = [r for r in cm.records if r.levelno == logging.WARNING]
        self.assertEqual(len(warns), 1)

    def test_missing_deck_is_retried_on_a_short_steady_beat(self):
        cfg = B.Config(adb_path=sys.executable, host="127.0.0.1", port=1, backoff_min=5,
                       backoff_max=30, connect_timeout=0.2)
        calls = []
        br = B.Bridge(cfg, B.Dispatcher(B.Mapper(cfg), B.HAClient(cfg, None, dry_run=True)),
                      use_adb=True, forward=lambda c: calls.append(time.monotonic()) and False)
        br.ADB_RETRY_S = 0.05
        th = threading.Thread(target=br.run, daemon=True)
        th.start()
        time.sleep(1.0)
        br.stop()
        th.join(3)
        # backoff_min alone would allow one try in this second; the steady beat many more
        self.assertGreaterEqual(len(calls), 4)

    def test_adb_retry_beat_is_short(self):
        self.assertLessEqual(B.Bridge.ADB_RETRY_S, 3)

    def test_backoff(self):
        b = B.Backoff(0.5, 4, rng=lambda: 0.5)
        self.assertEqual([b.next() for _ in range(6)], [0.5, 1, 2, 4, 4, 4])
        b.reset()
        self.assertEqual(b.next(), 0.5)


class LinkTests(unittest.TestCase):
    """Mock device -> Bridge -> fake HA, including link drops."""

    def setUp(self):
        quiet_logs()
        self.ha = FakeHA(token=TEST_TOKEN).start()
        self.addCleanup(self.ha.close)
        self.port = free_port()
        self.dev = MockDevice(port=self.port, quiet=True).start()
        self.addCleanup(lambda: self.dev.close())
        cfg = cfg_from(BASIC_TOML.replace("cooldown = 1.0", "cooldown = 0"))
        cfg.port = self.port
        cfg.ha_url = self.ha.url
        self.cfg = cfg
        self.forwards = 0

        def fake_forward(c):
            self.forwards += 1
            return True

        self.disp = B.Dispatcher(B.Mapper(cfg), B.HAClient(cfg, TEST_TOKEN))
        self.disp.start()
        self.bridge = B.Bridge(cfg, self.disp, use_adb=True, forward=fake_forward)
        self.t = threading.Thread(target=self.bridge.run, daemon=True)
        self.t.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.bridge.stop()
        self.t.join(3)
        self.disp.stop()

    def _send_until_link_up(self, button, event="press"):
        # The bridge only counts the link as "up" once a line arrives, so send
        # the first event as soon as the TCP client is connected.
        self.assertTrue(self.dev.wait_client(5), "bridge never connected")
        self.dev.send_event(button, event)

    def test_events_reach_ha(self):
        self._send_until_link_up("b2", "press")
        self.dev.send_event("b2", "release")
        self.dev.send_line("garbage")  # bad line must not break the link
        self.dev.send_event("unknown-button")
        self.dev.send_event("w", "press")
        self.assertTrue(self.ha.wait_for(3))
        paths = [r["path"] for r in self.ha.requests]
        self.assertEqual(paths, ["/api/services/cover/open_cover",
                                 "/api/services/cover/stop_cover",
                                 "/api/webhook/deck%20hook%2F1"])
        self.assertEqual(self.ha.requests[2]["body"]["button"], "w")

    def test_reconnect_after_drop(self):
        self._send_until_link_up("b1")
        self.assertTrue(self.ha.wait_for(1))
        self.dev.drop()  # simulate USB unplug
        self._send_until_link_up("b1")
        self.assertTrue(self.ha.wait_for(2))
        self.assertGreaterEqual(self.bridge.connections, 2)
        self.assertGreaterEqual(self.forwards, 2)  # adb forward re-run on reconnect

    def test_reconnect_after_device_restart(self):
        self._send_until_link_up("b1")
        self.assertTrue(self.ha.wait_for(1))
        self.dev.close()  # device binary gone entirely: connection refused for a while
        time.sleep(0.5)
        self.dev = MockDevice(port=self.port, quiet=True).start()
        self._send_until_link_up("b1")
        self.assertTrue(self.ha.wait_for(2))


class LoggingTests(unittest.TestCase):
    def test_json_fields_do_not_clobber_reserved_keys(self):
        buf = io.StringIO()
        B.setup_logging("INFO", "json")
        B.log.handlers[0].stream = buf
        B.logev(logging.INFO, "hello", ts=1, level="x", button="b1")
        out = json.loads(buf.getvalue())
        self.assertEqual(out["msg"], "hello")
        self.assertNotEqual(out["ts"], 1)
        self.assertEqual((out["field_ts"], out["field_level"], out["button"]), (1, "x", "b1"))


class CliTests(unittest.TestCase):
    def test_check_dry_run(self):
        buf = io.StringIO()
        orig = B.setup_logging

        def setup(level="INFO", fmt="text"):
            orig(level, fmt)
            B.log.handlers[0].stream = buf

        B.setup_logging = setup
        try:
            rc = B.main(["--check", "--dry-run", "--log-format", "json",
                         "-c", str(HERE.parent / "actions.example.toml")])
        finally:
            B.setup_logging = orig
        self.assertEqual(rc, 0)
        lines = [json.loads(l) for l in buf.getvalue().splitlines()]
        self.assertTrue(any(l["msg"] == "mapping" for l in lines))

    def test_missing_token_fails(self):
        env = os.environ.pop("HA_TOKEN", None)
        orig = B.setup_logging
        try:
            B.setup_logging = lambda *a, **k: orig("CRITICAL")
            rc = B.main(["--check", "-c", str(HERE.parent / "actions.example.toml")])
        finally:
            B.setup_logging = orig
            if env is not None:
                os.environ["HA_TOKEN"] = env
        self.assertEqual(rc, 2)


# ---------------------------------------------------------------------------
# Live state (tiles, feedback, push) — uses a frozen copy of the office mapping
# (tests/fixtures/actions.test.toml), NEVER the live actions.toml: button
# layouts are per-device user configuration, so no test may depend on one.
# ---------------------------------------------------------------------------

from fake_ha import OFFICE_FIXTURES  # noqa: E402

OFFICE = HERE / "fixtures" / "actions.test.toml"


def office_cfg() -> B.Config:
    return B.load_config(OFFICE)


def st(state, **attrs):
    return {"state": state, "attributes": attrs}


def wait_until(cond, timeout=5.0, step=0.02) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


class TileFormatTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.cfg = office_cfg()
        self.t = self.cfg.tiles

    def r(self, tid, s):
        return B.render_tile(self.t[tid], s)

    def test_office_tile_ids(self):
        self.assertEqual(list(self.t), ["temp", "humidity", "pc_power", "ac_status"])

    def test_numeric_tiles(self):
        self.assertEqual(self.r("temp", st("19.0")), "19.0°C")
        self.assertEqual(self.r("temp", st("19")), "19.0°C")
        self.assertEqual(self.r("temp", st("21.46")), "21.5°C")
        self.assertEqual(self.r("humidity", st("54.2")), "54%")
        self.assertEqual(self.r("humidity", st("54.6")), "55%")
        self.assertEqual(self.r("pc_power", st("14.0")), "14 W")
        self.assertEqual(self.r("pc_power", st("0")), "0 W")

    def test_unavailable_is_dashes(self):
        for tid in self.t:
            for s in (None, st("unavailable"), st("unknown")):
                with self.subTest(tid=tid, s=s):
                    self.assertEqual(self.r(tid, s), "--")

    def test_ac_status(self):
        cases = [
            (st("off", temperature=19), "Uit"),
            (st("heat", temperature=21), "Heat 21°"),
            (st("heat_cool", temperature=21), "Auto 21°"),
            (st("cool", temperature=23), "Cool 23°"),
            (st("heat", temperature=21.0), "Heat 21°"),
            (st("dry", temperature=21), "Dry"),
            (st("fan_only", temperature=21), "Fan"),
            (st("heat", temperature=None), "--"),  # no target -> can't format
            (st("heat"), "--"),
            (st("unavailable", temperature=21), "--"),
        ]
        for s, want in cases:
            with self.subTest(s=s):
                self.assertEqual(self.r("ac_status", s), want)

    def test_climate_code_hook_matches_declarative(self):
        hook = B.TileSpec(entity="climate.office", formatter="climate")
        for s in (st("off", temperature=19), st("heat", temperature=21),
                  st("heat_cool", temperature=21), st("cool", temperature=23),
                  st("dry", temperature=21), st("fan_only"), st("unavailable")):
            with self.subTest(s=s):
                self.assertEqual(B.render_tile(hook, s), self.r("ac_status", s))

    def test_attribute_source_and_format(self):
        spec = cfg_from('[tiles.x]\nentity = "climate.office"\nattribute = "current_temperature"\n'
                        'decimals = 1\nunit = "°"\n').tiles["x"]
        self.assertEqual(B.render_tile(spec, st("off", current_temperature=20)), "20.0°")
        self.assertEqual(B.render_tile(spec, st("off")), "--")
        spec = cfg_from('[tiles.x]\nentity = "sensor.a"\nformat = "{state}/{attr_unit_of_measurement}"\n'
                        ).tiles["x"]
        self.assertEqual(B.render_tile(spec, st("5", unit_of_measurement="W")), "5/W")

    def test_tile_config_errors(self):
        cases = {
            "no entity": '[tiles.x]\ndecimals = 1\n',
            "bad decimals": '[tiles.x]\nentity = "sensor.a"\ndecimals = "1"\n',
            "attr access": '[tiles.x]\nentity = "sensor.a"\nformat = "{value.__class__}"\n',
            "index access": '[tiles.x]\nentity = "sensor.a"\nformat = "{value[0]}"\n',
            "unknown key": '[tiles.x]\nentity = "sensor.a"\ncolour = "red"\n',
            "unknown formatter": '[tiles.x]\nentity = "sensor.a"\nformatter = "nope"\n',
            "bad format": '[tiles.x]\nentity = "sensor.a"\nformat = "{value"\n',
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(B.ConfigError):
                cfg_from(text)


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.b = office_cfg().buttons

    def fb(self, bid, s):
        return B.eval_feedback(self.b[bid].feedback, s)

    def test_office_buttons(self):
        self.assertEqual(list(self.b), ["ac_19", "ac_21", "ac_23", "ac_off", "light_boven",
                                        "staanlamp", "werkmodus", "office_off", "hal"])
        self.assertIsNone(self.b["werkmodus"].feedback)
        self.assertIsNone(self.b["office_off"].feedback)

    def test_ac_target_buttons(self):
        self.assertTrue(self.fb("ac_19", st("heat", temperature=19)))
        self.assertTrue(self.fb("ac_19", st("heat_cool", temperature=19.0)))
        self.assertFalse(self.fb("ac_19", st("off", temperature=19)))  # off wins
        self.assertFalse(self.fb("ac_19", st("heat", temperature=21)))
        self.assertTrue(self.fb("ac_21", st("heat", temperature=21)))
        self.assertTrue(self.fb("ac_23", st("cool", temperature=23)))
        self.assertFalse(self.fb("ac_23", st("cool")))  # attribute missing
        self.assertFalse(self.fb("ac_19", st("unavailable", temperature=19)))
        self.assertFalse(self.fb("ac_19", None))

    def test_ac_off_and_lights(self):
        self.assertTrue(self.fb("ac_off", st("off", temperature=19)))
        self.assertFalse(self.fb("ac_off", st("heat", temperature=19)))
        self.assertFalse(self.fb("ac_off", st("unavailable")))
        for bid in ("light_boven", "staanlamp"):
            self.assertTrue(self.fb(bid, st("on")))
            self.assertFalse(self.fb(bid, st("off")))
            self.assertFalse(self.fb(bid, st("unavailable")))

    def test_feedback_config(self):
        base = '[buttons.x]\ntype = "webhook"\nwebhook_id = "a"\n'
        fb = cfg_from(base + 'state_entity = "switch.a"\n').buttons["x"].feedback
        self.assertEqual(fb.state_in, ("on",))  # default rule
        fb = cfg_from(base + 'state_entity = "media_player.a"\n'
                             'active_when = { state = ["playing", "paused"] }\n').buttons["x"].feedback
        self.assertTrue(B.eval_feedback(fb, st("paused")))
        self.assertFalse(B.eval_feedback(fb, st("idle")))
        with self.assertRaises(B.ConfigError):
            cfg_from(base + 'active_when = { state = "on" }\n')
        with self.assertRaises(B.ConfigError):
            cfg_from(base + 'state_entity = "switch.a"\nactive_when = { attr = {} }\n')


class OfficeActionTests(unittest.TestCase):
    def setUp(self):
        self.b = office_cfg().buttons

    def body(self, bid):
        req = B.build_request("http://ha", TEST_TOKEN, self.b[bid].actions["press"], B.Event(bid, "press"))
        return urllib.parse.urlsplit(req.full_url).path, json.loads(req.data)

    def test_ac_script_calls(self):
        for t in (19, 21, 23):
            self.assertEqual(self.body(f"ac_{t}"),
                             ("/api/services/script/office_ac_set", {"temperatuur": t}))
            self.assertEqual(self.b[f"ac_{t}"].actions["press"].timeout, 15)

    def test_target_merged_into_body(self):
        self.assertEqual(self.body("ac_off"),
                         ("/api/services/climate/turn_off", {"entity_id": "climate.office"}))
        self.assertEqual(self.body("light_boven"),
                         ("/api/services/light/toggle", {"entity_id": "light.office_ceiling"}))
        self.assertEqual(self.body("werkmodus"),
                         ("/api/services/scene/turn_on", {"entity_id": "scene.office_work"}))
        self.assertEqual(self.body("office_off")[1]["entity_id"],
                         ["light.office_ceiling", "light.office_floor_lamp",
                          "light.office_desk_lamp"])

    def test_never_the_cloud_climate(self):
        for path in (HERE.parent / "actions.example.toml", OFFICE):
            with self.subTest(path.name):
                self._assert_no_cloud_climate(path)

    def _assert_no_cloud_climate(self, path):
        code = [l for l in path.read_text(encoding="utf-8").splitlines()
                if not l.lstrip().startswith("#")]
        self.assertNotIn("bureau_room_temperature", "\n".join(code))

    def test_data_target_overlap_rejected(self):
        with self.assertRaises(B.ConfigError):
            cfg_from('[buttons.x]\ntype = "service"\nservice = "a.b"\n'
                     'data = { entity_id = "a.x" }\ntarget = { entity_id = "a.y" }\n')

    def test_watched_entities(self):
        self.assertEqual(B.watched_entities(office_cfg()), [
            "sensor.office_temperature",
            "sensor.office_humidity",
            "sensor.pc_power",
            "climate.office",
            "light.office_ceiling",
            "light.office_floor_lamp",
            "input_text.navdeck_notificatie",
        ])


class PollerTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.ha = FakeHA(token=TEST_TOKEN, fixtures=OFFICE_FIXTURES).start()
        self.addCleanup(self.ha.close)
        self.cfg = office_cfg()
        self.cfg.ha_url = self.ha.url
        self.cfg.ha_timeout = 1
        self.views = []
        self.poller = B.StatePoller(lambda: self.cfg, B.HAStateReader(self.cfg, TEST_TOKEN),
                                    self.views.append)

    def test_initial_office_view(self):
        v = self.poller.poll_once()
        self.assertEqual(v, {
            ("tile", "temp"): "19.0°C", ("tile", "humidity"): "54%",
            ("tile", "pc_power"): "14 W", ("tile", "ac_status"): "Uit",
            ("state", "ac_19"): False, ("state", "ac_21"): False, ("state", "ac_23"): False,
            ("state", "ac_off"): True, ("state", "light_boven"): False,
            ("state", "staanlamp"): False, ("status", "ha"): "ok",
        })
        # one batch = each watched entity fetched exactly once
        self.assertEqual(sorted(self.ha.state_requests), sorted(B.watched_entities(self.cfg)))

    def test_changes_follow_ha(self):
        self.ha.set_state("climate.office", "heat", temperature=21)
        self.ha.set_state("light.office_ceiling", "on")
        v = self.poller.poll_once()
        self.assertEqual(v[("tile", "ac_status")], "Heat 21°")
        self.assertTrue(v[("state", "ac_21")])
        self.assertFalse(v[("state", "ac_off")])
        self.assertTrue(v[("state", "light_boven")])

    def test_ha_down_gives_dashes(self):
        self.ha.status_override = 503
        v = self.poller.poll_once()
        self.assertTrue(all(v[k] == "--" for k in v if k[0] == "tile"))
        self.assertTrue(all(v[k] is False for k in v if k[0] == "state"))
        self.assertIs(self.poller.ha_ok, False)
        self.assertEqual(v[("status", "ha")], "down")
        self.ha.status_override = None
        self.assertEqual(self.poller.poll_once()[("tile", "temp")], "19.0°C")
        self.assertIs(self.poller.ha_ok, True)

    def test_unreachable_and_bad_token(self):
        cfg = office_cfg()
        cfg.ha_url, cfg.ha_timeout = f"http://127.0.0.1:{free_port()}", 1
        v = B.StatePoller(lambda: cfg, B.HAStateReader(cfg, TEST_TOKEN), lambda v: None).poll_once()
        self.assertEqual(v[("tile", "ac_status")], "--")
        v = B.StatePoller(lambda: self.cfg, B.HAStateReader(self.cfg, "wrong-token-xyz"),
                          lambda v: None).poll_once()
        self.assertEqual(v[("tile", "temp")], "--")

    def test_missing_entity_is_not_fatal(self):
        self.ha.remove_state("light.office_floor_lamp")
        self.ha.set_state("sensor.office_temperature", "unavailable")
        v = self.poller.poll_once()
        self.assertFalse(v[("state", "staanlamp")])
        self.assertEqual(v[("tile", "temp")], "--")
        self.assertEqual(v[("tile", "humidity")], "54%")

    def test_no_reader_means_dashes(self):
        v = B.StatePoller(lambda: self.cfg, None, lambda v: None).poll_once()
        self.assertEqual(set(v.values()), {"--", False, "off"})
        self.assertEqual(v[("status", "ha")], "off")

    def test_notify_fires_only_on_change_not_on_baseline(self):
        notified = []
        poller = B.StatePoller(lambda: self.cfg, B.HAStateReader(self.cfg, TEST_TOKEN),
                               lambda v: None, on_notify=notified.append)
        self.ha.set_state("input_text.navdeck_notificatie", "Airco bureau 21 graden, verwarmen")
        poller.poll_once()  # first poll: baseline only, no notify fired
        self.assertEqual(notified, [])
        poller.poll_once()  # unchanged: still nothing
        self.assertEqual(notified, [])
        self.ha.set_state("input_text.navdeck_notificatie", "Iemand is thuis")
        poller.poll_once()
        self.assertEqual(notified, ["Iemand is thuis"])

    def test_notify_skips_unavailable(self):
        notified = []
        poller = B.StatePoller(lambda: self.cfg, B.HAStateReader(self.cfg, TEST_TOKEN),
                               lambda v: None, on_notify=notified.append)
        self.ha.remove_state("input_text.navdeck_notificatie")
        poller.poll_once()
        self.ha.set_state("input_text.navdeck_notificatie", "Iemand is thuis")
        poller.poll_once()
        self.assertEqual(notified, [])  # missing entity never became a baseline


class PushTests(unittest.TestCase):
    """Bridge -> mock deck pushes: resync on (re)connect, then changes only."""

    VIEW = {("tile", "temp"): "19.0°C", ("tile", "ac_status"): "Uit",
            ("state", "ac_off"): True, ("state", "light_boven"): False}

    def setUp(self):
        quiet_logs()
        self.port = free_port()
        self.dev = MockDevice(port=self.port, quiet=True).start()
        self.addCleanup(lambda: self.dev.close())
        self.cfg = office_cfg()
        self.cfg.port = self.port
        self.cfg.backoff_min, self.cfg.backoff_max = 0.05, 0.2
        self.cfg.resend_interval = 0

    def start_bridge(self):
        self.disp = B.Dispatcher(B.Mapper(self.cfg), B.HAClient(self.cfg, None, dry_run=True))
        self.disp.start()
        self.bridge = B.Bridge(self.cfg, self.disp, use_adb=False)
        self.bridge.set_view(self.VIEW)
        self.t = threading.Thread(target=self.bridge.run, daemon=True)
        self.t.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.bridge.stop()
        self.t.join(3)
        self.disp.stop()

    def test_resync_then_changes_only(self):
        self.start_bridge()
        self.assertTrue(self.dev.wait_received(4))
        self.assertEqual(self.dev.received, [
            {"type": "tile", "id": "temp", "text": "19.0°C"},
            {"type": "tile", "id": "ac_status", "text": "Uit"},
            {"type": "state", "id": "ac_off", "active": True},
            {"type": "state", "id": "light_boven", "active": False},
        ])
        self.bridge.set_view(self.VIEW)  # unchanged -> nothing sent
        new = dict(self.VIEW)
        new[("tile", "ac_status")] = "Heat 21°"
        new[("state", "ac_off")] = False
        self.bridge.set_view(new)
        self.assertTrue(self.dev.wait_received(6))
        time.sleep(0.3)
        self.assertEqual(self.dev.received[4:], [
            {"type": "tile", "id": "ac_status", "text": "Heat 21°"},
            {"type": "state", "id": "ac_off", "active": False},
        ])
        self.assertEqual(self.dev.tiles, {"temp": "19.0°C", "ac_status": "Heat 21°"})

    def test_full_resync_after_reconnect(self):
        self.start_bridge()
        self.assertTrue(self.dev.wait_received(4))
        self.dev.drop()
        self.assertTrue(self.dev.wait_received(8), "no resync after reconnect")
        self.assertEqual(self.dev.received[4:], self.dev.received[:4])
        self.assertEqual(self.bridge.resyncs, 2)

    def test_periodic_resend(self):
        self.cfg.resend_interval = 0.5
        self.start_bridge()
        self.assertTrue(self.dev.wait_received(8, timeout=3), "no periodic full re-send")

    def test_wire_format_is_raw_utf8(self):
        line = B.view_line(("tile", "temp"), "19.0°C")
        self.assertEqual(line, '{"type":"tile","id":"temp","text":"19.0°C"}\n')
        self.assertIn("°".encode("utf-8"), line.encode("utf-8"))
        self.assertEqual(B.view_line(("state", "x"), 1), '{"type":"state","id":"x","active":true}\n')
        self.assertEqual(B.view_line(("status", "ha"), "down"),
                         '{"type":"status","id":"ha","state":"down"}\n')

    def test_push_notify_sent_once_not_resent(self):
        self.start_bridge()
        self.assertTrue(self.dev.wait_received(4))  # initial resync
        self.assertTrue(self.bridge.push_notify("Iemand is thuis"))
        self.assertTrue(self.dev.wait_received(5))
        self.assertEqual(self.dev.received[-1]["type"], "notify")
        self.assertEqual(self.dev.received[-1]["text"], "Iemand is thuis")
        self.bridge.set_view(self.VIEW)  # unrelated view push: notify must not repeat
        time.sleep(0.2)
        self.assertEqual(self.dev.received[-1]["type"], "notify")

    def test_heartbeat_resends_status_line(self):
        self.cfg.heartbeat_interval = 0.3
        self.VIEW = dict(self.VIEW)
        self.VIEW[("status", "ha")] = "ok"
        self.start_bridge()
        self.assertTrue(self.dev.wait_received(5))  # resync incl. status
        self.assertTrue(self.dev.wait_received(7, timeout=4), "no heartbeat")
        beats = [m for m in self.dev.received[5:] if m.get("type") == "status"]
        self.assertTrue(beats)
        self.assertEqual(beats[0], {"type": "status", "id": "ha", "state": "ok"})

    def test_heartbeat_gating(self):
        bridge = B.Bridge(self.cfg, B.Dispatcher(B.Mapper(self.cfg),
                           B.HAClient(self.cfg, None, dry_run=True)), use_adb=False)
        bridge.set_view({("status", "ha"): "ok"})
        self.assertFalse(bridge.heartbeat(now=100.0), "no link -> nothing sent")
        bridge.cfg.heartbeat_interval = 0
        self.assertFalse(bridge.heartbeat(now=100.0), "0 = off")

    def test_push_notify_without_link_returns_false(self):
        bridge = B.Bridge(self.cfg, B.Dispatcher(B.Mapper(self.cfg),
                           B.HAClient(self.cfg, None, dry_run=True)), use_adb=False)
        self.assertFalse(bridge.push_notify("no link yet"))


class EndToEndStateTests(unittest.TestCase):
    """fake HA -> poller -> bridge -> mock deck, with live changes."""

    def setUp(self):
        quiet_logs()
        self.ha = FakeHA(token=TEST_TOKEN, fixtures=OFFICE_FIXTURES).start()
        self.addCleanup(self.ha.close)
        self.port = free_port()
        self.dev = MockDevice(port=self.port, quiet=True).start()
        self.addCleanup(lambda: self.dev.close())
        cfg = office_cfg()
        cfg.port, cfg.ha_url, cfg.ha_timeout = self.port, self.ha.url, 1
        cfg.poll_interval, cfg.resend_interval = 0.1, 0
        cfg.heartbeat_interval = 0  # "changes only" below: no periodic status re-send
        cfg.backoff_min, cfg.backoff_max = 0.05, 0.2
        self.disp = B.Dispatcher(B.Mapper(cfg), B.HAClient(cfg, TEST_TOKEN))
        self.disp.start()
        self.bridge = B.Bridge(cfg, self.disp, use_adb=False)
        self.poller = B.StatePoller(lambda: cfg, B.HAStateReader(cfg, TEST_TOKEN), self.bridge.set_view)
        self.poller.start()
        self.t = threading.Thread(target=self.bridge.run, daemon=True)
        self.t.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.poller.stop()
        self.bridge.stop()
        self.t.join(3)
        self.disp.stop()

    def test_states_flow_and_press_still_works(self):
        self.assertTrue(wait_until(lambda: self.dev.tiles.get("temp") == "19.0°C"))
        self.assertEqual(self.dev.tiles, {"temp": "19.0°C", "humidity": "54%", "pc_power": "14 W",
                                          "ac_status": "Uit"})
        self.assertTrue(self.dev.states["ac_off"])
        n = len(self.dev.received)
        self.ha.set_state("climate.office", "heat_cool", temperature=23)
        self.assertTrue(wait_until(lambda: self.dev.tiles["ac_status"] == "Auto 23°"))
        self.assertTrue(wait_until(lambda: self.dev.states.get("ac_23") is True))
        time.sleep(0.4)  # several more polls with no change
        ids = sorted(m["id"] for m in self.dev.received[n:])
        self.assertEqual(ids, ["ac_23", "ac_off", "ac_status"])  # changes only
        # button press goes out while state is flowing
        self.dev.send_event("ac_19", "press")
        self.assertTrue(self.ha.wait_for(1))
        self.assertEqual(self.ha.requests[0]["body"], {"temperatuur": 19})
        # HA goes away -> tiles drop to "--"
        self.ha.status_override = 503
        self.assertTrue(wait_until(lambda: set(self.dev.tiles.values()) == {"--"}))
        self.assertFalse(any(self.dev.states.values()))


class StatusFileTests(unittest.TestCase):
    def test_writes_atomic_json_and_removes_on_stop(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "status.json"
            cfg = B.Config()
            bridge = B.Bridge(cfg, B.Dispatcher(B.Mapper(cfg),
                              B.HAClient(cfg, None, dry_run=True)), use_adb=False)
            sf = B.StatusFile(path, bridge, lambda: "down")
            sf.write()
            st = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual((st["link"], st["ha"]), (False, "down"))
            self.assertAlmostEqual(st["ts"], time.time(), delta=5)
            bridge.connected.set()
            sf.write()
            self.assertTrue(json.loads(path.read_text(encoding="utf-8"))["link"])
            self.assertFalse((Path(d) / "status.json.tmp").exists())
            # the view the deck is told to show (the Windows app's mirror), as JSON
            bridge._view = {("tile", "t"): "21.5°C", ("state", "b"): True,
                            ("level", "d"): {"value": 40, "on": True}, B.STATUS_KEY: "ok"}
            sf.write()
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["view"],
                             {"tiles": {"t": "21.5°C"}, "states": {"b": True},
                              "levels": {"d": {"value": 40, "on": True}}})
            sf.start()
            sf.stop()
            self.assertFalse(path.exists())

    def test_path_resolves_next_to_config_and_can_be_disabled(self):
        cfg = B.Config(path=Path("/x/actions.toml"))
        self.assertEqual(B.resolve_status_file(cfg), Path("/x/status.json"))
        cfg.status_file = ""
        self.assertIsNone(B.resolve_status_file(cfg))


HELLO = {"type": "hello", "app": "android",
         "caps": {"sounds": ["notifications/Altair.ogg", "notifications/F1_New_SMS.ogg",
                             "ui/Effect_Tick_nav4.ogg"],
                  "sound_defaults": {"notify_sound": "notifications/F1_New_SMS.ogg",
                                     "click_sound": "ui/Effect_Tick_nav4.ogg"}},
         "settings": {"notify_sound": "", "click_sound": ""}}


class DeckSoundParseTests(unittest.TestCase):
    def test_parse_hello(self):
        h = B.parse_hello(json.dumps(HELLO).encode())
        self.assertEqual(h["caps"]["sounds"], HELLO["caps"]["sounds"])
        self.assertEqual(h["settings"], {"notify_sound": "", "click_sound": ""})

    def test_parse_hello_ignores_other_lines_and_cleans_bad_fields(self):
        self.assertIsNone(B.parse_hello(b'{"button":"b1","event":"press"}'))
        self.assertIsNone(B.parse_hello(b'{"type":"tile","id":"x","text":"1"}'))
        self.assertIsNone(B.parse_hello(b"not json"))
        self.assertIsNone(B.parse_hello(b"[1,2]"))
        h = B.parse_hello(b'{"type":"hello","caps":{"sounds":["a/b.ogg",3,null]},"settings":7}')
        self.assertEqual(h["caps"]["sounds"], ["a/b.ogg"])
        self.assertEqual(h["settings"], {})
        h = B.parse_hello(b'{"type":"hello"}')  # e.g. a future deck without sounds
        self.assertEqual(h["caps"]["sounds"], [])

    def test_hello_is_not_a_button_event(self):
        self.assertIsNone(B.parse_event(json.dumps(HELLO)))

    def test_sound_settings_from(self):
        self.assertEqual(B.sound_settings_from({"notify_sound": " ui/a.ogg ", "click_sound": 5,
                                                "notify": "all"}),
                         {"notify_sound": "ui/a.ogg", "click_sound": ""})
        self.assertEqual(B.sound_settings_from(None), {"notify_sound": "", "click_sound": ""})

    def test_haptics_from(self):
        self.assertIs(B.haptics_from({"haptics": False}), False)
        self.assertIs(B.haptics_from({"haptics": True}), True)
        self.assertIs(B.haptics_from({"haptics": "no"}), True, "not a bool: default on")
        self.assertIs(B.haptics_from(None), True)

    def test_wire_format(self):
        self.assertEqual(B.message_line({"type": "play_sound", "sound": "ui/é.ogg"}),
                         '{"type":"play_sound","sound":"ui/é.ogg"}\n')


class DeckSoundLinkTests(unittest.TestCase):
    """hello / settings / play_sound against the mock deck."""

    SOUNDS = {"notify_sound": "notifications/Altair.ogg", "click_sound": ""}

    def setUp(self):
        quiet_logs()
        self.port = free_port()
        self.dev = MockDevice(port=self.port, quiet=True, hello=HELLO).start()
        self.addCleanup(lambda: self.dev.close())
        self.cfg = office_cfg()
        self.cfg.port = self.port
        self.cfg.backoff_min, self.cfg.backoff_max = 0.05, 0.2
        self.cfg.resend_interval = 0
        self.cfg.heartbeat_interval = 0
        self.submitted = []
        self.disp = B.Dispatcher(B.Mapper(self.cfg), B.HAClient(self.cfg, None, dry_run=True))
        self.disp.submit = self.submitted.append  # nothing may reach Home Assistant
        self.bridge = B.Bridge(self.cfg, self.disp, use_adb=False)
        self.bridge.set_view({("tile", "temp"): "19.0°C"})

    def start(self):
        self.t = threading.Thread(target=self.bridge.run, daemon=True)
        self.t.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.bridge.stop()
        self.t.join(3)

    def settings_msgs(self):
        return [m for m in self.dev.received if m.get("type") == "settings"]

    def test_hello_is_stored(self):
        self.start()
        self.assertTrue(wait_until(lambda: self.bridge.deck_hello is not None))
        self.assertEqual(self.bridge.deck_hello["caps"]["sounds"], HELLO["caps"]["sounds"])
        self.assertEqual(self.submitted, [])

    def test_device_sized_hello_fits_in_one_line(self):
        big = json.loads(json.dumps(HELLO))
        big["caps"]["sounds"] = [f"ringtones/Some_Long_Ringtone_Name_{i:03d}.ogg"
                                 for i in range(400)]
        self.assertGreater(len(json.dumps(big)), 16 * 1024)
        self.dev.hello = big
        self.start()
        self.assertTrue(wait_until(lambda: self.bridge.deck_hello is not None))
        self.assertEqual(len(self.bridge.deck_hello["caps"]["sounds"]), 400)

    def test_no_settings_pushed_without_a_choice(self):
        self.start()
        self.assertTrue(self.dev.wait_received(1))
        time.sleep(0.2)
        self.assertEqual(self.settings_msgs(), [])

    def test_settings_pushed_after_resync_and_on_every_reconnect(self):
        self.assertFalse(self.bridge.set_sound_settings(self.SOUNDS), "no link yet: not sent")
        self.start()
        self.assertTrue(self.dev.wait_received(2))
        self.assertEqual(self.dev.received[0]["type"], "tile")
        self.assertEqual(self.dev.received[1], {"type": "settings", **self.SOUNDS})
        self.assertEqual(self.dev.sound_settings, self.SOUNDS)
        self.dev.drop()
        self.assertTrue(self.dev.wait_received(4), "no resync + settings after reconnect")
        self.assertEqual(self.dev.received[3], {"type": "settings", **self.SOUNDS})

    def test_haptics_rides_along_with_the_settings(self):
        self.bridge.set_haptics(False)
        self.bridge.set_sound_settings(self.SOUNDS)
        self.start()
        self.assertTrue(self.dev.wait_received(2))
        self.assertEqual(self.dev.received[1], {"type": "settings", **self.SOUNDS,
                                                "haptics": False})
        self.assertIs(self.dev.haptics, False)
        self.assertEqual(self.submitted, [])

    def test_haptics_never_set_is_not_sent(self):
        self.bridge.set_sound_settings(self.SOUNDS)
        self.start()
        self.assertTrue(self.dev.wait_received(2))
        self.assertNotIn("haptics", self.dev.received[1])

    def test_live_change_is_pushed(self):
        self.start()
        self.assertTrue(self.dev.wait_received(1))
        self.assertTrue(wait_until(lambda: self.bridge.set_sound_settings(
            {"notify_sound": "", "click_sound": "ui/Effect_Tick_nav4.ogg"})))
        self.assertTrue(wait_until(
            lambda: self.dev.sound_settings.get("click_sound") == "ui/Effect_Tick_nav4.ogg"))

    def test_play_sound_reaches_deck_and_never_ha(self):
        self.assertFalse(self.bridge.play_sound("ui/Effect_Tick_nav4.ogg"), "no link: dropped")
        self.start()
        self.assertTrue(self.dev.wait_received(1))
        self.assertTrue(wait_until(lambda: self.bridge.play_sound("notifications/Altair.ogg")))
        self.assertTrue(wait_until(lambda: self.dev.played == ["notifications/Altair.ogg"]))
        self.assertFalse(self.bridge.play_sound(""))
        self.assertEqual(self.submitted, [])

    def test_status_file_reports_deck_sounds(self):
        with tempfile.TemporaryDirectory() as d:
            sf = B.StatusFile(Path(d) / "status.json", self.bridge, lambda: "ok")
            self.assertNotIn("deck", sf.snapshot())
            self.bridge.deck_hello = B.parse_hello(json.dumps(HELLO))
            sf.write()
            st = json.loads((Path(d) / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(st["deck"]["sounds"], HELLO["caps"]["sounds"])
            self.assertEqual(st["deck"]["sound_defaults"]["click_sound"],
                             "ui/Effect_Tick_nav4.ogg")
            self.assertEqual(st["deck"]["settings"], HELLO["settings"])
            self.assertIs(st["deck"]["haptics"], False, "no caps.haptics: can't vibrate")
            hello = json.loads(json.dumps(HELLO))
            hello["caps"]["haptics"] = True
            self.bridge.deck_hello = B.parse_hello(json.dumps(hello))
            sf.write()
            st = json.loads((Path(d) / "status.json").read_text(encoding="utf-8"))
            self.assertIs(st["deck"]["haptics"], True)


class DeckSettingsWatcherTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.settings = self.dir / "settings.json"
        self.play = self.dir / "play_sound.json"
        self.pushed, self.played = [], []
        self.bridge = SimpleNamespace(set_sound_settings=self.pushed.append,
                                      play_sound=self.played.append)
        self.now = 1000.0
        self.writes = 0
        self.w = B.DeckSettingsWatcher(self.bridge, self.settings, self.play,
                                       clock=lambda: self.now)

    def write_settings(self, **kw):
        self.settings.write_text(json.dumps({"notify": "problems", **kw}), encoding="utf-8")
        # make sure the mtime moves even on a coarse clock (Windows): count the writes, not
        # the pushes, since a test may replace set_sound_settings and push nothing
        self.writes += 1
        st = self.settings.stat()
        os.utime(self.settings, (st.st_atime, st.st_mtime + self.writes))

    def test_missing_file_means_defaults_once(self):
        self.w.check()
        self.w.check()
        self.assertEqual(self.pushed, [{"notify_sound": "", "click_sound": ""}])

    def test_pushes_on_change_only(self):
        self.write_settings(notify_sound="notifications/Altair.ogg")
        self.w.check()
        self.w.check()
        self.assertEqual(self.pushed, [{"notify_sound": "notifications/Altair.ogg",
                                        "click_sound": ""}])
        self.write_settings(notify_sound="notifications/Altair.ogg", click_sound="ui/x.ogg")
        self.w.check()
        self.assertEqual(self.pushed[-1]["click_sound"], "ui/x.ogg")
        self.assertEqual(len(self.pushed), 2)

    def test_haptics_set_before_the_push(self):
        order = []
        self.bridge.set_haptics = lambda on: order.append(("haptics", on))
        self.bridge.set_sound_settings = lambda s: order.append(("push", s["click_sound"]))
        self.write_settings(haptics=False)
        self.w.check()
        self.assertEqual(order, [("haptics", False), ("push", "")])
        self.write_settings()
        self.w.check()
        self.assertEqual(order[-2], ("haptics", True), "absent = default on")

    def test_half_written_file_is_retried(self):
        self.settings.write_text("{not json", encoding="utf-8")
        self.w.check()
        self.assertEqual(self.pushed, [])
        self.write_settings(click_sound="ui/x.ogg")
        self.w.check()
        self.assertEqual(self.pushed, [{"notify_sound": "", "click_sound": "ui/x.ogg"}])

    def test_play_request_is_played_once_and_deleted(self):
        self.play.write_text(json.dumps({"sound": "ui/x.ogg", "ts": self.now - 1}),
                             encoding="utf-8")
        self.w.check()
        self.w.check()
        self.assertEqual(self.played, ["ui/x.ogg"])
        self.assertFalse(self.play.exists())

    def test_wake_request_goes_to_linked_decks_only(self):
        sent = []
        linked = SimpleNamespace(connected=SimpleNamespace(is_set=lambda: True),
                                 backlight_command=lambda a: sent.append(("a", a)),
                                 set_volume=lambda v: None, set_sound_settings=lambda s: None)
        offline = SimpleNamespace(connected=SimpleNamespace(is_set=lambda: False),
                                  backlight_command=lambda a: sent.append(("b", a)),
                                  set_volume=lambda v: None, set_sound_settings=lambda s: None)
        self.w.bridges = [linked, offline]
        self.play.write_text(json.dumps({"backlight": {"level": None}, "volume": 40,
                                         "ts": self.now - 1}), encoding="utf-8")
        self.w.check()
        self.assertEqual(len(sent), 1)
        name, action = sent[0]
        self.assertEqual(name, "a")
        self.assertEqual((action.kind, action.level, action.toggle), ("backlight", None, False))
        self.assertFalse(self.play.exists())

    def test_stale_play_request_is_dropped(self):
        self.play.write_text(json.dumps({"sound": "ui/x.ogg", "ts": self.now - 60}),
                             encoding="utf-8")
        self.w.check()
        self.assertEqual(self.played, [])
        self.assertFalse(self.play.exists())

    def test_thread_runs_and_stops(self):
        self.w.INTERVAL = 0.02
        self.w.clock = time.time
        self.w.start()
        self.addCleanup(self.w.stop)
        self.play.write_text(json.dumps({"sound": "ui/x.ogg", "ts": time.time()}),
                             encoding="utf-8")
        self.assertTrue(wait_until(lambda: self.played == ["ui/x.ogg"]))


import urllib.parse  # noqa: E402  (used by OfficeActionTests)

if __name__ == "__main__":
    unittest.main()
