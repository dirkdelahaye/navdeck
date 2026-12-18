"""Tests for layouts, the layout handshake and `bridge.py deploy` (docs/layouts.md).

Run from the bridge/ folder:  python -m unittest discover -s tests -v

Only fixture layouts (tests/fixtures/layouts/) and a fixture bridge.toml written into a temp
folder are used: never deck/layouts/, the real bridge.toml/actions.toml, a real deck or HA.
"""

from __future__ import annotations

import contextlib
import io
import json
import socket
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
import layouts as L  # noqa: E402
from mock_device import MockDevice  # noqa: E402

FIXTURES = HERE / "fixtures"
FIXTURE_LAYOUTS = FIXTURES / "layouts"
ICONS = L.known_icons()


def quiet_logs():
    B.setup_logging("CRITICAL")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(pred, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def raw(name: str) -> dict:
    return tomllib.loads((FIXTURE_LAYOUTS / f"{name}.toml").read_text(encoding="utf-8"))


def alpha() -> L.Layout:
    return L.parse_layout(raw("alpha"), "alpha", icons=ICONS)


class FixtureHost:
    """A temp folder with a fixture bridge.toml whose layouts_dir is tests/fixtures/layouts."""

    def __init__(self, decks: dict[str, dict], *, extra_bridge: str = "",
                 layouts_dir: Path = FIXTURE_LAYOUTS) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        lines = [
            "[bridge]",
            'host = "127.0.0.1"',
            "adb_forward = false",
            "backoff_min = 0.05",
            "backoff_max = 0.2",
            f"layouts_dir = {json.dumps(str(layouts_dir))}",
            'status_file = "status.json"',
            extra_bridge,
            "[homeassistant]",
            'url = "http://ha.example:8123/"',
            "[state]",
            "resend_interval = 0",
            "heartbeat_interval = 0",
        ]
        for name, d in decks.items():
            lines.append(f"[devices.{name}]")
            for k, v in d.items():
                lines.append(f"{k} = {json.dumps(v)}")
        self.path = self.dir / "bridge.toml"
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.store = B.DeckStore(self.dir / "decks.json")

    def close(self) -> None:
        self.tmp.cleanup()


class LiveDeck:
    """A DeckSession + Bridge running against a MockDevice."""

    def __init__(self, host: FixtureHost, name: str, *, hello_wait: float = 0.3) -> None:
        self.session = B.DeckSession(host.path, name, icons=ICONS)
        self.session.HELLO_WAIT = hello_wait
        cfg = self.session.active
        self.disp = B.Dispatcher(self.session.mapper, B.HAClient(cfg, None, dry_run=True))
        self.bridge = B.Bridge(cfg, self.disp, use_adb=False, reload_check=self.session.refresh,
                               session=self.session)
        self.thread = threading.Thread(target=self.bridge.run, daemon=True)

    def start(self) -> "LiveDeck":
        self.disp.start()
        self.thread.start()
        return self

    def stop(self) -> None:
        self.bridge.stop()
        self.thread.join(3)
        self.disp.stop()


# --------------------------------------------------------------------------------------------
# Format, validation, i18n
# --------------------------------------------------------------------------------------------

class ParseTests(unittest.TestCase):
    def test_fixtures_valid(self):
        for name in ("alpha", "beta"):
            lay = L.load_layout(FIXTURE_LAYOUTS / f"{name}.toml", icons=ICONS)
            self.assertEqual(lay.id, name)
            self.assertEqual(lay.warnings, [])

    def bad(self, mutate, msg: str):
        r = raw("alpha")
        mutate(r)
        with self.assertRaisesRegex(L.LayoutError, msg):
            L.parse_layout(r, "alpha", icons=ICONS)

    def test_errors(self):
        self.bad(lambda r: r["buttons"]["b_light"].update(row=0, col=0), "already used")
        self.bad(lambda r: r["buttons"]["b_light"].update(col=5), "col must be")
        self.bad(lambda r: r["buttons"]["b_light"].pop("col"), "both row and col")
        self.bad(lambda r: r["buttons"]["b_light"].update(icon="nope"), "unknown icon")
        self.bad(lambda r: r["buttons"]["b_light"].update(active_color="red"), "colour")
        self.bad(lambda r: r["buttons"]["b_light"].update(style="round"), "style")
        self.bad(lambda r: r["pickers"]["p_mode"].update(options=["m_off", "zz"]), "no button")
        self.bad(lambda r: r["pickers"]["p_mode"].update(options=["m_off"]), "unreachable")
        self.bad(lambda r: r["pickers"]["p_mode"].update(options=["b_light", "m_off", "m_heat"]),
                 "must not")
        self.bad(lambda r: r["pickers"]["p_mode"].update(options=["m_off", "m_heat"] * 3),
                 "don't fit")
        self.bad(lambda r: r["tiles"].update(b_light={"row": 0, "col": 4, "entity": "a.b"}),
                 "also used")
        self.bad(lambda r: r["layout"].update(rows=0), "rows must be")
        self.bad(lambda r: r.pop("layout"), r"\[layout\]")
        self.bad(lambda r: r["tiles"]["t_temp"].update(label={"en": 3}), "language")
        with self.assertRaisesRegex(L.LayoutError, "layout id"):
            L.parse_layout(raw("alpha"), "bad id!", icons=ICONS)

    def test_unknown_keys_kept_with_warning(self):
        r = raw("alpha")
        r["buttons"]["b_light"]["glow"] = True
        r["future"] = {"x": 1}
        lay = L.parse_layout(r, "alpha", icons=ICONS)
        self.assertTrue(any("glow" in w for w in lay.warnings))
        self.assertTrue(any("future" in w for w in lay.warnings))
        again = L.parse_layout(tomllib.loads(L.format_layout(lay)), "alpha", icons=ICONS)
        self.assertEqual(again.raw, lay.raw)
        # ...and never reach the HA parser (which is strict about tile keys)
        self.assertNotIn("glow", L.ha_tables(lay, "en")["buttons"]["b_light"])

    def test_missing_en_is_a_warning(self):
        r = raw("alpha")
        r["tiles"]["t_temp"]["label"] = {"nl": "Temperatuur"}
        lay = L.parse_layout(r, "alpha", icons=ICONS)
        self.assertTrue(any("no 'en'" in w for w in lay.warnings))


class I18nTests(unittest.TestCase):
    def test_resolve_fallback(self):
        t = {"nl": "Licht", "en": "Light", "de": "Licht!"}
        self.assertEqual(L.resolve_text(t, "nl"), "Licht")
        self.assertEqual(L.resolve_text(t, "fr"), "Light")  # -> en
        self.assertEqual(L.resolve_text({"nl": "Uit", "de": "Aus"}, "fr"), "Uit")  # -> first
        self.assertEqual(L.resolve_text("same", "nl"), "same")

    def test_spec_and_ha_resolved(self):
        lay = alpha()
        nl, en = L.spec(lay, "nl"), L.spec(lay, "en")
        labels = {i["id"]: i["label"] for i in nl["items"]}
        self.assertEqual(labels["b_light"], "Licht")
        self.assertEqual(labels["p_mode"], "Modus")
        self.assertEqual(nl["title"], "Alfa")
        self.assertEqual({i["id"]: i["label"] for i in en["items"]}["b_light"], "Light")
        ha = L.ha_tables(lay, "nl")
        self.assertEqual(ha["tiles"]["t_ac"]["state_labels"]["heat"], "Warm")
        self.assertEqual(ha["tiles"]["t_ac"]["off_text"], "Uit")
        cfg = B.parse_config(ha)
        self.assertEqual(B.render_tile(cfg.tiles["t_ac"], {"state": "off"}), "Uit")
        self.assertEqual(B.render_tile(cfg.tiles["t_ac"], {
            "state": "heat", "attributes": {"temperature": 21}}), "Warm 21°")

    def test_languages(self):
        self.assertEqual(L.languages(raw("alpha")), ["en", "nl"])


class SpecTests(unittest.TestCase):
    def test_no_ha_data_in_spec(self):
        text = json.dumps(L.spec(alpha(), "en"))
        for leak in ("light.fixture", "climate", "service", "entity", "sensor.", "script.",
                     "input_text", "notes"):
            self.assertNotIn(leak, text)

    def test_spec_shape(self):
        sp = L.spec(alpha(), "en")
        self.assertEqual((sp["rows"], sp["cols"], sp["lang"]), (3, 5, "en"))
        self.assertEqual(sp["key_color"], "#1e1f22")  # normalised to lower case
        kinds = {i["id"]: i["kind"] for i in sp["items"]}
        self.assertEqual(kinds, {"t_temp": "tile", "t_ac": "tile", "p_mode": "picker",
                                 "b_up": "button", "b_light": "button", "m_off": "button",
                                 "m_heat": "button"})
        picker = next(i for i in sp["items"] if i["id"] == "p_mode")
        self.assertEqual(picker["options"], ["m_off", "m_heat"])
        m_off = next(i for i in sp["items"] if i["id"] == "m_off")
        self.assertNotIn("row", m_off)

    def test_rev(self):
        lay = alpha()
        r_en = L.rev(L.spec(lay, "en"))
        self.assertEqual(len(r_en), 12)
        self.assertEqual(r_en, L.rev(L.spec(alpha(), "en")))  # stable
        self.assertNotEqual(r_en, L.rev(L.spec(lay, "nl")))  # language is part of it
        r = raw("alpha")
        r["buttons"]["b_light"]["service"] = "light.turn_on"  # HA-only change
        r["buttons"]["b_light"]["notes"] = "changed"
        self.assertEqual(L.rev(L.spec(L.parse_layout(r, "alpha", icons=ICONS), "en")), r_en)
        r["buttons"]["b_light"]["label"] = "Lamp"  # visible change
        self.assertNotEqual(L.rev(L.spec(L.parse_layout(r, "alpha", icons=ICONS), "en")), r_en)

    def test_check_caps(self):
        lay = alpha()
        self.assertEqual(L.check_caps(lay, None), [])
        self.assertEqual(L.check_caps(lay, {"screen": [1, 1]}), [])  # unknown = fine
        probs = L.check_caps(lay, {"max_rows": 2, "max_cols": 4, "icons": ["lightbulb"],
                                   "styles": ["key"], "pickers": False})
        text = " ".join(probs)
        for word in ("rows", "columns", "thermometer", "step_up", "pickers"):
            self.assertIn(word, text)


class FormatTests(unittest.TestCase):
    def test_fixtures_are_canonical(self):
        for p in FIXTURE_LAYOUTS.glob("*.toml"):
            lay = L.load_layout(p, icons=ICONS)
            self.assertEqual(L.format_layout(lay), p.read_text(encoding="utf-8"), p.name)

    def test_round_trip_and_idempotent(self):
        r = raw("alpha")
        r["buttons"]["b_light"]["data"] = {"brightness": 0.5, "list": [1, "a", True],
                                           "quoted key": "x"}
        r["meta"] = 3
        lay = L.parse_layout(r, "alpha", icons=ICONS)
        once = L.format_layout(lay)
        back = L.parse_layout(tomllib.loads(once), "alpha", icons=ICONS)
        self.assertEqual(back.raw, lay.raw)
        self.assertEqual(L.format_layout(back), once)

    def test_canonical_order(self):
        text = L.format_layout(alpha())
        heads = [ln for ln in text.splitlines() if ln.startswith("[")]
        self.assertEqual(heads, ["[layout]", "[notify]", "[tiles.t_temp]", "[tiles.t_ac]",
                                 "[pickers.p_mode]", "[buttons.b_up]", "[buttons.b_light]",
                                 "[buttons.m_off]", "[buttons.m_heat]"])

    def test_fmt_command(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "alpha.toml"
            p.write_text("# a comment\n" + (FIXTURE_LAYOUTS / "alpha.toml").read_text(
                encoding="utf-8"), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(B.main(["fmt", "--check", str(p)]), 1)
                self.assertEqual(B.main(["fmt", str(p)]), 0)
                self.assertEqual(B.main(["fmt", "--check", str(p)]), 0)
            self.assertNotIn("# a comment", p.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------------------------
# Host config, decks.json
# --------------------------------------------------------------------------------------------

class HostTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def test_legacy_actions_toml(self):
        host = B.load_host(FIXTURES / "actions.test.toml")
        self.assertTrue(host.legacy)
        self.assertEqual(list(host.devices), [B.LEGACY_DEVICE])
        s = B.DeckSession(FIXTURES / "actions.test.toml", icons=ICONS)
        self.assertTrue(s.legacy)
        self.assertIn("light_boven", s.active.buttons)
        self.assertEqual(s.active.layout_id, "")

    def test_devices_and_lookup(self):
        h = FixtureHost({"one": {"serial": "SER1", "port": 7101, "layout": "alpha"},
                         "two": {"serial": "SER2", "port": 7102, "layout": "beta",
                                 "language": "nl"}})
        self.addCleanup(h.close)
        host = B.load_host(h.path)
        self.assertFalse(host.legacy)
        self.assertEqual(host.device("two").port, 7102)
        self.assertEqual(host.device("SER1").name, "one")
        with self.assertRaisesRegex(B.ConfigError, "several decks"):
            host.device(None)
        with self.assertRaisesRegex(B.ConfigError, "no deck"):
            host.device("three")

    def test_host_errors(self):
        for decks, extra, msg in [
            ({"a": {"serial": "S1", "port": 7101}, "b": {"serial": "S2", "port": 7101}}, "",
             "own host port"),
            ({"a": {"port": 7101}, "b": {"serial": "S2", "port": 7102}}, "", "serial is required"),
            ({"a": {"serial": "S", "port": 7101}, "b": {"serial": "S", "port": 7102}}, "",
             "also used"),
        ]:
            h = FixtureHost(decks, extra_bridge=extra)
            self.addCleanup(h.close)
            with self.assertRaisesRegex(B.ConfigError, msg):
                B.load_host(h.path)
        h = FixtureHost({"a": {"port": 7101}})
        self.addCleanup(h.close)
        h.path.write_text(h.path.read_text() + '\n[buttons.x]\ntype = "service"\n'
                          'service = "a.b"\n', encoding="utf-8")
        with self.assertRaisesRegex(B.ConfigError, "belong in a layout"):
            B.load_host(h.path)

    def test_language_precedence(self):
        h = FixtureHost({"one": {"port": 7101, "layout": "alpha"}},
                        extra_bridge='language = "en"')
        self.addCleanup(h.close)
        host = B.load_host(h.path)
        dev = host.device("one")
        self.assertEqual(B.deck_language(host, dev, h.store), "en")
        h.store.update(lambda d: d.update(language="nl"))
        self.assertEqual(B.deck_language(host, dev, h.store), "nl")
        h.store.update_deck("one", language="de")
        self.assertEqual(B.deck_language(host, dev, h.store), "de")

    def test_missing_layout(self):
        h = FixtureHost({"one": {"port": 7101}})
        self.addCleanup(h.close)
        with self.assertRaisesRegex(B.ConfigError, "has no layout"):
            B.DeckSession(h.path, icons=ICONS)
        h.store.update_deck("one", layout="gamma")
        with self.assertRaisesRegex(B.ConfigError, "no layout 'gamma'"):
            B.DeckSession(h.path, icons=ICONS)

    def test_default_config_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "bridge.toml").write_text("", encoding="utf-8")
            self.assertEqual(B.default_config_path(Path(d) / "actions.toml"),
                             Path(d) / "bridge.toml")
            other = Path(d) / "other.toml"
            self.assertEqual(B.default_config_path(other), other)

    def test_layouts_command(self):
        h = FixtureHost({"one": {"port": 7101, "layout": "alpha"}})
        self.addCleanup(h.close)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(B.main(["layouts", "-c", str(h.path)]), 0)
        text = out.getvalue()
        self.assertIn("alpha", text)
        self.assertIn("beta", text)
        self.assertIn("on: one", text)


# --------------------------------------------------------------------------------------------
# Live handshake: hello / layout / layout_ack over a mock deck
# --------------------------------------------------------------------------------------------

class HandshakeTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.port = free_port()
        self.h = FixtureHost({"desk": {"serial": "SERDESK", "port": self.port,
                                       "layout": "alpha", "language": "nl"}})
        self.addCleanup(self.h.close)
        self.devs: list[MockDevice] = []
        self.decks: list[LiveDeck] = []

    def tearDown(self):
        for d in self.decks:
            d.stop()
        for m in self.devs:
            m.close()

    def mock(self, **kw) -> MockDevice:
        m = MockDevice(port=self.port, quiet=True, **kw).start()
        self.devs.append(m)
        return m

    def live(self, name: str = "desk", **kw) -> LiveDeck:
        d = LiveDeck(self.h, name, **kw).start()
        self.decks.append(d)
        return d

    def pushes(self, m: MockDevice) -> list[dict]:
        return [x for x in m.received if x.get("type") == "layout"]

    def test_push_on_connect_and_ack(self):
        m = self.mock(hello=True)
        d = self.live()
        self.assertTrue(wait_for(lambda: m.layout_id == "alpha"), "layout not pushed")
        s = d.session
        self.assertEqual(m.layout_rev, s.desired.layout_rev)
        self.assertEqual(m.layout["spec"]["lang"], "nl")
        self.assertTrue(wait_for(lambda: s.reported == ("alpha", s.desired.layout_rev)))
        self.assertEqual(s.active.layout_id, "alpha")
        self.assertTrue(wait_for(lambda: self.h.store.deck("desk").get(
            "reported", {}).get("layout") == "alpha"))
        stored = self.h.store.deck("desk")
        self.assertEqual(stored["caps"]["max_rows"], 3)
        self.assertEqual(len(self.pushes(m)), 1)

    def test_no_push_when_deck_already_has_it(self):
        lay_file = self.h.dir / "deck_layout.json"
        m = self.mock(hello=True, layout_file=lay_file)
        d = self.live()
        self.assertTrue(wait_for(lambda: m.layout_id == "alpha"))
        d.stop()
        self.decks.remove(d)
        m.close()
        self.devs.remove(m)
        # "reboot": a new mock reads the persisted layout and reports it in its hello
        m2 = self.mock(hello=True, layout_file=lay_file)
        self.assertEqual(m2.layout_id, "alpha")
        d2 = self.live()
        self.assertTrue(wait_for(lambda: d2.session.reported is not None))
        time.sleep(0.5)
        self.assertEqual(self.pushes(m2), [])
        self.assertEqual(d2.session.active.layout_id, "alpha")

    def test_deploy_while_running_switches_after_ack(self):
        m = self.mock(hello=True)
        d = self.live()
        s = d.session
        self.assertTrue(wait_for(lambda: s.reported and s.reported[0] == "alpha"))
        self.h.store.update_deck("desk", layout="beta")  # what `deploy beta` writes
        self.assertTrue(wait_for(lambda: m.layout_id == "beta"), "beta not pushed")
        self.assertTrue(wait_for(lambda: s.active.layout_id == "beta"))
        self.assertIn("x_scene", s.mapper.cfg.buttons)
        self.assertNotIn("b_light", s.mapper.cfg.buttons)

    def test_refused_layout_keeps_old_mapping(self):
        lay_file = self.h.dir / "deck_layout.json"
        good = L.spec(L.load_layout(FIXTURE_LAYOUTS / "beta.toml", icons=ICONS), "nl")
        lay_file.write_text(json.dumps(L.layout_message("beta", good)), encoding="utf-8")
        m = self.mock(hello=True, layout_file=lay_file, refuse="out of memory")
        d = self.live()
        s = d.session
        self.assertTrue(wait_for(lambda: s.error != ""), "refusal not seen")
        self.assertIn("out of memory", s.error)
        self.assertEqual(s.active.layout_id, "beta")  # what the deck really shows
        self.assertIn("x_scene", s.mapper.cfg.buttons)
        self.assertTrue(wait_for(lambda: "out of memory" in self.h.store.deck("desk").get(
            "error", "")))
        time.sleep(0.5)
        self.assertEqual(len(self.pushes(m)), 1)  # not retried in a loop

    def test_old_deck_without_hello(self):
        m = self.mock(hello=False)
        d = self.live(hello_wait=0.2)
        self.assertTrue(wait_for(lambda: len(self.pushes(m)) == 1), "no push to an old deck")
        self.assertEqual(d.session.active.layout_id, "alpha")  # maps with the assigned layout
        time.sleep(0.5)
        self.assertEqual(len(self.pushes(m)), 1)

    def test_language_change_repushes(self):
        m = self.mock(hello=True)
        d = self.live()
        self.assertTrue(wait_for(lambda: m.layout_id == "alpha"))
        first_rev = m.layout_rev
        self.h.store.update_deck("desk", language="en")  # what the tray toggle writes
        self.assertTrue(wait_for(lambda: m.layout_rev not in ("", first_rev)), "no re-push")
        self.assertEqual(m.layout["spec"]["lang"], "en")
        self.assertTrue(wait_for(lambda: d.session.active.language == "en"))

    def test_layout_edit_repushes(self):
        lib = Path(self.h.dir) / "layouts"
        lib.mkdir()
        for p in FIXTURE_LAYOUTS.glob("*.toml"):
            (lib / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
        text = self.h.path.read_text(encoding="utf-8").replace(
            json.dumps(str(FIXTURE_LAYOUTS)), json.dumps(str(lib)))
        self.h.path.write_text(text, encoding="utf-8")
        m = self.mock(hello=True)
        d = self.live()
        self.assertTrue(wait_for(lambda: m.layout_id == "alpha"))
        first_rev = m.layout_rev
        p = lib / "alpha.toml"
        time.sleep(0.05)
        p.write_text(p.read_text(encoding="utf-8").replace('"Licht"', '"Lamp"'),
                     encoding="utf-8")
        self.assertTrue(wait_for(lambda: m.layout_rev not in ("", first_rev)), "edit not pushed")
        d.session.refresh()

    def test_caps_refusal(self):
        caps = {"max_rows": 2, "max_cols": 5}
        m = self.mock(hello=True, caps=caps)
        d = self.live()
        self.assertTrue(wait_for(lambda: d.session.error != ""))
        self.assertIn("rows", d.session.error)
        self.assertEqual(self.pushes(m), [])

    def test_one_hello_for_sounds_and_layouts(self):
        sounds = {"type": "hello", "app": "android",
                  "caps": {"sounds": ["ui/a.ogg", "ui/b.ogg"]},
                  "settings": {"notify_sound": "", "click_sound": ""}}
        m = self.mock(hello=sounds, layouts=True)
        d = self.live()
        self.assertTrue(wait_for(lambda: m.layout_id == "alpha"))
        self.assertEqual(d.bridge.deck_hello["caps"]["sounds"], ["ui/a.ogg", "ui/b.ogg"])
        self.assertEqual(d.session.hello["caps"]["max_rows"], 3)
        sf = B.StatusFile(self.h.dir / "status.json", d.bridge, lambda: "off",
                          decks=[("desk", d.bridge, lambda: "off", d.session)])
        snap = sf.snapshot()
        self.assertEqual(snap["deck"]["sounds"], ["ui/a.ogg", "ui/b.ogg"])  # tray app's pickers
        self.assertEqual(snap["devices"]["desk"]["layout"], "alpha")

    def test_status_snapshot(self):
        m = self.mock(hello=True)
        d = self.live()
        self.assertTrue(wait_for(lambda: d.session.reported == (
            "alpha", d.session.desired.layout_rev)))
        self.assertTrue(wait_for(lambda: d.bridge.connected.is_set()))
        sf = B.StatusFile(self.h.dir / "status.json", d.bridge, lambda: "off",
                          decks=[("desk", d.bridge, lambda: "off", d.session)])
        snap = sf.snapshot()
        self.assertTrue(snap["link"])  # top level: unchanged shape for tray.ps1
        dev = snap["devices"]["desk"]
        self.assertEqual(dev["layout"], "alpha")
        self.assertEqual(dev["reported_rev"], d.session.desired.layout_rev)
        self.assertEqual(dev["language"], "nl")


class MultiDeckTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def test_two_decks_two_layouts(self):
        p1, p2 = free_port(), free_port()
        h = FixtureHost({"a": {"serial": "SA", "port": p1, "layout": "alpha"},
                         "b": {"serial": "SB", "port": p2, "layout": "beta"}})
        self.addCleanup(h.close)
        m1 = MockDevice(port=p1, quiet=True, hello=True).start()
        m2 = MockDevice(port=p2, quiet=True, hello=True).start()
        self.addCleanup(m1.close)
        self.addCleanup(m2.close)
        d1, d2 = LiveDeck(h, "a").start(), LiveDeck(h, "SB").start()
        self.addCleanup(d1.stop)
        self.addCleanup(d2.stop)
        self.assertTrue(wait_for(lambda: m1.layout_id == "alpha" and m2.layout_id == "beta"))
        self.assertEqual(d2.session.name, "b")
        self.assertIn("b_light", d1.session.mapper.cfg.buttons)
        self.assertIn("x_scene", d2.session.mapper.cfg.buttons)
        # the same layout on two decks
        h.store.update_deck("b", layout="alpha")
        self.assertTrue(wait_for(lambda: m2.layout_id == "alpha"))


# --------------------------------------------------------------------------------------------
# bridge.py deploy
# --------------------------------------------------------------------------------------------

class DeployTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.port = free_port()
        self.h = FixtureHost({"desk": {"serial": "SERDESK", "port": self.port,
                                       "layout": "alpha"}})
        self.addCleanup(self.h.close)

    def deploy(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.main(["deploy", "-c", str(self.h.path), *args])
        quiet_logs()
        return rc, out.getvalue()

    def test_one_shot_without_bridge(self):
        m = MockDevice(port=self.port, quiet=True, hello=True).start()
        self.addCleanup(m.close)
        rc, out = self.deploy("beta", "--device", "desk", "--lang", "nl", "--timeout", "3")
        self.assertEqual(rc, 0, out)
        self.assertEqual(m.layout_id, "beta")
        self.assertEqual(m.layout["spec"]["lang"], "nl")
        d = self.h.store.deck("desk")
        self.assertEqual((d["layout"], d["language"]), ("beta", "nl"))
        self.assertEqual(d["reported"]["rev"], m.layout_rev)
        self.assertIn("max_rows", d["caps"])
        rc, out = self.deploy("--list")
        self.assertEqual(rc, 0)
        self.assertIn("layout=beta", out)
        self.assertIn("deck_reports=beta@", out)

    def test_by_serial_and_unknown(self):
        m = MockDevice(port=self.port, quiet=True, hello=True).start()
        self.addCleanup(m.close)
        rc, out = self.deploy("beta", "--device", "SERDESK", "--timeout", "3")
        self.assertEqual(rc, 0, out)
        rc, out = self.deploy("nope", "--device", "desk")
        self.assertEqual(rc, 2)
        self.assertIn("no layout 'nope'", out)
        self.assertEqual(self.h.store.deck("desk")["layout"], "beta")  # untouched

    def test_caps_from_hello_refuse(self):
        m = MockDevice(port=self.port, quiet=True, hello=True, caps={"max_rows": 2}).start()
        self.addCleanup(m.close)
        rc, out = self.deploy("alpha", "--timeout", "3")
        self.assertEqual(rc, 1)
        self.assertIn("rows", out)
        self.assertIsNone(m.layout)
        # stored caps now refuse it up front; --force pushes anyway
        rc, out = self.deploy("alpha", "--timeout", "3")
        self.assertEqual(rc, 1)
        self.assertIn("refused", out)
        rc, out = self.deploy("alpha", "--force", "--timeout", "3")
        self.assertEqual(rc, 0, out)
        self.assertEqual(m.layout_id, "alpha")

    def test_old_deck_and_offline(self):
        m = MockDevice(port=self.port, quiet=True, hello=False).start()
        self.addCleanup(m.close)
        rc, out = self.deploy("beta", "--timeout", "1")
        self.assertEqual(rc, 1)
        self.assertIn("too old", out)
        self.assertEqual(self.h.store.deck("desk")["layout"], "beta")  # still assigned
        m.close()
        rc, out = self.deploy("alpha", "--timeout", "1")
        self.assertEqual(rc, 1)
        self.assertIn("can't reach", out)

    def test_hands_over_to_running_bridge(self):
        m = MockDevice(port=self.port, quiet=True, hello=True).start()
        self.addCleanup(m.close)
        d = LiveDeck(self.h, "desk").start()
        self.addCleanup(d.stop)
        sf = B.StatusFile(self.h.dir / "status.json", d.bridge, lambda: "off",
                          decks=[("desk", d.bridge, lambda: "off", d.session)])
        sf.INTERVAL = 0.2
        sf.start()
        self.addCleanup(sf.stop)
        self.assertTrue(wait_for(lambda: m.layout_id == "alpha"))
        status = self.h.dir / "status.json"
        self.assertTrue(wait_for(lambda: status.exists() and json.loads(
            status.read_text(encoding="utf-8"))["devices"]["desk"]["link"]))
        rc, out = self.deploy("beta", "--timeout", "5")
        self.assertEqual(rc, 0, out)
        self.assertIn("handing over to the running bridge", out)
        self.assertEqual(m.layout_id, "beta")
        self.assertTrue(wait_for(lambda: d.session.active.layout_id == "beta"))

    def test_legacy_config_cannot_deploy(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = B.main(["deploy", "office", "-c", str(FIXTURES / "actions.test.toml")])
        self.assertEqual(rc, 2)
        self.assertIn("legacy", out.getvalue())


if __name__ == "__main__":
    unittest.main()
