"""A dimmer's colour (docs/layouts.md "Dimmers", HA's light card): the light's colour
temperature and colour in the ``level`` line, the deck's ``kelvin`` / ``rgb`` lines -> throttled
``light.turn_on`` calls, ``colors`` presets in layouts, the editor demo, and the deck app /
PC renderer / Windows app staying in sync. Fixtures and fakes only: no HA, no deck."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_dimmer import LAMP, EXAMPLE, FakeClock, base, dimmer_tbl  # noqa: E402
from test_layouts import ICONS, quiet_logs  # noqa: E402

import bridge as B  # noqa: E402
import dimmer as DM  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402

try:
    import deckrender as R
except ImportError:  # pragma: no cover - Pillow missing
    R = None

REPO = HERE.parent.parent
JAVA_DIR = REPO / "apps" / "android" / "src" / "com" / "navdeck"
CS_LOOK = REPO / "apps" / "windows" / "src" / "NavDeck.Core" / "DimmerLook.cs"

# light.office_floor_lamp as HA reports it (a Hue colour lamp)
HUE = {"state": "on", "attributes": {
    "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6535,
    "supported_color_modes": ["color_temp", "xy"], "color_mode": "xy", "brightness": 204,
    "color_temp_kelvin": None, "hs_color": [38.667, 52.941], "rgb_color": [255, 207, 120],
    "xy_color": [0.457, 0.41]}}


def ct_state(k: int = 2700) -> dict:
    return {"state": "on", "attributes": {**HUE["attributes"], "color_mode": "color_temp",
                                          "color_temp_kelvin": k,
                                          "rgb_color": list(DM.kelvin_rgb(k))}}


class LevelViewTests(unittest.TestCase):
    def test_colour_light(self):
        v = DM.level_view(HUE)
        self.assertEqual(v["value"], 80)
        self.assertEqual((v["kmin"], v["kmax"]), (2000, 6535))
        self.assertNotIn("kelvin", v)  # in xy mode: no colour temperature now
        self.assertTrue(v["color"])
        self.assertEqual(v["rgb"], "#ffcf78")
        v = DM.level_view(ct_state(3000))
        self.assertEqual(v["kelvin"], 3000)

    def test_off_and_plain_lights(self):
        off = DM.level_view({"state": "off", "attributes": {
            "supported_color_modes": ["color_temp", "xy"], "min_color_temp_kelvin": 2000,
            "max_color_temp_kelvin": 6535, "rgb_color": None}})
        self.assertEqual((off["kmin"], off["kmax"]), (2000, 6535))  # the fader still works
        self.assertNotIn("kelvin", off)
        self.assertNotIn("rgb", off)
        plain = DM.level_view({"state": "on", "attributes": {
            "brightness": 128, "supported_color_modes": ["brightness"]}})
        for k in ("kmin", "kmax", "kelvin", "color", "rgb"):
            self.assertNotIn(k, plain)
        # color_temp without a range: HA's usual default
        ct = DM.level_view({"state": "on", "attributes": {"supported_color_modes": ["color_temp"],
                                                          "color_temp_kelvin": 4000}})
        self.assertEqual((ct["kmin"], ct["kmax"], ct["kelvin"]), (2000, 6500, 4000))
        self.assertNotIn("color", ct)

    def test_level_line(self):
        msg = DM.level_message("lamp", DM.level_view(ct_state(2700)))
        self.assertEqual({k: msg[k] for k in ("kmin", "kmax", "kelvin", "color")},
                         {"kmin": 2000, "kmax": 6535, "kelvin": 2700, "color": True})
        self.assertRegex(msg["rgb"], r"^#[0-9a-f]{6}$")
        plain = DM.level_message("x", {"value": 5, "on": True})
        self.assertEqual(set(plain), {"type", "id", "value", "on", "dimmable"})


class DeckLineTests(unittest.TestCase):
    def test_parse(self):
        p = DM.parse_color_message
        self.assertIsNone(p({"type": "dimmer", "id": "lamp", "level": 4}))
        self.assertEqual(p({"id": "lamp", "kelvin": 2712.4, "final": True}),
                         ("lamp", 2712, None, True))
        self.assertEqual(p({"id": "lamp", "kelvin": 99999}), ("lamp", DM.KELVIN_MAX, None, False))
        self.assertEqual(p({"id": "lamp", "rgb": "#FF3b30"}), ("lamp", None, (255, 59, 48), True))
        for bad in ({"id": "lamp", "kelvin": "warm"}, {"id": "lamp", "rgb": "red"},
                    {"id": "lamp", "rgb": [1, 2, 3]}, {"kelvin": 3000}, {"id": "", "rgb": "#000000"}):
            with self.assertRaises(ValueError, msg=bad):
                p(bad)

    def test_service_calls(self):
        self.assertEqual(DM.service_call(LAMP, None, None, kelvin=2700),
                         ("light", "turn_on", {"entity_id": LAMP, "color_temp_kelvin": 2700}))
        self.assertEqual(DM.service_call(LAMP, None, None, rgb=(10, 132, 255)),
                         ("light", "turn_on", {"entity_id": LAMP, "rgb_color": [10, 132, 255]}))
        self.assertEqual(DM.service_call(LAMP, 30, None)[2], {"entity_id": LAMP,
                                                              "brightness_pct": 30})


class ControlTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.clock = FakeClock()
        self.calls: list[tuple] = []
        self.timers: list = []
        self.specs = {"lamp": DM.DimmerSpec(LAMP, 0.3)}
        self.ctl = DM.DimmerControl(lambda: self.specs, lambda *a: self.calls.append(a),
                                    clock=self.clock,
                                    schedule=lambda d, fn: self.timers.append((d, fn)))

    def fire(self):
        timers, self.timers = self.timers, []
        for _, fn in timers:
            fn()

    def data(self):
        return [c[3] for c in self.calls]

    def test_kelvin_drag_is_throttled_apart_from_brightness(self):
        h = self.ctl.handle
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "kelvin": 3000}), "sent")
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "level": 40}), "sent")  # own key
        self.clock.t += 0.1
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "kelvin": 3500, "final": True}),
                         "held")
        self.clock.t += 0.2
        self.fire()
        self.assertEqual(self.data(), [
            {"entity_id": LAMP, "color_temp_kelvin": 3000},
            {"entity_id": LAMP, "brightness_pct": 40},
            {"entity_id": LAMP, "color_temp_kelvin": 3500}])

    def test_preset_and_power_drop_a_pending_kelvin(self):
        h = self.ctl.handle
        h({"type": "dimmer", "id": "lamp", "kelvin": 3000})
        self.clock.t += 0.1
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "kelvin": 4000}), "held")
        self.assertEqual(h({"type": "dimmer", "id": "lamp", "rgb": "#0a84ff"}), "sent")
        self.clock.t += 0.5
        self.fire()
        self.assertEqual(self.data()[-1], {"entity_id": LAMP, "rgb_color": [10, 132, 255]})
        self.assertEqual(len(self.calls), 2)  # the 4000 K never went
        self.clock.t += 1
        h({"type": "dimmer", "id": "lamp", "kelvin": 5000})
        self.clock.t += 0.1
        h({"type": "dimmer", "id": "lamp", "kelvin": 5500})
        h({"type": "dimmer", "id": "lamp", "on": False})
        self.clock.t += 0.5
        self.fire()
        self.assertEqual(self.calls[-1][2], "turn_off")

    def test_bad_and_unknown(self):
        self.assertEqual(self.ctl.handle({"type": "dimmer", "id": "lamp", "rgb": "x"}), "bad")
        self.assertEqual(self.ctl.handle({"type": "dimmer", "id": "zz", "kelvin": 3000}),
                         "unknown")
        self.assertEqual(self.calls, [])

    def test_bridge_line(self):
        self.assertEqual(B.parse_dimmer_line(b'{"type":"dimmer","id":"lamp","kelvin":2700,'
                                             b'"final":true}')["kelvin"], 2700)


class LayoutTests(unittest.TestCase):
    def test_colors(self):
        lay = L.parse_layout(base(lamp=dimmer_tbl(colors=["#FF0000", "#00ff00"])), "t",
                             icons=ICONS)
        it = next(i for i in L.spec(lay, "en")["items"] if i["id"] == "lamp")
        self.assertEqual(it["colors"], ["#ff0000", "#00ff00"])
        L.parse_layout(base(lamp=dimmer_tbl(colors=[])), "t", icons=ICONS)  # no presets
        for bad in (["red"], "#ff0000", ["#ff000080"], ["#ff0000"] * 7):
            with self.assertRaises(L.LayoutError, msg=bad):
                L.parse_layout(base(lamp=dimmer_tbl(colors=bad)), "t", icons=ICONS)
        with self.assertRaises(L.LayoutError):  # only on a dimmer
            L.parse_layout(base(b={"row": 0, "col": 0, "type": "service",
                                   "service": "light.toggle", "colors": ["#ff0000"]}), "t",
                           icons=ICONS)

    def test_editor_field_and_loose_spec(self):
        self.assertIn(("colors", "inline"), E.FIELDS["buttons"])


class DemoTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.cfg = E.demo_config(L.load_layout(EXAMPLE, icons=ICONS), "nl")

    def test_sample_light_has_colour(self):
        demo = E.Demo(self.cfg)
        v = demo.view()[("level", "floor_lamp")]
        self.assertEqual((v["kmin"], v["kmax"], v["kelvin"], v["color"]), (2000, 6500, 2700, True))

    def test_kelvin_and_preset_preview_and_follow(self):
        demo = E.Demo(self.cfg)
        res = demo.dimmer("floor_lamp", kelvin=4000)
        self.assertEqual(res.outcome, "preview")
        self.assertEqual(res.call["body"], {"color_temp_kelvin": 4000, "entity_id": LAMP})
        self.assertEqual(demo.view()[("level", "floor_lamp")]["kelvin"], 4000)
        res = demo.dimmer("floor_lamp", rgb="#0a84ff")
        self.assertEqual(res.call["body"], {"rgb_color": [10, 132, 255], "entity_id": LAMP})
        v = demo.view()[("level", "floor_lamp")]
        self.assertNotIn("kelvin", v)
        self.assertEqual(v["rgb"], "#0a84ff")


class SyncTests(unittest.TestCase):
    """bridge/dimmer.py, Dimmer.java, deckrender.py and DimmerLook.cs agree."""

    def test_default_colors(self):
        java = (JAVA_DIR / "Dimmer.java").read_text(encoding="utf-8")
        cs = CS_LOOK.read_text(encoding="utf-8")
        for c in DM.DEFAULT_COLORS:
            self.assertIn("0xFF" + c[1:].upper(), java)
            self.assertIn(f'"{c}"', cs)
        m = re.search(r"DEFAULT_COLORS = \{([^}]*)\}", java)
        self.assertEqual(len(re.findall(r"0xFF[0-9A-F]{6}", m.group(1))), len(DM.DEFAULT_COLORS))
        self.assertEqual(L.MAX_COLORS, DM.MAX_COLORS)
        self.assertIn(f"MAX_COLORS = {DM.MAX_COLORS};", java)

    def test_kelvin_maths(self):
        # Dimmer.kelvinRgb is a transcription of kelvin_rgb: same constants
        java = (JAVA_DIR / "Dimmer.java").read_text(encoding="utf-8")
        for const in ("99.4708025861", "161.1195681661", "138.5177312231", "305.0447927307",
                      "329.698727446", "0.1332047592", "288.1221695283", "0.0755148492"):
            self.assertIn(const, java)
        self.assertEqual(DM.kelvin_rgb(6600), (255, 255, 253))  # DimmerTest: 0xFFFFFFFD
        r, _g, b = DM.kelvin_rgb(2000)
        self.assertTrue(r == 255 and b < 60)

    @unittest.skipIf(R is None, "Pillow missing")
    def test_renderer_constants(self):
        java = (JAVA_DIR / "Dimmer.java").read_text(encoding="utf-8")
        fader = (JAVA_DIR / "Fader.java").read_text(encoding="utf-8")
        self.assertIn(f'CT_KIND = "{R.DIMMER_CT_KIND}"', java)
        self.assertIn(f"KELVIN_STEP = {R.KELVIN_STEP};", java)
        self.assertIn(f"SWATCH_PAD = {R.SWATCH_PAD};", java)
        self.assertIn(f"THUMB_H = {R.THUMB_H};", fader)
        self.assertEqual(R.dimmer_columns(1, 5, 3), [1, 2, 3])  # DimmerTest's cases
        self.assertEqual(R.dimmer_columns(4, 5, 3), [4, 3, 2])
        self.assertEqual(R.dimmer_columns(3, 5, 3), [3, 4, 2])
        self.assertEqual(len(R.dimmer_columns(0, 2, 3)), 2)
        self.assertEqual(R.kelvin_at(0.0, 2000, 6535), 2000)
        self.assertEqual(R.kelvin_at(1.0, 2000, 6535), 6535)
        self.assertEqual(R.swatch_at(0, 0, 72, 252, 6, 36, 251), 5)
        self.assertEqual(R.preset_for(0xFFFF4A35, R.dimmer_presets(
            R.build_deck({"items": []}).by_id.get("x") or _key(), {"color": True})), 0)
        self.assertEqual(R.preset_for(0xFFFFF4E8, tuple(R.parse_color(c)
                                                        for c in DM.DEFAULT_COLORS)), -1)


def _key():
    k = R.Key("x", "button", 0, 0, "", None, 0, 0, 0, 0)
    k.dimmer = True
    return k


@unittest.skipIf(R is None, "Pillow missing")
class RenderTests(unittest.TestCase):
    def setUp(self):
        lay = L.load_layout(EXAMPLE, icons=ICONS)
        self.spec = L.spec(lay, "nl")
        self.cfg = E.demo_config(lay, "nl")
        self.geo = R.geometry(self.spec, None)
        self.key = R.build_deck(self.spec).by_id["floor_lamp"]

    def view(self, st: dict) -> dict:
        states = E.sample_states(self.cfg)
        states[LAMP] = st
        return B.compute_view(self.cfg, states)

    def test_panels_next_to_the_key(self):
        view = self.view(ct_state(2700))
        f, ct, sw = R.dimmer_flyout(self.geo, self.key, view, "nl")
        self.assertEqual((f.left, f.right), (98, 170))  # over the floor lamp's column (1)
        self.assertEqual((ct.left, sw.left), (188, 278))  # columns 2 and 3
        self.assertEqual(ct.text, "2700K")
        self.assertFalse(ct.blank)
        self.assertEqual(sw.selected, -1)  # in colour-temperature mode: no preset ringed
        # a colour: ringed, the kelvin fader shows "--", the pill takes the colour
        view = self.view({**HUE, "attributes": {**HUE["attributes"], "rgb_color": [20, 120, 255]}})
        f, ct, sw = R.dimmer_flyout(self.geo, self.key, view, "nl")
        self.assertEqual((ct.text, ct.blank), ("--", True))
        self.assertEqual(sw.selected, 4)
        self.assertEqual(f.accent, 0xFF1478FF)

    def test_plain_light_has_only_the_brightness_fader(self):
        view = self.view({"state": "on", "attributes": {"brightness": 128,
                                                        "supported_color_modes": ["brightness"]}})
        f, ct, sw = R.dimmer_flyout(self.geo, self.key, view, "nl")
        self.assertIsNone(ct)
        self.assertIsNone(sw)
        self.assertEqual(f.accent, R.DIMMER_FILL)

    def test_render_and_key_tint(self):
        view = self.view({**HUE, "attributes": {**HUE["attributes"], "rgb_color": [20, 120, 255]}})
        closed = R.render(self.spec, R.DeckState(view=view, lang="nl"), None, zoom=1,
                          supersample=1)
        r, g, b = closed.getpixel((134, 214))  # the key's lamp icon, in the light's blue
        self.assertTrue(b > 180 and r < 100, (r, g, b))
        opened = R.render(self.spec, R.DeckState(view=view, lang="nl", dimmer="floor_lamp"),
                          None, zoom=1, supersample=1)
        r, g, b = opened.getpixel((223, 220))  # the kelvin track's warm bottom
        self.assertTrue(r > 200 and b < 120, (r, g, b))
        r, g, b = opened.getpixel((313, R.swatch_cy(8, 260, 6, 0)))  # first preset: red
        self.assertTrue(r > 200 and g < 100, (r, g, b))


if __name__ == "__main__":
    unittest.main()
