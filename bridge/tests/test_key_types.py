"""J12: the simple layout editor's key types (key_types.py) and its host ops.

Entity ids are neutral (fake_registry and made-up ones)."""
from __future__ import annotations

import base64
import sys
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fake_registry  # noqa: E402
import key_types as K  # noqa: E402
import layout_ai as A  # noqa: E402
import layouts as L  # noqa: E402
from test_host import HostCase  # noqa: E402


def row(eid, name="Thing", area="", state="on", extra=False, **attrs):
    return {"entity_id": eid, "name": name, "domain": eid.split(".", 1)[0], "area": area,
            "area_id": None, "attributes": attrs, "state": state, "extra": extra}


class OptionsTests(unittest.TestCase):
    def test_suggestions_per_domain(self):
        cases = [
            (row("light.a", supported_color_modes=["brightness"]), ["dimmer", "toggle", "value"]),
            (row("light.a", supported_color_modes=["color_temp", "hs"]),
             ["dimmer", "toggle", "value"]),
            (row("light.a", supported_color_modes=["onoff"]), ["toggle", "value"]),
            (row("light.a"), ["dimmer", "toggle", "value"]),  # modes unknown: dimmable
            (row("switch.a"), ["toggle", "value"]),
            (row("fan.a"), ["toggle", "value"]),
            (row("input_boolean.a"), ["toggle", "value"]),
            (row("climate.a", state="heat"), ["thermostat", "value"]),
            (row("camera.a", state="idle"), ["camera"]),
            (row("sensor.a", state="21", device_class="temperature"), ["value"]),
            (row("binary_sensor.a", device_class="door"), ["value"]),
            (row("weather.a", state="sunny"), ["weather", "value"]),
            (row("scene.a"), ["run"]),
            (row("script.a"), ["run"]),
            (row("button.a"), ["run"]),
            (row("cover.a", state="open"), ["cover", "value"]),
            (row("media_player.a", state="playing", supported_features=1 | 16384),
             ["media", "value"]),
            (row("media_player.a", state="idle", supported_features=4), ["value"]),
            (row("update.a"), ["value"]),
            (row("sun.sun", state="above_horizon"), ["value"]),
        ]
        for r, want in cases:
            with self.subTest(entity=r["entity_id"], attrs=r["attributes"]):
                self.assertEqual(K.options(r, 3, 5), want)
                self.assertEqual(K.suggest(r, 3, 5), want[0])

    def test_small_grids(self):
        # a thermostat's pop-over needs 2 x 4, a dimmer's fader two rows
        self.assertEqual(K.options(row("climate.a"), 1, 5), ["value"])
        self.assertEqual(K.options(row("climate.a"), 2, 3), ["value"])
        self.assertEqual(K.options(row("climate.a"), 2, 4), ["thermostat", "value"])
        self.assertEqual(K.options(row("light.a"), 1, 5), ["toggle", "value"])

    def test_every_type_is_a_valid_layout_and_reads_back(self):
        rows = {"dimmer": row("light.a"), "toggle": row("switch.a"),
                "thermostat": row("climate.a"), "camera": row("camera.a"),
                "value": row("sensor.a", device_class="humidity", unit_of_measurement="%"),
                "weather": row("weather.a"), "run": row("scene.a"),
                "cover": row("cover.a"), "media": row("media_player.a")}
        self.assertEqual(set(rows), set(K.TYPES))
        raw = {"layout": {"title": "T", "rows": 3, "cols": 5}}
        for n, (typ, r) in enumerate(rows.items()):
            g, t = K.make_key(typ, r, "Key")
            self.assertEqual(g, K.group_of(typ))
            self.assertNotIn("row", t)
            raw.setdefault(g, {})[f"k{n}"] = {"row": n // 5, "col": n % 5, **t}
            self.assertEqual(K.classify(g, t), typ)
            self.assertEqual(K.entity_of(g, t), r["entity_id"])
        L.parse_layout(raw, "t", icons=set(p.stem for p in L.DEFAULT_ICONS_DIR.glob("*.png")))

    def test_standard_look(self):
        g, t = K.make_key("dimmer", row("light.desk_lamp", "Desk Lamp"))
        self.assertEqual((t["icon"], t["active_color"], t["active_icon_color"]),
                         ("floor_lamp", K.WARM_BG, K.WARM_ICON))
        g, t = K.make_key("toggle", row("light.a", supported_color_modes=["onoff"]))
        self.assertEqual((t["service"], t["active_when"]), ("light.toggle", {"state": "on"}))
        g, t = K.make_key("value", row("sensor.t", device_class="temperature",
                                       unit_of_measurement="°C"))
        self.assertEqual((g, t["icon"], t["decimals"], t["suffix"]),
                         ("tiles", "thermometer", 1, "°C"))
        g, t = K.make_key("value", row("sensor.e", unit_of_measurement="kWh"))
        self.assertEqual(t["suffix"], " kWh")
        g, t = K.make_key("value", row("binary_sensor.d", device_class="door"))
        self.assertEqual(t["state_labels"]["off"], {"en": "Closed", "nl": "Dicht"})
        self.assertEqual(t["format"], "{label}")  # else the deck shows "off"
        self.assertNotIn("icon", t)
        g, t = K.make_key("run", row("script.a"))
        self.assertEqual((t["service"], t["icon_color"]), ("script.turn_on", "#7aa2f7"))
        with self.assertRaises(ValueError):
            K.make_key("zap", row("light.a"))

    def test_classify_hand_made(self):
        self.assertIsNone(K.classify("pickers", {"options": []}))
        self.assertIsNone(K.classify("buttons", {"type": "service", "service": "script.x",
                                                 "data": {"delta": 1}}))
        self.assertIsNone(K.classify("buttons", {"type": "webhook", "webhook_id": "x"}))
        self.assertEqual(K.classify("buttons", {"type": "service", "service": "light.toggle",
                                                "target": {"entity_id": "light.a"},
                                                "hold": {"type": "service",
                                                         "service": "light.turn_on"}}),
                         "toggle")
        self.assertIsNone(K.entity_of("buttons", {"target": {"entity_id": ["light.a",
                                                                           "light.b"]}}))


class LabelTests(unittest.TestCase):
    def test_terse(self):
        cases = [
            ("Kitchen Light", "Kitchen", "light", "Light"),
            ("Kitchen Counter Light", "Kitchen", "light", "Counter"),
            ("Living Room Floor Lamp", "Living Room", "light", "Floor Lamp"),
            ("Living Room TV Power", "Living Room", "power", "TV"),
            ("Kitchen Temperature", "Kitchen", "temperature", "Temp"),
            ("Make Coffee", "Kitchen", "script", "Make Coffee"),
            ("Home", "", "weather", "Weather"),
            ("Upstairs Hallway Ceiling Spots", "", "light", "Upstairs"),
            ("Front Door", "Hall", "binary_sensor", "Front Door"),
        ]
        for name, area, kind, want in cases:
            with self.subTest(name=name):
                got = K.terse_label(name, area, kind)
                self.assertEqual(got, want)
                self.assertLessEqual(len(got), K.MAX_LABEL)

    def test_label_for_uses_the_sensor_kind(self):
        r = row("sensor.kitchen_humidity", "Kitchen Humidity", "Kitchen",
                device_class="humidity")
        self.assertEqual(K.label_for(r), "Humidity")

    def test_starter_shares_it(self):
        self.assertIs(A.terse_label, K.terse_label)


class FilterTests(unittest.TestCase):
    def test_deck_worthy(self):
        ha = A.HAData.from_json(fake_registry.registry())
        all_rows = {r["entity_id"]: r for r in ha.entity_rows(extra=True)}
        shown = {e for e, r in all_rows.items() if K.deck_worthy(r)}
        self.assertIn("light.kitchen", shown)
        self.assertIn("sensor.kitchen_temperature", shown)
        self.assertIn("weather.home", shown)
        # diagnostic, hidden, a built-in like the sun: only under "Show all"
        for eid in ("sensor.kitchen_battery", "switch.kitchen_hidden", "sun.sun"):
            self.assertIn(eid, all_rows)
            self.assertNotIn(eid, shown)
        self.assertNotIn("light.kitchen_old", all_rows)  # disabled: never
        # the starter layout still sees only the usual ones
        self.assertNotIn("sensor.kitchen_battery", {r["entity_id"] for r in ha.entity_rows()})


class RebindTests(unittest.TestCase):
    """Another entity for a key (key_types.rebind)."""
    def test_same_type_follows_the_entity(self):
        old = row("climate.office", "Office", area="Office")
        new = row("climate.attic", "Attic", area="Attic")
        g, t = K.make_key("thermostat", old)
        t.update(row=1, col=0, hold={"type": "service", "service": "script.warm_up",
                                     "data": {"climate": "climate.office",
                                              "also": ["climate.office", "climate.office_2"],
                                              "msg": "{{ states('climate.office') }}"}},
                 active_color="#123456", notes="climate.office stays in notes")
        g2, t2, typ = K.rebind(g, t, old, new)
        self.assertEqual((g2, typ, t2["row"], t2["col"]), ("buttons", "thermostat", 1, 0))
        self.assertEqual(t2["target"], {"entity_id": "climate.attic"})
        self.assertEqual(t2["hold"]["data"], {"climate": "climate.attic",
                                              "also": ["climate.attic", "climate.office_2"],
                                              "msg": "{{ states('climate.attic') }}"})
        self.assertEqual(t2["active_color"], "#123456")
        self.assertEqual(t2["notes"], "climate.office stays in notes")
        # the label was the old one's own: it follows
        self.assertEqual(t2["label"], K.label_for(new))

    def test_typed_label_and_icon_stay(self):
        old = row("light.desk_lamp", "Desk Lamp")
        new = row("light.ceiling", "Ceiling")
        g, t = K.make_key("dimmer", old)
        self.assertEqual(t["icon"], "floor_lamp")
        _, t2, _ = K.rebind(g, dict(t, label="Mine"), old, new)
        self.assertEqual((t2["label"], t2["icon"]), ("Mine", "lightbulb"))
        _, t3, _ = K.rebind(g, dict(t, icon="star"), old, new)
        self.assertEqual((t3["label"], t3["icon"]), ("Ceiling", "star"))

    def test_value_tile_takes_the_new_sensors_look(self):
        old = row("sensor.office_temp", "Office Temp", unit_of_measurement="°C",
                  device_class="temperature")
        new = row("sensor.desk_power", "Desk Power", unit_of_measurement="W",
                  device_class="power")
        g, t = K.make_key("value", old)
        g2, t2, typ = K.rebind(g, t, old, new)
        _, want = K.make_key("value", new)
        self.assertEqual((g2, typ), ("tiles", "value"))
        self.assertEqual(t2, want)

    def test_type_that_no_longer_fits_is_the_suggestion(self):
        old = row("climate.office", "Office")
        new = row("light.ceiling", "Ceiling")
        g, t = K.make_key("thermostat", old)
        t.update(row=0, col=2, label="Airco", notes="n", hold={"type": "none"})
        g2, t2, typ = K.rebind(g, t, old, new)
        self.assertEqual((g2, typ), ("buttons", "dimmer"))
        self.assertEqual((t2["row"], t2["col"], t2["label"], t2["notes"]), (0, 2, "Airco", "n"))
        self.assertNotIn("hold", t2)
        # not on a 1-row deck: a dimmer needs two
        self.assertEqual(K.rebind(g, t, old, new, rows=1, cols=5)[2], "toggle")

    def test_hand_made_key_only_changes_the_entity(self):
        old = row("light.a", "A")
        new = row("light.b", "B")
        t = {"row": 0, "col": 0, "label": "Scene", "type": "service",
             "service": "light.turn_on", "target": {"entity_id": "light.a"},
             "data": {"brightness_pct": 30}}
        self.assertIsNone(K.classify("buttons", t))
        g2, t2, typ = K.rebind("buttons", t, old, new)
        self.assertIsNone(typ)
        self.assertEqual(t2, dict(t, target={"entity_id": "light.b"}))

    def test_fits_key(self):
        self.assertTrue(K.fits_key("thermostat", None, row("climate.x")))
        self.assertFalse(K.fits_key("thermostat", None, row("light.x")))
        self.assertTrue(K.fits_key("value", None, row("light.x")))
        self.assertTrue(K.fits_key(None, "light", row("light.x")))
        self.assertFalse(K.fits_key(None, "light", row("switch.x")))


class EditorHostTests(HostCase):
    def setUp(self):
        super().setUp()
        self.host.ha_registry_reader = fake_registry.registry
        self.ok("PUT", "config/homeassistant", {"values": {"token": "tok-secret-123"}})

    def edit(self, raw, *ops):
        return self.ok("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": list(ops)})

    def test_entity_list(self):
        out = self.ok("GET", "ha/deck_entities")
        ids = [e["entity_id"] for e in out["entities"]]
        self.assertNotIn("sensor.kitchen_battery", ids)
        self.assertNotIn("sun.sun", ids)
        self.assertEqual(out["more"], 3)
        # by area (Garage, Kitchen, Living Room), no area last
        areas = [e["area"] for e in out["entities"]]
        self.assertEqual(areas[0], "Garage")
        self.assertEqual(areas[-1], "")
        lamp = next(e for e in out["entities"] if e["entity_id"] == "light.kitchen")
        self.assertEqual((lamp["icon"], lamp["type"], lamp["more"]),
                         ("lightbulb", "dimmer", False))
        every = self.ok("GET", "ha/deck_entities?all=1")["entities"]
        self.assertEqual(len(every), len(ids) + 3)
        self.assertTrue(next(e for e in every if e["entity_id"] == "sun.sun")["more"])

    def test_key_options_for_an_entity(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.ok("POST", "layouts/key", {"id": "alpha", "raw": raw,
                                              "entity": "light.kitchen_counter"})
        self.assertEqual([t["id"] for t in out["types"]], ["dimmer", "toggle", "value"])
        self.assertEqual((out["suggested"], out["label"], out["type"]),
                         ("dimmer", "Counter", None))
        self.assertEqual(out["types"][0]["name"], "Dimming light")
        png = out["types"][0]["preview"]
        if png is not None:  # Pillow present
            self.assertTrue(base64.b64decode(png).startswith(b"\x89PNG"))
        unknown = self.ok("POST", "layouts/key", {"id": "alpha", "raw": raw,
                                                  "entity": "switch.made_up"})
        self.assertFalse(unknown["known"])
        self.assertEqual(unknown["suggested"], "toggle")

    def test_key_options_for_a_key(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.ok("POST", "layouts/key", {"id": "alpha", "raw": raw, "item": "b_light"})
        self.assertEqual((out["entity"], out["type"], out["label"]),
                         ("light.fixture", "toggle", "Light"))
        picker = self.ok("POST", "layouts/key", {"id": "alpha", "raw": raw, "item": "p_mode"})
        self.assertEqual((picker["entity"], picker["types"]), (None, []))
        step = self.ok("POST", "layouts/key", {"id": "alpha", "raw": raw, "item": "b_up"})
        self.assertIsNone(step["type"])  # made by hand (data = ...)

    def test_place_and_change(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.edit(raw, {"op": "place", "entity": "light.kitchen_counter", "row": 2,
                              "col": 4})
        iid = out["placed"]
        self.assertEqual(iid, "kitchen_counter")
        t = out["raw"]["buttons"][iid]
        self.assertEqual((t["type"], t["row"], t["col"], t["label"]), ("dimmer", 2, 4, "Counter"))
        out = self.edit(out["raw"], {"op": "set_type", "id": iid, "type": "toggle"},
                        {"op": "set_label", "id": iid, "label": "Counter top"})
        t = out["raw"]["buttons"][iid]
        self.assertEqual((t["service"], t["label"], t["row"]), ("light.toggle", "Counter top", 2))
        out = self.edit(out["raw"], {"op": "set_type", "id": iid, "type": "value"})
        self.assertNotIn(iid, out["raw"]["buttons"])
        self.assertEqual(out["raw"]["tiles"][iid]["label"], "Counter top")
        # another entity on that key: an id of its own, same cell
        out = self.edit(out["raw"], {"op": "place", "entity": "switch.kitchen_fan", "row": 2,
                                     "col": 4, "old_id": iid})
        self.assertEqual(out["placed"], "kitchen_fan")
        self.assertNotIn(iid, out["raw"].get("tiles", {}))
        self.assertEqual(out["raw"]["buttons"]["kitchen_fan"]["col"], 4)
        # a taken cell, no room for a thermostat
        s, err = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "place", "entity": "switch.kitchen_fan", "row": 0, "col": 0}]})
        self.assertEqual((s, err["error"]["message"]), (422, "That spot is taken."))
        raw1 = {"layout": {"title": "x", "rows": 1, "cols": 5}}
        s, err = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw1, "ops": [
            {"op": "place", "entity": "climate.living_room", "type": "thermostat", "row": 0,
             "col": 0}]})
        self.assertEqual(s, 422)

    def test_translated_label_keeps_the_other_language(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.edit(raw, {"op": "set_label", "id": "b_light", "label": "Lamp",
                              "lang": "nl"})
        self.assertEqual(out["raw"]["buttons"]["b_light"]["label"], {"en": "Light", "nl": "Lamp"})

    def test_round_trip_keeps_hand_made_keys(self):
        """Editing one key in the simple editor and saving keeps every other key's own
        settings (colours, hold, confirm, data, translations, picker options) as they were."""
        raw = self.ok("GET", "layouts/alpha")["raw"]
        b = raw["buttons"]["b_light"]
        b.update(color="#202020", confirm=True, notes="hand made",
                 hold={"type": "service", "service": "light.turn_on",
                       "data": {"brightness_pct": 100}})
        self.ok("POST", "layouts/save", {"id": "alpha", "raw": raw})
        before = tomllib.loads((self.lay_dir / "alpha.toml").read_text(encoding="utf-8"))

        out = self.edit(before, {"op": "place", "entity": "light.kitchen", "row": 2, "col": 3})
        new = out["placed"]
        out = self.edit(out["raw"], {"op": "set_type", "id": new, "type": "toggle"},
                        {"op": "set_label", "id": new, "label": "Kit"},
                        {"op": "move", "id": new, "row": 2, "col": 4})
        self.ok("POST", "layouts/save", {"id": "alpha", "raw": out["raw"]})
        after = tomllib.loads((self.lay_dir / "alpha.toml").read_text(encoding="utf-8"))
        for g in ("tiles", "pickers", "buttons", "notify", "layout"):
            for k, v in before.get(g, {}).items():
                self.assertEqual(after[g][k], v, f"{g}.{k} changed")
        self.assertEqual(after["buttons"][new]["label"], "Kit")

        # and taking it away again gives the file back exactly
        out = self.edit(after, {"op": "delete", "id": new})
        self.ok("POST", "layouts/save", {"id": "alpha", "raw": out["raw"]})
        self.assertEqual(tomllib.loads((self.lay_dir / "alpha.toml").read_text(encoding="utf-8")),
                         before)

    def test_entity_list_says_what_fits_a_key(self):
        out = self.ok("GET", "ha/deck_entities?type=thermostat")["entities"]
        fits = {e["entity_id"] for e in out if e["fits"]}
        self.assertEqual(fits, {"climate.living_room"})
        out = self.ok("GET", "ha/deck_entities?domain=light")["entities"]
        self.assertIn("light.kitchen", {e["entity_id"] for e in out if e["fits"]})
        self.assertNotIn("fits", self.ok("GET", "ha/deck_entities")["entities"][0])
        s, _ = self.req("GET", "ha/deck_entities?type=nonsense")
        self.assertEqual(s, 400)

    def test_set_entity(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.edit(raw, {"op": "place", "entity": "light.kitchen", "row": 2, "col": 3})
        iid = out["placed"]
        t = out["raw"]["buttons"][iid]
        t["hold"] = {"type": "service", "service": "script.fade",
                     "data": {"light": "light.kitchen"}}
        out = self.edit(out["raw"], {"op": "set_entity", "id": iid,
                                     "entity": "light.living_room_floor_lamp"})
        new = out["placed"]
        self.assertEqual(new, "living_room_floor_lamp")  # the id followed: it was made from it
        self.assertNotIn(iid, out["raw"]["buttons"])
        t = out["raw"]["buttons"][new]
        self.assertEqual((t["type"], t["row"], t["col"], t["icon"]),
                         ("dimmer", 2, 3, "floor_lamp"))
        self.assertEqual(t["target"], {"entity_id": "light.living_room_floor_lamp"})
        self.assertEqual(t["hold"]["data"], {"light": "light.living_room_floor_lamp"})
        # a hand-picked id and a typed label stay; a switch can't dim: an on/off key
        out = self.edit(out["raw"], {"op": "set_label", "id": new, "label": "Reading"})
        out = self.edit(out["raw"], {"op": "set_item", "group": "buttons", "id": "reading",
                                     "old_id": new, "table": out["raw"]["buttons"][new]})
        out = self.edit(out["raw"], {"op": "set_entity", "id": "reading",
                                     "entity": "switch.kitchen_fan"})
        self.assertEqual(out["placed"], "reading")
        t = out["raw"]["buttons"]["reading"]
        self.assertEqual((t["service"], t["label"], t["row"]), ("switch.toggle", "Reading", 2))
        # the same entity again: nothing changes
        again = self.edit(out["raw"], {"op": "set_entity", "id": "reading",
                                       "entity": "switch.kitchen_fan"})
        self.assertEqual(again["raw"], out["raw"])
        s, _ = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "set_entity", "id": "p_mode", "entity": "light.kitchen"}]})
        self.assertEqual(s, 422)  # a picker isn't about one entity

    def test_set_entity_round_trip_keeps_the_rest(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        self.ok("POST", "layouts/save", {"id": "alpha", "raw": raw})
        before = tomllib.loads((self.lay_dir / "alpha.toml").read_text(encoding="utf-8"))
        out = self.edit(before, {"op": "set_entity", "id": "b_light", "entity": "light.kitchen"})
        self.assertEqual(out["placed"], "b_light")  # its own id: stays
        self.ok("POST", "layouts/save", {"id": "alpha", "raw": out["raw"]})
        after = tomllib.loads((self.lay_dir / "alpha.toml").read_text(encoding="utf-8"))
        b = after["buttons"]["b_light"]
        self.assertEqual(b["label"], {"en": "Light", "nl": "Licht"})  # translated: by hand
        self.assertEqual(b["target"], {"entity_id": "light.kitchen"})
        for g in ("tiles", "pickers", "buttons", "notify", "layout"):
            for k, v in before.get(g, {}).items():
                if k != "b_light":
                    self.assertEqual(after[g][k], v, f"{g}.{k} changed")

    def test_set_type_keeps_label_and_notes(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        raw["buttons"]["b_light"]["notes"] = "mine"
        out = self.edit(raw, {"op": "set_type", "id": "b_light", "type": "dimmer"})
        t = out["raw"]["buttons"]["b_light"]
        self.assertEqual((t["type"], t["label"], t["notes"], t["row"], t["col"]),
                         ("dimmer", {"en": "Light", "nl": "Licht"}, "mine", 2, 0))
        s, _ = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "set_type", "id": "p_mode", "type": "toggle"}]})
        self.assertEqual(s, 422)  # a picker isn't about one entity


if __name__ == "__main__":
    unittest.main()
