"""The installed-app pieces (docs/install.md): the user config folder and its migration from
a checkout (userconfig.py), finding adb (adbfind.py), and the deck app checks without git
(deckapp: bundled APK, device lock, reference build).

Run from the bridge/ folder:  python -m unittest discover -s tests -v

Temp folders only; NAVDECK_CONFIG_DIR and LOCALAPPDATA are pointed at them, so the real
%APPDATA%\\NavDeck is never read or written.
"""
from __future__ import annotations

import os
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import adbfind  # noqa: E402
import bridge as B  # noqa: E402
import deckapp  # noqa: E402
import userconfig  # noqa: E402

CHECKOUT_TOML = """\
[bridge]
adb_path = "adb"

[homeassistant]
url = "http://ha.example:8123"
token_file = "../secrets/ha_token"

[devices.bureau]
serial = "S1"
port = 7070
layout = "office"
"""


class TempDirs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = self.root / "cfg"
        self.local = self.root / "local"
        env = {"NAVDECK_CONFIG_DIR": str(self.cfg), "LOCALAPPDATA": str(self.local)}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def checkout(self, toml: str = CHECKOUT_TOML) -> Path:
        """A fake checkout: bridge/ with config files, deck/layouts with one layout."""
        repo = self.root / "repo"
        (repo / "bridge").mkdir(parents=True)
        (repo / "deck" / "layouts").mkdir(parents=True)
        (repo / "deck" / "layouts" / "office.toml").write_text("title = 'x'\n", encoding="utf-8")
        (repo / "bridge" / "bridge.toml").write_text(toml, encoding="utf-8")
        (repo / "bridge" / "bridge.local.toml").write_text('[devices.bureau]\nserial = "S9"\n',
                                                           encoding="utf-8")
        (repo / "bridge" / "decks.json").write_text('{"decks": {}}', encoding="utf-8")
        return repo


class UserConfigTests(TempDirs):
    def test_config_dir_override(self):
        self.assertEqual(userconfig.config_dir(), self.cfg)
        self.assertEqual(userconfig.runtime_dir(), self.local / "NavDeck")

    def test_resolve_prefers_the_user_config_and_never_writes(self):
        self.assertEqual(userconfig.resolve().parent, userconfig.HERE)  # nothing migrated yet
        self.assertFalse(self.cfg.exists())
        self.cfg.mkdir()
        (self.cfg / "bridge.toml").write_text("", encoding="utf-8")
        self.assertEqual(userconfig.resolve(), self.cfg / "bridge.toml")
        self.assertEqual(B.default_config_path(None), self.cfg / "bridge.toml")

    def test_migrate_copies_files_and_fixes_relative_paths(self):
        repo = self.checkout()
        with mock.patch.object(userconfig, "PROJECT_ROOT", repo):
            out = userconfig.ensure(bridge_dir=repo / "bridge")
        self.assertEqual(out.action, "migrated")
        self.assertEqual(out.path, self.cfg / "bridge.toml")
        raw = tomllib.loads(out.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["bridge"]["layouts_dir"], "layouts")
        self.assertEqual(Path(raw["homeassistant"]["token_file"]),
                         (repo / "secrets" / "ha_token").resolve())
        self.assertEqual(raw["devices"]["bureau"]["serial"], "S1")
        for f in ("bridge.local.toml", "decks.json", "layouts/office.toml"):
            self.assertTrue((self.cfg / f).is_file(), f)
        self.assertTrue((repo / "bridge" / "bridge.toml").is_file())  # originals stay
        host = B.load_host(out.path)
        self.assertEqual(host.layouts_dir, self.cfg / "layouts")
        self.assertEqual(host.decks_file, self.cfg / "decks.json")
        self.assertEqual(host.devices["bureau"].serial, "S9")  # bridge.local.toml came along
        # a second start uses it as is
        self.assertEqual(userconfig.ensure(bridge_dir=repo / "bridge").action, "user")

    def test_migrate_keeps_an_explicit_layouts_dir(self):
        repo = self.checkout(CHECKOUT_TOML.replace('adb_path = "adb"',
                                                   'layouts_dir = "../deck/layouts"'))
        out = userconfig.ensure(bridge_dir=repo / "bridge")
        raw = tomllib.loads(out.path.read_text(encoding="utf-8"))
        self.assertEqual(Path(raw["bridge"]["layouts_dir"]), (repo / "deck" / "layouts").resolve())
        self.assertFalse((self.cfg / "layouts").exists())

    def test_seed_without_a_checkout_config(self):
        empty = self.root / "install" / "bridge"
        empty.mkdir(parents=True)
        out = userconfig.ensure(token_file=self.local / "NavDeck" / "ha_token", bridge_dir=empty)
        self.assertEqual(out.action, "seeded")
        raw = tomllib.loads(out.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["homeassistant"]["token_file"],
                         str(self.local / "NavDeck" / "ha_token"))
        self.assertEqual(raw["bridge"]["layouts_dir"], "layouts")
        self.assertTrue(any((self.cfg / "layouts").glob("*.toml")))
        B.load_host(out.path)  # the example is a valid config

    def test_fallback_when_the_user_folder_cant_be_written(self):
        repo = self.checkout()
        with mock.patch.object(userconfig, "migrate", side_effect=PermissionError("denied")):
            out = userconfig.ensure(bridge_dir=repo / "bridge")
        self.assertEqual(out.action, "fallback")
        self.assertEqual(out.path, repo / "bridge" / "bridge.toml")

    def test_migrate_config_command(self):
        repo = self.checkout()
        with mock.patch.object(userconfig, "HERE", repo / "bridge"), \
                mock.patch.object(B, "_say"):
            self.assertEqual(B.main(["migrate-config"]), 0)
            self.assertTrue((self.cfg / "bridge.toml").is_file())
            self.assertEqual(B.main(["migrate-config"]), 0)  # again: nothing to do


class AdbFindTests(TempDirs):
    def test_path_wins(self):
        self.assertEqual(adbfind.find("adb", env={}, which=lambda n: "C:/pt/adb.exe"),
                         "C:/pt/adb.exe")

    def test_explicit_path_only_that_one(self):
        exe = self.root / "x" / adbfind.EXE
        self.assertIsNone(adbfind.find(str(exe), env={}, which=lambda n: "C:/pt/adb.exe"))
        exe.parent.mkdir()
        exe.write_bytes(b"")
        self.assertEqual(adbfind.find(str(exe), env={}), str(exe))

    def test_sdk_and_winget_folders(self):
        env = {"LOCALAPPDATA": str(self.local)}
        self.assertIsNone(adbfind.find("adb", env=env, which=lambda n: None))
        wg = (self.local / "Microsoft" / "WinGet" / "Packages" /
              "Google.PlatformTools_Microsoft.Winget.Source_x" / "platform-tools")
        wg.mkdir(parents=True)
        (wg / adbfind.EXE).write_bytes(b"")
        self.assertEqual(adbfind.find("adb", env=env, which=lambda n: None), str(wg / adbfind.EXE))
        sdk = self.local / "Android" / "Sdk" / "platform-tools"
        sdk.mkdir(parents=True)
        (sdk / adbfind.EXE).write_bytes(b"")
        self.assertEqual(adbfind.find("adb", env=env, which=lambda n: None), str(sdk / adbfind.EXE))


def fake_apk(path: Path, commit: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(deckapp.STAMP_ASSET, f"commit={commit}\ntime=2026-12-01T10:00:00Z\n")
    return path


class InstalledDeckAppTests(TempDirs):
    def install_dir(self, commit: str = "1a2b3c4d5e") -> Path:
        inst = self.root / "Programs" / "NavDeck"
        (inst / "bridge").mkdir(parents=True)
        fake_apk(inst / "deck-app" / "navdeck.apk", commit)
        return inst

    def test_install_dir_is_not_a_checkout(self):
        inst = self.install_dir()
        self.assertFalse(deckapp.is_checkout(inst))
        self.assertTrue(deckapp.is_checkout(deckapp.REPO))

    def test_default_apk_is_the_bundled_one(self):
        inst = self.install_dir()
        self.assertEqual(deckapp.default_apk(inst), str(inst / "deck-app" / "navdeck.apk"))
        self.assertEqual(Path(deckapp.default_apk(self.root / "repo")),
                         self.root / "deckapp-build" / "navdeck.apk")

    def test_reference_is_the_bundled_stamp(self):
        inst = self.install_dir("1a2b3c4d5e")
        ref = deckapp.reference_commit(inst, runner=None)  # type: ignore[arg-type]
        self.assertEqual(ref, "1a2b3c4d5e")
        self.assertTrue(deckapp.matches_main({"commit": "1a2b3c4d5e"}, ref))
        self.assertFalse(deckapp.matches_main({"commit": "9999999999"}, ref))
        dirty = deckapp.reference_commit(self.install_dir_dirty())
        self.assertTrue(deckapp.matches_main({"commit": dirty}, dirty))

    def install_dir_dirty(self) -> Path:
        inst = self.root / "Programs2" / "NavDeck"
        (inst / "bridge").mkdir(parents=True)
        fake_apk(inst / "deck-app" / "navdeck.apk", "1a2b3c4d5e-dirty")
        return inst

    def test_lock_without_git_goes_to_local_appdata(self):
        inst = self.install_dir()
        lock = deckapp.default_lock_dir(inst, runner=None)  # type: ignore[arg-type]
        self.assertEqual(lock, self.local / "NavDeck" / deckapp.LOCK_NAME)

    def test_plan_never_builds_without_a_checkout(self):
        inst = self.install_dir()
        host = B.parse_host(tomllib.loads(CHECKOUT_TOML), self.root / "bridge.toml")
        with mock.patch.object(deckapp, "REPO", inst):
            with mock.patch.object(deckapp, "is_checkout", return_value=False), \
                    mock.patch.object(deckapp, "default_apk",
                                      return_value=str(inst / "deck-app" / "navdeck.apk")):
                plan = deckapp.plan_for(host, "bureau", build=True)
        self.assertFalse(plan.build)
        self.assertEqual(plan.apk, str(inst / "deck-app" / "navdeck.apk"))


if __name__ == "__main__":
    unittest.main()
