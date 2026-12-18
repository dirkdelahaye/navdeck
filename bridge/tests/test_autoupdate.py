"""J16: the deck's app updates itself. When to update, the quiet-moment gate, backoff, the
no-loop guard (navdeck_host/autoupdate.py), the host running it (core.py, fake Installer),
the bridge's ``activity`` in status.json, and the deckapp helpers it uses.

Run from the bridge/ folder:  python -m unittest discover -s tests -v

Fixtures only: fake APK zips, fake Installers and clocks. Never a real deck, adb or lock.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
import deckapp  # noqa: E402
import i18n  # noqa: E402
from test_deckapp import FakeRunner, make_apk  # noqa: E402
from test_host import HostCase  # noqa: E402
from test_layouts import quiet_logs  # noqa: E402
from navdeck_host import autoupdate as A  # noqa: E402

NEW = {"commit": "2b3c4d5e6f", "time": "2026-12-01T10:00:00Z", "version": "1.2.0"}
OLD = {"commit": "1a2b3c4d5e", "time": "2026-11-20T10:00:00Z"}
T = A.Target(Path("navdeck.apk"), NEW)


def dev(build=OLD, *, linked=0.0, used=None, busy=(), link=True, **kw):
    d = {"link": link, "build": build,
         "activity": {"linked_at": linked, "input_at": used, "busy": list(busy)}}
    d.update(kw)
    return d


class OlderTests(unittest.TestCase):
    def test_is_older(self):
        self.assertTrue(deckapp.is_older(OLD, NEW))
        self.assertTrue(deckapp.is_older(None, NEW), "an app from before the stamp")
        self.assertTrue(deckapp.is_older({"commit": "x"}, NEW), "no build time")
        self.assertFalse(deckapp.is_older(dict(NEW), NEW))
        self.assertFalse(deckapp.is_older({"commit": "9", "time": "2026-12-02T00:00:00Z"}, NEW),
                         "a newer dev build is never replaced")
        self.assertIsNone(deckapp.is_older(OLD, {"commit": "x", "time": ""}))

    def test_same_build_ignores_version(self):
        self.assertTrue(deckapp.same_build({"commit": NEW["commit"], "time": NEW["time"]}, NEW))
        self.assertFalse(deckapp.same_build(None, NEW))

    def test_short_version(self):
        self.assertEqual(deckapp.short_version(NEW), "1.2.0")
        self.assertEqual(deckapp.short_version(OLD), "1a2b3c4")
        self.assertEqual(deckapp.short_version({"commit": "a67952a175-dirty"}), "a67952a-dirty")
        self.assertEqual(deckapp.short_version({"commit": "unknown"}), "")
        self.assertEqual(deckapp.short_version(None), "")

    def test_hello_keeps_the_version(self):
        self.assertEqual(B.hello_build({"build": NEW}), NEW)
        self.assertEqual(B.hello_build({"build": OLD}), OLD)

    def test_stamp_version(self):
        st = deckapp.parse_build_stamp("commit=abc\ntime=t\nversion=1.2.0\n")
        self.assertEqual(st, {"commit": "abc", "time": "t", "version": "1.2.0"})
        self.assertNotIn("version", deckapp.parse_build_stamp("commit=abc\ntime=t\n"))


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"  # its parent holds deckapp-build/
        (self.repo / "deck-app").mkdir(parents=True)
        self.stamp = "commit=2b3c4d5e6f\ntime=2026-12-01T10:00:00Z\nversion=1.2.0\n"

    def test_installed_copy_uses_the_bundled_apk(self):
        make_apk(self.repo / "deck-app" / "navdeck.apk", self.stamp)
        t = A.find_target(self.repo, None, checkout=False)
        self.assertEqual((t.apk.name, t.version), ("navdeck.apk", "1.2.0"))
        self.assertIsNone(A.find_target(self.repo, {"auto_update": False}, checkout=False))

    def test_checkout_uses_install_apk_else_build_sh_output(self):
        apk = make_apk(self.repo / "built.apk", self.stamp)
        self.assertIsNone(A.find_target(self.repo, {}, checkout=True), "nothing built yet")
        (self.repo.parent / "deckapp-build").mkdir()
        built = make_apk(self.repo.parent / "deckapp-build" / "navdeck.apk", self.stamp)
        self.assertEqual(A.dev_apk(self.repo), built)
        self.assertEqual(A.find_target(self.repo, {}, checkout=True).apk, built)
        self.assertIsNone(A.find_target(self.repo, {}, checkout=True, dev_default=False))
        self.assertIsNone(A.find_target(self.repo, {"auto_update": False}, checkout=True))
        self.assertIsNone(A.find_target(self.repo, {"apk": str(self.repo / "nope.apk")},
                                        checkout=True))
        self.assertEqual(A.find_target(self.repo, {"apk": str(apk)}, checkout=True).apk, apk)
        self.assertIsNone(A.find_target(self.repo, {"apk": str(apk), "auto_update": False},
                                        checkout=True))

    def test_no_stamp_or_time_no_target(self):
        make_apk(self.repo / "deck-app" / "navdeck.apk", None)
        self.assertIsNone(A.find_target(self.repo, None, checkout=False))
        make_apk(self.repo / "deck-app" / "navdeck.apk", "commit=abc\n")
        self.assertIsNone(A.find_target(self.repo, None, checkout=False))
        (self.repo / "deck-app" / "navdeck.apk").write_bytes(b"not a zip")
        self.assertIsNone(A.find_target(self.repo, None, checkout=False))


class QuietMomentTests(unittest.TestCase):
    def q(self, now, **act):
        base = {"linked_at": 0.0, "input_at": None, "busy": []}
        base.update(act)
        return A.quiet_moment(base, now)

    def test_just_after_connecting(self):
        self.assertEqual(self.q(1), "settling")
        self.assertIsNone(self.q(A.SETTLE_S))
        self.assertIsNone(self.q(A.JUST_LINKED_S))
        self.assertEqual(self.q(A.JUST_LINKED_S + 1), "in_use")
        self.assertIsNone(self.q(A.QUIET_S), "untouched for a minute")

    def test_a_minute_without_touches(self):
        self.assertEqual(self.q(100, input_at=50), "in_use")
        self.assertIsNone(self.q(110, input_at=50))
        self.assertEqual(self.q(20, input_at=10), "in_use", "touched right after connecting")

    def test_input_from_an_earlier_link_doesnt_count(self):
        self.assertIsNone(self.q(110, linked_at=100, input_at=50))

    def test_never_while_busy(self):
        for what in ("camera", "voice", "notify"):
            self.assertEqual(self.q(500, busy=[what]), "busy")

    def test_unknown_without_activity(self):
        self.assertEqual(A.quiet_moment(None, 0), "unknown")
        self.assertEqual(A.quiet_moment({"busy": []}, 0), "unknown")


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.u = A.AutoUpdater(lambda: self.now)

    def due(self, d, target=T, **kw):
        return self.u.due("office", d, target, **kw)

    def test_when(self):
        self.assertEqual(self.due(dev(linked=990)), (True, None))
        self.assertEqual(self.u.view("office", dev(), T)["state"], "updating")
        self.assertEqual(self.due(dev(linked=990)), (False, None), "one at a time")

    def test_not_when(self):
        self.assertFalse(self.due(dev(NEW, linked=990))[0], "already current")
        self.assertFalse(self.due(dev(linked=990), target=None)[0], "nothing to install")
        self.assertFalse(self.due(dev(linked=990), enabled=False)[0], "enabled = false")
        self.assertFalse(self.due(dev(linked=990, link=False))[0], "no link")
        self.assertFalse(self.due(dev(linked=990, powered_off=True))[0])
        self.assertFalse(self.due(dev(linked=990, busy=["camera"]))[0])
        self.assertFalse(self.due(dev(linked=900, used=990))[0], "touched 10 s ago")
        self.assertEqual(self.u.view("office", dev(), T)["state"], "pending")

    def test_backoff_then_stop_and_notify(self):
        waits = []
        for i in range(A.NOTIFY_AFTER):
            self.assertTrue(self.due(dev(linked=0))[0], f"attempt {i + 1}")
            n = self.u.finished("office", T, "failed", "pm install failed: Failure")
            if i < A.NOTIFY_AFTER - 1:
                self.assertIsNone(n)
                waits.append(self.u.tracks["office"].next_at - self.now)
                self.assertFalse(self.due(dev(linked=0))[0], "backing off")
                self.now = self.u.tracks["office"].next_at
        self.assertEqual(waits, list(A.BACKOFF_S))
        self.assertEqual((n.kind, n.error), ("failed", "pm install failed: Failure"))
        self.now += 3600
        self.assertFalse(self.due(dev(linked=0))[0], "stopped until Retry")
        self.assertEqual(self.u.view("office", dev(), T)["state"], "failed")
        self.u.retry("office")
        self.assertTrue(self.due(dev(linked=0))[0])

    def test_success_resets_failures(self):
        self.due(dev(linked=0))
        self.u.finished("office", T, "failed", "x")
        self.now += 1000
        self.due(dev(linked=0))
        n = self.u.finished("office", T, "ok")
        self.assertEqual((n.kind, n.version), ("updated", "1.2.0"))
        self.assertEqual(self.u.tracks["office"].failures, 0)
        self.assertEqual(self.u.view("office", dev(NEW), T)["state"], "current")

    def test_busy_lock_is_not_a_failure(self):
        self.due(dev(linked=0))
        self.assertIsNone(self.u.finished("office", T, "busy", "device lock is taken"))
        self.assertEqual(self.u.tracks["office"].failures, 0)
        self.assertFalse(self.due(dev(linked=0))[0])
        self.now += A.LOCK_RETRY_S
        self.assertTrue(self.due(dev(linked=0))[0])

    def test_still_old_build_stops_at_once(self):
        self.due(dev(linked=0))
        n = self.u.finished("office", T, "still_old", "the deck came back with 1a2b3c4d5e")
        self.assertEqual(n.kind, "loop")
        self.now += 100000
        self.assertFalse(self.due(dev(linked=0))[0], "never installs it again by itself")

    def test_back_on_old_build_after_an_update_stops(self):
        self.due(dev(linked=0))
        self.u.finished("office", T, "ok")
        self.assertEqual(self.due(dev(NEW, linked=0)), (False, None))
        go, n = self.due(dev(OLD, linked=0))
        self.assertFalse(go)
        self.assertEqual(n.kind, "loop")
        self.assertEqual(self.due(dev(OLD, linked=0)), (False, None), "said once")

    def test_a_new_target_starts_over(self):
        self.due(dev(linked=0))
        self.u.finished("office", T, "still_old", "x")
        newer = A.Target(Path("t.apk"), {"commit": "3", "time": "2026-12-05T00:00:00Z"})
        self.assertTrue(self.due(dev(linked=0), target=newer)[0])


HEAD = "9f8e7d6c5b4a39281706f5e4d3c2b1a098765432"  # main, newer than the target
BUILT = A.Target(Path("navdeck.apk"), {"commit": "5555555555-dirty",
                                       "time": "2026-12-05T10:00:00Z"})


class NeedsBuildTests(unittest.TestCase):
    def test_when_main_is_newer(self):
        self.assertFalse(A.needs_build(BUILT, None), "no main, no build")
        self.assertTrue(A.needs_build(None, HEAD), "nothing built yet")
        self.assertTrue(A.needs_build(BUILT, HEAD))
        self.assertTrue(A.needs_build(BUILT, HEAD, lambda c: False))
        self.assertFalse(A.needs_build(BUILT, HEAD, lambda c: c == "5555555555"),
                         "main changed nothing the APK is built from")
        self.assertFalse(A.needs_build(BUILT, "5555555555ffff"), "main's own (dirty) build")
        self.assertTrue(A.needs_build(A.Target(Path("x"), {"commit": "unknown", "time": "t"}),
                                      HEAD))


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.t = 1000.0
        self.b = A.Builder(lambda: self.t)

    def test_once_per_main_commit(self):
        self.assertFalse(self.b.due(HEAD, needed=False))
        self.assertTrue(self.b.due(HEAD, needed=True))
        self.assertEqual(self.b.state(HEAD, True), ("building", ""))
        self.assertFalse(self.b.due(HEAD, needed=True), "one at a time")
        self.assertIsNone(self.b.finished(HEAD, "ok"))
        self.assertFalse(self.b.due(HEAD, needed=True), "built once for this commit")
        self.assertEqual(self.b.state(HEAD, True), ("", ""))
        self.assertTrue(self.b.due("1" * 40, needed=True), "a new commit on main")

    def test_skipped_isnt_retried(self):
        self.b.due(HEAD, True)
        self.b.finished(HEAD, "skipped")
        self.t += 10**6
        self.assertFalse(self.b.due(HEAD, True))

    def test_backoff_then_stop_and_notify(self):
        notices = []
        for i in range(A.NOTIFY_AFTER):
            self.assertTrue(self.b.due(HEAD, True), i)
            notices.append(self.b.finished(HEAD, "failed", "build failed (exit 2)"))
            if i < A.NOTIFY_AFTER - 1:
                self.assertFalse(self.b.due(HEAD, True), "backing off")
                self.assertEqual(self.b.state(HEAD, True), ("waiting", "build failed (exit 2)"))
                self.t += A.BACKOFF_S[i]
        self.assertEqual([n.kind if n else None for n in notices],
                         [None] * (A.NOTIFY_AFTER - 1) + ["build_failed"])
        self.t += 10**6
        self.assertFalse(self.b.due(HEAD, True), "stopped")
        self.assertEqual(self.b.state(HEAD, True)[0], "failed")
        self.b.retry()
        self.assertTrue(self.b.due(HEAD, True))

    def test_busy_lock_waits_without_counting(self):
        for _ in range(A.NOTIFY_AFTER + 1):
            self.assertTrue(self.b.due(HEAD, True))
            self.assertIsNone(self.b.finished(HEAD, "busy"))
            self.assertFalse(self.b.due(HEAD, True))
            self.t += A.LOCK_RETRY_S
        self.assertEqual(self.b.track.failures, 0)


class HostDevBuildTests(HostCase):
    """A dev checkout builds main's APK by itself (fake build, fake checkout, temp lock)."""

    def setUp(self):
        super().setUp()
        import logging
        host_log = logging.getLogger("navdeck.host")
        self.addCleanup(host_log.setLevel, host_log.level)
        host_log.setLevel(logging.ERROR)
        h = self.host
        h.dev_build = True
        h.dev_checkout_fn = lambda: True
        h.lock_dir = Path(self.tmp.name) / "lock"
        h._main_head_fn = lambda: HEAD
        h._same_app_fn = lambda c: False
        self.target = BUILT
        h.update_target_fn = lambda: self.target
        h.checkout_head_fn = lambda: HEAD
        self.builds = 0
        self.fail: str | None = None
        test = self

        def build(say):
            test.builds += 1
            say("building …")
            if test.fail:
                raise deckapp.InstallError(test.fail)
            return "C:/deckapp-build/navdeck.apk"
        h.build_fn = build
        self.installs = []
        h._start_update = lambda name, target, run=None: self.installs.append(name)
        self.run_now = lambda fn: fn()

    def status(self):
        st = self.write_status()
        st["devices"]["bureau"].update(dev(build={"commit": "5555555555-dirty",
                                                  "time": BUILT.build["time"]},
                                           linked=self.now - 10))
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        return st

    def test_builds_once_when_main_is_newer_and_holds_installs_meanwhile(self):
        later = []
        self.host.auto_update(self.status(), run=later.append)
        self.assertEqual(len(later), 1)
        d = self.ok("GET", "status")["decks"][0]
        self.assertEqual((d["update"]["state"], d["app_hint"]), ("updating", False),
                         "the version row says updating, not Reinstall")
        self.host.auto_update(self.status(), run=later.append)
        self.assertEqual((len(later), self.installs), (1, []), "one build, no install yet")
        later[0]()
        self.assertEqual(self.builds, 1)
        hist = self.host.history()[0]
        self.assertEqual((hist["kind"], hist["ok"], hist["commit"]), ("build", True, HEAD[:10]))
        self.target = A.Target(Path("navdeck.apk"), {"commit": HEAD[:10],
                                                     "time": "2026-12-07T10:00:00Z"})
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual((self.builds, self.installs), (1, ["bureau"]),
                         "the new build rolls out; main isn't built again")

    def test_never_while_the_device_lock_is_held(self):
        (Path(self.tmp.name) / "lock").mkdir()
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(self.builds, 0)
        self.assertEqual(self.ok("GET", "status")["decks"][0]["update"]["state"], "pending")
        (Path(self.tmp.name) / "lock").rmdir()
        self.mono += A.LOCK_RETRY_S
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(self.builds, 1)
        self.assertNotIn("toast", [e["kind"] for e in self.host.events.items])

    def test_failures_retry_quietly_then_notify_once(self):
        self.fail = "build failed (exit 2):\nno signing key"
        for i in range(A.NOTIFY_AFTER + 1):
            self.host.auto_update(self.status(), run=self.run_now)
            self.mono += 3600
        self.assertEqual(self.builds, A.NOTIFY_AFTER)
        toasts = [e for e in self.host.events.items if e["kind"] == "toast"]
        self.assertEqual(len(toasts), 1)
        self.assertEqual(toasts[0]["action"], "show_deck")
        self.assertIn("build failed", toasts[0]["body"])
        d = self.ok("GET", "status")["decks"][0]
        self.assertEqual((d["update"]["state"], d["update"]["why"]), ("failed", "build"))
        self.assertEqual(self.installs, [], "no install of the old APK meanwhile")
        self.fail = None
        self.ok("POST", "deck/update/retry", {"deck": "bureau"})
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(self.builds, A.NOTIFY_AFTER + 1)

    def test_checkout_on_another_branch_isnt_built(self):
        self.host.checkout_head_fn = lambda: "0" * 40
        self.host.auto_update(self.status(), run=self.run_now)
        self.mono += 10**6
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual((self.builds, self.host.history()), (0, []))

    def test_off_switches(self):
        for host_change in (lambda h: setattr(h, "dev_build", False),
                            lambda h: setattr(h, "dev_checkout_fn", lambda: False),
                            lambda h: setattr(h, "_install", {"auto_update": False}),
                            lambda h: setattr(h, "_install", {"apk": "C:/pinned.apk"})):
            self.setUp()
            host_change(self.host)
            self.host.auto_update(self.status(), run=self.run_now)
            self.assertEqual(self.builds, 0)

    def test_install_auto_update_false_in_the_config(self):
        self.host.update_target_fn = None
        with open(self.fx.path, "a", encoding="utf-8") as f:
            f.write("\n[install]\nauto_update = false\n")
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual((self.builds, self.installs), (0, []))


class HostAutoUpdateTests(HostCase):
    """The host's poll starts the update with a fake Installer and tells the person."""

    def setUp(self):
        super().setUp()
        import logging
        host_log = logging.getLogger("navdeck.host")
        self.addCleanup(host_log.setLevel, host_log.level)
        host_log.setLevel(logging.ERROR)  # the failure warnings are the point, not noise
        self.host.lock_dir = Path(self.tmp.name) / "lock"
        self.host.update_target_fn = lambda: T
        self.outcome: Exception | None = None
        self.made = []
        test = self

        class FakeInstaller:
            def __init__(self, plan, lock, say):
                self.plan, self.lock, self.say = plan, lock, say
                test.made.append(self)

            def run(self):
                self.say("adb push …")
                if test.outcome is not None:
                    raise test.outcome
                return dict(NEW)

        self.host.installer_factory = FakeInstaller
        self.run_now = lambda fn: fn()

    def status(self, **kw):
        st = self.write_status()
        st["devices"]["bureau"].update(dev(linked=self.now - 10, **kw))
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        return st

    def test_updates_at_a_quiet_moment_and_logs_one_line(self):
        self.host.settings.deck_names = {"bureau": "Office"}
        self.host.auto_update(self.status(busy=["voice"]), run=self.run_now)
        self.assertEqual(self.made, [], "never during a voice question")
        self.host.auto_update(self.status(), run=self.run_now)
        plan = self.made[0].plan
        self.assertEqual((plan.device, plan.build, plan.apk), ("bureau", False, "navdeck.apk"))
        self.assertEqual(self.made[0].lock.path, Path(self.tmp.name) / "lock")
        hist = self.host.history()[0]
        self.assertEqual((hist["kind"], hist["ok"], hist["deck"], hist["version"]),
                         ("update", True, "bureau", "1.2.0"))
        self.assertEqual(hist["lines"][-1], "Office updated to 1.2.0")
        kinds = [e["kind"] for e in self.host.events.items]
        self.assertIn("deck_updated", kinds)
        job = next(e for e in self.host.events.items if e["kind"] == "job")
        self.assertIsInstance(job["id"], int, "the event's own id stays the sequence number")
        self.assertEqual(self.host.job(job["job"])["state"], "done")
        self.assertNotIn("toast", kinds, "no dialog, no notification")

    def test_disabled_deck_is_left_alone(self):
        self.fx.path.write_text(self.fx.path.read_text(encoding="utf-8").replace(
            'serial = "SER1"', 'serial = "SER1"\nenabled = false'), encoding="utf-8")
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(self.made, [])

    def test_another_signing_key_stops_at_once_and_points_to_reinstall(self):
        self.host.settings.deck_names = {"bureau": "Office"}
        self.outcome = deckapp.InstallError(
            "pm install failed: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]")
        self.host.auto_update(self.status(), run=self.run_now)
        self.now += 3600
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(len(self.made), 1, "retrying can't help: stopped after one try")
        self.assertFalse(self.made[0].plan.replace, "never replaced without the user's yes")
        toasts = [e for e in self.host.events.items if e["kind"] == "toast"]
        self.assertEqual(len(toasts), 1)
        self.assertIn(i18n.tr("upd_fail_signature_body", deck="Office"), toasts[0]["body"])

    def test_repeated_failure_notifies_with_retry(self):
        self.outcome = deckapp.InstallError("pm install failed: Failure [INSTALL_FAILED]")
        for _ in range(A.NOTIFY_AFTER):
            self.host.auto_update(self.status(), run=self.run_now)
            self.now += 3600
        self.assertEqual(len(self.made), A.NOTIFY_AFTER)
        toasts = [e for e in self.host.events.items if e["kind"] == "toast"]
        self.assertEqual(len(toasts), 1)
        self.assertEqual((toasts[0]["action"], toasts[0]["deck"]), ("retry_update", "bureau"))
        self.assertIn("INSTALL_FAILED", toasts[0]["body"])
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(len(self.made), A.NOTIFY_AFTER, "stopped")
        decks = self.ok("GET", "status")["decks"]
        self.assertEqual(decks[0]["update"]["state"], "failed")
        self.ok("POST", "deck/update/retry", {"deck": "bureau"})
        self.outcome = None
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(len(self.made), A.NOTIFY_AFTER + 1)
        s, out = self.req("POST", "deck/update/retry", {"deck": "nope"})
        self.assertEqual((s, out["error"]["code"]), (404, "no_deck"))

    def test_still_old_build_notifies_at_once(self):
        self.outcome = deckapp.StillOldBuild("installed, but the deck came back with 1a2b3c4d5e")
        self.host.auto_update(self.status(), run=self.run_now)
        toasts = [e for e in self.host.events.items if e["kind"] == "toast"]
        self.assertEqual(len(toasts), 1)
        self.assertIn("old version", toasts[0]["body"])
        self.now += 100000
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(len(self.made), 1)

    def test_lock_busy_waits_quietly(self):
        self.outcome = deckapp.LockBusy("device lock is taken: someone")
        self.host.auto_update(self.status(), run=self.run_now)
        self.assertEqual(self.host.history(), [], "no history line for a wait")
        self.assertFalse([e for e in self.host.events.items if e["kind"] == "toast"])

    def test_status_has_version_and_update_state(self):
        self.status()
        d = self.ok("GET", "status")["decks"][0]
        self.assertEqual((d["version"], d["update"]["state"]), ("1a2b3c4", "pending"))
        self.assertIn("app_hint", d)

    def test_poll_runs_it_and_no_out_of_date_toast(self):
        self.host._main_head_fn = lambda: "fffffff000"
        self.host._same_app_fn = lambda c: False
        self.mono += 20
        started = []
        self.host._start_update = lambda name, target, run=None: started.append(name)
        self.status()
        self.host.poll_once()
        self.assertEqual(started, ["bureau"])
        self.assertFalse([e for e in self.host.events.items
                          if e["kind"] == "toast" and e.get("action") == "install_update"])


class BridgeActivityTests(unittest.TestCase):
    """What the bridge tells the host about a deck's quiet moments (status.json)."""

    def setUp(self):
        quiet_logs()
        self.cfg = B.Config()
        self.br = B.Bridge(self.cfg, B.Dispatcher(B.Mapper(self.cfg),
                                                  B.HAClient(self.cfg, None, dry_run=True)),
                           use_adb=False)

    def test_link_and_input_times(self):
        self.assertEqual(self.br.activity(), {"linked_at": None, "input_at": None, "busy": []})
        self.br._link_up("test")
        a = self.br.activity()
        self.assertAlmostEqual(a["linked_at"], time.time(), delta=2)
        self.assertIsNone(a["input_at"])
        self.br._handle_line(b'{"button":"k1","event":"press","ts":1}')
        self.assertIsNotNone(self.br.activity()["input_at"])
        self.br._link_up("test")
        self.assertIsNone(self.br.activity()["input_at"], "a new link starts fresh")
        self.br._handle_line(b'{"type":"power","on_battery":false}')
        self.assertIsNone(self.br.activity()["input_at"], "a report isn't a touch")

    def test_busy_reasons(self):
        self.br.cameras = SimpleNamespace(shows={"garage": object()})
        self.br.voice = SimpleNamespace(busy=lambda: True)
        self.br.notify_at = time.time()
        self.assertEqual(self.br.activity()["busy"], ["camera", "voice", "notify"])
        self.br.notify_at = time.time() - B.NOTIFY_BUSY_S - 1
        self.br.cameras = SimpleNamespace(shows={})
        self.br.voice = SimpleNamespace(busy=lambda: False)
        self.assertEqual(self.br.activity()["busy"], [])

    def test_status_file_carries_it(self):
        with tempfile.TemporaryDirectory() as d:
            sf = B.StatusFile(Path(d) / "status.json", self.br, lambda: "ok",
                              decks=[("bureau", self.br, lambda: "ok", None)])
            self.br._link_up("test")
            sf.write()
            st = json.loads((Path(d) / "status.json").read_text())
            self.assertEqual(st["devices"]["bureau"]["activity"]["busy"], [])
            self.assertIsNotNone(st["devices"]["bureau"]["activity"]["linked_at"])


class StillOldBuildTests(unittest.TestCase):
    """install-apk notices a deck that comes back with its old build after the install."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.apk = make_apk(self.dir / "navdeck.apk")  # 1a2b3c4d5e, 2026-11-30T12:00:00Z
        self.status = self.dir / "status.json"
        self.lock = deckapp.DeviceLock(self.dir / "lock", "test", "install-apk desk")
        self.wall = [5000.0]

    def report(self, linked_at, commit="0000000000", time_="2026-11-01T00:00:00Z"):
        self.status.write_text(json.dumps({"devices": {"desk": {
            "link": True, "build": {"commit": commit, "time": time_},
            "activity": {"linked_at": linked_at, "input_at": None, "busy": []}}}}),
            encoding="utf-8")

    def run_install(self, on_start):
        plan = deckapp.InstallPlan(serial="S", device="desk", build=False, apk=str(self.apk),
                                   hello_timeout=60, poll=1, status_files=[self.status])
        mono = [0.0]

        def sleep(s):
            mono[0] += s
            self.wall[0] += s
        return deckapp.Installer(plan, self.lock, runner=FakeRunner(self.apk, on_start=on_start),
                                 say=lambda m: None, sleep=sleep, clock=lambda: mono[0],
                                 wallclock=lambda: self.wall[0]).run()

    def test_old_build_on_a_new_link_stops_early(self):
        self.report(4000)  # the link from before the install: old build, no verdict yet
        with self.assertRaisesRegex(deckapp.StillOldBuild, "came back with 0000000000"):
            self.run_install(on_start=lambda: self.report(self.wall[0] + 1))
        self.assertLess(self.wall[0] - 5000, 30, "well before the 60 s hello timeout")
        self.assertFalse(self.lock.path.exists())

    def test_new_build_on_the_new_link_is_fine(self):
        self.report(4000)
        got = self.run_install(on_start=lambda: self.report(
            self.wall[0] + 1, "1a2b3c4d5e", "2026-11-30T12:00:00Z"))
        self.assertEqual(got["commit"], "1a2b3c4d5e")


if __name__ == "__main__":
    unittest.main()
