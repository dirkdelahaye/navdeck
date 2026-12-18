"""EN/NL: the string catalog, the tray app's language setting, the language precedence, the
layout re-push and the deck ``settings`` message (docs/layouts.md "Language").

Run from the bridge/ folder:  python -m unittest discover -s tests -v

Fixtures only (tests/fixtures/layouts, temp folders, MockDevice): never the real bridge.toml,
deck/layouts/, a real deck or HA.
"""
from __future__ import annotations

import json
import re
import string
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import assist  # noqa: E402
import bridge as B  # noqa: E402
import i18n  # noqa: E402
from mock_device import MockDevice  # noqa: E402
from navdeck_host import settings, sounds, status, supervisor  # noqa: E402
from test_layouts import FixtureHost, LiveDeck, free_port, quiet_logs, wait_for  # noqa: E402

ROOT = HERE.parent.parent


def placeholders(s: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(s) if f}


class CatalogTests(unittest.TestCase):
    def tearDown(self):
        i18n.set_language(i18n.DEFAULT_LANG)

    def test_every_key_in_every_language(self):
        keys = {lang: set(t) for lang, t in i18n.TEXT.items()}
        self.assertEqual(set(keys), set(i18n.LANGS))
        for lang in i18n.LANGS:
            self.assertEqual(keys[lang] ^ keys["en"], set(), f"keys differ between en and {lang}")

    def test_same_placeholders_and_no_empty_text(self):
        for key, en in i18n.TEXT["en"].items():
            for lang in i18n.LANGS:
                text = i18n.TEXT[lang][key]
                self.assertTrue(text.strip(), f"{lang}:{key} is empty")
                self.assertEqual(placeholders(text), placeholders(en), f"{lang}:{key}")

    def test_lookup_and_fallbacks(self):
        self.assertEqual(i18n.tr("menu_quit", "en"), "Quit")
        self.assertEqual(i18n.tr("menu_quit", "nl"), "Afsluiten")
        self.assertEqual(i18n.tr("sup_restarting", "en", code=2, wait=4),
                         "connection lost, reconnecting in 4 s")
        self.assertEqual(i18n.tr("no_such_key", "nl"), "no_such_key")
        self.assertEqual(i18n.tr("menu_quit", "fr"), "Quit")  # unsupported -> current (en)

    def test_normalize(self):
        self.assertEqual(i18n.normalize("NL"), "nl")
        self.assertEqual(i18n.normalize("en-GB"), "en")
        self.assertEqual(i18n.normalize("nl_BE"), "nl")
        self.assertEqual(i18n.normalize("fr"), i18n.DEFAULT_LANG)
        self.assertEqual(i18n.normalize(None), i18n.DEFAULT_LANG)
        self.assertEqual(i18n.normalize(3, default=""), "")

    def test_default_is_english_and_follows_windows(self):
        # J14: English first; with no choice in Settings, NavDeck follows the Windows display
        # language (Dutch when Windows is Dutch, English otherwise)
        self.assertEqual(i18n.DEFAULT_LANG, "en")
        self.assertEqual(settings.Settings().language, "")  # "" = follow Windows
        with mock.patch.object(i18n, "system_language", return_value="nl"):
            self.assertEqual(i18n.effective(""), "nl")
            self.assertEqual(i18n.effective(None), "nl")
            self.assertEqual(i18n.effective("en"), "en")  # a choice in Settings wins
        with mock.patch.object(i18n, "system_language", return_value="en"):
            self.assertEqual(i18n.effective(""), "en")
            self.assertEqual(i18n.effective("nl"), "nl")

    def test_windows_langid(self):
        self.assertEqual(i18n.language_for_langid(0x0413), "nl")  # nl-NL
        self.assertEqual(i18n.language_for_langid(0x0813), "nl")  # nl-BE
        self.assertEqual(i18n.language_for_langid(0x0409), "en")  # en-US
        self.assertEqual(i18n.language_for_langid(0x0407), "en")  # de-DE: not ours -> English
        self.assertEqual(i18n.language_for_langid(0x040C), "en")  # fr-FR
        self.assertIn(i18n.system_language(), i18n.LANGS)


# J27: words a user never meets outside Settings › Advanced › Developer options
JARGON = re.compile(r"\b(bridge|adb|apk|wsl|config|deck[- ]app)\b", re.IGNORECASE)
DEVELOPER_OPTIONS = {  # the keys only shown under Settings › Advanced › Developer options
    "app_set_config", "app_set_args", "app_set_args_d", "app_set_bridge", "app_set_log",
    "app_set_adb", "app_set_adb_missing",
}


class PlainLanguageTests(unittest.TestCase):
    """J27 (docs/user-journey.md principle 7): no bridge, adb, APK, WSL, config or deck app in
    what a user reads, in either language, except under Developer options."""

    def test_no_jargon_outside_developer_options(self):
        for lang in i18n.LANGS:
            found = {k: v for k, v in i18n.TEXT[lang].items()
                     if k not in DEVELOPER_OPTIONS and JARGON.search(v)}
            self.assertEqual(found, {}, f"{lang}: jargon in user-facing text")

    def test_developer_options_allow_list_is_real(self):
        # a stale allow-list entry would hide a future slip
        for k in DEVELOPER_OPTIONS:
            self.assertIn(k, i18n.TEXT["en"])

    def test_composed_layout_checks_are_translated_and_plain(self):
        # "doesn't fit the deck: …" wrapped an English reason from layouts.check_caps that
        # said "deck app", also in Dutch. Every reason now comes from the catalog: render
        # them all through the editor's checks in each language.
        import layout_editor as E
        import layouts as L
        from test_layouts import alpha
        lay = alpha()
        caps = {"max_rows": 1, "max_cols": 1, "icons": [], "styles": [], "pickers": False,
                "hold": False, "thermostats": False, "dimmers": False, "weather": False}
        texts = {}
        for lang in i18n.LANGS:
            tr = lambda k, _l=lang, **f: i18n.tr(k, _l, **f)  # noqa: E731
            texts[lang] = L.check_caps(lay, caps, tr=tr)
            self.assertTrue(texts[lang])
            for t in texts[lang]:
                self.assertIsNone(JARGON.search(t), f"{lang}: {t}")
        self.assertFalse(set(texts["en"]) & set(texts["nl"]), "a reason stayed English")
        # every reason the check can give is a catalog key (no English literals left)
        src = (HERE.parent / "layouts.py").read_text(encoding="utf-8")
        body = src[src.index("def caps_problems("):src.index("def check_caps(")]
        self.assertNotRegex(body, r'append\(f?"[^c]')
        for key in re.findall(r'"(caps_\w+)"', body):
            self.assertIn(key, i18n.TEXT["en"])
        # and the editor hands its own tr down, so the reason follows the app's language
        class Doc:
            rows, cols = 0, 0
        msgs = [i.message for i in E.checks(Doc(), lay, caps,
                                            tr=lambda k, **f: i18n.tr(k, "nl", **f))]
        self.assertTrue(any(texts["nl"][0] in m for m in msgs), msgs)

    def test_key_words(self):
        self.assertEqual(i18n.tr("app_restart", "en"), "Reconnect")
        self.assertEqual(i18n.tr("app_restart", "nl"), "Opnieuw verbinden")
        self.assertEqual(i18n.tr("app_ok", "en"), "Connected")
        self.assertEqual(i18n.tr("app_not_connected", "en"), "Not connected")
        self.assertEqual(i18n.tr("app_booting", "en"), "Starting…")
        self.assertEqual(i18n.tr("app_screen_dark", "en"), "Asleep")
        self.assertEqual(i18n.tr("ob_tools_title", "en"), "Android connection tools")
        self.assertEqual(i18n.tr("app_set_token", "en"), "Home Assistant access")

    def test_set_language_switches_section_tables_live(self):
        i18n.set_language("en")
        self.assertEqual(sounds.TEXT["hint"], i18n.TEXT["en"]["snd_hint"])
        i18n.set_language("nl")
        self.assertEqual(sounds.TEXT["hint"], i18n.TEXT["nl"]["snd_hint"])
        self.assertEqual(set(sounds.TEXT.keys()),
                         {k[4:] for k in i18n.TEXT["en"] if k.startswith("snd_")})

    def test_no_dutch_literals_left_in_the_host(self):
        # every user-facing string goes through i18n: spot-check the old Dutch texts are gone
        app = HERE.parent / "navdeck_host"
        src = "\n".join(p.read_text(encoding="utf-8") for p in app.glob("*.py"))
        for old in ("Instellingen…", "Afsluiten", "toestel verbonden", "bridge gestopt",
                    "Opslaan", "Geluiden op het toestel", "Testmelding"):
            self.assertNotIn(f'"{old}', src, old)


class TrayLanguageTests(unittest.TestCase):
    def tearDown(self):
        i18n.set_language(i18n.DEFAULT_LANG)

    def test_settings_language_roundtrip_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "settings.json"
            settings.save(p, settings.Settings(language="en"))
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["language"], "en")
            self.assertEqual(settings.load(p).language, "en")
            p.write_text(json.dumps({"language": "klingon"}), encoding="utf-8")
            self.assertEqual(settings.load(p).language, "")  # unknown = follow Windows
            p.write_text(json.dumps({"notify": "all"}), encoding="utf-8")  # pre-toggle file
            self.assertEqual(settings.load(p).language, "")

    def test_status_text_follows_the_language(self):
        st = {"ts": 100.0, "link": True, "ha": "ok"}
        i18n.set_language("en")
        s = status.evaluate(st, 101.0, 10)
        self.assertEqual(s.detail, "deck connected · Home Assistant ok")
        self.assertTrue(s.tooltip().startswith("NavDeck: connected - "))
        i18n.set_language("nl")
        self.assertEqual(status.evaluate(st, 101.0, 10).detail,
                         "deck verbonden · Home Assistant ok")
        self.assertEqual(s.title, "NavDeck: verbonden")  # title is looked up when shown

    def test_supervisor_text_follows_the_language(self):
        sup = supervisor.Supervisor(lambda: ["x"], Path("unused.log"), Path("unused.json"))
        sup.wanted = False
        i18n.set_language("en")
        self.assertEqual(sup.describe(), "not connected")
        i18n.set_language("nl")
        self.assertEqual(sup.describe(), "niet verbonden")


class PrecedenceTests(unittest.TestCase):
    def test_tray_language_wins_over_everything(self):
        h = FixtureHost({"one": {"port": 7101, "layout": "alpha", "language": "nl"}},
                        extra_bridge='language = "nl"')
        self.addCleanup(h.close)
        host = B.load_host(h.path)
        dev = host.device("one")
        h.store.update(lambda d: d.update(language="nl"))
        h.store.update_deck("one", language="nl")
        self.assertEqual(B.deck_language(host, dev, h.store), "nl")
        self.assertEqual(B.deck_language(host, dev, h.store, "en"), "en")
        self.assertEqual(B.deck_language(host, dev, h.store, None), "nl")

    def test_no_language_anywhere_follows_windows(self):
        # J14: no pick in Settings, no decks.json, no [devices.*]/[bridge] language -> the
        # Windows display language; a per-deck language in bridge.toml still wins over it
        h = FixtureHost({"one": {"port": 7101, "layout": "alpha", "serial": "emulator-5554"},
                         "two": {"port": 7102, "layout": "alpha", "language": "en",
                                 "serial": "emulator-5556"}})
        self.addCleanup(h.close)
        host = B.load_host(h.path)
        self.assertEqual(host.language, "")
        for windows in ("nl", "en"):
            with mock.patch.object(i18n, "system_language", return_value=windows):
                self.assertEqual(B.deck_language(host, host.device("one"), h.store), windows)
                self.assertEqual(B.deck_language(host, host.device("two"), h.store), "en")
        self.assertIsNone(B.language_from({"language": ""}))  # "" in settings.json: no override

    def test_language_from_settings_file(self):
        self.assertEqual(B.language_from({"language": "en"}), "en")
        self.assertEqual(B.language_from({"language": "NL"}), "nl")
        self.assertIsNone(B.language_from({"language": "fr"}))
        self.assertIsNone(B.language_from({"notify_sound": ""}))  # key absent: no override
        self.assertIsNone(B.language_from([]))

    def test_session_override_resolves_layout_text(self):
        h = FixtureHost({"one": {"port": 7101, "layout": "alpha", "language": "nl"}})
        self.addCleanup(h.close)
        s = B.DeckSession(h.path, "one")
        self.assertEqual(s.desired.language, "nl")
        labels = {i["id"]: i.get("label") for i in s.desired.layout_spec["items"]}
        self.assertEqual(labels["b_light"], "Licht")
        nl_rev = s.desired.layout_rev
        s.set_language_override("en")
        self.assertEqual(s.desired.language, "en")
        self.assertEqual(s.language(), "en")
        labels = {i["id"]: i.get("label") for i in s.desired.layout_spec["items"]}
        self.assertEqual(labels["b_light"], "Light")
        self.assertNotEqual(s.desired.layout_rev, nl_rev)
        s.set_language_override(None)  # back to bridge.toml
        self.assertEqual(s.desired.language, "nl")
        self.assertEqual(s.desired.layout_rev, nl_rev)


class LiveToggleTests(unittest.TestCase):
    """The tray toggle end to end: settings.json -> watcher -> layout re-push + settings."""

    def setUp(self):
        quiet_logs()
        self.port = free_port()
        self.h = FixtureHost({"desk": {"port": self.port, "layout": "alpha", "language": "nl"}})
        self.addCleanup(self.h.close)
        self.settings = self.h.dir / "settings.json"
        self.m = MockDevice(port=self.port, quiet=True, hello=True).start()
        self.addCleanup(self.m.close)
        self.d = LiveDeck(self.h, "desk").start()
        self.addCleanup(self.d.stop)
        self.w = B.DeckSettingsWatcher([self.d.bridge], self.settings, None)

    def write(self, **data) -> None:
        self.settings.write_text(json.dumps(data), encoding="utf-8")
        self.w._mtime = object()  # mtime granularity: force a re-read

    def settings_msgs(self) -> list[dict]:
        return [x for x in self.m.received if x.get("type") == "settings"]

    def test_toggle_en_nl_en(self):
        m = self.m
        self.assertTrue(wait_for(lambda: m.layout_id == "alpha"))
        self.assertEqual(m.layout["spec"]["lang"], "nl")
        self.assertTrue(wait_for(lambda: m.language == "nl"), "deck not told its language")
        for lang, light in (("en", "Light"), ("nl", "Licht"), ("en", "Light")):
            self.write(language=lang, notify_sound="", click_sound="")
            self.w.check()
            self.assertTrue(wait_for(lambda: m.layout and m.layout["spec"]["lang"] == lang),
                            f"layout not re-pushed in {lang}")
            labels = {i["id"]: i.get("label") for i in m.layout["spec"]["items"]}
            self.assertEqual(labels["b_light"], light)
            self.assertTrue(wait_for(lambda: m.language == lang), f"deck UI not set to {lang}")
            self.assertTrue(wait_for(lambda: self.d.session.active.language == lang))
        self.assertEqual(self.settings_msgs()[-1]["language"], "en")

    def test_settings_file_without_language_keeps_config(self):
        self.assertTrue(wait_for(lambda: self.m.layout_id == "alpha"))
        self.write(notify_sound="", click_sound="")
        self.w.check()
        time.sleep(0.3)
        self.assertEqual(self.d.session.desired.language, "nl")
        self.assertEqual(self.settings_msgs()[-1].get("language"), "nl")


class ProtocolTests(unittest.TestCase):
    def test_settings_message_carries_language(self):
        sent: list[dict] = []
        h = FixtureHost({"one": {"port": 7101, "layout": "alpha", "language": "nl"}})
        self.addCleanup(h.close)
        s = B.DeckSession(h.path, "one")
        b = B.Bridge(s.active, B.Dispatcher(s.mapper, B.HAClient(s.active, None, dry_run=True)),
                     use_adb=False, session=s)
        b.send_message = lambda msg: sent.append(dict(msg)) or True  # type: ignore[method-assign]
        self.assertTrue(b.push_settings())
        self.assertEqual(sent[-1], {"type": "settings", "language": "nl"})
        b.set_sound_settings({"notify_sound": "a.ogg", "click_sound": ""})
        self.assertEqual(sent[-1], {"type": "settings", "notify_sound": "a.ogg",
                                    "click_sound": "", "language": "nl"})
        s.set_language_override("en")  # a language change pushes settings by itself
        self.assertEqual(sent[-1]["language"], "en")

    def test_protocol_doc_lists_language(self):
        doc = (ROOT / "docs" / "protocol.md").read_text(encoding="utf-8")
        self.assertIn('"type":"settings","notify_sound":"<sound id>","click_sound":"<sound id>",'
                      '"language":"en"|"nl"', doc)

    def test_android_parses_language(self):
        src = (ROOT / "apps/android/src/com/navdeck/Bridge.java").read_text(encoding="utf-8")
        self.assertIn('"\\"language\\"', src)


class VoiceTextTests(unittest.TestCase):
    def test_banners_follow_the_deck_language(self):
        lang = ["en"]
        sent: list[dict] = []
        vc = assist.VoiceController("http://ha.invalid", "t", lambda m: sent.append(m) or True,
                                    language=lambda: lang[0])
        self.assertEqual(vc._text("voice_listening"), "Listening…")
        lang[0] = "nl"
        self.assertEqual(vc._text("voice_thinking"), "Even denken…")
        lang[0] = ""
        self.assertEqual(vc._text("voice_listening"), "Listening…")  # unknown: English (J14)


if __name__ == "__main__":
    unittest.main()
