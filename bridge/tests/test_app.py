"""The host's shared logic (navdeck_host: settings, status, sounds, supervisor), formerly
the tkinter tray app's non-GUI modules."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import i18n  # noqa: E402
from navdeck_host import settings, sounds, status, supervisor  # noqa: E402
from navdeck_host.paths import BRIDGE_DIR  # noqa: E402


class SettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sub" / "settings.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_missing_file_gives_defaults(self):
        self.assertEqual(settings.load(self.path), settings.Settings())

    def test_roundtrip_creates_folder(self):
        s = settings.Settings(notify="all", config_path=r"C:\x\actions.toml",
                              bridge_args="--dry-run")
        settings.save(self.path, s)
        self.assertEqual(settings.load(self.path), s)
        self.assertFalse(self.path.with_name("settings.json.tmp").exists())

    def test_corrupt_file_gives_defaults(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(settings.load(self.path), settings.Settings())
        self.path.write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(settings.load(self.path), settings.Settings())

    def test_unknown_keys_ignored_and_bad_values_fixed(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"notify": "loud", "future": 1, "stale_after": "x",
                                         "bridge_args": "  --dry-run  "}), encoding="utf-8")
        s = settings.load(self.path)
        self.assertEqual(s.notify, "problems")
        self.assertEqual(s.stale_after, 10.0)
        self.assertEqual(s.bridge_args, "--dry-run")

    def test_stale_after_floor(self):
        self.assertEqual(settings.Settings(stale_after=0.5).validated().stale_after, 3.0)

    def test_bridge_argv_keeps_backslashes_and_quotes(self):
        s = settings.Settings(bridge_args=r'--dry-run -c "C:\My Deck\a.toml" --ha-url http://h:1')
        self.assertEqual(s.bridge_argv(),
                         ["--dry-run", "-c", r"C:\My Deck\a.toml", "--ha-url", "http://h:1"])
        self.assertEqual(settings.Settings().bridge_argv(), [])


class EvaluateTest(unittest.TestCase):
    def ev(self, st, now=100.0):
        return status.evaluate(st, now, 10)

    def test_missing(self):
        self.assertEqual(self.ev(None).state, "red")
        self.assertIn("not connected", self.ev(None).detail)

    def test_stale(self):
        s = self.ev({"ts": 80, "link": True, "ha": "ok"})
        self.assertEqual(s.state, "red")
        self.assertIn("20 s", s.detail)

    def test_bad_ts_is_stale(self):
        self.assertEqual(self.ev({"ts": "x", "link": True, "ha": "ok"}).state, "red")

    def test_booting(self):
        s = self.ev({"ts": 99, "link": False, "ha": "ok", "booting": True, "powered_off": True})
        self.assertEqual((s.state, s.kind), ("amber", "booting"))  # before "off": coming back
        self.assertEqual(s.title, i18n.tr("title_booting"))
        self.assertEqual(s.detail, i18n.tr("st_booting"))
        st = {"ts": 99, "link": False, "ha": "ok",
              "devices": {"a": {"booting": False}, "b": {"booting": True}}}
        self.assertEqual(self.ev(st).kind, "booting")
        self.assertEqual(self.ev({"ts": 99, "link": True, "ha": "ok", "booting": True}).state,
                         "green")  # a link is a link

    def test_switched_off_on_purpose(self):
        s = self.ev({"ts": 99, "link": False, "ha": "ok", "powered_off": True})
        self.assertEqual((s.state, s.kind), ("red", "off"))
        self.assertIn("power button", s.detail)
        # one of two decks off is still a fault for the other
        two = {"ts": 99, "link": False, "ha": "ok",
               "devices": {"a": {"powered_off": True}, "b": {"powered_off": False}}}
        self.assertEqual(self.ev(two).kind, "")
        self.assertEqual(self.ev({"ts": 99, "link": True, "ha": "ok",
                                  "powered_off": True}).state, "green")

    def test_no_link(self):
        s = self.ev({"ts": 99, "link": False, "ha": "ok"})
        self.assertEqual((s.state, s.detail), ("red", "deck not connected"))

    def test_ha_states(self):
        self.assertEqual(self.ev({"ts": 99, "link": True, "ha": "ok"}).state, "green")
        self.assertEqual(self.ev({"ts": 99, "link": True, "ha": "down"}).state, "amber")
        self.assertEqual(self.ev({"ts": 99, "link": True, "ha": "off"}).state, "amber")

    def test_tooltip_limit(self):
        s = status.Status("green", "x" * 300)
        self.assertEqual(len(s.tooltip()), 127)
        self.assertTrue(s.tooltip().startswith("NavDeck: connected - "))


class PollTest(unittest.TestCase):
    def test_file_states(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "status.json"
            self.assertEqual(status.poll(p, 10, now=lambda: 5).state, "red")
            p.write_text("{half", encoding="utf-8")
            self.assertIsNone(status.poll(p, 10, now=lambda: 5))  # mid-write: keep
            p.write_text(json.dumps({"ts": 4, "link": True, "ha": "ok"}), encoding="utf-8")
            self.assertEqual(status.poll(p, 10, now=lambda: 5).state, "green")


def S(state: str) -> status.Status:
    return status.Status(state, state)


class NotifyDecisionTest(unittest.TestCase):
    def test_modes(self):
        self.assertFalse(status.wants_notification("off", "red"))
        self.assertTrue(status.wants_notification("problems", "red"))
        self.assertTrue(status.wants_notification("problems", "amber"))
        self.assertFalse(status.wants_notification("problems", "green"))
        self.assertTrue(status.wants_notification("all", "green"))


class DebouncerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.mode = "all"
        self.d = status.Debouncer(lambda: self.mode)

    def test_first_status_shown_without_notification(self):
        self.assertEqual(self.d.update(S("red")), (True, False))
        self.assertEqual(self.d.shown, "red")

    def test_change_needs_two_polls(self):
        self.d.update(S("green"))
        self.assertEqual(self.d.update(S("red")), (False, False))
        self.assertEqual(self.d.shown, "green")
        self.assertEqual(self.d.update(S("red")), (True, True))
        self.assertEqual(self.d.shown, "red")

    def test_blip_is_swallowed(self):
        self.d.update(S("green"))
        self.d.update(S("red"))
        self.assertEqual(self.d.update(S("green")), (False, False))
        self.assertEqual(self.d.update(S("red")), (False, False))  # candidate reset
        self.assertEqual(self.d.shown, "green")

    def test_candidate_switch_restarts_wait(self):
        self.d.update(S("green"))
        self.d.update(S("red"))
        self.assertEqual(self.d.update(S("amber")), (False, False))
        self.assertEqual(self.d.update(S("amber")), (True, True))

    def test_problems_mode_skips_green(self):
        self.mode = "problems"
        self.d.update(S("red"))
        self.d.update(S("green"))
        self.assertEqual(self.d.update(S("green")), (True, False))
        self.d.update(S("amber"))
        self.assertEqual(self.d.update(S("amber")), (True, True))

    def test_mode_is_read_live(self):
        self.mode = "off"
        self.d.update(S("green"))
        self.d.update(S("red"))
        self.assertEqual(self.d.update(S("red")), (True, False))
        self.mode = "problems"
        self.d.update(S("amber"))
        self.assertEqual(self.d.update(S("amber")), (True, True))


class CommandTest(unittest.TestCase):
    def test_source(self):
        argv = supervisor.bridge_command(Path("a.toml"), Path("s.json"), ["--dry-run"],
                                         executable="py.exe")
        self.assertEqual(argv, ["py.exe", "-u", str(BRIDGE_DIR / "bridge.py"), "-c", "a.toml",
                                "--status-file", "s.json", "--dry-run"])

class RotateTest(unittest.TestCase):
    def test_rotate(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bridge.log"
            self.assertFalse(supervisor.rotate_log(p, 10))  # missing: fine
            p.write_bytes(b"x" * 5)
            self.assertFalse(supervisor.rotate_log(p, 10))
            p.write_bytes(b"y" * 20)
            self.assertTrue(supervisor.rotate_log(p, 10))
            self.assertFalse(p.exists())
            self.assertEqual(Path(d, "bridge.log.1").read_bytes(), b"y" * 20)


class RestartDelayTest(unittest.TestCase):
    def test_backoff_and_reset(self):
        r = supervisor.RestartDelay(2, 60, 60)
        self.assertEqual([r.after_exit(1) for _ in range(7)], [2, 4, 8, 16, 32, 60, 60])
        self.assertEqual(r.after_exit(120), 2)  # it ran long enough: healthy again


class FakeProc:
    def __init__(self) -> None:
        self.returncode = None
        self.pid = 4242
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 1

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class FakeTree:
    def __init__(self) -> None:
        self.killed = self.closed = False

    def creationflags(self) -> int:
        return 0

    def adopt(self, proc) -> None:
        pass

    def kill(self) -> None:
        self.killed = True

    def close(self) -> None:
        self.closed = True


class SupervisorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.status = d / "status.json"
        self.t = 0.0
        self.procs: list[FakeProc] = []
        self.argvs: list[list[str]] = []

        def popen(argv, **kw):
            self.argvs.append(argv)
            self.assertIs(kw["stdin"], subprocess.DEVNULL)
            self.assertIs(kw["stderr"], subprocess.STDOUT)
            p = FakeProc()
            self.procs.append(p)
            return p

        self.changes = 0
        self.sup = supervisor.Supervisor(lambda: ["bridge", str(len(self.argvs))],
                                         d / "logs" / "bridge.log", self.status,
                                         popen=popen, clock=lambda: self.t,
                                         on_change=self._changed)
        self.sup.tree_factory = FakeTree
        self.sup.wanted = True
        self.sup.next_start = 0.0

    def _changed(self):
        self.changes += 1

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_spawn_logs_and_restarts_with_backoff(self):
        self.sup.step()
        self.assertEqual(len(self.procs), 1)
        self.assertTrue(self.sup.running())
        log = (Path(self.tmp.name) / "logs" / "bridge.log").read_text(encoding="utf-8")
        self.assertIn("starting bridge", log)

        self.status.write_text("{}", encoding="utf-8")
        self.procs[0].returncode = 2  # crash
        self.t = 1.0
        self.sup.step()
        self.assertFalse(self.status.exists())  # stale status removed
        self.assertEqual(self.sup.last_exit, 2)
        self.assertIn("reconnecting in 2 s", self.sup.describe())
        self.t = 2.5
        self.sup.step()
        self.assertEqual(len(self.procs), 1)  # still waiting
        self.t = 3.0
        self.sup.step()
        self.assertEqual(len(self.procs), 2)
        self.assertEqual(self.argvs[1], ["bridge", "1"])  # argv rebuilt per start
        self.assertGreaterEqual(self.changes, 3)

    def test_stop_kills_and_does_not_restart(self):
        self.sup.step()
        tree = self.sup._tree
        self.sup.stop()
        self.assertTrue(self.procs[0].terminated)
        self.assertTrue(tree.killed and tree.closed)
        self.assertEqual(self.sup.describe(), "not connected")
        self.t = 100
        self.sup.step()
        self.assertEqual(len(self.procs), 1)

    def test_restart_spawns_fresh(self):
        self.sup.step()
        with mock.patch.object(self.sup, "start"):  # don't start the real thread
            self.sup.restart()
        self.assertTrue(self.procs[0].terminated)
        self.sup.step()
        self.assertEqual(len(self.procs), 2)

    def test_spawn_failure_retries(self):
        def boom(argv, **kw):
            raise FileNotFoundError("no python")
        self.sup.popen = boom
        self.sup.step()
        self.assertFalse(self.sup.running())
        self.assertEqual(self.sup.last_exit, -1)
        self.assertGreater(self.sup.next_start, self.t)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class ProcessTreeTest(unittest.TestCase):
    """Real processes: stopping must also end a grandchild (venv/Store python launchers)."""

    def test_stop_kills_grandchild(self):
        import time
        # killed processes release their log handle a moment later: don't fail cleanup on it
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            pidfile = Path(d) / "gc.pid"
            grandchild = (f"import os,time; open({str(pidfile)!r},'w').write(str(os.getpid())); "
                          "time.sleep(120)")
            child = (f"import subprocess,sys; subprocess.run([sys.executable,'-c',{grandchild!r}])")
            sup = supervisor.Supervisor(lambda: [sys.executable, "-c", child],
                                        Path(d) / "bridge.log", Path(d) / "status.json")
            sup.wanted, sup.next_start = True, 0.0
            sup.step()
            try:
                deadline = time.monotonic() + 20
                while not pidfile.exists() and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertTrue(pidfile.exists(), "grandchild never started")
                time.sleep(0.2)
                gc_pid = int(pidfile.read_text())
                self.assertTrue(_pid_alive(gc_pid))
            finally:
                sup.stop()
            deadline = time.monotonic() + 5
            while _pid_alive(gc_pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertFalse(_pid_alive(gc_pid), "grandchild survived stop()")


def _pid_alive(pid: int) -> bool:
    import ctypes
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


STATUS_WITH_DECK = {
    "ts": 1.0, "link": True, "ha": "ok",
    "deck": {"app": "android",
             "sounds": ["alarms/Alarm_Beep.ogg", "notifications/Altair.ogg",
                        "notifications/F1_New_SMS.ogg", "ui/Effect_Tick_nav4.ogg", "ui/Lock.ogg"],
             "sound_defaults": {"notify_sound": "notifications/F1_New_SMS.ogg",
                                "click_sound": "ui/Effect_Tick_nav4.ogg"},
             "settings": {"notify_sound": "", "click_sound": ""}}}


class SoundSettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.json"

    def test_defaults_are_deck_defaults(self):
        s = settings.Settings()
        self.assertEqual((s.notify_sound, s.click_sound), ("", ""))

    def test_roundtrip_and_cleanup(self):
        settings.save(self.path, settings.Settings(notify_sound=" notifications/Altair.ogg ",
                                                   click_sound="ui/Lock.ogg"))
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["notify_sound"], "notifications/Altair.ogg")
        s = settings.load(self.path)
        self.assertEqual((s.notify_sound, s.click_sound),
                         ("notifications/Altair.ogg", "ui/Lock.ogg"))
        self.path.write_text(json.dumps({"notify_sound": 3, "click_sound": None}),
                             encoding="utf-8")
        s = settings.load(self.path)
        self.assertEqual((s.notify_sound, s.click_sound), ("", ""))

    def test_bridge_reads_the_same_file(self):
        import bridge as B
        settings.save(self.path, settings.Settings(notify="all", click_sound="ui/Lock.ogg"))
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(B.sound_settings_from(raw), {"notify_sound": "", "click_sound": "ui/Lock.ogg"})


class SoundChoicesTest(unittest.TestCase):
    def test_from_status(self):
        d = sounds.from_status(STATUS_WITH_DECK)
        self.assertTrue(d.known and d.linked)
        self.assertEqual(len(d.sounds), 5)
        self.assertEqual(d.defaults["click_sound"], "ui/Effect_Tick_nav4.ogg")
        self.assertFalse(sounds.from_status(None).known)
        old = sounds.from_status({"link": True, "ha": "ok"})  # bridge without a deck hello
        self.assertFalse(old.known)
        self.assertTrue(old.linked)
        bad = sounds.from_status({"deck": {"sounds": "x", "sound_defaults": 1}})
        self.assertEqual((bad.sounds, dict(bad.defaults), bad.known), ((), {}, True))

    def test_choices_order_default_first_preferred_folder_next(self):
        d = sounds.from_status(STATUS_WITH_DECK)
        ids = [sid for sid, _ in sounds.choices(d, "click_sound", "")]
        self.assertEqual(ids[0], "")
        self.assertEqual(ids[1:3], ["ui/Effect_Tick_nav4.ogg", "ui/Lock.ogg"])
        ids = [sid for sid, _ in sounds.choices(d, "notify_sound", "")]
        self.assertEqual(ids[1:3], ["notifications/Altair.ogg", "notifications/F1_New_SMS.ogg"])
        first = sounds.choices(d, "notify_sound", "")[0][1]
        self.assertIn("F1_New_SMS", first)

    def test_saved_choice_missing_on_deck_stays_visible(self):
        d = sounds.from_status(STATUS_WITH_DECK)
        ch = sounds.choices(d, "notify_sound", "notifications/Gone.ogg")
        self.assertEqual(ch[1][0], "notifications/Gone.ogg")
        self.assertIn(sounds.TEXT["missing"], ch[1][1])
        ch = sounds.choices(sounds.DeckSounds(), "notify_sound", "notifications/Gone.ogg")
        self.assertEqual([sid for sid, _ in ch], ["", "notifications/Gone.ogg"])

    def test_labels_and_effective(self):
        self.assertEqual(sounds.short_name("notifications/F1_New_SMS.ogg"), "F1_New_SMS")
        self.assertEqual(sounds.label("ui/Lock.ogg"), "Lock  (ui)")
        d = sounds.from_status(STATUS_WITH_DECK)
        self.assertEqual(sounds.effective(d, "click_sound", ""), "ui/Effect_Tick_nav4.ogg")
        self.assertEqual(sounds.effective(d, "click_sound", "ui/Lock.ogg"), "ui/Lock.ogg")
        self.assertEqual(sounds.effective(sounds.DeckSounds(), "click_sound", ""), "")

    def test_request_play_is_consumed_by_the_bridge(self):
        import bridge as B
        with tempfile.TemporaryDirectory() as d:
            req = Path(d) / "sub" / "play_sound.json"
            sounds.request_play(req, "ui/Lock.ogg")
            self.assertFalse(req.with_name("play_sound.json.tmp").exists())
            played: list[str] = []
            fake = mock.Mock(play_sound=played.append)
            B.DeckSettingsWatcher(fake, None, req).check()
            self.assertEqual(played, ["ui/Lock.ogg"])
            self.assertFalse(req.exists())


class SoundCommandTest(unittest.TestCase):
    def test_deck_settings_and_play_request_args(self):
        argv = supervisor.bridge_command(Path("a.toml"), Path("s.json"), ["--dry-run"],
                                         deck_settings=Path("set.json"),
                                         play_request=Path("play.json"),
                                         executable="py.exe")
        self.assertEqual(argv[3:], ["-c", "a.toml", "--status-file", "s.json",
                                    "--deck-settings", "set.json", "--play-request", "play.json",
                                    "--dry-run"])

    def test_bridge_accepts_the_args(self):
        import bridge as B
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "a.toml"
            cfg.write_text("[bridge]\n", encoding="utf-8")
            rc = B.main(["-c", str(cfg), "--dry-run", "--check", "--log-level", "ERROR",
                         "--deck-settings", str(Path(d) / "set.json"),
                         "--play-request", str(Path(d) / "play.json")])
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
