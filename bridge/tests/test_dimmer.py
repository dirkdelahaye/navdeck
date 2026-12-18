"""Dimmer keys (docs/layouts.md "Dimmers"): layout validation, the bridge's parsing, HA state ->
fader, deck lines -> throttled light calls, the wire protocol, the editor demo and the PC
renderer's sync with the deck app. Fixtures and fakes only: no HA, no deck."""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_layouts import ICONS, quiet_logs  # noqa: E402

import bridge as B  # noqa: E402
import dimmer as DM  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402

try:
    import deckrender as R
except ImportError:  # pragma: no cover - Pillow missing
    R = None

JAVA_DIR = HERE.parent.parent / "apps" / "android" / "src" / "com" / "navdeck"
EXAMPLE = L.DEFAULT_LAYOUTS_DIR / "example.toml"  # the repo's example layout
LAMP = "light.office_floor_lamp"


def base(**buttons) -> dict:
    raw = {"layout": {"rows": 3, "cols": 5}, "buttons": {}}
    for bid, tbl in buttons.items():
        raw["buttons"][bid] = tbl
    return raw


def dimmer_tbl(**extra) -> dict:
    return {"row": 2, "col": 1, "label": "Lamp", "icon": "floor_lamp", "type": "dimmer",
            "target": {"entity_id": LAMP}, **extra}


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


# --------------------------------------------------------------------------------------------
# layout file
# --------------------------------------------------------------------------------------------

class LayoutTests(unittest.TestCase):
    def test_a_dimmer_parses_and_goes_to_the_deck_as_a_button(self):
        lay = L.parse_layout(base(lamp=dimmer_tbl(fill_color="#FFAA00", close_after=15)), "t",
                             icons=ICONS)
        self.assertEqual(lay.dimmers(), ["lamp"])
        it = next(i for i in L.spec(lay, "en")["items"] if i["id"] == "lamp")
        self.assertEqual(it["kind"], "button")  # an older deck just draws a toggle
        self.assertTrue(it["dimmer"])
        self.assertEqual(it["fill_color"], "#ffaa00")
        self.assertEqual(it["close_after"], 15)
        self.assertNotIn("target", it)  # look-only: no entity reaches the deck

    def test_close_after_is_always_sent(self):
        lay = L.parse_layout(base(lamp=dimmer_tbl()), "t")
        it = L.spec(lay, "en")["items"][0]
        self.assertEqual(it["close_after"], L.DEFAULT_CLOSE_AFTER)

    def test_a_plain_layout_keeps_its_rev(self):
        # nothing about dimmers leaks into layouts without one (their rev must not change)
        lay = L.parse_layout(base(b={"row": 0, "col": 0, "type": "service",
                                     "service": "light.toggle"}), "t")
        self.assertNotIn("dimmer", L.spec(lay, "en")["items"][0])

    def test_validation(self):
        bad = {
            "no target": {"target": None},
            "not a light": {"target": {"entity_id": "switch.x"}},
            "two lights": {"target": {"entity_id": [LAMP, "light.y"]}},
            "a service too": {"service": "light.toggle"},
            "close_after too short": {"close_after": 1},
            "close_after not an int": {"close_after": 5.5},
            "throttle too fast": {"throttle": 0.01},
        }
        for what, change in bad.items():
            tbl = dimmer_tbl(**change)
            tbl = {k: v for k, v in tbl.items() if v is not None}
            with self.subTest(what):
                with self.assertRaises(L.LayoutError):
                    L.parse_layout(base(lamp=tbl), "t")

    def test_dimmer_keys_only_on_a_dimmer(self):
        with self.assertRaisesRegex(L.LayoutError, "only go with"):
            L.parse_layout(base(b={"row": 0, "col": 0, "type": "service",
                                   "service": "light.toggle", "fill_color": "#ffffff"}), "t")

    def test_a_dimmer_needs_a_cell_and_room_for_its_fly_out(self):
        tbl = dimmer_tbl()
        del tbl["row"], tbl["col"]
        raw = base(lamp=tbl)
        raw["pickers"] = {"p": {"row": 0, "col": 0, "options": ["lamp"]}}
        with self.assertRaises(L.LayoutError):
            L.parse_layout(raw, "t")
        raw = {"layout": {"rows": 1, "cols": 5},
               "buttons": {"lamp": {**dimmer_tbl(), "row": 0}}}
        with self.assertRaisesRegex(L.LayoutError, "2 rows"):
            L.parse_layout(raw, "t")

    def test_caps(self):
        lay = L.parse_layout(base(lamp=dimmer_tbl()), "t")
        self.assertEqual(L.check_caps(lay, {"dimmers": True}), [])
        self.assertEqual(L.check_caps(lay, {"icons": ["floor_lamp"]}), [])  # unknown = ok
        self.assertTrue(L.check_caps(lay, {"dimmers": False}))

    def test_format_round_trip(self):
        lay = L.parse_layout(base(lamp=dimmer_tbl(fill_color="#ffaa00", close_after=12,
                                                  throttle=0.5)), "t")
        text = L.format_layout(lay)
        again = L.parse_layout(__import__("tomllib").loads(text), "t")
        self.assertEqual(again.raw, lay.raw)
        self.assertEqual(L.format_layout(again), text)

    def test_example_floor_lamp_is_a_dimmer(self):
        lay = L.load_layout(EXAMPLE, icons=ICONS)
        b = lay.group("buttons")["floor_lamp"]
        self.assertEqual((b["row"], b["col"], b["type"]), (2, 1, "dimmer"))
        self.assertEqual(b["target"], {"entity_id": LAMP})
        # the on/off-only ceiling light stays a toggle
        self.assertEqual(lay.group("buttons")["ceiling"]["service"], "light.toggle")
        self.assertEqual(L.format_layout(lay), EXAMPLE.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------------------------
# bridge config
# --------------------------------------------------------------------------------------------

class BridgeConfigTests(unittest.TestCase):
    def cfg(self, **extra) -> B.Config:
        lay = L.parse_layout(base(lamp=dimmer_tbl(**extra)), "t")
        return B.parse_config(L.ha_tables(lay, "en"))

    def test_mapping(self):
        bm = self.cfg(throttle=0.5).buttons["lamp"]
        self.assertEqual(bm.dimmer, DM.DimmerSpec(LAMP, 0.5))
        press = bm.actions["press"]  # an old deck / a light that can't dim: a toggle
        self.assertEqual((press.kind, press.domain, press.service), ("service", "light",
                                                                      "toggle"))
        self.assertEqual(dict(press.target), {"entity_id": LAMP})
        self.assertEqual(bm.feedback, B.Feedback(LAMP, state_in=("on",)))
        self.assertEqual(self.cfg().buttons["lamp"].dimmer.throttle, DM.DEFAULT_THROTTLE)

    def test_watched_and_view(self):
        cfg = self.cfg()
        self.assertIn(LAMP, B.watched_entities(cfg))
        view = B.compute_view(cfg, {LAMP: {"state": "on", "attributes": {"brightness": 38},
                                           "last_changed": 1700000000.5}})
        self.assertEqual(view[("state", "lamp")], True)
        self.assertEqual(view[("level", "lamp")], {"value": 15, "on": True, "dimmable": True,
                                                   "available": True})

    def test_level_line(self):
        # no "x min ago": the deck shows the level only (Stream Deck terse)
        v = {"value": 15, "on": True, "dimmable": True, "available": True}
        line = B.view_line(("level", "lamp"), v)
        self.assertEqual(json.loads(line), {"type": "level", "id": "lamp", "value": 15,
                                            "on": True, "dimmable": True})
        off = DM.level_message("lamp", DM.level_view(None))
        self.assertEqual(off["available"], False)

    def test_cant_dim_warning(self):
        cfg = self.cfg()
        st = {LAMP: {"state": "on", "attributes": {"supported_color_modes": ["onoff"]}}}
        self.assertFalse(B.compute_view(cfg, st)[("level", "lamp")]["dimmable"])
        (w,) = B.dimmer_warnings(cfg, st)
        self.assertIn("buttons.lamp", w)
        self.assertIn("toggle", w)
        st[LAMP]["attributes"]["supported_color_modes"] = ["color_temp", "xy"]
        self.assertEqual(B.dimmer_warnings(cfg, st), [])


class StateMappingTests(unittest.TestCase):
    def test_brightness_pct(self):
        for raw, pct in ((0, 0), (1, 0), (3, 1), (128, 50), (204, 80), (255, 100), (300, 100)):
            self.assertEqual(DM.brightness_pct(raw), pct, raw)
        self.assertIsNone(DM.brightness_pct(None))
        self.assertIsNone(DM.brightness_pct(True))
        # what the deck sends comes back as the same %, as HA rounds brightness_pct
        for pct in range(1, 101):
            self.assertEqual(DM.brightness_pct(round(pct * 255 / 100)), pct)

    def test_dimmable(self):
        self.assertTrue(DM.is_dimmable({"supported_color_modes": ["color_temp", "xy"]}))
        self.assertTrue(DM.is_dimmable({"supported_color_modes": ["brightness"]}))
        self.assertFalse(DM.is_dimmable({"supported_color_modes": ["onoff"]}))
        self.assertTrue(DM.is_dimmable({"brightness": 10}))
        self.assertIsNone(DM.is_dimmable({}))

    def test_level_view(self):
        on = DM.level_view({"state": "on", "attributes": {"brightness": 204}})
        self.assertEqual((on["value"], on["on"], on["available"]), (80, True, True))
        off = DM.level_view({"state": "off", "attributes": {}})
        self.assertEqual((off["value"], off["on"]), (0, False))
        no_b = DM.level_view({"state": "on", "attributes": {}})
        self.assertEqual(no_b["value"], 100)
        gone = DM.level_view({"state": "unavailable", "attributes": {}})
        self.assertFalse(gone["available"])

    def test_websocket_brightness_change(self):
        # subscribe_entities: a brightness change arrives as an attribute diff
        states = {LAMP: None}
        B.apply_entities_event(states, {"a": {LAMP: {"s": "on", "a": {"brightness": 51},
                                                     "lc": 100.0}}})
        B.apply_entities_event(states, {"c": {LAMP: {"+": {"a": {"brightness": 102},
                                                           "lu": 160.0}}}})
        v = DM.level_view(states[LAMP])
        self.assertEqual(v["value"], 40)


# --------------------------------------------------------------------------------------------
# deck lines -> HA calls
# --------------------------------------------------------------------------------------------

class ThrottleTests(unittest.TestCase):
    def test_coalesces_and_keeps_the_last(self):
        clock = FakeClock()
        th = DM.Throttle(0.3, clock)
        self.assertEqual(th.offer("a", 10), 10)  # first: at once
        clock.t += 0.1
        self.assertIsNone(th.offer("a", 20))
        clock.t += 0.1
        self.assertIsNone(th.offer("a", 30))  # replaces 20
        self.assertAlmostEqual(th.next_due(), 1000.3)
        self.assertEqual(th.take_due(), [])  # not yet
        clock.t = 1000.3
        self.assertEqual(th.take_due(), [("a", 30)])
        self.assertIsNone(th.next_due())

    def test_same_value_not_resent(self):
        clock = FakeClock()
        th = DM.Throttle(0.3, clock)
        th.offer("a", 50)
        clock.t += 0.1
        th.offer("a", 60)
        clock.t += 0.1
        th.offer("a", 50)  # back to what HA already has
        clock.t += 0.2
        self.assertEqual(th.take_due(), [])

    def test_keys_are_independent(self):
        clock = FakeClock()
        th = DM.Throttle(0.3, clock)
        self.assertEqual(th.offer("a", 1), 1)
        self.assertEqual(th.offer("b", 1), 1)

    def test_rate_over_a_long_drag(self):
        # a finger moving for 3 s with a deck line every 100 ms: at most one call per 0.3 s
        clock = FakeClock()
        th = DM.Throttle(0.3, clock)
        sent = []
        for i in range(31):
            clock.t = 1000 + i * 0.1
            sent += [v for v in [th.offer("a", i)] if v is not None]
            sent += [v for _, v in th.take_due()]
        self.assertLessEqual(len(sent), 11)
        clock.t += 0.3
        sent += [v for _, v in th.take_due()]
        self.assertEqual(sent[-1], 30)  # the last value always arrives


class ControlTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.clock = FakeClock()
        self.calls: list[tuple] = []
        self.timers: list[tuple[float, object]] = []
        self.specs = {"lamp": DM.DimmerSpec(LAMP, 0.3)}
        self.ctl = DM.DimmerControl(lambda: self.specs,
                                    lambda *a: self.calls.append(a), clock=self.clock,
                                    schedule=lambda d, fn: self.timers.append((d, fn)))

    def fire(self):
        timers, self.timers = self.timers, []
        for _, fn in timers:
            fn()

    def test_drag_then_release(self):
        h = self.ctl.handle
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "level": 40}), "sent")
        self.clock.t += 0.1
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "level": 35}), "held")
        self.clock.t += 0.1
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "level": 30, "final": True}),
                         "held")
        self.assertEqual(len(self.timers), 1)  # one timer, not one per line
        self.assertAlmostEqual(self.timers[0][0], 0.2)  # armed at the first held value
        self.clock.t += 0.1
        self.fire()
        self.assertEqual(self.calls, [
            ("lamp", "light", "turn_on", {"entity_id": LAMP, "brightness_pct": 40}),
            ("lamp", "light", "turn_on", {"entity_id": LAMP, "brightness_pct": 30}),
        ])

    def test_zero_turns_off_and_power(self):
        self.ctl.handle({"type": "dimmer", "id": "lamp", "level": 0, "final": True})
        self.clock.t += 1
        self.assertEqual(self.ctl.handle({"type": "dimmer", "id": "lamp", "on": True}), "sent")
        self.assertEqual(self.ctl.handle({"type": "dimmer", "id": "lamp", "on": False}),
                         "cooldown")
        self.assertEqual(self.calls, [
            ("lamp", "light", "turn_off", {"entity_id": LAMP}),
            ("lamp", "light", "turn_on", {"entity_id": LAMP}),
        ])

    def test_power_cancels_a_pending_level(self):
        self.ctl.handle({"type": "dimmer", "id": "lamp", "level": 40})
        self.clock.t += 0.1
        self.ctl.handle({"type": "dimmer", "id": "lamp", "level": 60, "final": True})
        self.ctl.handle({"type": "dimmer", "id": "lamp", "on": False})
        self.clock.t += 1
        self.fire()
        self.assertEqual([c[2] for c in self.calls], ["turn_on", "turn_off"])

    def test_bad_and_unknown(self):
        self.assertEqual(self.ctl.handle({"type": "dimmer", "id": "x", "level": 5}), "unknown")
        self.assertEqual(self.ctl.handle({"type": "dimmer", "id": "lamp"}), "bad")
        self.assertEqual(self.ctl.handle({"type": "dimmer", "level": 5}), "bad")
        self.assertEqual(self.ctl.handle({"type": "dimmer", "id": "lamp", "level": "x"}), "bad")
        self.assertEqual(self.calls, [])

    def test_level_clamped(self):
        self.ctl.handle({"type": "dimmer", "id": "lamp", "level": 140})
        self.assertEqual(self.calls[0][3]["brightness_pct"], 100)


class BridgeLineTests(unittest.TestCase):
    """A deck ``dimmer`` line through Bridge._handle_line into the dispatcher's queue."""

    def setUp(self):
        quiet_logs()
        lay = L.parse_layout(base(lamp=dimmer_tbl()), "t")
        self.cfg = B.parse_config(L.ha_tables(lay, "en"))
        self.disp = B.Dispatcher(B.Mapper(self.cfg), B.HAClient(self.cfg, None, dry_run=True))
        self.bridge = B.Bridge(self.cfg, self.disp, use_adb=False)

        class Sess:
            mapper = self.disp.mapper
        self.bridge.dimmers = B.make_dimmer_control(Sess(), self.disp)

    def test_line_becomes_a_queued_light_call(self):
        self.bridge._handle_line(b'{"type":"dimmer","id":"lamp","level":42,"final":true}')
        _, ev, action = self.disp.q.get_nowait()
        self.assertEqual((ev.button, ev.event), ("lamp", "dimmer"))
        self.assertEqual((action.domain, action.service), ("light", "turn_on"))
        self.assertEqual(dict(action.target), {"entity_id": LAMP})
        self.assertEqual(dict(action.data), {"brightness_pct": 42})
        req = B.build_request("http://ha", "t", action, ev)
        self.assertEqual(json.loads(req.data), {"brightness_pct": 42, "entity_id": LAMP})
        self.assertTrue(req.full_url.endswith("/api/services/light/turn_on"))

    def test_plain_press_still_toggles(self):
        # an older deck (or a light that can't dim) sends a normal press
        self.bridge._handle_line(b'{"button":"lamp","event":"press","ts":1}')
        _, ev, action = self.disp.q.get_nowait()
        self.assertEqual((action.domain, action.service), ("light", "toggle"))

    def test_not_a_dimmer_line(self):
        self.assertIsNone(B.parse_dimmer_line(b'{"type":"power","level":5}'))
        self.assertIsNone(B.parse_dimmer_line(b'{"type":"dimmer",'))
        self.assertEqual(B.parse_dimmer_line('{"type":"dimmer","id":"x","on":true}')["on"],
                         True)


# --------------------------------------------------------------------------------------------
# editor demo
# --------------------------------------------------------------------------------------------

class DemoTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.lay = L.load_layout(EXAMPLE, icons=ICONS)
        self.cfg = E.demo_config(self.lay, "nl")

    def test_looks_only_previews_and_follows(self):
        made = []
        demo = E.Demo(self.cfg, client_factory=lambda c: made.append(c),
                      reader_factory=lambda c: made.append(c))
        self.assertEqual(demo.view()[("level", "floor_lamp")]["value"], 50)  # sample light
        res = demo.dimmer("floor_lamp", level=20)
        self.assertEqual(res.outcome, "preview")
        self.assertEqual(res.call["path"], "/api/services/light/turn_on")
        self.assertEqual(res.call["body"], {"brightness_pct": 20, "entity_id": LAMP})
        self.assertEqual(demo.view()[("level", "floor_lamp")]["value"], 20)
        self.assertEqual(demo.dimmer("floor_lamp", on=False).call["path"],
                         "/api/services/light/turn_off")
        self.assertEqual(made, [])  # nothing toward HA in looks-only mode
        self.assertEqual(demo.dimmer("ceiling", level=5).outcome, "none")

    def test_live_calls_ha(self):
        class Client:
            def __init__(self):
                self.calls = []

            def call(self, action, ev):
                self.calls.append((action.service, dict(action.data)))
                return 200
        client = Client()
        demo = E.Demo(self.cfg, client_factory=lambda c: client, reader_factory=lambda c: None)
        demo.set_live(True)
        self.assertEqual(demo.dimmer("floor_lamp", level=33).outcome, "sent")
        self.assertEqual(client.calls, [("turn_on", {"brightness_pct": 33})])

    def test_editor_fields(self):
        keys = [k for k, _ in E.FIELDS["buttons"]]
        for k in ("fill_color", "close_after", "throttle"):
            self.assertIn(k, keys)
        self.assertIn("dimmer", dict(E.FIELDS["buttons"])["type"])
        tbl = E.apply_form("buttons", {}, {"type": "dimmer", "close_after": "15",
                                           "target": '{ entity_id = "light.x" }'})
        self.assertEqual(tbl, {"type": "dimmer", "close_after": 15,
                               "target": {"entity_id": "light.x"}})

    def test_checks_flag_lights_that_cant_dim(self):
        doc = E.EditorDoc.load(EXAMPLE)
        issues = E.checks(doc, self.lay, None, dimmer_warnings=[
            "buttons.floor_lamp: light.x can't dim"])
        self.assertTrue(any(i.item == "floor_lamp" and i.level == "warning" for i in issues))
        issues = E.checks(doc, self.lay, None, unknown_entities={LAMP})
        self.assertTrue(any(i.item == "floor_lamp" for i in issues))


@unittest.skipIf(R is None, "Pillow not installed")
class FlyoutTests(unittest.TestCase):
    """The dimmer on the shared fly-out fader (deckrender.Fader / Fader.java)."""

    def setUp(self):
        self.lay = L.load_layout(EXAMPLE, icons=ICONS)
        self.spec = L.spec(self.lay, "nl")
        self.geo = R.geometry(self.spec, None)
        self.key = R.build_deck(self.spec).by_id["floor_lamp"]

    def test_the_fader_sits_over_the_keys_column(self):
        f = self.geo.dimmer_fader(self.key)
        # the numbers DimmerTest.java uses: col 1 on the GO 5000, full grid height
        self.assertEqual((f.left, f.top, f.right, f.bottom), (98, 8, 170, 260))
        self.assertEqual((f.kind, f.icon, f.accent), ("dimmer", "floor_lamp", R.DIMMER_FILL))
        self.assertTrue(R.dimmer_on_power(f, 134, 245))
        self.assertTrue(R.dimmer_on_power(f, 134, 231))
        self.assertFalse(R.dimmer_on_power(f, 134, 200))
        self.assertFalse(R.dimmer_on_power(f, 40, 245))

    def test_demo_flyout_gesture(self):
        clock = FakeClock()
        f = E.DemoFlyout("floor_lamp", self.geo.dimmer_fader(self.key), throttle=0.3,
                         clock=clock)
        _l, top, _r, bottom = f.fader.track()

        def y(pct):
            return bottom - (bottom - top) * pct / 100

        self.assertEqual(f.down(134, y(0)), [("send", 0, None)])
        clock.t += 0.1
        self.assertEqual(f.move(134, y(50)), [])  # throttled
        self.assertEqual(f.local, 50)
        self.assertEqual(f.up(134, y(70), True), [])  # held: due later
        self.assertFalse(f.dragging)
        clock.t += 0.3
        self.assertEqual(f.flush(), [("send", 70, None)])
        self.assertEqual(f.down(134, 245), [])  # the lamp icon
        self.assertEqual(f.up(134, 245, True), [("send", None, False)])
        f.down(134, 245)
        self.assertEqual(f.up(134, 100, False), [])  # slid off the icon: nothing
        self.assertEqual(f.down(20, 20), [("close", "tap outside")])

    def test_sync_from_the_light(self):
        f = self.geo.dimmer_fader(self.key)
        view = {("level", "floor_lamp"): {"value": 30, "on": True, "dimmable": True,
                                         "available": True}}
        R.sync_dimmer_fader(f, self.key, view, "nl")
        self.assertEqual((f.percent, f.text, f.icon_lit), (30, None, True))
        view[("level", "floor_lamp")] = {"value": 0, "on": False, "dimmable": True,
                                        "available": True}
        R.sync_dimmer_fader(f, self.key, view, "nl")
        self.assertEqual((f.percent, f.text, f.icon_lit), (0, "Uit", False))
        R.sync_dimmer_fader(f, self.key, view, "en", local=45)  # the finger's value wins
        self.assertEqual((f.percent, f.text, f.icon_lit), (45, None, True))
        R.sync_dimmer_fader(f, self.key, {}, "en")
        self.assertEqual(f.text, "--")

    def test_constants_match_the_deck_app(self):
        java = (JAVA_DIR / "Dimmer.java").read_text(encoding="utf-8")
        self.assertIn(f'KIND = "{R.DIMMER_KIND}"', java)
        self.assertIn(f"FILL = 0x{R.DIMMER_FILL:08X}", java)
        self.assertIn(f"CLOSE_AFTER_S = {R.CLOSE_AFTER_S}", java)
        self.assertIn("y > f.trackBottom() && y <= f.bottom + m;", java)
        self.assertIn("float m = f.hitMargin();", java)
        main = (JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
        for snippet in ('canvas.drawText(t.dim.shown(now) + "%", x + 7, y + 15, pctPaint)',
                        "pctPaint.setTextSize(10)",
                        "f.at(keyX(t.col) * s, lightTop(), (keyX(t.col) + KEY) * s, gridBottom())",
                        'f.text = !d.known || !d.available ? "--" : on ? null : tr("dimmer_off")',
                        "int iconTint = f.dragging || f.iconLit ? f.accent : ICON_COLOR;"):
            self.assertIn(snippet, main)
        strings = (JAVA_DIR / "Strings.java").read_text(encoding="utf-8")
        self.assertIn('{ "dimmer_off", "Off" }', strings)
        self.assertIn('{ "dimmer_off", "Uit" }', strings)
        self.assertNotIn("age_min", strings)  # no "x min ago" on the deck

    def test_render(self):
        cfg = E.demo_config(self.lay, "nl")
        view = B.compute_view(cfg, E.sample_states(cfg))
        closed = R.render(self.spec, R.DeckState(view=view, lang="nl"), None, zoom=1,
                          supersample=1)
        f = self.geo.dimmer_fader(self.key)
        R.sync_dimmer_fader(f, self.key, view, "nl")
        opened = R.render(self.spec, R.DeckState(view=view, lang="nl", fader=f), None,
                          zoom=1, supersample=1)
        self.assertEqual(closed.size, (480, 272))
        self.assertNotEqual(closed.tobytes(), opened.tobytes())
        r, g, b = opened.getpixel((134, 225))  # the pill's fill: warm yellow
        self.assertTrue(r > 180 and g > 120 and b < 80, (r, g, b))
        # the rest of the deck is behind the scrim
        self.assertLess(sum(opened.getpixel((40, 40))), sum(closed.getpixel((40, 40))))
        # a light that can't dim: no fly-out, no % on the key
        view[("level", "floor_lamp")] = {**view[("level", "floor_lamp")], "dimmable": False}
        self.assertFalse(R.opens_flyout(self.key, view))
        self.assertIsNone(R.dimmer_shown(self.key, view))


if __name__ == "__main__":
    unittest.main()
