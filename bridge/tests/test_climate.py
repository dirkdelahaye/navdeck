"""Thermostat keys (docs/layouts.md "Thermostats"): layout validation, the bridge's parsing,
HA state -> what the deck draws, deck lines -> debounced climate calls, the wire protocol,
the editor demo and the PC renderer's sync with the deck app. Fixtures and fakes only: no HA,
no deck."""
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
import climate as CL  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402

try:
    import deckrender as R
except ImportError:  # pragma: no cover - Pillow missing
    R = None

JAVA_DIR = HERE.parent.parent / "apps" / "android" / "src" / "com" / "navdeck"
EXAMPLE = L.DEFAULT_LAYOUTS_DIR / "example.toml"  # the repo's example layout
AC = "climate.fixture_ac"

# climate.office (the local Daikin) as HA reports it
DAIKIN = {"state": "heat", "attributes": {
    "hvac_modes": ["fan_only", "dry", "cool", "heat", "heat_cool", "off"], "min_temp": 7,
    "max_temp": 35, "target_temp_step": 1, "fan_modes": ["Auto", "Silence", "1", "2", "3", "4",
                                                        "5"],
    "preset_modes": ["none", "away", "eco", "boost"], "current_temperature": 20,
    "temperature_unit": "°C", "temperature": 16, "fan_mode": "Auto", "hvac_action": "heating",
    "preset_mode": "none"}}


def base(rows: int = 3, cols: int = 5, **buttons) -> dict:
    return {"layout": {"rows": rows, "cols": cols}, "buttons": dict(buttons)}


def thermo_tbl(**extra) -> dict:
    return {"row": 1, "col": 0, "label": "AC", "icon": "device_thermostat", "type": "thermostat",
            "target": {"entity_id": AC}, **extra}


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


# --------------------------------------------------------------------------------------------
# layout file
# --------------------------------------------------------------------------------------------

class LayoutTests(unittest.TestCase):
    def test_parses_and_goes_to_the_deck_as_a_button(self):
        lay = L.parse_layout(base(ac=thermo_tbl(hvac_modes=["off", "heat"])), "t")
        it = L.spec(lay, "en")["items"][0]
        self.assertEqual((it["kind"], it["thermostat"], it["close_after"]),
                         ("button", True, L.THERMO_CLOSE_AFTER))
        self.assertNotIn("hvac_modes", it)  # HA data stays on the bridge
        self.assertNotIn("target", it)
        self.assertEqual(lay.thermostats(), ["ac"])

    def test_validation(self):
        bad = [
            thermo_tbl(target={"entity_id": "light.x"}),
            thermo_tbl(target={"entity_id": "climate.a,climate.b"}),
            thermo_tbl(service="climate.turn_on"),
            thermo_tbl(fill_color="#ffffff"),
            thermo_tbl(hvac_modes="heat"),
            thermo_tbl(debounce=9),
            thermo_tbl(close_after=1),
        ]
        for tbl in bad:
            with self.subTest(tbl=tbl), self.assertRaises(L.LayoutError):
                L.parse_layout(base(ac=tbl), "t")
        no_cell = thermo_tbl()
        del no_cell["row"], no_cell["col"]
        with self.assertRaises(L.LayoutError):
            L.parse_layout(base(ac=no_cell), "t")
        with self.assertRaisesRegex(L.LayoutError, "4 columns"):
            L.parse_layout(base(3, 3, ac=thermo_tbl()), "t")
        with self.assertRaisesRegex(L.LayoutError, "only go with"):
            L.parse_layout(base(x={"row": 0, "col": 0, "type": "service",
                                   "service": "light.toggle", "hvac_modes": ["heat"]}), "t")

    def test_caps(self):
        lay = L.parse_layout(base(ac=thermo_tbl()), "t")
        self.assertEqual(L.check_caps(lay, {"thermostats": True}), [])
        self.assertEqual(L.check_caps(lay, {"dimmers": True}), [])  # unknown = ok
        self.assertTrue(L.check_caps(lay, {"thermostats": False}))

    def test_format_round_trip(self):
        lay = L.parse_layout(base(ac=thermo_tbl(hvac_modes=["off", "heat"], preset_modes=[],
                                                debounce=0.5)), "t")
        text = L.format_layout(lay)
        again = L.parse_layout(L.tomllib.loads(text), "t")
        self.assertEqual(again.raw, lay.raw)
        self.assertEqual(L.format_layout(again), text)

    def test_example_has_a_thermostat(self):
        lay = L.load_layout(EXAMPLE, icons=ICONS)
        self.assertEqual(lay.thermostats(), ["ac"])
        t = lay.group("buttons")["ac"]
        self.assertEqual(t["target"], {"entity_id": "climate.office"})  # never the cloud one
        self.assertEqual(list(lay.group("pickers")), ["scenes"])


# --------------------------------------------------------------------------------------------
# bridge config + view
# --------------------------------------------------------------------------------------------

class BridgeConfigTests(unittest.TestCase):
    def cfg(self, **extra):
        lay = L.parse_layout(base(ac=thermo_tbl(**extra)), "t")
        cfg = B.parse_config(L.ha_tables(lay, "en"))
        cfg.language = "en"  # the deck's language: the labels come in it
        return cfg

    def test_mapping(self):
        bm = self.cfg(hvac_modes=["off", "heat"], debounce=0.5).buttons["ac"]
        self.assertEqual(bm.climate, CL.ClimateSpec(AC, ("off", "heat"), None, None, 0.5))
        self.assertEqual(bm.feedback.entity, AC)  # lit while it runs
        self.assertTrue(B.eval_feedback(bm.feedback, {"state": "cool", "attributes": {}}))
        self.assertFalse(B.eval_feedback(bm.feedback, {"state": "off", "attributes": {}}))
        # an old deck's plain press only wakes its screen: no HA call
        self.assertEqual(bm.actions["press"].kind, "backlight")
        self.assertIsNone(bm.actions["press"].level)

    def test_watched_and_view_and_line(self):
        cfg = self.cfg()
        self.assertIn(AC, B.watched_entities(cfg))
        view = B.compute_view(cfg, {AC: DAIKIN})
        v = view[("climate", "ac")]
        self.assertEqual((v["current"], v["target"], v["step"], v["min"], v["max"]),
                         (20, 16, 1, 7, 35))
        self.assertEqual(B.view_json(view)["climates"]["ac"], v)
        line = B.view_line(("climate", "ac"), v)
        msg = json.loads(line)
        self.assertEqual((msg["type"], msg["id"], msg["action_label"]),
                         ("climate", "ac", "Heating"))
        self.assertIn('"unit":"°C"', line)  # raw UTF-8, like the tiles
        self.assertNotIn("climates", B.view_json({}))  # only with thermostats


class ViewTests(unittest.TestCase):
    def test_daikin(self):
        v = CL.climate_view(DAIKIN, CL.ClimateSpec(AC, ("off", "heat", "cool", "heat_cool")),
                            "en")
        self.assertEqual(v["modes"], [["off", "Off"], ["heat", "Heat"], ["cool", "Cool"],
                                      ["heat_cool", "Auto"]])
        self.assertEqual(v["presets"][1], ["away", "Away"])
        self.assertEqual(v["fans"][:2], [["Auto", "Auto"], ["Silence", "Silent"]])
        self.assertEqual((v["mode"], v["action"], v["preset"], v["fan"]),
                         ("heat", "heating", "none", "Auto"))

    def test_dutch_and_unknown_names(self):
        st = {"state": "heat", "attributes": {"hvac_modes": ["heat", "magic_mode"],
                                              "preset_modes": ["eco", "party_time"]}}
        v = CL.climate_view(st, CL.ClimateSpec(AC), "nl")
        self.assertEqual(v["modes"], [["heat", "Warm"], ["magic_mode", "Magic Mode"]])
        self.assertEqual(v["presets"], [["eco", "Eco"], ["party_time", "Party Time"]])
        self.assertEqual(v["action"], "idle")  # no hvac_action: idle while on
        self.assertEqual(v["action_label"], "Warm")  # idle shows the mode, not "Rust"
        self.assertEqual(v["step"], 0.5)  # HA's default for °C

    def test_hidden_lists_and_off(self):
        st = {**DAIKIN, "state": "off", "attributes": {**DAIKIN["attributes"],
                                                       "hvac_action": None}}
        v = CL.climate_view(st, CL.ClimateSpec(AC, preset_modes=(), fan_modes=()), "en")
        self.assertNotIn("presets", v)
        self.assertNotIn("fans", v)
        self.assertEqual((v["action"], v["action_label"]), ("off", "Off"))

    def test_unavailable_and_dual_setpoint(self):
        self.assertEqual(CL.climate_view(None, CL.ClimateSpec(AC)), {"available": False})
        self.assertEqual(CL.climate_view({"state": "unavailable"}, CL.ClimateSpec(AC)),
                         {"available": False})
        st = {"state": "heat_cool", "attributes": {"target_temp_low": 19,
                                                   "target_temp_high": 24.5}}
        v = CL.climate_view(st, CL.ClimateSpec(AC))
        self.assertIsNone(v["target"])
        self.assertEqual((v["low"], v["high"]), (19, 24.5))


# --------------------------------------------------------------------------------------------
# deck -> HA
# --------------------------------------------------------------------------------------------

class ControlTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.clock = FakeClock()
        self.calls: list[tuple] = []
        self.timers: list[tuple[float, object]] = []
        self.specs = {"ac": CL.ClimateSpec(AC, debounce=1.0)}
        self.ctl = CL.ClimateControl(lambda: self.specs, lambda *a: self.calls.append(a),
                                     clock=self.clock,
                                     schedule=lambda d, fn: self.timers.append((d, fn)))

    def fire(self):
        timers, self.timers = self.timers, []
        for _, fn in timers:
            fn()

    def test_rapid_presses_become_one_call(self):
        h = self.ctl.handle
        for i, t in enumerate((17, 18, 19)):
            self.assertEqual(h({"type": "climate", "id": "ac", "target": t}), "held")
            self.clock.t += 0.3
        self.assertEqual(len(self.timers), 1)  # armed once, at the first press's due time
        self.assertEqual(self.calls, [])
        self.fire()  # too early (1 s after the first press): re-armed for the last one
        self.assertEqual(self.calls, [])
        self.assertAlmostEqual(self.timers[0][0], 0.7)  # 1 s after the last press
        self.clock.t += 0.7
        self.fire()
        self.assertEqual(self.calls, [("ac", "climate", "set_temperature",
                                       {"entity_id": AC, "temperature": 19})])
        self.assertEqual(self.timers, [])

    def test_a_long_burst_still_sends(self):
        for i in range(20):
            self.ctl.handle({"type": "climate", "id": "ac", "target": 16 + i * 0.5})
            self.clock.t += 0.3
            while self.timers and self.clock.t >= 1000 + 0:
                due = self.ctl.debounce.next_due()
                if due is None or due > self.clock.t:
                    break
                self.fire()
        self.assertTrue(self.calls)  # MAX_WAIT: something went during the burst
        self.assertEqual(self.calls[0][3]["temperature"], 16 + 13 * 0.5)

    def test_choices_go_at_once(self):
        h = self.ctl.handle
        self.assertEqual(h({"type": "climate", "id": "ac", "hvac_mode": "cool"}), "sent")
        self.assertEqual(h({"type": "climate", "id": "ac", "hvac_mode": "cool"}), "cooldown")
        self.assertEqual(h({"type": "climate", "id": "ac", "hvac_mode": "heat"}), "sent")
        self.assertEqual(h({"type": "climate", "id": "ac", "preset_mode": "eco"}), "sent")
        self.assertEqual(h({"type": "climate", "id": "ac", "fan_mode": "2"}), "sent")
        self.assertEqual([c[2] for c in self.calls], ["set_hvac_mode", "set_hvac_mode",
                                                      "set_preset_mode", "set_fan_mode"])
        self.assertEqual(self.calls[2][3], {"entity_id": AC, "preset_mode": "eco"})

    def test_bad_and_unknown(self):
        h = self.ctl.handle
        self.assertEqual(h({"type": "climate", "target": 20}), "bad")
        self.assertEqual(h({"type": "climate", "id": "ac", "target": "hot"}), "bad")
        self.assertEqual(h({"type": "climate", "id": "ac", "hvac_mode": ""}), "bad")
        self.assertEqual(h({"type": "climate", "id": "ac"}), "bad")
        self.assertEqual(h({"type": "climate", "id": "nope", "target": 20}), "unknown")
        self.assertEqual(self.calls, [])

    def test_service_call(self):
        self.assertEqual(CL.service_call(AC, "target", 21.0),
                         ("climate", "set_temperature", {"entity_id": AC, "temperature": 21}))
        self.assertEqual(CL.service_call(AC, "target", 21.5)[2]["temperature"], 21.5)


class BridgeLineTests(unittest.TestCase):
    """A deck ``climate`` line through Bridge._handle_line into the dispatcher's queue."""

    def setUp(self):
        quiet_logs()
        lay = L.parse_layout(base(ac=thermo_tbl()), "t")
        self.cfg = B.parse_config(L.ha_tables(lay, "en"))
        self.disp = B.Dispatcher(B.Mapper(self.cfg), B.HAClient(self.cfg, None, dry_run=True))
        self.bridge = B.Bridge(self.cfg, self.disp, use_adb=False)

        class Sess:
            mapper = self.disp.mapper
        self.bridge.climates = B.make_climate_control(Sess(), self.disp)

    def test_mode_line_becomes_a_queued_call(self):
        self.bridge._handle_line(b'{"type":"climate","id":"ac","hvac_mode":"cool"}')
        _, ev, action = self.disp.q.get_nowait()
        self.assertEqual((ev.button, ev.event), ("ac", "thermostat"))
        self.assertEqual((action.domain, action.service), ("climate", "set_hvac_mode"))
        req = B.build_request("http://ha", "t", action, ev)
        self.assertEqual(json.loads(req.data), {"hvac_mode": "cool", "entity_id": AC})
        self.assertTrue(req.full_url.endswith("/api/services/climate/set_hvac_mode"))

    def test_target_line_is_debounced(self):
        sent = []
        self.bridge.climates.schedule = lambda d, fn: sent.append((d, fn))
        self.bridge._handle_line(b'{"type":"climate","id":"ac","target":21}')
        self.assertTrue(self.disp.q.empty())  # held for the debounce
        self.assertEqual(len(sent), 1)

    def test_not_a_climate_line(self):
        self.assertIsNone(B.parse_climate_line(b'{"type":"dimmer","id":"x","on":true}'))
        self.assertIsNone(B.parse_climate_line(b'{"type":"climate",'))
        self.assertEqual(B.parse_climate_line('{"type":"climate","id":"x","target":20}')["target"],
                         20)


# --------------------------------------------------------------------------------------------
# editor demo
# --------------------------------------------------------------------------------------------

class DemoTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.lay = L.load_layout(EXAMPLE, icons=ICONS)
        self.cfg = E.demo_config(self.lay, "en")

    def test_looks_only_previews_and_follows(self):
        made = []
        demo = E.Demo(self.cfg, client_factory=lambda c: made.append(c),
                      reader_factory=lambda c: made.append(c))
        v = demo.view()[("climate", "ac")]
        self.assertEqual((v["mode"], v["target"], v["current"]), ("heat", 21, 20.5))
        res = demo.climate("ac", "target", 22.5)
        self.assertEqual(res.outcome, "preview")
        self.assertEqual(res.call["path"], "/api/services/climate/set_temperature")
        self.assertEqual(res.call["body"], {"temperature": 22.5, "entity_id": "climate.office"})
        self.assertEqual(demo.view()[("climate", "ac")]["target"], 22.5)
        demo.climate("ac", "hvac_mode", "cool")
        v = demo.view()[("climate", "ac")]
        self.assertEqual((v["mode"], v["action"]), ("cool", "cooling"))
        self.assertTrue(demo.view()[("state", "ac")])  # lit while it runs
        demo.climate("ac", "hvac_mode", "off")
        self.assertFalse(demo.view()[("state", "ac")])
        demo.climate("ac", "preset_mode", "eco")
        self.assertEqual(demo.view()[("climate", "ac")]["preset"], "eco")
        self.assertEqual(made, [])  # nothing toward HA in looks-only mode
        self.assertEqual(demo.climate("ceiling", "target", 20).outcome, "none")
        self.assertEqual(demo.climate("ac", "swing_mode", "x").outcome, "none")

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
        self.assertEqual(demo.climate("ac", "fan_mode", "2").outcome, "sent")
        self.assertEqual(client.calls, [("set_fan_mode", {"fan_mode": "2"})])

    def test_editor_fields(self):
        keys = [k for k, _ in E.FIELDS["buttons"]]
        for k in ("hvac_modes", "preset_modes", "fan_modes", "debounce", "close_after"):
            self.assertIn(k, keys)
        self.assertIn("thermostat", dict(E.FIELDS["buttons"])["type"])
        self.assertTrue(E.GO5000_CAPS["thermostats"])


# --------------------------------------------------------------------------------------------
# the deck app and its PC port
# --------------------------------------------------------------------------------------------

@unittest.skipIf(R is None, "needs Pillow")
class RenderTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.lay = L.load_layout(EXAMPLE, icons=ICONS)
        self.spec = L.spec(self.lay, "en")
        self.v = CL.climate_view(DAIKIN, CL.ClimateSpec("climate.office",
                                                        ("off", "heat", "cool", "heat_cool")),
                                 "en")

    def test_panels_match_the_deck_app(self):
        # the same numbers as ThermostatTest.panels (the office deck: 8 .. 264 px)
        self.assertEqual(R.thermo_panels(self.v), [R.SETPOINT, R.MODES, R.FANS, R.PRESETS])
        self.assertEqual(R.thermo_fit(8, 264, R.FANS, 7), 7)
        self.assertEqual(R.thermo_fit(8, 264, R.MODES, 12), 9)
        self.assertEqual(R.thermo_row_at(8, 264, R.MODES, 4, 20), 0)
        self.assertEqual(R.thermo_row_at(8, 264, R.MODES, 4, 250), 3)
        self.assertEqual(R.thermo_row_at(8, 264, R.MODES, 4, 300), 3)
        self.assertEqual(R.thermo_row_at(8, 264, R.FANS, 7, 20), -1)
        self.assertEqual(R.thermo_row_at(8, 264, R.FANS, 7, 50), 0)
        self.assertEqual(round(R.thermo_row_cy(8, 264, R.MODES, 4, 0)), 46)
        self.assertEqual([R.thermo_step_at(8, 264, y) for y in (30, 136, 250)], [1, 0, -1])
        java = (HERE.parent.parent / "apps" / "android" / "test" / "ThermostatTest.java"
                ).read_text(encoding="utf-8")
        for snippet in ('eq(Thermostat.fit(8, 264, Thermostat.FANS, 7), 7,',
                        'eq(Thermostat.rowAt(8, 264, Thermostat.FANS, 7, 20), -1,',
                        'Thermostat.MODES, 4, 0)), 46,', 'eq(kinds(m), "0123",'):
            self.assertIn(snippet, java)
        no_fans = dict(self.v, fans=[], presets=[])
        self.assertEqual(R.thermo_panels(no_fans), [R.SETPOINT, R.MODES])

    def test_constants_match_the_deck_app(self):
        java = (JAVA_DIR / "Thermostat.java").read_text(encoding="utf-8")

        def arr(name):
            m = re.search(name + r"\s*=\s*\{([^}]*)\}", java)
            return [x.strip() for x in m.group(1).replace("\n", " ").split(",") if x.strip()]
        self.assertEqual(arr("MODE_IDS"), [f'"{x}"' for x in R.THERMO_MODES])
        self.assertEqual(arr("MODE_ICONS"), [f'"{x}"' for x in R.THERMO_MODE_ICONS])
        self.assertEqual(arr("MODE_FILLS"), [f"0x{x:08X}" for x in R.THERMO_MODE_FILLS])
        self.assertEqual(arr("MODE_ICON_COLORS"),
                         [f"0x{x:08X}" for x in R.THERMO_MODE_ICON_COLORS])
        self.assertEqual(arr("ACTIONS"), [f'"{x}"' for x in R.THERMO_ACTIONS])
        self.assertEqual(arr("ACTION_COLORS"), [f"0x{x:08X}" for x in R.THERMO_ACTION_COLORS])
        for snippet in (f"HOLD_MS = {R.THERMO_HOLD_MS}",
                        f"CLOSE_AFTER_S = {R.THERMO_CLOSE_AFTER_S}",
                        f"PILL_TOP = {R.PILL_TOP}, PILL_BOTTOM = {R.PILL_BOTTOM}, "
                        f"PILL_INSET = {R.PILL_INSET}",
                        f'OTHER_MODE_ICON = "{R.OTHER_MODE_ICON}"',
                        f"OTHER_FILL = 0x{R.OTHER_FILL:08X}, OTHER_ICON_COLOR = "
                        f"0x{R.OTHER_ICON_COLOR:08X}",
                        f"OTHER_ACTION_COLOR = 0x{R.OTHER_ACTION_COLOR:08X}",
                        f"SETPOINT = {R.SETPOINT}, MODES = {R.MODES}, FANS = {R.FANS}, "
                        f"PRESETS = {R.PRESETS};",
                        f"PAD = {R.THERMO_PAD};", f"HEAD_H = {R.THERMO_HEAD_H};",
                        f"MIN_ROW = {R.THERMO_MIN_ROW};", f"CHOICE_H = {R.CHOICE_H};",
                        f"UP_COLOR = 0x{R.STEP_UP_COLOR:08X}, DOWN_COLOR = "
                        f"0x{R.STEP_DOWN_COLOR:08X};",
                        f"CHOICE_FILL = 0x{R.CHOICE_FILL:08X};",
                        f"CHOICE_IDLE = 0x{R.CHOICE_IDLE:08X};"):
            self.assertIn(snippet, java)
        self.assertEqual(L.THERMO_CLOSE_AFTER, R.THERMO_CLOSE_AFTER_S)
        self.assertEqual(CL.DEFAULT_CLOSE_AFTER, R.THERMO_CLOSE_AFTER_S)
        main = (JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
        for snippet in ("fitText(valuePaint, big, KEY - 10, 22, 11);",
                        "canvas.drawText(big, cx, y + 40, valuePaint);",
                        "canvas.drawText(small, x + 7, y + 15, pctPaint);",
                        "fitText(labelPaint, m.actionLabel, KEY - 2 * Thermostat.PILL_INSET - 6, "
                        "10, 8);",
                        "fitText(valuePaint, tgt, w - 10, 26, 12);",
                        "canvas.drawText(tgt, cx, mid + 9, valuePaint);",
                        "canvas.drawText(cur, cx, mid - 22, labelPaint);",
                        "float pt = mid + 17,",
                        "boolean named = rh >= 48;",
                        "float rr = Math.min(w / 2f - 16, (named ? rh - 22 : rh - 8) / 2f);",
                        "canvas.drawText(c.label, cx, ccy + rr + 13, labelPaint);",
                        "rect.set(b[0] + 8, cy - ph / 2f, b[2] - 8, cy + ph / 2f);",
                        "fitText(labelPaint, c.label, w - 24, 12, 8);",
                        "b[1] + Thermostat.HEAD_H / 2f + 4, 18, ICON_COLOR);",
                        "float gw = 34, gap = 12;"):
            self.assertIn(snippet, main)
        strings = (JAVA_DIR / "Strings.java").read_text(encoding="utf-8")
        for lang, text in R.WAITING_TEXT.items():
            self.assertIn(f'{{ "waiting_pc", "{text}" }}', strings, lang)

    def test_text(self):
        self.assertEqual(R.fmt_target(21, 1), "21°")
        self.assertEqual(R.fmt_target(21.5, 0.5), "21.5°")
        self.assertEqual(R.fmt_current(20.46), "20.5°")
        self.assertEqual(R.step_label(False, 0.5), "-0.5°")
        self.assertEqual(R.step_label(True, 1), "+1°")

    def test_render_key_and_fly_out(self):
        cfg = E.demo_config(self.lay, "en")
        view = B.compute_view(cfg, {**E.sample_states(cfg), "climate.office": DAIKIN})
        st = R.DeckState(view=view)
        closed = R.render(self.spec, st, None, zoom=1, supersample=1)
        st.open_thermo = "ac"
        opened = R.render(self.spec, st, None, zoom=1, supersample=1)
        self.assertEqual(closed.size, (480, 272))
        self.assertNotEqual(closed.tobytes(), opened.tobytes())
        # the key's action pill: heating orange, at the bottom of row 1, col 0
        r, g, b = closed.getpixel((44, 98 + 57))
        self.assertTrue(r > 150 and g < 140 and b < 90, (r, g, b))
        # the pop-over: panels over cols 0..3 (setpoint, modes, fans, presets), the grid stays
        geo = R.geometry(self.spec, None)
        k = R.build_deck(self.spec).by_id["ac"]
        boxes = geo.thermo_boxes(k, view[("climate", "ac")])
        self.assertEqual([kind for kind, _ in boxes], [R.SETPOINT, R.MODES, R.FANS, R.PRESETS])
        self.assertEqual([round(b[0]) for _, b in boxes], [8, 98, 188, 278])
        # the active preset pill ("none", the first) is filled blue
        _, (l, t, rr, bt) = boxes[3]
        y = R.thermo_row_cy(t, bt, R.PRESETS, 4, 0)
        r, g, b = opened.getpixel((round(l + 14), round(y)))
        self.assertTrue(b > r + 40, (r, g, b))
        # the waiting screen
        st3 = R.DeckState(view=view, waiting=True, lang="nl")
        self.assertNotEqual(R.render(self.spec, st3, None, zoom=1, supersample=1).tobytes(),
                            closed.tobytes())
        # no climate line yet: a plain key (icon + label), as on the deck
        st2 = R.DeckState(view={})
        R.render(self.spec, st2, None, zoom=1, supersample=1)

    def test_host_view_round_trip(self):
        from navdeck_host.render import view_tuples
        cfg = E.demo_config(self.lay, "en")
        view = B.compute_view(cfg, E.sample_states(cfg))
        back = view_tuples(json.loads(json.dumps(B.view_json(view))))
        self.assertEqual(back[("climate", "ac")], view[("climate", "ac")])


if __name__ == "__main__":
    unittest.main()
