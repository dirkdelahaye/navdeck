"""Deck app build stamp, the hello's ``build`` in status.json/decks.json, the tray's
"differs from main" check, and ``bridge.py install-apk`` with a fake runner/adb.

Run from the bridge/ folder:  python -m unittest discover -s tests -v

Fixtures only: temp folders, fake APK zips, a fake subprocess runner. Never a real deck,
adb, WSL, the real lock directory or the real bridge.toml.
"""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
import deckapp  # noqa: E402
import i18n  # noqa: E402
from navdeck_host import status  # noqa: E402
from test_layouts import ICONS, FixtureHost, quiet_logs  # noqa: E402

MAIN = "1a2b3c4d5e6f7a8b9c0d1a2b3c4d5e6f7a8b9c0d"
STAMP = "commit=1a2b3c4d5e\ntime=2026-11-30T12:00:00Z\n"


def make_apk(path: Path, stamp: str | None = STAMP) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("classes.dex", b"dex")
        if stamp is not None:
            z.writestr(deckapp.STAMP_ASSET, stamp)
    return path


class StampTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(deckapp.parse_build_stamp(STAMP),
                         {"commit": "1a2b3c4d5e", "time": "2026-11-30T12:00:00Z"})
        self.assertEqual(deckapp.parse_build_stamp("commit=abc-dirty\r\nnoise\nx=y\n"),
                         {"commit": "abc-dirty", "time": ""})
        for empty in (None, "", "commit=\n", "garbage"):
            self.assertEqual(deckapp.parse_build_stamp(empty)["commit"], "unknown")

    def test_read_apk(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(deckapp.read_apk_stamp(make_apk(Path(d) / "a.apk"))["commit"],
                             "1a2b3c4d5e")
            self.assertIsNone(deckapp.read_apk_stamp(make_apk(Path(d) / "b.apk", None)))

    def test_matches_main(self):
        m = deckapp.matches_main
        self.assertTrue(m({"commit": "1a2b3c4d5e"}, MAIN))
        self.assertTrue(m({"commit": "1A2B3C4"}, MAIN))
        self.assertFalse(m({"commit": "1a2b3c4d5e-dirty"}, MAIN))  # dirty counts as differing
        self.assertFalse(m({"commit": "unknown"}, MAIN))
        self.assertFalse(m({"commit": "ffffffffff"}, MAIN))
        self.assertFalse(m({"commit": "1a2"}, MAIN))                # too short to trust
        self.assertFalse(m(None, MAIN))                              # an older app: no build
        self.assertIsNone(m({"commit": "1a2b3c4d5e"}, None))        # main unknown: can't tell
        # an older clean build whose app inputs didn't change since: still main's app
        self.assertTrue(m({"commit": "ffffffffff"}, MAIN, lambda c: True))
        self.assertFalse(m({"commit": "ffffffffff"}, MAIN, lambda c: False))
        self.assertFalse(m({"commit": "ffffffffff"}, MAIN, lambda c: None))  # git can't tell
        self.assertFalse(m({"commit": "ffffffffff-dirty"}, MAIN, lambda c: True))  # dirty never

    def test_app_unchanged_since(self):
        calls = []

        def runner(rc):
            def run(cmd, **kw):
                calls.append(cmd)
                return type("R", (), {"returncode": rc, "stdout": "", "stderr": ""})()
            return run

        self.assertTrue(deckapp.app_unchanged_since("abc1234", Path("."), runner(0)))
        self.assertFalse(deckapp.app_unchanged_since("abc1234", Path("."), runner(1)))
        self.assertIsNone(deckapp.app_unchanged_since("abc1234", Path("."), runner(128)))
        self.assertEqual(calls[0][3:7], ["diff", "--quiet", "abc1234", "refs/heads/main"])
        self.assertEqual(calls[0][-len(deckapp.APK_INPUTS):], list(deckapp.APK_INPUTS))

    def test_describe_and_paths(self):
        self.assertEqual(deckapp.describe({"commit": "1a2b3c4d5e", "time": "2026-11-30T12:00:00Z"}),
                         "1a2b3c4d5e · 2026-11-30 12:00")
        self.assertEqual(deckapp.describe(None), "")
        self.assertEqual(deckapp.wsl_path(r"C:\Users\x\TomTom"), "/mnt/c/Users/x/TomTom")
        self.assertEqual(deckapp.windows_path("/mnt/c/Users/x/out/navdeck.apk"),
                         "C:/Users/x/out/navdeck.apk")
        self.assertEqual(deckapp.windows_path("/home/x/navdeck.apk"), "/home/x/navdeck.apk")


class HelloBuildTests(unittest.TestCase):
    HELLO = {"type": "hello", "app": "android", "app_version": "2", "proto": 3,
             "layout": "", "rev": "", "caps": {"sounds": []}, "settings": {},
             "build": {"commit": "1a2b3c4d5e", "time": "2026-11-30T12:00:00Z"}}

    def test_hello_build(self):
        self.assertEqual(B.hello_build(self.HELLO), self.HELLO["build"])
        self.assertIsNone(B.hello_build({"type": "hello"}))
        self.assertEqual(B.hello_build({"build": {"time": 5}}), {"commit": "unknown", "time": ""})
        parsed = B.parse_hello(json.dumps(self.HELLO))
        self.assertEqual(B.hello_build(parsed)["commit"], "1a2b3c4d5e")

    def test_stored_in_decks_json_and_status(self):
        h = FixtureHost({"desk": {"serial": "s1", "port": 1, "layout": "alpha"}})
        self.addCleanup(h.close)
        sess = B.DeckSession(h.path, "desk", icons=ICONS)
        sess.on_message(self.HELLO)
        quiet_logs()
        self.assertEqual(h.store.deck("desk")["reported"]["build"], self.HELLO["build"])
        self.assertEqual(sess.status()["build"], self.HELLO["build"])
        # an older deck: no build field -> None, not a crash
        sess.on_message({k: v for k, v in self.HELLO.items() if k != "build"})
        self.assertIsNone(h.store.deck("desk")["reported"]["build"])

    def test_status_file_snapshot(self):
        br = SimpleNamespace(connected=threading.Event(), connections=1, deck_hello=self.HELLO)
        sf = B.StatusFile(Path("unused.json"), br, lambda: "ok")
        self.assertEqual(sf.snapshot()["deck"]["build"], self.HELLO["build"])


class OutOfDateTests(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en")
        self.addCleanup(i18n.set_language, i18n.DEFAULT_LANG)

    @staticmethod
    def st(build=..., devices=True):
        d = {} if build is ... else {"build": build}
        return {"devices": {"desk": d}} if devices else {"deck": {"app": "android", **d}}

    def test_no_hello_nothing_shown(self):
        for st in (None, {}, {"devices": {"desk": {}}}):
            v = status.build_view(st, MAIN)
            self.assertEqual((v.line, v.differs), ("", False))

    def test_main_build_no_warning(self):
        v = status.build_view(self.st({"commit": "1a2b3c4d5e", "time": "2026-11-30T12:00:00Z"}),
                              MAIN)
        self.assertFalse(v.differs)
        self.assertEqual(v.line, "Version 1a2b3c4d5e · 2026-11-30 12:00")
        self.assertEqual(v.tooltip, v.line)
        self.assertFalse(status.BuildWarner().update(v))

    def test_differs_dirty_unknown_older(self):
        for b in ({"commit": "ffffffffff"}, {"commit": "1a2b3c4d5e-dirty"},
                  {"commit": "unknown"}):
            v = status.build_view(self.st(b), MAIN)
            self.assertTrue(v.differs, b)
            self.assertIn("not the current version", v.tooltip)
        v = status.build_view(self.st(None, devices=False), MAIN)  # hello without a build
        self.assertTrue(v.differs)
        self.assertEqual(v.line, "Version unknown (older deck)")

    def test_main_unknown_no_warning(self):
        self.assertFalse(status.build_view(self.st({"commit": "ffffffffff"}), None).differs)

    def test_warns_once_per_build_and_main(self):
        w = status.BuildWarner()
        v = status.build_view(self.st({"commit": "ffffffffff", "time": "t1"}), MAIN)
        self.assertTrue(w.update(v))
        self.assertFalse(w.update(v))                     # not repeated every poll
        self.assertFalse(w.update(status.build_view(self.st({"commit": "ffffffffff",
                                                             "time": "t1"}), MAIN)))
        v2 = status.build_view(self.st({"commit": "eeeeeeeeee", "time": "t2"}), MAIN)
        self.assertTrue(w.update(v2))                     # another wrong build: warn again

    def test_tooltip_second_line_fits(self):
        v = status.build_view(self.st({"commit": "1a2b3c4d5e-dirty",
                                       "time": "2026-11-30T12:00:00Z"}), MAIN)
        tip = status.Status("green", "deck connected · Home Assistant ok").tooltip(extra=v.tooltip)
        self.assertLessEqual(len(tip), 127)
        self.assertIn("\n⚠", tip)
        i18n.set_language("nl")
        self.assertIn("niet de huidige versie", status.build_view(self.st({"commit": "x" * 10}), MAIN).tooltip)


# --------------------------------------------------------------------------------------------
# install-apk
# --------------------------------------------------------------------------------------------

class FakeRunner:
    """subprocess.run stand-in: records every command, answers git/wsl/adb like the real ones.

    ``on_start`` runs when ``am start`` is called (to play the live bridge writing the
    deck's hello build into status.json)."""

    def __init__(self, apk: Path, *, pm_out="Success", pm_timeout=False, build_rc=0,
                 on_start=None, uninstall_out="Success", uninstall_rc=0):
        self.apk = apk
        self.uninstall_out = uninstall_out
        self.uninstall_rc = uninstall_rc
        self.pm_out = pm_out
        self.pm_timeout = pm_timeout
        self.build_rc = build_rc
        self.on_start = on_start
        self.calls: list[list[str]] = []
        self.envs: list[dict] = []

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        self.envs.append(kw.get("env") or {})
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[0] == "git":
            if "rev-parse" in cmd:
                ok.stdout = "1a2b3c4d5e\n"
            return ok
        if cmd[0] == "wsl":
            if self.build_rc:
                return SimpleNamespace(returncode=self.build_rc, stdout="javac: error\n",
                                       stderr="boom\n")
            ok.stdout = f"{deckapp.wsl_path(self.apk)}\n"
            return ok
        # adb -s <serial> ...
        args = cmd[3:]
        if args[:1] == ["uninstall"]:
            return SimpleNamespace(returncode=self.uninstall_rc, stdout=self.uninstall_out + "\n",
                                   stderr="")
        if args[:2] == ["shell", "pm"]:
            if self.pm_timeout:
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
            ok.stdout = self.pm_out + "\n"
        if args[:2] == ["shell", "am"]:
            ok.stdout = "Starting: Intent { cmp=com.navdeck/.MainActivity }\n"
            if self.on_start:
                self.on_start()
        return ok

    def adb_steps(self) -> list[str]:
        return [" ".join(c[3:5]) for c in self.calls if c[0] not in ("git", "wsl")]


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.apk = make_apk(self.dir / "navdeck.apk")
        self.status = self.dir / "status.json"
        self.lock = deckapp.DeviceLock(self.dir / "git" / deckapp.LOCK_NAME, "test",
                                       "install-apk desk")
        (self.dir / "git").mkdir()
        self.out: list[str] = []
        self.now = [0.0]

    def plan(self, **kw) -> deckapp.InstallPlan:
        base = dict(serial="169.254.0.1:5555", device="desk", adb="adb",
                    repo=Path(r"C:\work\TomTom"), apk=str(self.apk), hello_timeout=10,
                    poll=1, status_files=[self.status])
        base.update(kw)
        return deckapp.InstallPlan(**base)

    def report(self, commit="1a2b3c4d5e", time_="2026-11-30T12:00:00Z"):
        self.status.write_text(json.dumps({"devices": {"desk": {
            "link": True, "build": {"commit": commit, "time": time_}}}}), encoding="utf-8")

    def installer(self, plan, runner) -> deckapp.Installer:
        def sleep(s):
            self.assertTrue(self.lock.path.is_dir(), "lock held while waiting")
            self.now[0] += s
        return deckapp.Installer(plan, self.lock, runner=runner, say=self.out.append,
                                 sleep=sleep, clock=lambda: self.now[0])

    def test_full_sequence(self):
        self.report("0000000000", "old")  # the old build until the new app says hello
        r = FakeRunner(self.apk, on_start=lambda: threading.Timer(0, self.report).run())
        build = self.installer(self.plan(), r).run()
        self.assertEqual(build["commit"], "1a2b3c4d5e")
        wsl = next(c for c in r.calls if c[0] == "wsl")
        self.assertEqual(wsl[:4], ["wsl", "-d", "Debian", "--"])
        self.assertIn("BUILD_COMMIT=1a2b3c4d5e", wsl)  # Windows git, not WSL's
        self.assertIn("cd /mnt/c/work/TomTom && sh apps/android/build.sh", wsl[-1])
        self.assertEqual(r.adb_steps(), ["push " + deckapp.windows_path(
            deckapp.wsl_path(self.apk)), "shell pm", "shell am"])
        push = next(c for c in r.calls if "push" in c)
        self.assertEqual(push[:3], ["adb", "-s", "169.254.0.1:5555"])
        self.assertEqual(push[-1], "/data/local/tmp/navdeck.apk")
        self.assertTrue(all(e.get("MSYS_NO_PATHCONV") == "1" for c, e in zip(r.calls, r.envs)
                            if c[0] == "adb"))
        self.assertFalse(self.lock.path.exists(), "lock released")
        self.assertTrue(any("deck reports build 1a2b3c4d5e" in m for m in self.out))

    def test_waits_for_the_new_build(self):
        self.report("1a2b3c4d5e", "an older build of the same commit")
        r = FakeRunner(self.apk)
        ticks = []

        def sleep(s):
            ticks.append(s)
            self.now[0] += s
            if len(ticks) == 3:
                self.report()
        inst = deckapp.Installer(self.plan(build=False), self.lock, runner=r,
                                 say=self.out.append, sleep=sleep, clock=lambda: self.now[0])
        inst.run()
        self.assertEqual(len(ticks), 3)
        self.assertFalse(any(c[0] == "wsl" for c in r.calls), "--no-build skips the build")

    def test_decks_json_counts_too(self):
        decks = self.dir / "decks.json"
        decks.write_text(json.dumps({"decks": {"desk": {"reported": {"build": {
            "commit": "1a2b3c4d5e", "time": "2026-11-30T12:00:00Z"}}}}}), encoding="utf-8")
        self.installer(self.plan(build=False, status_files=[self.status, decks]),
                       FakeRunner(self.apk)).run()

    def test_hello_timeout_fails_and_releases(self):
        with self.assertRaisesRegex(deckapp.InstallError, "no hello with build"):
            self.installer(self.plan(build=False), FakeRunner(self.apk)).run()
        self.assertFalse(self.lock.path.exists())

    def test_pm_failure_releases_lock(self):
        r = FakeRunner(self.apk, pm_out="Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]")
        with self.assertRaisesRegex(deckapp.InstallError, "INSTALL_FAILED"):
            self.installer(self.plan(build=False), r).run()
        self.assertFalse(self.lock.path.exists())
        self.assertNotIn("shell am", r.adb_steps())

    def test_signature_error_is_recognised(self):
        self.assertTrue(deckapp.is_signature_error(
            "pm install failed: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"))
        self.assertTrue(deckapp.is_signature_error(
            "Failure [INSTALL_PARSE_FAILED_INCONSISTENT_CERTIFICATES]"))
        self.assertFalse(deckapp.is_signature_error("Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]"))
        self.assertFalse(deckapp.is_signature_error(""))

    def test_replace_uninstalls_first_then_runs_after_install(self):
        r = FakeRunner(self.apk)
        seen = []
        plan = self.plan(build=False, hello_timeout=0, replace=True)
        plan.after_install = lambda: seen.append((r.adb_steps()[-1], self.lock.path.is_dir()))
        self.installer(plan, r).run()
        self.assertEqual(r.adb_steps()[:2], ["uninstall com.navdeck", "push " + str(self.apk)])
        self.assertEqual(r.adb_steps()[-2:], ["shell pm", "shell am"])
        self.assertEqual(seen, [("shell am", True)])  # after the start, under the lock
        self.assertIn("the old app is removed", self.out)

    def test_no_replace_never_uninstalls(self):
        r = FakeRunner(self.apk)
        self.installer(self.plan(build=False, hello_timeout=0), r).run()
        self.assertNotIn("uninstall com.navdeck", r.adb_steps())

    def test_replace_with_nothing_installed_goes_on(self):
        for out, rc in (("Failure [DELETE_FAILED_INTERNAL_ERROR]", 0),
                        ("Failure [not installed for 0]", 1)):
            self.out.clear()
            r = FakeRunner(self.apk, uninstall_out=out, uninstall_rc=rc)
            self.installer(self.plan(build=False, hello_timeout=0, replace=True), r).run()
            self.assertIn("shell am", r.adb_steps())
            self.assertIn("no NavDeck app on the device to remove", self.out)

    def test_replace_uninstall_failure_stops_before_install(self):
        r = FakeRunner(self.apk, uninstall_out="error: device offline", uninstall_rc=1)
        called = []
        plan = self.plan(build=False, hello_timeout=0, replace=True)
        plan.after_install = lambda: called.append(1)
        with self.assertRaisesRegex(deckapp.InstallError, "adb uninstall failed"):
            self.installer(plan, r).run()
        self.assertEqual(r.adb_steps(), ["uninstall com.navdeck"])
        self.assertEqual(called, [])
        self.assertFalse(self.lock.path.exists())

    def test_pm_hang_times_out(self):
        r = FakeRunner(self.apk, pm_timeout=True)
        with self.assertRaisesRegex(deckapp.InstallError, "adb reboot"):
            self.installer(self.plan(build=False), r).run()
        self.assertFalse(self.lock.path.exists())

    def test_build_failure_releases_lock(self):
        r = FakeRunner(self.apk, build_rc=1)
        with self.assertRaisesRegex(deckapp.InstallError, r"(?s)build failed.*boom"):
            self.installer(self.plan(), r).run()
        self.assertFalse(self.lock.path.exists())
        self.assertEqual(r.adb_steps(), [])

    def test_lock_busy_leaves_it_alone(self):
        self.lock.path.mkdir()
        (self.lock.path / "owner").write_text("other 2026-11-30T10:00:00+01:00 push\n")
        r = FakeRunner(self.apk)
        with self.assertRaisesRegex(deckapp.LockBusy, "other 2026-11-30"):
            self.installer(self.plan(), r).run()
        self.assertTrue((self.lock.path / "owner").exists(), "someone else's lock untouched")
        self.assertEqual(r.calls, [])

    def test_owner_file(self):
        self.lock.acquire()
        owner = (self.lock.path / "owner").read_text(encoding="utf-8")
        self.assertRegex(owner, r"^test \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\S* install-apk desk\n$")
        self.lock.release()
        self.assertFalse(self.lock.path.exists())

    def test_cli_wires_config(self):
        h = FixtureHost({"desk": {"serial": "169.254.0.1:5555", "port": 7070}})
        self.addCleanup(h.close)
        seen = {}

        class FakeInstaller:
            def __init__(self, plan, lock):
                seen["plan"], seen["lock"] = plan, lock

            def run(self):
                return {"commit": "1a2b3c4d5e", "time": ""}
        orig = deckapp.Installer
        deckapp.Installer = FakeInstaller
        self.addCleanup(setattr, deckapp, "Installer", orig)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = B.main(["install-apk", "-c", str(h.path), "--device", "desk", "--no-build",
                         "--apk", str(self.apk), "--lock-dir", str(self.lock.path)])
        quiet_logs()
        self.assertEqual(rc, 0)
        p = seen["plan"]
        self.assertEqual((p.serial, p.device, p.build, p.apk), ("169.254.0.1:5555", "desk",
                                                                False, str(self.apk)))
        self.assertIn(h.dir / "decks.json", p.status_files)
        self.assertEqual(seen["lock"].path, self.lock.path)


if __name__ == "__main__":
    unittest.main()
