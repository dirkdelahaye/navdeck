"""layout_ai.py (J11 starter layout, J29 the layout as text) and docs/layout-schema.json."""
from __future__ import annotations

import copy
import json
import re
import sys
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fake_registry  # noqa: E402
import i18n  # noqa: E402
import layout_ai as A  # noqa: E402
import layouts as L  # noqa: E402

ROOT = HERE.parent.parent
SCHEMA = ROOT / "docs" / "layout-schema.json"


def ha() -> A.HAData:
    return A.HAData.from_json(fake_registry.registry())


class EnglishCase(unittest.TestCase):
    def setUp(self):
        i18n.set_language("en")
        self.addCleanup(i18n.set_language, i18n.DEFAULT_LANG)


# --------------------------------------------------------------------------------------------
class RegistryTests(EnglishCase):
    def test_entity_rows(self):
        rows = {r["entity_id"]: r for r in ha().entity_rows()}
        self.assertEqual(rows["sensor.kitchen_temperature"]["area"], "Kitchen")  # via device
        self.assertEqual(rows["light.kitchen"]["area_id"], "kitchen")
        for gone in ("sensor.kitchen_battery", "switch.kitchen_hidden", "light.kitchen_old"):
            self.assertNotIn(gone, rows)  # diagnostic, hidden, disabled
        self.assertEqual(rows["sun.sun"]["area_id"], None)  # states only (no registry entry)
        self.assertEqual(rows["light.kitchen"]["name"], "Kitchen Light")

    def test_kind_of(self):
        rows = {r["entity_id"]: r for r in ha().entity_rows()}
        self.assertEqual(A.kind_of(rows["sensor.kitchen_temperature"]), "temperature")
        self.assertEqual(A.kind_of(rows["sensor.kitchen_humidity"]), "humidity")
        self.assertEqual(A.kind_of(rows["sensor.living_room_power"]), "power")
        self.assertIsNone(A.kind_of(rows["sun.sun"]))


class StarterTests(EnglishCase):
    def test_every_kind(self):
        raw, cands = A.starter(ha(), ["kitchen", "living_room", "garage"], 3, 6,
                               layout_id="home")
        kinds = {c.entity: c.kind for c in cands}
        self.assertEqual(kinds, {
            "weather.home": "weather", "sensor.kitchen_temperature": "temperature",
            "sensor.kitchen_humidity": "humidity", "sensor.living_room_power": "power",
            "climate.living_room": "climate", "light.kitchen": "light",
            "light.kitchen_counter": "light", "light.living_room_floor_lamp": "light",
            "cover.living_room_blinds": "cover", "switch.kitchen_fan": "switch",
            "scene.kitchen_dinner": "scene", "script.kitchen_coffee": "script",
            "camera.garage": "camera"})
        b, t = raw["buttons"], raw["tiles"]
        self.assertEqual(t["home"]["type"], "weather")
        self.assertEqual(t["kitchen_temperature"]["suffix"], "°C")
        self.assertEqual(t["living_room_power"]["suffix"], " W")
        self.assertEqual(b["kitchen"]["type"], "dimmer")
        self.assertEqual(b["kitchen"]["target"], {"entity_id": "light.kitchen"})
        self.assertEqual(b["living_room_floor_lamp"]["icon"], "floor_lamp")
        self.assertEqual(b["living_room"]["type"], "thermostat")
        self.assertEqual(b["living_room_blinds"]["service"], "cover.toggle")
        self.assertEqual(b["living_room_blinds"]["active_when"], {"state": "open"})
        self.assertEqual(b["kitchen_fan"]["service"], "switch.toggle")
        self.assertEqual(b["kitchen_dinner"]["service"], "scene.turn_on")
        self.assertEqual(b["kitchen_coffee"]["service"], "script.turn_on")
        self.assertEqual(b["garage"]["type"], "camera")
        # tiles first, row by row
        self.assertEqual((t["home"]["row"], t["home"]["col"]), (0, 0))
        lay = L.parse_layout(raw, "home", icons=L.known_icons())
        self.assertEqual(lay.warnings, [])

    def test_terse_labels(self):
        _, cands = A.starter(ha(), ["kitchen", "living_room"], 3, 5)
        labels = {c.entity: c.label for c in cands}
        self.assertEqual(labels["sensor.kitchen_temperature"], "Temp")
        self.assertEqual(labels["light.kitchen_counter"], "Counter")
        self.assertEqual(labels["light.kitchen"], "Light")
        self.assertEqual(labels["light.living_room_floor_lamp"], "Floor Lamp")
        self.assertEqual(labels["weather.home"], "Weather")
        self.assertEqual(labels["sensor.living_room_power"], "TV")
        for lab in labels.values():
            self.assertLessEqual(len(lab), A.MAX_LABEL)
        self.assertEqual(A.terse_label("Kitchen Big Ceiling Spots Left", "Kitchen", "light"),
                         "Big Ceiling")

    def test_sized_to_the_grid(self):
        raw, cands = A.starter(ha(), ["kitchen", "living_room", "garage"], 2, 4)
        placed = [i for g in L.GROUPS for i in raw.get(g, {})]
        self.assertEqual(len(placed), 8)
        self.assertEqual(sum(c.checked for c in cands), 8)
        self.assertTrue(all(0 <= t["row"] < 2 and 0 <= t["col"] < 4
                            for g in L.GROUPS for t in raw.get(g, {}).values()))

    def test_pick(self):
        raw, cands = A.starter(ha(), ["kitchen"], 3, 5,
                               pick=["kitchen", "kitchen_fan", "nope"])
        self.assertEqual(set(raw["buttons"]), {"kitchen", "kitchen_fan"})
        self.assertNotIn("tiles", raw)
        self.assertEqual({c.id for c in cands if c.checked}, {"kitchen", "kitchen_fan"})
        self.assertEqual((raw["buttons"]["kitchen"]["row"], raw["buttons"]["kitchen"]["col"]),
                         (0, 0))

    def test_small_grids(self):
        raw, cands = A.starter(ha(), ["kitchen", "living_room"], 1, 3)
        self.assertNotIn("climate", {c.kind for c in cands})  # needs 2 x 4
        lights = [t for t in raw.get("buttons", {}).values() if "light." in str(t)]
        self.assertTrue(all(t["type"] == "service" for t in lights))  # no fader on one row
        L.parse_layout(raw, "x")
        raw, _ = A.starter(ha(), ["kitchen", "living_room"], 2, 3)
        self.assertNotIn("living_room", raw.get("buttons", {}))

    def test_area_by_name_and_title(self):
        raw, _ = A.starter(ha(), ["Living Room"], 3, 5)
        self.assertEqual(raw["layout"]["title"], "Living Room")
        self.assertIn("living_room", raw["buttons"])

    def test_text_is_canonical(self):
        raw, _ = A.starter(ha(), ["kitchen"], 3, 5, layout_id="kitchen")
        text = A.starter_text(raw, "kitchen")
        self.assertTrue(text.startswith("#:schema " + L.SCHEMA_URL + "\n"))
        again = L.parse_layout(tomllib.loads(text), "kitchen")
        self.assertEqual(L.format_layout(again), text)


# --------------------------------------------------------------------------------------------
LAYOUT = '''[layout]
title = "Kitchen"
rows = 2
cols = 3

[buttons.kitchen]
row = 0
col = 0
label = "Light"
icon = "lightbulb"
type = "service"
service = "light.toggle"
target = { entity_id = "light.kitchen" }
'''


class TextBasicsTests(EnglishCase):
    def test_broken(self):
        res = A.check_text(LAYOUT.replace('label = "Light"', 'label = "Light'), "k")
        self.assertFalse(res.ok)
        self.assertEqual(res.problems[0].line, 9)
        self.assertIn("isn't valid layout text", res.problems[0].message)

    def test_no_layout(self):
        res = A.check_text('[tiles.t]\nrow = 0\n', "k")
        self.assertFalse(res.ok)
        self.assertEqual([p.message for p in res.problems],
                         ["There is no [layout] table (with rows and cols)."])

    def test_crlf(self):
        res = A.check_text(LAYOUT.replace("\n", "\r\n"), "k")
        self.assertTrue(res.ok, res.problems)
        self.assertEqual(res.text, LAYOUT)


class LocateTests(unittest.TestCase):
    def test_key_lines(self):
        text = ('[layout]\nrows = 2\n\n[buttons.a]\nrow = 0\ntarget = { entity_id = "x" }\n'
                'hold.type = "service"\n[ "tiles" . "t-1" ]\nentity = "s"\nlst = [\n'
                '  "y = 1",\n]\nafter = 1\n')
        lines = dict(A.key_lines(text))
        self.assertEqual(lines[("layout", "rows")], 2)
        self.assertEqual(lines[("buttons", "a", "target")], 6)
        self.assertEqual(lines[("buttons", "a", "hold", "type")], 7)
        self.assertEqual(lines[("tiles", "t-1", "entity")], 9)
        self.assertEqual(lines[("tiles", "t-1", "after")], 13)
        self.assertNotIn(("tiles", "t-1", "y"), lines)
        self.assertEqual(A.locate(text, ["buttons", "a", "target", "entity_id"]), 6)
        self.assertEqual(A.locate(text, ["buttons", "a", "label"]), 4)  # the table
        self.assertIsNone(A.locate(text, ["camera", "z"]))

    def test_where_of(self):
        self.assertEqual(A.where_of("buttons.k.row must be an integer 0..2"),
                         ["buttons", "k", "row"])
        self.assertEqual(A.where_of("[notify] must be a table"), ["notify"])
        self.assertEqual(A.where_of("tiles.t-2: needs row and col"), ["tiles", "t-2"])
        self.assertEqual(A.where_of("thermostats need a grid of at least 2 rows"), [])


class CheckTextTests(EnglishCase):
    KNOWN = {"light.kitchen", "light.kitchen_counter", "sensor.kitchen_temperature"}

    def test_ok(self):
        res = A.check_text(LAYOUT, "k", entities=self.KNOWN, icons=L.known_icons())
        self.assertTrue(res.ok, res.problems)
        self.assertEqual(res.problems, [])
        self.assertEqual(res.raw["buttons"]["kitchen"]["row"], 0)
        self.assertTrue(res.canonical.startswith("#:schema"))

    def test_off_grid(self):
        res = A.check_text(LAYOUT.replace("row = 0", "row = 3"), "k", entities=self.KNOWN)
        self.assertFalse(res.ok)
        self.assertEqual(len(res.problems), 1, res.problems)  # not the parser's too
        p = res.problems[0]
        self.assertEqual(p.message, "Key “kitchen” sits on row 3, but this deck has rows "
                                    "0–1. Free cell: row 0, column 0.")
        self.assertEqual(p.line, 7)
        self.assertEqual(p.item, "kitchen")

    def test_off_grid_column(self):
        res = A.check_text(LAYOUT.replace("col = 0", "col = 7"), "k")
        self.assertIn("sits in column 7, but this deck has columns 0–2", res.problems[0].message)
        self.assertEqual(res.problems[0].line, 8)

    def test_did_you_mean(self):
        res = A.check_text(LAYOUT.replace("light.kitchen", "light.kitchn"), "k",
                           entities=self.KNOWN)
        self.assertTrue(res.ok)  # a warning: HA may just not have it yet
        p = res.problems[0]
        self.assertEqual(p.level, "warning")
        self.assertEqual(p.message, "“light.kitchn” isn't in Home Assistant. Did you mean "
                                    "“light.kitchen”?")
        self.assertEqual(p.line, 13)
        res = A.check_text(LAYOUT.replace("light.kitchen", "light.zzz_qqq"), "k",
                           entities=self.KNOWN)
        self.assertIsNone(res.problems[0].hint)
        res = A.check_text(LAYOUT.replace("light.kitchen", "light.kitchn"), "k",
                           entities=None)  # HA not reachable: not checked
        self.assertEqual(res.problems, [])

    def test_grid_bigger_than_the_deck(self):
        res = A.check_text(LAYOUT.replace("rows = 2", "rows = 5"), "k",
                           caps={"max_rows": 3, "max_cols": 6})
        self.assertFalse(res.ok)
        self.assertEqual(res.problems[0].message,
                         "5 rows don't fit this deck: it shows at most 3.")
        self.assertEqual(res.problems[0].line, 3)

    def test_parser_error_on_its_line(self):
        res = A.check_text(LAYOUT.replace('icon = "lightbulb"', 'icon = "lightbulb"\n'
                                          'color = "red"'), "k")
        self.assertFalse(res.ok)
        self.assertEqual(res.problems[0].line, 11)
        self.assertIn("buttons.kitchen.color", res.problems[0].message)

    def test_cell_used_twice(self):
        text = LAYOUT + '\n[tiles.t]\nrow = 0\ncol = 0\nentity = "sensor.kitchen_temperature"\n'
        res = A.check_text(text, "k")
        self.assertFalse(res.ok)
        self.assertEqual(res.problems[0].line, 6)  # tiles claim cells first: the button
        self.assertIn("already used", res.problems[0].message)

    def test_validate_hook(self):
        res = A.check_text(LAYOUT, "k", validate=lambda lid, raw: (
            [("kitchen", "buttons.kitchen.service: no such service")], None))
        self.assertFalse(res.ok)
        self.assertEqual(res.problems[0].line, 12)

    def test_dutch(self):
        i18n.set_language("nl")
        res = A.check_text(LAYOUT.replace("row = 0", "row = 3"), "k")
        self.assertIn("staat op rij 3", res.problems[0].message)


# --------------------------------------------------------------------------------------------
# The schema: generated from layouts.py, and checked against every layout in the repo.

class MiniValidator:
    """Just enough JSON Schema (draft 2020-12) for docs/layout-schema.json."""

    def __init__(self, schema: dict):
        self.root = schema

    def errors(self, inst, schema=None, path="$") -> list[str]:
        s = self.root if schema is None else schema
        out: list[str] = []
        if "$ref" in s:
            name = s["$ref"].split("/")[-1]
            return self.errors(inst, self.root["$defs"][name], path)
        t = s.get("type")
        types = {"object": dict, "array": list, "string": str, "boolean": bool}
        if t == "integer" and (not isinstance(inst, int) or isinstance(inst, bool)):
            return [f"{path}: not an integer"]
        if t == "number" and (not isinstance(inst, (int, float)) or isinstance(inst, bool)):
            return [f"{path}: not a number"]
        if t in types and not isinstance(inst, types[t]):
            return [f"{path}: not {t}"]
        if "const" in s and inst != s["const"]:
            out.append(f"{path}: not {s['const']!r}")
        if "enum" in s and inst not in s["enum"]:
            out.append(f"{path}: {inst!r} not in {s['enum']}")
        if "pattern" in s and isinstance(inst, str) and not re.search(s["pattern"], inst):
            out.append(f"{path}: {inst!r} doesn't match {s['pattern']}")
        if isinstance(inst, str) and len(inst) < s.get("minLength", 0):
            out.append(f"{path}: too short")
        if isinstance(inst, (int, float)) and not isinstance(inst, bool):
            if "minimum" in s and inst < s["minimum"]:
                out.append(f"{path}: < {s['minimum']}")
            if "maximum" in s and inst > s["maximum"]:
                out.append(f"{path}: > {s['maximum']}")
        if isinstance(inst, list):
            if len(inst) < s.get("minItems", 0) or len(inst) > s.get("maxItems", 1 << 30):
                out.append(f"{path}: wrong number of items")
            for i, x in enumerate(inst):
                if "items" in s:
                    out += self.errors(x, s["items"], f"{path}[{i}]")
        if isinstance(inst, dict):
            for r in s.get("required", []):
                if r not in inst:
                    out.append(f"{path}: missing {r}")
            if len(inst) < s.get("minProperties", 0):
                out.append(f"{path}: empty")
            props = s.get("properties", {})
            for k, v in inst.items():
                if "propertyNames" in s:
                    out += self.errors(k, s["propertyNames"], f"{path}.<{k}>")
                if k in props:
                    out += self.errors(v, props[k], f"{path}.{k}")
                elif s.get("additionalProperties") is False:
                    out.append(f"{path}: unknown key {k!r}")
                elif isinstance(s.get("additionalProperties"), dict):
                    out += self.errors(v, s["additionalProperties"], f"{path}.{k}")
        for sub in s.get("allOf", []):
            out += self.errors(inst, sub, path)
        if "anyOf" in s and all(self.errors(inst, sub, path) for sub in s["anyOf"]):
            out.append(f"{path}: matches none of anyOf")
        if "oneOf" in s and sum(not self.errors(inst, sub, path) for sub in s["oneOf"]) != 1:
            out.append(f"{path}: doesn't match exactly one of oneOf")
        if "if" in s and not self.errors(inst, s["if"], path):
            out += self.errors(inst, s.get("then", {}), path)
        return out


def repo_layouts() -> dict[str, dict]:
    paths = [ROOT / "deck" / "layouts" / "example.toml",
             *sorted((HERE / "fixtures" / "layouts").glob("*.toml"))]
    out = {p.name: tomllib.loads(p.read_text(encoding="utf-8")) for p in paths}
    raw, _ = A.starter(ha(), ["kitchen", "living_room", "garage"], 3, 6)
    out["starter"] = raw
    return out


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        self.v = MiniValidator(self.schema)

    def test_file_is_current(self):
        self.assertEqual(SCHEMA.read_text(encoding="utf-8"), L.schema_text(),
                         "run: python bridge/bridge.py schema")

    def test_header_points_at_it(self):
        self.assertTrue(L.HEADER.startswith(f"#:schema {L.SCHEMA_URL}\n"))
        self.assertEqual(self.schema["$id"], L.SCHEMA_URL)
        self.assertTrue(L.SCHEMA_URL.endswith("/docs/layout-schema.json"))

    def test_covers_every_parser_key(self):
        props = self.schema["properties"]
        self.assertEqual(set(props), set(L.TOP_ORDER))
        self.assertEqual(set(props["layout"]["properties"]), set(L.LAYOUT_KEYS))
        tile = props["tiles"]["additionalProperties"]["properties"]
        self.assertEqual(set(tile), set(L.LOOK_KEYS) | set(L.TILE_HA_KEYS) | {"notes"})
        btn = props["buttons"]["additionalProperties"]["properties"]
        self.assertEqual(set(btn), set(L.LOOK_KEYS) | set(L.BUTTON_HA_KEYS) | {"notes"})
        self.assertEqual(set(btn["hold"]["properties"]), set(L.HOLD_KEYS))
        picker = props["pickers"]["additionalProperties"]["properties"]
        self.assertEqual(set(picker), set(L.PICKER_KEYS) | {"notes"})
        self.assertEqual(btn["style"]["enum"], list(L.STYLES))
        self.assertEqual(tile["type"]["enum"], list(L.TILE_TYPES))

    def test_repo_layouts_pass_both(self):
        for name, raw in repo_layouts().items():
            with self.subTest(name):
                L.parse_layout(raw, "x")
                self.assertEqual(self.v.errors(raw), [])

    def test_both_refuse(self):
        """Mutations the parser refuses, the schema refuses too."""
        base = repo_layouts()["example.toml"]
        cases = {
            "rows": lambda r: r["layout"].__setitem__("rows", 13),
            "row type": lambda r: r["tiles"]["temp"].__setitem__("row", "0"),
            "colour": lambda r: r["buttons"]["ceiling"].__setitem__("color", "red"),
            "style": lambda r: r["buttons"]["ceiling"].__setitem__("style", "round"),
            "dimmer entity": lambda r: r["buttons"]["desk_lamp"].__setitem__(
                "target", {"entity_id": "switch.x"}),
            "thermostat entity": lambda r: r["buttons"]["ac"].__setitem__(
                "target", {"entity_id": "light.x"}),
            "weather entity": lambda r: r["tiles"]["weather"].__setitem__("entity",
                                                                         "sensor.x"),
            "hold type": lambda r: r["buttons"]["ceiling"]["hold"].__setitem__("type",
                                                                               "dimmer"),
            "flyout": lambda r: r["buttons"]["desk_lamp"].__setitem__("flyout", "swipe"),
            "id": lambda r: r["buttons"].__setitem__("bad id", {"row": 2, "col": 4}),
            "no layout": lambda r: r.pop("layout"),
            "picker options": lambda r: r["pickers"]["scenes"].__setitem__("options", []),
            "forecast": lambda r: r["tiles"]["weather"].__setitem__("forecast", "week"),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                raw = copy.deepcopy(base)
                mutate(raw)
                with self.assertRaises(L.LayoutError):
                    L.parse_layout(raw, "x")
                self.assertNotEqual(self.v.errors(raw), [])

    def test_unknown_key_refused(self):
        """The parser keeps it with a warning; the schema refuses it (it does nothing)."""
        raw = copy.deepcopy(repo_layouts()["example.toml"])
        raw["buttons"]["ceiling"]["colour"] = "#ffffff"
        self.assertTrue(L.parse_layout(raw, "x").warnings)
        self.assertTrue(self.v.errors(raw))


if __name__ == "__main__":
    unittest.main()
