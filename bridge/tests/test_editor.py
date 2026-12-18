"""The layout editor's logic and the demo deck renderer (layout_editor.py, deckrender.py).

Run from the bridge/ folder:  python -m unittest discover -s tests -v

No GUI. Fixtures only (tests/fixtures/layouts, temp folders): never deck/layouts/office.toml,
the real bridge.toml, a real deck or HA. HA is a fake client/reader that records every call,
so the Live gate (looks-only mode never touches HA) is asserted, not assumed.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_layouts import FIXTURE_LAYOUTS, ICONS, FixtureHost, quiet_logs  # noqa: E402

import bridge as B  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402

try:
    import deckrender as R
except ImportError:  # Pillow missing: the renderer tests are skipped
    R = None

JAVA = HERE.parent.parent / "apps" / "android" / "src" / "com" / "navdeck" / "MainActivity.java"


def tmp_copy(name: str = "alpha") -> tuple[tempfile.TemporaryDirectory, Path]:
    tmp = tempfile.TemporaryDirectory()
    dst = Path(tmp.name) / f"{name}.toml"
    shutil.copy(FIXTURE_LAYOUTS / f"{name}.toml", dst)
    return tmp, dst


def fmt_check(path: Path) -> int:
    with contextlib.redirect_stdout(io.StringIO()):
        return B.cmd_fmt(["--check", str(path)])


class DocTests(unittest.TestCase):
    def setUp(self):
        self.tmp, self.path = tmp_copy()
        self.doc = E.EditorDoc.load(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def saved(self) -> dict:
        self.doc.save(icons=ICONS)
        self.assertEqual(fmt_check(self.path), 0, self.path.read_text(encoding="utf-8"))
        return tomllib.loads(self.path.read_text(encoding="utf-8"))

    def test_round_trip_unchanged(self):
        before = tomllib.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(self.saved(), before)
        self.assertFalse(self.doc.dirty)

    def test_edits_save_canonical_and_keep_unknown_keys(self):
        t = dict(self.doc.group("buttons")["b_light"])
        t["future_key"] = "kept"
        self.doc.set_item("buttons", "b_light", t, old_id="b_light")
        self.doc.set_item("buttons", "b_new", {"row": 2, "col": 4, "label": "New",
                                               "type": "service", "service": "script.x"})
        self.doc.move("b_light", 0, 4)
        data = self.saved()
        self.assertEqual(data["buttons"]["b_light"]["future_key"], "kept")
        self.assertEqual((data["buttons"]["b_light"]["row"], data["buttons"]["b_light"]["col"]),
                         (0, 4))
        self.assertIn("b_new", data["buttons"])

    def test_move_swaps_and_rejects_outside(self):
        self.doc.move("b_up", 0, 0)  # t_temp was there
        self.assertEqual(self.doc.at(0, 0), "b_up")
        self.assertEqual(self.doc.at(1, 1), "t_temp")
        with self.assertRaises(L.LayoutError):
            self.doc.move("b_up", 9, 9)

    def test_rename_follows_into_picker_options(self):
        t = self.doc.group("buttons")["m_heat"]
        self.doc.set_item("buttons", "m_warm", t, old_id="m_heat")
        self.assertEqual(self.doc.group("pickers")["p_mode"]["options"], ["m_off", "m_warm"])
        self.assertTrue(E.validate(self.doc, ICONS).ok)
        with self.assertRaises(L.LayoutError):
            self.doc.set_item("buttons", "m_off", t, old_id="m_warm")  # id taken

    def test_delete_picker_takes_its_options(self):
        self.doc.delete("p_mode")
        self.assertNotIn("m_off", self.doc.group("buttons"))
        self.assertTrue(E.validate(self.doc, ICONS).ok)

    def test_copy_as(self):
        new = self.doc.copy_as("gamma", self.path.parent)
        self.assertEqual(new.path, self.path.parent / "gamma.toml")
        self.assertTrue(new.dirty)
        with self.assertRaises(L.LayoutError):
            self.doc.copy_as("alpha", self.path.parent)  # exists
        with self.assertRaises(L.LayoutError):
            self.doc.copy_as("bad name", self.path.parent)
        new.save(icons=ICONS)
        self.assertEqual(fmt_check(new.path), 0)

    def test_new_layout(self):
        doc = E.EditorDoc.new("fresh", 2, 3)
        doc.set_item("tiles", "t", {"row": 0, "col": 0, "label": "T", "entity": "sensor.x"})
        doc.save(Path(self.tmp.name) / "fresh.toml", icons=ICONS)
        self.assertEqual(fmt_check(doc.path), 0)

    def test_save_refuses_errors_and_leaves_file(self):
        before = self.path.read_text(encoding="utf-8")
        self.doc.group("buttons")["b_up"]["service"] = "nodot"
        with self.assertRaises(L.LayoutError):
            self.doc.save(icons=ICONS)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_off_grid_and_picker_of(self):
        self.assertEqual(self.doc.off_grid(), ["m_off", "m_heat"])
        self.assertEqual(self.doc.picker_of("m_heat"), "p_mode")
        # an option dragged onto the grid leaves its picker
        self.doc.move("m_heat", 2, 4)
        self.assertEqual(self.doc.group("pickers")["p_mode"]["options"], ["m_off"])

    def test_loose_spec_draws_broken_layouts(self):
        self.doc.group("buttons")["b_up"]["row"] = 0  # clashes with t_temp
        self.doc.group("buttons")["b_up"]["col"] = 0
        self.doc.group("tiles")["t_temp"]["icon_color"] = "orange"
        self.assertFalse(E.validate(self.doc, ICONS).ok)
        spec = E.loose_spec(self.doc, "nl")
        ids = [it["id"] for it in spec["items"]]
        self.assertIn("t_temp", ids)
        self.assertNotIn("icon_color", next(i for i in spec["items"] if i["id"] == "t_temp"))


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp, path = tmp_copy()
        self.doc = E.EditorDoc.load(path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ha_errors_are_all_reported_with_their_item(self):
        self.doc.group("buttons")["b_up"]["service"] = "nodot"
        del self.doc.group("tiles")["t_temp"]["entity"]
        v = E.validate(self.doc, ICONS)
        items = {i.item for i in v.errors}
        self.assertIn("b_up", items)
        self.assertIn("t_temp", items)
        self.assertIsNone(v.text)

    def test_structure_errors_name_the_item(self):
        self.doc.group("buttons")["b_up"]["row"] = 7
        v = E.validate(self.doc, ICONS)
        self.assertEqual([i.item for i in v.errors], ["b_up"])
        self.doc.group("buttons")["b_up"]["row"] = 1
        self.doc.group("buttons")["b_up"]["icon"] = "no_such_icon"
        self.assertIn("unknown icon", E.validate(self.doc, ICONS).errors[0].message)

    def test_valid_gives_canonical_text(self):
        v = E.validate(self.doc, ICONS)
        self.assertTrue(v.ok)
        self.assertEqual(v.text, L.format_layout(v.layout))

    def test_item_of(self):
        self.assertEqual(E.item_of("layout alpha: buttons.b_up: bad"), "b_up")
        self.assertIsNone(E.item_of("missing [layout] table"))


class FormTests(unittest.TestCase):
    def test_round_trip(self):
        tbl = {"row": 1, "col": 2, "label": {"en": "Light", "nl": "Licht"}, "icon": "lightbulb",
               "type": "service", "service": "light.toggle",
               "target": {"entity_id": "light.x"}, "cooldown": 0.5, "extra": 1}
        vals = E.form_values("buttons", tbl)
        self.assertEqual((vals["label.en"], vals["label.nl"]), ("Light", "Licht"))
        self.assertEqual(vals["target"], '{ entity_id = "light.x" }')
        self.assertEqual(E.apply_form("buttons", tbl, vals), tbl)

    def test_text_fields(self):
        out = E.apply_form("buttons", {}, {"label.en": "Same", "label.nl": ""})
        self.assertEqual(out["label"], "Same")
        out = E.apply_form("buttons", {}, {"label.en": "A", "label.nl": "A"})
        self.assertEqual(out["label"], "A")
        out = E.apply_form("buttons", {"label": {"en": "x", "de": "y"}},
                           {"label.en": "A", "label.nl": "B"})
        self.assertEqual(out["label"], {"en": "A", "nl": "B", "de": "y"})  # other langs kept

    def test_empty_removes_and_types(self):
        tbl = {"cooldown": 1, "data": {"a": 1}}
        out = E.apply_form("buttons", tbl, {"cooldown": "", "data": "{ delta = -1 }",
                                            "timeout": "2,5"})
        self.assertNotIn("cooldown", out)
        self.assertEqual(out["data"], {"delta": -1})
        self.assertEqual(out["timeout"], 2.5)
        out = E.apply_form("tiles", {}, {"decimals": "1", "state_labels": '{ on = "Aan" }'})
        self.assertEqual(out, {"decimals": 1, "state_labels": {"on": "Aan"}})
        out = E.apply_form("pickers", {}, {"options": "a, b ,c"})
        self.assertEqual(out["options"], ["a", "b", "c"])
        for bad in ({"decimals": "x"},):
            with self.assertRaises(L.LayoutError):
                E.apply_form("tiles", {}, bad)
        with self.assertRaises(L.LayoutError):
            E.apply_form("buttons", {}, {"target": "{ not toml"})


class PreviewTests(unittest.TestCase):
    def test_service(self):
        a = B.Action("service", domain="light", service="toggle", target={"entity_id": "l.x"},
                     data={"brightness": 3})
        p = E.call_preview(a, B.Event("b", "press"))
        self.assertEqual((p["domain"], p["service"], p["target"], p["data"]),
                         ("light", "toggle", {"entity_id": "l.x"}, {"brightness": 3}))
        self.assertEqual(p["path"], "/api/services/light/toggle")
        self.assertEqual(p["body"], {"brightness": 3, "entity_id": "l.x"})
        text = E.describe_call(p, lambda k, **f: k)
        self.assertIn("light.toggle", text)
        self.assertIn('"entity_id": "l.x"', text)

    def test_webhook_and_voice(self):
        p = E.call_preview(B.Action("webhook", webhook_id="hook1", data={"x": 1}),
                           B.Event("b", "press", 5))
        self.assertEqual(p["body"], {"x": 1, "button": "b", "event": "press", "ts": 5})
        self.assertEqual(E.call_preview(B.Action("voice"), B.Event("b", "press")),
                         {"kind": "voice"})


class FakeClient:
    def __init__(self, status: int = 200):
        self.calls: list = []
        self.status = status
        self.cfg = None

    def call(self, action, ev):
        self.calls.append((action, ev))
        return self.status


class FakeReader:
    def __init__(self, states: dict):
        self.states = states
        self.fetched: list = []

    def fetch(self, entity):
        self.fetched.append(entity)
        return self.states.get(entity)  # None = 404, like HAStateReader


class DemoTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        lay = L.parse_layout(tomllib.loads((FIXTURE_LAYOUTS / "alpha.toml")
                                           .read_text(encoding="utf-8")), "alpha", icons=ICONS)
        self.cfg = E.demo_config(lay, "nl")
        self.created: list[str] = []
        self.client = FakeClient()
        self.reader = FakeReader({"light.fixture": {"state": "on", "attributes": {}},
                                  "sensor.fixture_temp": {"state": "19.04", "attributes": {}},
                                  "climate.fixture": {"state": "off", "attributes": {}}})
        self.now = [100.0]

        def cf(cfg):
            self.created.append("client")
            return self.client

        def rf(cfg):
            self.created.append("reader")
            return self.reader

        self.demo = E.Demo(self.cfg, client_factory=cf, reader_factory=rf,
                           clock=lambda: self.now[0])

    def test_looks_only_never_touches_ha(self):
        d = self.demo
        r = d.press("b_light")
        self.assertEqual(r.outcome, "preview")
        self.assertEqual(r.call["target"], {"entity_id": "light.fixture"})
        d.press("b_light", "release")
        d.press("m_heat")
        d.press("b_up")
        d.poll()
        d.view()
        self.assertEqual(self.created, [])
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.reader.fetched, [])
        self.assertEqual(d.light(), "green")

    def test_looks_only_simulates_feedback(self):
        d = self.demo
        self.assertFalse(d.view()[("state", "b_light")])
        d.press("b_light")
        self.assertTrue(d.view()[("state", "b_light")])
        d.press("m_off")
        v = d.view()
        self.assertTrue(v[("state", "m_off")])
        self.assertFalse(v[("state", "m_heat")])
        self.assertEqual(v[("tile", "t_ac")], "Uit")
        self.assertEqual(v[("tile", "t_temp")], "21.5°C")

    def test_live_calls_and_reads_through_the_factories(self):
        d = self.demo
        d.set_live(True)
        self.assertEqual(self.created, ["client", "reader"])
        r = d.press("b_light")
        self.assertEqual((r.outcome, r.status), ("sent", 200))
        self.assertEqual(self.client.calls[0][0].service, "toggle")
        d.poll()
        self.assertIn("light.fixture", self.reader.fetched)
        self.assertEqual(d.unknown, {"input_text.fixture_notify"})  # 404
        self.assertEqual(d.view()[("tile", "t_temp")], "19.0°C")
        self.assertTrue(d.view()[("state", "b_light")])
        self.assertEqual(d.light(), "green")
        d.set_live(False)
        d.press("b_light")
        d.poll()
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(d.unknown, set())

    def test_live_unreachable_is_amber(self):
        class Down(FakeReader):
            def fetch(self, entity):
                raise B.HAUnreachable("down")
        self.demo.reader_factory = lambda cfg: Down({})
        self.demo.set_live(True)
        self.demo.poll()
        self.assertEqual(self.demo.light(), "amber")

    def test_live_needs_a_token(self):
        cfg = E.demo_config(L.parse_layout(tomllib.loads(
            (FIXTURE_LAYOUTS / "alpha.toml").read_text(encoding="utf-8")), "alpha"), "en")
        cfg.ha_url, cfg.token_file = "http://ha.invalid:8123", ""
        d = E.Demo(cfg)
        with self.assertRaises(B.ConfigError):
            d.set_live(True)
        self.assertFalse(d.live)

    def test_cooldown_and_voice(self):
        raw = tomllib.loads((FIXTURE_LAYOUTS / "alpha.toml").read_text(encoding="utf-8"))
        raw["buttons"]["b_up"]["cooldown"] = 1.0
        raw["buttons"]["mic"] = {"row": 2, "col": 4, "label": "HAL", "type": "voice"}
        cfg = E.demo_config(L.parse_layout(raw, "alpha"), "en")
        d = E.Demo(cfg, client_factory=None, reader_factory=None, clock=lambda: self.now[0])
        self.assertEqual(d.press("b_up").outcome, "preview")
        self.assertEqual(d.press("b_up").outcome, "cooldown")
        self.now[0] += 1.5
        self.assertEqual(d.press("b_up").outcome, "preview")
        self.assertEqual(d.press("mic").outcome, "voice")
        self.assertEqual(d.press("nope").outcome, "none")


class ChecksTests(unittest.TestCase):
    def setUp(self):
        self.tmp, path = tmp_copy()
        self.doc = E.EditorDoc.load(path)
        self.lay = E.validate(self.doc, ICONS).layout

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_cells_caps_and_unknown(self):
        caps = {"max_rows": 2, "icons": ["thermometer"]}
        out = E.checks(self.doc, self.lay, caps, unknown_entities={"light.fixture"},
                       tr=lambda k, **f: f"{k}:{f}")
        empties = [i.cell for i in out if i.cell]
        self.assertIn((0, 2), empties)
        self.assertNotIn((0, 0), empties)
        msgs = " ".join(i.message for i in out)
        self.assertIn("ed_chk_caps", msgs)
        self.assertIn("light.fixture", msgs)
        self.assertIn("b_light", {i.item for i in out})

    def test_deck_caps_fallback(self):
        self.assertEqual(E.deck_caps(None, None)["screen"], [480, 272])
        host = FixtureHost({"bureau": {"layout": "alpha"}})
        try:
            h = B.load_host(host.path)
            self.assertEqual(E.deck_caps(h, "bureau")["max_rows"], 3)
            host.store.update_deck("bureau", caps={"screen": [800, 480], "max_rows": 4})
            caps = E.deck_caps(h, "bureau")
            self.assertEqual((caps["screen"], caps["max_rows"], caps["max_cols"]),
                             ([800, 480], 4, 6))
            self.assertEqual(E.decks_using(h, "alpha"), ["bureau"])
            self.assertEqual(E.decks_using(h, "beta"), [])
        finally:
            host.close()


class DeployTests(unittest.TestCase):
    def setUp(self):
        quiet_logs()
        self.host = FixtureHost({"bureau": {"layout": "beta", "port": 17999}})
        self.lines: list[str] = []
        self.pushed: list = []

    def tearDown(self):
        self.host.close()

    def push(self, cfg, msg, **kw):
        self.pushed.append((cfg, msg))
        return True, {"type": "hello", "caps": {"max_rows": 3}}, ""

    def test_one_shot_push_when_no_bridge_runs(self):
        rc = E.deploy(self.host.path, "alpha", "bureau", status_file=self.host.dir / "none.json",
                      say=self.lines.append, push=self.push)
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.host.store.deck("bureau")["layout"], "alpha")
        self.assertEqual(self.pushed[0][1]["id"], "alpha")
        self.assertEqual(self.host.store.deck("bureau")["reported"]["rev"],
                         self.pushed[0][1]["rev"])

    def test_running_bridge_picks_it_up(self):
        """The tray bridge's status file (not bridge.toml's) is the one deploy watches."""
        status = self.host.dir / "tray-status.json"
        lay = L.load_layout(FIXTURE_LAYOUTS / "alpha.toml", icons=ICONS)
        h = B.load_host(self.host.path)
        cfg = B.deck_config(h, h.devices["bureau"], lay, B.deck_language(
            h, h.devices["bureau"], self.host.store))
        status.write_text(json.dumps({"ts": time.time(), "devices": {"bureau": {
            "link": True, "reported_layout": "alpha", "reported_rev": cfg.layout_rev}}}),
            encoding="utf-8")
        rc = E.deploy(self.host.path, "alpha", "bureau", status_file=status,
                      say=self.lines.append, push=self.push, timeout=2)
        self.assertEqual(rc, 0, self.lines)
        self.assertEqual(self.pushed, [])  # handed over, no second connection to the deck
        self.assertIn("handing over to the running bridge...", self.lines)

    def test_refuses_invalid_layout(self):
        rc = E.deploy(self.host.path, "nope", "bureau", status_file=None,
                      say=self.lines.append, push=self.push)
        self.assertEqual(rc, 2)
        self.assertEqual(self.pushed, [])


@unittest.skipIf(R is None, "Pillow not installed")
class RenderTests(unittest.TestCase):
    def spec(self, lang="en"):
        return L.spec(L.load_layout(FIXTURE_LAYOUTS / "alpha.toml", icons=ICONS), lang)

    def test_constants_match_the_deck_app(self):
        java = JAVA.read_text(encoding="utf-8")

        def const(name):
            m = re.search(rf"\b{name}\s*=\s*(0x[0-9A-Fa-f]+|[0-9.]+f?)", java)
            self.assertIsNotNone(m, name)
            v = m.group(1).rstrip("f")
            return int(v, 16) if v.startswith("0x") else float(v)

        for name in ("KEY", "GAP", "MARGIN", "LIGHT_STRIP", "MIN_KEY_PX", "KEY_COLOR",
                     "EMPTY_KEY_COLOR", "LABEL_COLOR", "BUTTON_LABEL_COLOR", "STALE_COLOR",
                     "ICON_COLOR", "ACTIVE_COLOR", "BANNER_HEIGHT", "LIGHT_H",
                     "LAMP_R", "WX_ICON", "WX_ICON_Y"):
            self.assertEqual(const(name), getattr(R, name), name)
        self.assertIn("{ 0xFFFF4D4D, 0xFFFFB020, 0xFF3DDC84 }", java)
        self.assertIn("fitText(valuePaint, v, KEY - 10, 20, 11)", java)
        self.assertIn("fitText(labelPaint, label, KEY - 8, 11, 9)", java)
        self.assertIn("canvas.scale(0.92f, 0.92f", java)

    def test_geometry_matches_the_go5000(self):
        geo = R.geometry(self.spec(), {"screen": [480, 272]})
        self.assertAlmostEqual(geo.scale, 1.0)  # 3x5 fills 480x272 at scale 1
        self.assertEqual(geo.cell_at(8 + 36, 8 + 36), (0, 0))
        self.assertIsNone(geo.cell_at(8 + 72 + 9, 20))  # the gap
        self.assertTrue(geo.in_light(470, 20))

    def test_render_size_and_picker(self):
        spec = self.spec()
        img = R.render(spec, R.DeckState(), {"screen": [480, 272]}, zoom=1, supersample=1)
        self.assertEqual(img.size, (480, 272))
        img2 = R.render(spec, R.DeckState(open_picker="p_mode", banner=("hi", R.VOICE_ACCENT)),
                        {"screen": [800, 480]}, zoom=1, supersample=1)
        self.assertEqual(img2.size, (800, 480))
        deck = R.build_deck(spec)
        vis = {k.id: (k.row, k.col) for k in R.visible_keys(deck, "p_mode")}
        self.assertEqual(vis["m_off"], (1, 0))
        self.assertEqual(vis["m_heat"], (1, 1))
        self.assertNotIn("b_up", vis)  # its row is taken by the options

    def test_label_problems(self):
        spec = self.spec()
        self.assertEqual(R.label_problems(spec), [])
        spec["items"][-1]["label"] = "A very long label for a small key"
        flagged = {iid for iid, _msg in R.label_problems(spec)}
        # the option itself, and its picker ("Mode · <option>" while it is active)
        self.assertEqual(flagged, {spec["items"][-1]["id"], "p_mode"})
        lay = L.load_layout(FIXTURE_LAYOUTS / "alpha.toml", icons=ICONS)
        doc = E.EditorDoc("alpha", lay.raw)
        out = E.checks(doc, lay, None, label_problems=R.label_problems)
        self.assertFalse([i for i in out if i.level == "warning"])

    def test_colors(self):
        self.assertEqual(R.parse_color("#1e1f22"), 0xFF1E1F22)
        self.assertEqual(R.parse_color("#801e1f22"), 0x801E1F22)
        self.assertIsNone(R.parse_color("red"))
        self.assertEqual(R.dim(0xFF646464), 0xFF464646)
        self.assertEqual(R.mix(0xFF000000, 0xFFFFFFFF, 0.5), 0xFF7F7F7F)


if __name__ == "__main__":
    unittest.main()
