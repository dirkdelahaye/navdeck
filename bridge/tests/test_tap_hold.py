"""Tap and hold actions with an optional confirm (docs/layouts.md "Tap and hold").

Run from the bridge/ folder:  python -m unittest discover -s tests -v

Fixture layouts only; no deck, no Home Assistant.
"""

from __future__ import annotations

import sys
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402

ICONS = L.known_icons()
FIXTURE = HERE / "fixtures" / "layouts" / "alpha.toml"

BASE = """
[layout]
rows = 2
cols = 3

[buttons.lamp]
row = 0
col = 0
label = "Lamp"
type = "service"
service = "light.toggle"
target = { entity_id = "light.a" }

[buttons.dim]
row = 0
col = 1
label = "Dim"
type = "dimmer"
target = { entity_id = "light.b" }

[buttons.off]
row = 0
col = 2
label = "Off"
type = "service"
service = "light.turn_off"
target = { entity_id = "light.a" }
"""


def quiet_logs():
    B.setup_logging("CRITICAL")


def raw(extra: dict[str, dict] | None = None) -> dict:
    r = tomllib.loads(BASE)
    for bid, kv in (extra or {}).items():
        r["buttons"][bid].update(kv)
    return r


def parse(extra: dict[str, dict] | None = None) -> L.Layout:
    return L.parse_layout(raw(extra), "t", icons=ICONS)


def items(lay: L.Layout) -> dict[str, dict]:
    return {i["id"]: i for i in L.spec(lay, "en")["items"]}


HOLD_ON = {"type": "service", "service": "light.turn_on", "target": {"entity_id": "light.a"},
           "data": {"brightness_pct": 100}}


class LayoutTests(unittest.TestCase):
    def test_plain_layout_unchanged(self):
        lay = parse()
        self.assertEqual(lay.uses_hold(), [])
        for it in items(lay).values():
            for k in ("hold", "hold_confirm", "confirm", "flyout"):
                self.assertNotIn(k, it)

    def test_existing_fixture_rev_unchanged_by_the_feature(self):
        lay = L.load_layout(FIXTURE, icons=ICONS)
        self.assertEqual(lay.uses_hold(), [])
        self.assertEqual(L.format_layout(lay), FIXTURE.read_text(encoding="utf-8"))

    def test_hold_and_confirm_in_spec(self):
        lay = parse({"lamp": {"hold": {**HOLD_ON, "confirm": True}},
                     "off": {"confirm": True},
                     "dim": {"flyout": "hold", "confirm": True}})
        self.assertEqual(lay.warnings, [])
        it = items(lay)
        self.assertEqual((it["lamp"].get("hold"), it["lamp"].get("hold_confirm"),
                          it["lamp"].get("confirm")), (True, True, None))
        self.assertEqual((it["off"].get("hold"), it["off"].get("confirm")), (None, True))
        self.assertEqual((it["dim"]["flyout"], it["dim"]["confirm"], it["dim"]["dimmer"]),
                         ("hold", True, True))
        self.assertEqual(sorted(lay.uses_hold()), ["dim", "lamp", "off"])
        # still look-only: the hold action's service never reaches the deck
        self.assertNotIn("turn_on", L.canonical_json(L.spec(lay, "en")))

    def test_errors(self):
        bad = [
            ({"lamp": {"confirm": "yes"}}, "confirm must be true or false"),
            ({"lamp": {"hold": "light.turn_on"}}, "hold must be a table"),
            ({"lamp": {"hold": {"type": "dimmer"}}}, "hold.type must be one of"),
            ({"lamp": {"hold": {**HOLD_ON, "confirm": 1}}}, "hold.confirm must be true"),
            ({"lamp": {"flyout": "hold"}}, 'only go with type = "dimmer"'),
            ({"dim": {"flyout": "double"}}, 'flyout must be "tap" or "hold"'),
            ({"dim": {"confirm": True}}, "opens its fader"),
            ({"dim": {"flyout": "hold", "hold": HOLD_ON}}, "hold opens its fader"),
        ]
        for extra, msg in bad:
            with self.subTest(extra=extra):
                with self.assertRaises(L.LayoutError) as cm:
                    parse(extra)
                self.assertIn(msg, str(cm.exception))

    def test_thermostat_tap_is_local(self):
        r = raw()
        r["layout"]["cols"] = 4
        r["buttons"]["th"] = {"row": 1, "col": 0, "type": "thermostat",
                              "target": {"entity_id": "climate.x"}}
        lay = L.parse_layout(r, "t", icons=ICONS)
        r["buttons"]["th"]["hold"] = HOLD_ON  # a hold action next to its fly-out: fine
        self.assertTrue(items(L.parse_layout(r, "t", icons=ICONS))["th"]["hold"])
        r["buttons"]["th"]["confirm"] = True
        with self.assertRaises(L.LayoutError) as cm:
            L.parse_layout(r, "t", icons=ICONS)
        self.assertIn("thermostat's tap opens its fly-out", str(cm.exception))
        self.assertEqual(lay.uses_hold(), [])

    def test_unknown_hold_key_is_a_warning(self):
        lay = parse({"lamp": {"hold": {**HOLD_ON, "colour": "red"}}})
        self.assertTrue(any("hold.colour" in w for w in lay.warnings))

    def test_dimmer_tap_fader_may_still_hold(self):
        lay = parse({"dim": {"hold": HOLD_ON}})
        self.assertTrue(items(lay)["dim"]["hold"])

    def test_canonical_format(self):
        lay = parse({"lamp": {"hold": {"confirm": True, "target": {"entity_id": "light.a"},
                                       "service": "light.turn_on", "type": "service"},
                              "confirm": False}})
        text = L.format_layout(lay)
        self.assertIn('hold = { type = "service", service = "light.turn_on", '
                      'target = { entity_id = "light.a" }, confirm = true }', text)
        again = L.parse_layout(tomllib.loads(text), "t", icons=ICONS)
        self.assertEqual(L.format_layout(again), text)
        self.assertEqual(again.raw["buttons"]["lamp"]["hold"]["service"], "light.turn_on")

    def test_check_caps(self):
        lay = parse({"off": {"confirm": True}})
        old = {"pickers": True, "styles": ["key"]}
        self.assertTrue(any("hold or confirm" in p for p in L.check_caps(lay, old)))
        self.assertEqual(L.check_caps(lay, {**old, "hold": True}), [])
        self.assertEqual(L.check_caps(parse(), old), [])
        self.assertEqual(L.check_caps(lay, {"sounds": []}), [])  # unknown: let the deck say


class BridgeTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()

    def mapping(self, extra: dict[str, dict]) -> dict[str, B.ButtonMapping]:
        t = L.ha_tables(parse(extra), "en")["buttons"]
        return {bid: B._parse_button(bid, tbl, 0.0) for bid, tbl in t.items()}

    def test_parse_event(self):
        self.assertEqual(B.parse_event('{"button":"a","event":"hold","ts":5}'),
                         B.Event("a", "hold", 5, False))
        self.assertTrue(B.parse_event('{"button":"a","event":"press","confirmed":true}')
                        .confirmed)
        self.assertFalse(B.parse_event('{"button":"a","event":"press","confirmed":1}')
                         .confirmed)
        with self.assertRaises(B.ParseError):
            B.parse_event('{"button":"a","event":"double"}')

    def test_hold_action_and_confirm_set(self):
        bms = self.mapping({"lamp": {"hold": {**HOLD_ON, "confirm": True}},
                            "off": {"confirm": True}, "dim": {"flyout": "hold",
                                                              "confirm": True}})
        self.assertEqual(bms["lamp"].actions["hold"].service, "turn_on")
        self.assertEqual(bms["lamp"].actions["hold"].data, {"brightness_pct": 100})
        self.assertEqual(bms["lamp"].actions["press"].service, "toggle")
        self.assertEqual(bms["lamp"].confirm, frozenset({"hold"}))
        self.assertEqual(bms["off"].confirm, frozenset({"press"}))
        self.assertEqual(bms["dim"].confirm, frozenset({"press"}))
        self.assertEqual(bms["dim"].actions["press"].service, "toggle")  # flyout on hold
        self.assertNotIn("hold", bms["dim"].actions)

    def test_mapper_refuses_unconfirmed(self):
        cfg = B.Config(buttons=self.mapping({"lamp": {"hold": {**HOLD_ON, "confirm": True}},
                                             "off": {"confirm": True}}))
        m = B.Mapper(cfg)
        self.assertIsNone(m.lookup(B.Event("lamp", "hold")))
        self.assertEqual(m.lookup(B.Event("lamp", "hold", confirmed=True)).service, "turn_on")
        self.assertEqual(m.lookup(B.Event("lamp", "press")).service, "toggle")  # tap: no ask
        self.assertIsNone(m.lookup(B.Event("off", "press")))
        self.assertEqual(m.lookup(B.Event("off", "press", confirmed=True)).service, "turn_off")
        self.assertIsNone(m.lookup(B.Event("off", "release", confirmed=True)))

    def test_hold_cooldown_apart_from_tap(self):
        tbl = {"type": "service", "service": "light.toggle", "cooldown": 1.0,
               "hold": {"type": "service", "service": "light.turn_on"}}
        now = [10.0]
        m = B.Mapper(B.Config(buttons={"k": B._parse_button("k", tbl, 0.0)}),
                     clock=lambda: now[0])
        self.assertIsNotNone(m.lookup(B.Event("k", "press")))
        self.assertIsNotNone(m.lookup(B.Event("k", "hold")))
        self.assertIsNone(m.lookup(B.Event("k", "hold")))

    def test_legacy_hold_table(self):
        tbl = {"type": "service", "service": "light.toggle",
               "hold": {"type": "backlight", "level": 0}}
        bm = B._parse_button("k", tbl, 0.0)
        self.assertEqual(bm.actions["hold"].kind, "backlight")
        with self.assertRaises(B.ConfigError):
            B._parse_button("k", {**tbl, "hold": {"type": "dimmer",
                                                  "target": {"entity_id": "light.x"}}}, 0.0)
        with self.assertRaises(B.ConfigError):
            B._parse_button("k", {**tbl, "confirm": "yes"}, 0.0)

    def test_dispatcher_runs_hold_action(self):
        calls = []

        class Client:
            def call(self, action, ev):
                calls.append((ev.event, action.service))
                return 200

        cfg = B.Config(buttons=self.mapping({"lamp": {"hold": HOLD_ON}}))
        d = B.Dispatcher(B.Mapper(cfg), Client())
        d.start()
        try:
            d.submit(B.Event("lamp", "hold"))
            d.submit(B.Event("lamp", "press"))
        finally:
            d.stop()
        self.assertEqual(calls, [("hold", "turn_on"), ("press", "toggle")])


class EditorTests(unittest.TestCase):
    def test_fields_round_trip(self):
        tbl = raw({"lamp": {"hold": {**HOLD_ON, "confirm": True}, "confirm": True}}
                  )["buttons"]["lamp"]
        vals = E.form_values("buttons", tbl)
        self.assertEqual(vals["confirm"], "true")
        self.assertIn('confirm = true', vals["hold"])
        self.assertEqual(E.apply_form("buttons", tbl, vals), tbl)
        out = E.apply_form("buttons", tbl, {**vals, "confirm": "", "hold": ""})
        self.assertNotIn("confirm", out)
        self.assertNotIn("hold", out)

    def test_demo_hold_and_confirm(self):
        lay = parse({"lamp": {"hold": {**HOLD_ON, "confirm": True}}, "off": {"confirm": True}})
        demo = E.Demo(E.demo_config(lay, "en"))
        r = demo.press("lamp", "hold")
        self.assertEqual(r.outcome, "unconfirmed")
        r = demo.press("lamp", "hold", confirmed=True)
        self.assertEqual((r.outcome, r.call["path"]), ("preview", "/api/services/light/turn_on"))
        self.assertEqual(demo.press("off", "press").outcome, "unconfirmed")
        self.assertEqual(demo.press("off", "press", confirmed=True).outcome, "preview")
        self.assertEqual(demo.press("dim", "hold").outcome, "none")


JAVA_DIR = HERE.parent.parent / "apps" / "android" / "src" / "com" / "navdeck"


class RenderSyncTests(unittest.TestCase):
    """deckrender.py draws the hold bar and the confirm overlay as MainActivity does."""

    def test_constants_match_the_deck_app(self):
        import re

        import deckrender as R
        java = ((JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
                + (JAVA_DIR / "Gesture.java").read_text(encoding="utf-8"))
        for name in ("CONFIRM_OK_COLOR", "CONFIRM_OK_ICON", "HOLD_TRACK", "HOLD_MS"):
            m = re.search(rf"\b{name}\s*=\s*(0x[0-9A-Fa-f]+|[0-9]+)", java)
            self.assertIsNotNone(m, name)
            v = m.group(1)
            self.assertEqual(int(v, 16) if v.startswith("0x") else int(v), getattr(R, name),
                             name)
        # the bar's and the glyphs' geometry, as written in MainActivity
        for snippet in ("x + 10, right = x + KEY - 10, top = y + KEY - 5, bottom = y + KEY - 2.5f",
                        "path.moveTo(cx - 13, cy + 1)", "path.lineTo(cx - 4, cy + 10)",
                        "path.lineTo(cx + 14, cy - 9)", "float h = 11;"):
            self.assertIn(snippet, java)

    def test_confirm_cells_match_gesture_test(self):
        import deckrender as R
        # the same cases as apps/android/test/GestureTest.java cells()
        self.assertEqual(R.confirm_cells(3, 5, 2, 3), (1, 1, 2, 3))
        self.assertEqual(R.confirm_cells(3, 5, 1, 3), (1, 1, 3, 2))
        self.assertEqual(R.confirm_cells(2, 2, 0, 0), (1, -1, 0, 1))
        self.assertEqual(R.confirm_cells(1, 1, 0, 0), (0, -1, -1, 0))
        self.assertEqual(R.confirm_cells(4, 6, 0, 0), (2, 1, 2, 3))

    def test_render_overlay_and_bar(self):
        try:
            import deckrender as R
        except ImportError:  # no Pillow
            self.skipTest("Pillow not installed")
        lay = parse({"off": {"confirm": True}, "lamp": {"hold": HOLD_ON}})
        sp = L.spec(lay, "en")
        plain = R.render(sp, R.DeckState(), zoom=1, supersample=1)
        over = R.render(sp, R.DeckState(confirm=("off", False)), zoom=1, supersample=1)
        row, _, _, ok = R.confirm_cells(2, 3, 0, 2)
        x, y = int(R.key_x(ok) + R.KEY / 2 + 14), int(R.key_y(row) + R.KEY / 2 - 9)
        # the tick's end, scaled to the 2x3 grid: it is green, and wasn't there before
        geo = R.geometry(sp, None)
        px = (round(x * geo.scale), round(y * geo.scale))
        self.assertNotEqual(plain.getpixel(px), over.getpixel(px))
        g = over.getpixel(px)
        self.assertGreater(g[1], g[0])
        bar = R.render(sp, R.DeckState(pressed="lamp", hold_progress=1.0), zoom=1, supersample=1)
        pressed = R.render(sp, R.DeckState(pressed="lamp"), zoom=1, supersample=1)
        self.assertNotEqual(bar.tobytes(), pressed.tobytes())


if __name__ == "__main__":
    unittest.main()
