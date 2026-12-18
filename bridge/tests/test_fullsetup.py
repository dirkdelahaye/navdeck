"""J31: the two ways to run a deck. The full-setup steps against a fake NAV4 sat-nav, the
device profiles' step lists, the host's ``decks/<name>/setup`` endpoints, switching the
fully set-up decks off at PC shutdown, the bridge starting the deck app when it connects,
and the config key.

Run from the bridge/ folder:  python -m unittest tests.test_fullsetup -v

Fakes only: a simulated device (files, ``pm``, ``dumpsys``), never a real adb or deck.
"""
from __future__ import annotations

import json
import re
import shlex
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
import i18n  # noqa: E402
from test_host import HostCase  # noqa: E402
from navdeck_host import devices as D, fullsetup as F, setupmode  # noqa: E402

ROOT = HERE.parent.parent
SPLASH = D.NAV4_PROFILE["splash_dir"]
DIR = F.SPLASH_DIR
ORIGINAL = b"\x89PNG maker's original" * 100  # stands in for TomTom's (never in the repo)


class FakeNav4:
    """A rooted NAV4 sat-nav's shell, as far as the full setup uses it: ``ls``, ``ls -l``,
    ``cat a > b``, ``rm``, ``sync``, ``id``, ``pm enable|disable``, ``dumpsys window``,
    ``getprop``, ``am start`` and ``adb push``. No cp, no grep, like the real one."""

    def __init__(self, *, root=True, screen="480x272", splash=None, has_orig=False):
        self.root = root
        self.screen = screen
        self.files: dict[str, bytes] = {}
        for name in splash or ("splash_480x272.png", "splash_480x800.png",
                               "splash_800x480_par_1135.png", "splash_908x480.png"):
            self.files[f"{DIR}/{name}"] = ORIGINAL + name.encode()
        if has_orig:
            live = f"{DIR}/splash_480x272.png"
            self.files[live + ".orig"] = self.files[live]
        self.receiver = "default"
        self.calls: list[list[str]] = []
        self.boot_completed = "1"
        self.started = 0
        self.installed = True
        self.other_key = False  # the installed app is signed with another key

    def _ls_l(self, path):
        data = self.files.get(path)
        if data is None:
            return ""
        return f"-rw-rw-r-- root     sdcard_tt_rw   {len(data)} 2026-12-01 12:21 {path.rsplit('/', 1)[1]}\r\n"

    def sh(self, command: str) -> tuple[int, str]:
        out = []
        for part in [p.strip() for p in re.split(r";|&&", command) if p.strip()]:
            args = shlex.split(part.replace("2>/dev/null", ""))
            if args == ["true"] or args == ["sync"]:
                continue
            if args == ["id"]:
                out.append("uid=0(root) gid=0(root)" if self.root else "uid=2000(shell)")
            elif args[:2] == ["ls", "-l"]:
                out.append(self._ls_l(args[2]))
            elif args[0] == "ls":
                names = sorted(p.rsplit("/", 1)[1] for p in self.files
                               if p.startswith(args[1] + "/"))
                out.append("\r\n".join(names) + "\r\n")
            elif args[0] == "cat" and len(args) == 4 and args[2] == ">":
                if args[1] not in self.files:
                    return 1, f"{args[1]}: No such file or directory"
                if not self.root and args[3].startswith(DIR):
                    return 1, "Permission denied"
                self.files[args[3]] = self.files[args[1]]
            elif args[0] == "rm":
                self.files.pop(args[1], None)
            elif args[:2] == ["pm", "install"]:
                if self.installed and self.other_key:
                    out.append("Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]\r\n")
                else:
                    # an update keeps the receiver's state; a new install starts switched off
                    self.installed, self.other_key = True, False
                    out.append("Success\r\n")
            elif args[0] == "pm" and args[2] == F.BOOT_RECEIVER:
                if not self.root:
                    return 0, "Error: java.lang.SecurityException: Permission Denial"
                self.receiver = "enabled" if args[1] == "enable" else "disabled"
                out.append(f"Component {{com.navdeck/com.navdeck.BootReceiver}} new state: "
                           f"{self.receiver}\r\n")
            elif args[:2] == ["dumpsys", "window"]:
                out.append(f"  Display: init={self.screen} base={self.screen} cur={self.screen} "
                           f"app={self.screen} raw={self.screen}\r\n")
            elif args == ["getprop", "sys.boot_completed"]:
                out.append(self.boot_completed + "\r\n")
            elif args[:2] == ["am", "start"]:
                self.started += 1
                out.append("Starting: Intent { cmp=com.navdeck/.MainActivity }\r\n")
            else:
                return 1, f"{args[0]}: not found"
        return 0, "".join(out)

    def runner(self, cmd, **kw):
        args = cmd[1:]
        if args[:1] == ["-s"]:
            args = args[2:]
        self.calls.append(args)
        if args[0] == "shell":
            if len(args) > 2:  # deckapp.Installer passes the command as separate words
                args = ["shell", shlex.join(args[1:])]
                self.calls[-1] = args
            rc, out = self.sh(args[1])
            return SimpleNamespace(returncode=rc, stdout=out, stderr="")
        if args[0] == "push":
            self.files[args[2]] = Path(args[1]).read_bytes()
            return SimpleNamespace(returncode=0, stdout="1 file pushed", stderr="")
        if args == ["uninstall", F.PACKAGE]:
            if not self.installed:
                return SimpleNamespace(returncode=0, stdout="Failure [DELETE_FAILED_INTERNAL_ERROR]",
                                       stderr="")
            self.installed, self.other_key, self.receiver = False, False, "default"
            return SimpleNamespace(returncode=0, stdout="Success", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="?")


def ctx_for(dev: FakeNav4, lines: list[str] | None = None) -> F.Context:
    return F.Context(F.Adb("adb", "169.254.255.1:5555", dev.runner), SPLASH,
                     (lines if lines is not None else []).append)


def ours(name: str) -> bytes:
    return (SPLASH / f"navdeck_{name[len('splash_'):]}").read_bytes()


class StepTests(unittest.TestCase):
    NAV4 = ("boot_screen", "boot_start", "power_off")

    def test_full_setup_then_restore_on_a_nav4(self):
        dev = FakeNav4()
        live = f"{DIR}/splash_480x272.png"
        orig = dev.files[live]
        lines: list[str] = []
        F.run("full", self.NAV4, ctx_for(dev, lines))
        self.assertEqual(dev.files[live], ours("splash_480x272.png"))
        self.assertEqual(dev.files[live + ".orig"], orig)  # the maker's, kept on the device
        self.assertEqual(dev.receiver, "enabled")
        # only the file for its screen; the other sizes are untouched
        self.assertEqual(dev.files[f"{DIR}/splash_908x480.png"],
                         ORIGINAL + b"splash_908x480.png")
        self.assertNotIn(F.TMP, dev.files)  # the pushed copy is cleaned up
        # nothing runs from /data (noexec): no chmod, no executing a pushed file
        self.assertFalse(any("chmod" in " ".join(c) or c[-1].startswith("/data/local/tmp/")
                             and c[0] == "shell" for c in dev.calls))
        F.run("simple", self.NAV4, ctx_for(dev, lines))
        self.assertEqual(dev.files[live], orig)
        self.assertEqual(dev.files[live + ".orig"], orig)  # still kept
        self.assertEqual(dev.receiver, "disabled")
        self.assertTrue(any("original boot screen" in ln for ln in lines))

    def test_again_is_harmless_and_never_loses_the_original(self):
        dev = FakeNav4()
        live = f"{DIR}/splash_480x272.png"
        orig = dev.files[live]
        F.run("full", self.NAV4, ctx_for(dev))
        F.run("full", self.NAV4, ctx_for(dev))  # .orig exists: not overwritten with ours
        self.assertEqual(dev.files[live + ".orig"], orig)
        F.run("simple", self.NAV4, ctx_for(dev))
        F.run("simple", self.NAV4, ctx_for(dev))
        self.assertEqual(dev.files[live], orig)

    def test_already_navdeck_without_original_keeps_no_fake_original(self):
        # swapped by hand before, the original lost: never save our own picture as ".orig"
        dev = FakeNav4()
        live = f"{DIR}/splash_480x272.png"
        dev.files[live] = ours("splash_480x272.png")
        lines: list[str] = []
        F.run("full", self.NAV4, ctx_for(dev, lines))
        self.assertNotIn(live + ".orig", dev.files)
        F.run("simple", self.NAV4, ctx_for(dev, lines))
        self.assertEqual(dev.files[live], ours("splash_480x272.png"))
        self.assertTrue(any("nothing to put back" in ln for ln in lines))

    def test_the_existing_go5000_state(self):
        # the real deck on 2026-12-01: NavDeck splash in place, the original as .orig
        dev = FakeNav4(has_orig=True)
        live = f"{DIR}/splash_480x272.png"
        orig = dev.files[live]
        dev.files[live] = ours("splash_480x272.png")
        F.run("full", self.NAV4, ctx_for(dev))
        self.assertEqual(dev.files[live + ".orig"], orig)
        F.run("simple", self.NAV4, ctx_for(dev))
        self.assertEqual(dev.files[live], orig)
        self.assertEqual(dev.files[live + ".orig"], orig)

    def test_wide_screen_uses_its_par_file(self):
        dev = FakeNav4(screen="800x480")
        F.run("full", ("boot_screen",), ctx_for(dev))
        name = "splash_800x480_par_1135.png"
        self.assertEqual(dev.files[f"{DIR}/{name}"], ours(name))
        self.assertIn(f"{DIR}/{name}.orig", dev.files)

    def test_unknown_screen_fails_plainly_and_changes_nothing(self):
        dev = FakeNav4(screen="1024x600")
        before = dict(dev.files)
        with self.assertRaises(F.StepError) as cm:
            F.run("full", ("boot_screen",), ctx_for(dev))
        self.assertIn("1024x600", str(cm.exception))
        self.assertEqual(dev.files, before)

    def test_power_off_needs_root(self):
        with self.assertRaises(F.StepError):
            F.run("full", ("power_off",), ctx_for(FakeNav4(root=False)))
        F.run("full", ("power_off",), ctx_for(FakeNav4()))

    def test_boot_start_reports_a_refusal(self):
        with self.assertRaises(F.StepError):
            F.run("full", ("boot_start",), ctx_for(FakeNav4(root=False)))

    def test_parsers(self):
        ls = "splash_480x272.png\r\nsplash_480x272.png.orig\r\nsplash_800x480_par_1135.png\r\nfoo.png\r\n"
        self.assertEqual(F.splash_names(ls), ["splash_480x272.png", "splash_800x480_par_1135.png"])
        self.assertEqual(F.screen_size("Display: init=480x272 base=480x272 cur=480x272 "
                                       "app=480x272 raw=480x272"), (480, 272))
        self.assertIsNone(F.screen_size("nothing"))
        have = {"480x272", "800x480_par_1135"}
        self.assertEqual(F.pick_splash(["splash_480x272.png", "splash_480x800.png"],
                                       (480, 272), have), ["splash_480x272.png"])
        self.assertEqual(F.pick_splash(["splash_480x800.png"], (480, 272), have), [])
        adb = F.Adb("adb", "s", lambda cmd, **kw: SimpleNamespace(
            returncode=0, stdout="-rw-rw-r-- root 1015 150581 2026-12-01 12:21 x.png\r\n",
            stderr=""))
        self.assertEqual(adb.size("/x.png"), 150581)  # a numeric group isn't the size

    def test_no_profile_assets_means_no_boot_screen(self):
        dev = FakeNav4()
        with self.assertRaises(F.StepError):
            F.run("full", ("boot_screen",), F.Context(F.Adb("adb", "s", dev.runner), None,
                                                      lambda s: None))

    def test_runtime_never_reads_devices(self):
        # product rule (2026-12-01): devices/ is documentation only
        self.assertEqual(SPLASH, ROOT / "bridge" / "profiles" / "tomtom-nav4" / "splash")
        for p in list((ROOT / "bridge").rglob("*.py")) +                 list((ROOT / "apps" / "windows" / "src").rglob("*.cs")):
            if "tests" in p.parts or "obj" in p.parts or "bin" in p.parts:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            # a path into devices/: "devices/…", "devices\…", / "devices" (a Path join)
            self.assertIsNone(re.search(r"""["'/\\]devices[/\\]|/ *["']devices["']""", text), p)

    def test_every_splash_size_is_rendered(self):
        for name in ("480x272", "908x480", "800x480_par_1135", "480x800"):
            p = SPLASH / f"navdeck_{name}.png"
            self.assertTrue(p.is_file(), p)
            from PIL import Image
            w, h = (int(x) for x in name.split("_")[0].split("x"))
            with Image.open(p) as im:
                self.assertEqual(im.size, (w, h), name)


class ProfileTests(unittest.TestCase):
    def test_steps_per_device(self):
        nav4 = {"manufacturer": "TomTom", "model": "TomTom GO 5000", "root": True}
        self.assertEqual(D.full_setup_for(nav4), ("boot_screen", "boot_start", "power_off"))
        self.assertEqual(D.full_setup_for({**nav4, "root": False}), ())
        phone = {"manufacturer": "HTC", "model": "HTC Vision", "root": True}
        self.assertEqual(D.full_setup_for(phone), D.GENERIC_FULL_SETUP)
        self.assertEqual(D.full_setup_for({"manufacturer": "HTC", "root": False}), ())
        for s in D.GENERIC_FULL_SETUP + tuple(D.NAV4_PROFILE["full_setup"]):
            self.assertIn(s, F.STEPS)
            self.assertIn(f"fs_step_{s}", i18n.TEXT["en"])

    def test_the_app_ships_without_starting_at_boot(self):
        manifest = (ROOT / "apps" / "android" / "AndroidManifest.xml").read_text(encoding="utf-8")
        m = re.search(r"<receiver android:name=\"\.BootReceiver\"[^>]*>", manifest)
        self.assertIsNotNone(m)
        self.assertIn('android:enabled="false"', m.group(0))
        self.assertEqual(F.BOOT_RECEIVER, "com.navdeck/.BootReceiver")

    def test_question_wording_is_plain(self):
        # J31: never adopt, root install, adb, APK or bridge in what the user reads
        bad = re.compile(r"\b(adopt\w*|root\w*|adb|apk|bridge)\b", re.IGNORECASE)
        for lang in i18n.LANGS:
            for k, v in i18n.TEXT[lang].items():
                if k.startswith(("fs_", "app_fs_", "app_setup_")):
                    self.assertIsNone(bad.search(v), f"{lang}:{k}: {v}")


class NavHostCase(HostCase):
    """A host whose adb is the fake NAV4 (deck ``bureau``, serial SER1)."""

    def setUp(self):
        super().setUp()
        text = self.fx.path.read_text(encoding="utf-8").replace(
            "[bridge]\n", f"[bridge]\nadb_path = {json.dumps(sys.executable)}\n", 1)
        self.fx.path.write_text(text, encoding="utf-8")
        self.dev = FakeNav4()
        self.dev_ready = True
        self.lock_dir = Path(self.tmp.name) / "lock"
        self.host.lock_dir = self.lock_dir
        self.host.probe_runner = lambda fn: fn()  # status probes inline

        def runner(cmd, **kw):
            if cmd[1:3] == ["devices", "-l"]:
                text = "List of devices attached\n" + (
                    "SER1   device product:am335x model:TomTom_GO_5000\n" if self.dev_ready else "")
                return SimpleNamespace(returncode=0, stdout=text, stderr="")
            if cmd[1] == "-s" and cmd[3] == "shell" and cmd[4].startswith("echo M="):
                return SimpleNamespace(returncode=0, stdout=(
                    "M=TomTom\nD=TomTom GO 5000\nP=am335x\nR=25.1\nS=15\n"
                    f"I={'uid=0(root)' if self.dev.root else 'uid=2000(shell)'}\nW=\nB=\nK=\n"),
                    stderr="")
            return self.dev.runner(cmd, **kw)
        self.host.adb_runner = runner

    def local(self) -> dict:
        p = self.fx.path.with_name("bridge.local.toml")
        return tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def run_job(self, mode: str) -> dict:
        job = self.ok("POST", "decks/bureau/setup", {"mode": mode})
        import time
        for _ in range(200):
            j = self.ok("GET", f"jobs/{job['id']}")
            if j["state"] != "running":
                return j
            time.sleep(0.02)
        self.fail("job didn't finish")

class SetupHostTests(NavHostCase):
    def test_get_full_then_restore(self):
        info = self.ok("GET", "decks/bureau/setup")
        self.assertEqual(info["mode"], "simple")
        self.assertTrue(info["available"])
        self.assertEqual([s["id"] for s in info["steps"]],
                         ["boot_screen", "boot_start", "power_off"])
        self.assertTrue(all(s["label"] for s in info["steps"]))
        j = self.run_job("full")
        self.assertEqual(j["state"], "done", j["lines"])
        self.assertEqual(j["progress"]["done"], 3)
        self.assertEqual(self.local()["devices"]["bureau"]["setup"], "full")
        self.assertNotIn("setup", tomllib.loads(self.fx.path.read_text(encoding="utf-8"))
                         ["devices"]["bureau"])
        self.assertEqual(self.ok("GET", "decks/bureau/setup")["mode"], "full")
        self.assertEqual(self.dev.receiver, "enabled")
        self.assertFalse(self.lock_dir.exists())  # released
        B.load_host(self.fx.path)  # the bridge still accepts the config
        j = self.run_job("simple")
        self.assertEqual(j["state"], "done", j["lines"])
        self.assertNotIn("setup", self.local()["devices"]["bureau"])
        self.assertEqual(self.dev.receiver, "disabled")
        self.assertEqual(self.dev.files[f"{DIR}/splash_480x272.png"],
                         ORIGINAL + b"splash_480x272.png")
        kinds = [(h["kind"], h.get("mode")) for h in self.ok("GET", "history")["history"]]
        self.assertEqual(kinds[:2], [("setup", "simple"), ("setup", "full")])

    def test_refusals(self):
        self.dev.root = False
        info = self.ok("GET", "decks/bureau/setup")
        self.assertFalse(info["available"])
        self.assertEqual(info["steps"], [])
        st, body = self.req("POST", "decks/bureau/setup", {"mode": "full"})
        self.assertEqual((st, body["error"]["code"]), (409, "not_possible"))
        self.dev.root = True
        self.dev_ready = False
        self.host._probe_cache = {}
        st, body = self.req("POST", "decks/bureau/setup", {"mode": "full"})
        self.assertEqual((st, body["error"]["code"]), (409, "not_connected"))
        st, _ = self.req("POST", "decks/bureau/setup", {"mode": "adopted"})
        self.assertEqual(st, 400)
        st, _ = self.req("GET", "decks/nope/setup")
        self.assertEqual(st, 404)

    def test_lock_taken_fails_without_touching_the_device(self):
        self.lock_dir.mkdir()
        (self.lock_dir / "owner").write_text("someone 2026 test\n", encoding="utf-8")
        j = self.run_job("full")
        self.assertEqual(j["state"], "failed")
        self.assertEqual(self.dev.receiver, "default")
        self.assertNotIn(f"{DIR}/splash_480x272.png.orig", self.dev.files)
        self.assertNotIn("setup", self.local().get("devices", {}).get("bureau", {}))

    def test_status_shows_mode_and_whether_full_is_possible(self):
        self.write_status(link=True)
        deck = self.ok("GET", "status")["decks"][0]
        self.assertEqual(deck["setup"], "simple")
        self.assertTrue(deck["full_setup"])
        self.run_job("full")
        deck = self.ok("GET", "status")["decks"][0]
        self.assertEqual(deck["setup"], "full")

    def test_shutdown_switches_only_fully_set_up_decks_off(self):
        calls = []
        orig = B.decks_power_off
        B.decks_power_off = lambda host, device=None, **kw: calls.append(kw.get("only")) or {}
        self.addCleanup(setattr, B, "decks_power_off", orig)
        self.assertEqual(self.ok("POST", "deck/off", {"shutdown": True, "only_full": True}),
                         {"ok": True, "results": {}})
        self.assertEqual(calls, [])  # nobody is fully set up: nothing sent
        self.host.shutting_down = False
        self.run_job("full")
        self.ok("POST", "deck/off", {"shutdown": True, "only_full": True})
        self.assertEqual(calls, [["bureau"]])


class ReplaceAppTests(NavHostCase):
    """An app signed with another key on the deck (a developer's debug key, the pre-1.0.0
    key): POST deck/install {replace: true} uninstalls it, installs, and switches a full
    setup's start with the device on again (the uninstall reset it). Through the real
    ``deckapp.Installer``, with the fake NAV4 as adb."""

    def setUp(self):
        super().setUp()
        import deckapp
        apk = Path(self.tmp.name) / "navdeck.apk"
        import zipfile
        with zipfile.ZipFile(apk, "w") as z:  # no build stamp: no hello to wait for
            z.writestr("classes.dex", b"dex")

        def factory(plan, lock, say):
            plan.apk, plan.build, plan.hello_timeout = str(apk), False, 0
            return deckapp.Installer(plan, lock, runner=self.host.adb_runner, say=say)
        self.host.installer_factory = factory

    def install(self, **body) -> dict:
        out = self.host.install({"deck": "bureau", "build": False, **body}, run=lambda fn: fn())
        return self.host.job(out["id"])

    def deck_setup(self) -> str:
        return self.local().get("devices", {}).get("bureau", {}).get("setup", "simple")

    def test_full_deck_is_replaced_and_starts_with_the_device_again(self):
        self.assertEqual(self.run_job("full")["state"], "done")
        self.assertEqual(self.dev.receiver, "enabled")
        self.dev.other_key = True
        j = self.install()
        self.assertEqual(j["state"], "failed")
        import deckapp
        self.assertTrue(deckapp.is_signature_error("\n".join(j["lines"])))
        self.assertEqual(self.dev.receiver, "enabled")  # nothing changed on the device

        j = self.install(replace=True)
        self.assertEqual(j["state"], "done", j["lines"])
        steps = [c[0] if c[0] != "shell" else c[1].split()[0:2] for c in self.dev.calls]
        i = steps.index("uninstall")
        self.assertEqual(steps[i + 1], "push")
        self.assertEqual(steps[i + 2], ["pm", "install"])
        self.assertEqual(steps[i + 3], ["am", "start"])
        self.assertEqual(steps[i + 4], ["pm", "enable"])
        self.assertFalse(self.dev.other_key)
        self.assertEqual(self.dev.receiver, "enabled")
        self.assertEqual(self.deck_setup(), "full")
        self.assertIn("full setup: starting with the device is on again", j["lines"])
        self.assertFalse(any(ln.startswith(setupmode.SETUP_AGAIN) for ln in j["lines"]))
        self.assertFalse(self.lock_dir.exists())
        hist = self.host.history()[0]
        self.assertEqual((hist["kind"], hist["ok"], hist.get("replace")), ("install", True, True))

    def test_simple_deck_gets_nothing_switched_on(self):
        self.dev.other_key = True
        j = self.install(replace=True)
        self.assertEqual(j["state"], "done", j["lines"])
        self.assertEqual(self.dev.receiver, "default")
        self.assertNotIn(["shell", f"pm enable {F.BOOT_RECEIVER}"], self.dev.calls)
        self.assertEqual(self.deck_setup(), "simple")

    def test_boot_start_that_doesnt_take_asks_for_the_full_setup_again(self):
        self.run_job("full")
        self.dev.other_key = True
        self.dev.root = False  # pm enable is refused now
        self.host._probe_cache = {}
        j = self.install(replace=True)
        self.assertEqual(j["state"], "done", j["lines"])  # the app itself is installed
        self.assertTrue(any(ln.startswith(setupmode.SETUP_AGAIN) for ln in j["lines"]), j["lines"])
        self.assertEqual(self.deck_setup(), "simple")  # so its menu offers Set up fully again
        self.dev.root = True
        self.host._probe_cache = {}
        self.assertTrue(self.ok("GET", "decks/bureau/setup")["available"])
        self.assertEqual(self.run_job("full")["state"], "done")
        self.assertEqual(self.dev.receiver, "enabled")

    def test_reinstall_of_a_fresh_installs_deck_claims_its_device_first(self):
        # a fresh install's deck has no serial; it is linked to the only device, so Reinstall
        # saves the serial (and the TomTom's keys) instead of failing with "no adb serial"
        text = self.fx.path.read_text(encoding="utf-8")
        self.fx.path.write_text(text.split("[devices.")[0]
                                + '[devices.deck]\nport = 7070\nlayout = "alpha"\n',
                                encoding="utf-8")
        self.host._deck_tables_cache = None
        self.write_status(devices={"deck": {"link": True}})
        self.dev.other_key = True
        out = self.host.install({"deck": "deck", "build": False}, run=lambda fn: fn())
        j = self.host.job(out["id"])
        self.assertEqual(j["state"], "failed")
        self.assertIn("INSTALL_FAILED_UPDATE_INCOMPATIBLE", "\n".join(j["lines"]))
        self.assertEqual(self.local()["devices"]["deck"]["serial"], "SER1")
        tbl = tomllib.loads(self.fx.path.read_text(encoding="utf-8"))["devices"]["deck"]
        self.assertTrue(tbl["dismiss_overlays"])
        out = self.host.install({"deck": "deck", "build": False, "replace": True},
                                run=lambda fn: fn())
        self.assertEqual(self.host.job(out["id"])["state"], "done")
        self.assertFalse(self.dev.other_key)

    def test_replace_must_be_a_bool(self):
        st, body = self.req("POST", "deck/install", {"deck": "bureau", "replace": "yes"})
        self.assertEqual((st, body["error"]["code"]), (400, "bad_value"))

    def test_the_app_reads_the_host_line(self):
        cs = (ROOT / "apps" / "windows" / "src" / "NavDeck.Core" / "Onboarding.cs").read_text(
            encoding="utf-8")
        self.assertIn(f'SetupAgainLine = "{setupmode.SETUP_AGAIN}"', cs)


class ConfigTests(unittest.TestCase):
    def test_setup_key(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bridge.toml"
            for val, ok in (('"full"', True), ('"simple"', True), ('"root"', False)):
                p.write_text(f"[devices.a]\nport = 7070\nsetup = {val}\n", encoding="utf-8")
                if ok:
                    B.load_host(p)
                else:
                    with self.assertRaises(B.ConfigError):
                        B.load_host(p)


class AppStarterTests(unittest.TestCase):
    def make(self, dev: FakeNav4):
        t = [0.0]
        cfg = B.Config(adb_path=sys.executable, adb_serial="SER9")
        s = B.AppStarter(cfg, dev.runner, clock=lambda: t[0], after_s=6, every_s=60)
        return s, t

    def test_starts_once_booted_after_a_grace_and_not_too_often(self):
        dev = FakeNav4()
        s, t = self.make(dev)
        self.assertFalse(s.tick())  # adb just saw it: give a running app time to link
        t[0] = 3
        self.assertFalse(s.tick())
        t[0] = 7
        self.assertTrue(s.tick())
        self.assertEqual(dev.started, 1)
        t[0] = 30
        self.assertFalse(s.tick())  # not again within a minute
        t[0] = 68
        self.assertTrue(s.tick())
        self.assertEqual(dev.started, 2)

    def test_waits_for_android_to_finish_booting(self):
        dev = FakeNav4()
        dev.boot_completed = ""
        s, t = self.make(dev)
        s.tick()
        t[0] = 10
        self.assertFalse(s.tick())
        dev.boot_completed = "1"
        t[0] = 12
        self.assertTrue(s.tick())

    def test_never_a_deck_switched_off_on_purpose(self):
        dev = FakeNav4()
        s, t = self.make(dev)
        B.mark_powered_off("SER9")
        self.addCleanup(B.clear_powered_off, "SER9")
        s.tick()
        t[0] = 10
        self.assertFalse(s.tick())
        self.assertEqual(dev.started, 0)

    def test_reset_restarts_the_grace(self):
        dev = FakeNav4()
        s, t = self.make(dev)
        s.tick()
        t[0] = 5
        s.reset()
        self.assertFalse(s.tick())
        t[0] = 9
        self.assertFalse(s.tick())
        t[0] = 11.5
        self.assertTrue(s.tick())


if __name__ == "__main__":
    unittest.main()
