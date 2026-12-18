"""Weather tiles (``type = "weather"``, docs/layouts.md "Weather tiles"): the layout rules,
the bridge's rendering and forecast cache, the wire line, the editor demo and deckrender.

Fixtures only: ``fake_ha.FakeHA`` plays Home Assistant on localhost; no real deck or HA.
"""

from __future__ import annotations

import datetime
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402
from fake_ha import FakeHA  # noqa: E402

try:
    import deckrender as R
except ImportError:  # pragma: no cover - Pillow missing
    R = None

ICONS = L.known_icons()
ICONS_DIR = HERE.parent.parent / "deck" / "icons"
TOKEN = "weather-test-token-0123456789"
WX = "weather.home"
TODAY = datetime.date(2026, 11, 30)


def layout(tile: dict | None = None, **layout_keys) -> dict:
    t = {"row": 0, "col": 0, "label": {"en": "Weather", "nl": "Weer"},
         "icon": "partly_cloudy_day", "type": "weather", "entity": WX}
    t.update(tile or {})
    return {"layout": {"rows": 2, "cols": 3, **layout_keys},
            "tiles": {"wx": t, "temp": {"row": 0, "col": 1, "entity": "sensor.t",
                                        "suffix": "°C", "decimals": 1}}}


def cfg_for(raw: dict, lang: str = "en") -> B.Config:
    lay = L.parse_layout(raw, "t", icons=ICONS)
    return B.parse_config(L.ha_tables(lay, lang))


def daily(*entries: tuple[str, float | None, float | None]) -> list[dict]:
    out = []
    for day, hi, lo in entries:
        f: dict = {"datetime": f"{day}T11:00:00+00:00", "condition": "rainy"}
        if hi is not None:
            f["temperature"] = hi
        if lo is not None:
            f["templow"] = lo
        out.append(f)
    return out


class LayoutRuleTests(unittest.TestCase):
    def test_a_weather_tile_parses_and_is_flagged_in_the_spec(self):
        lay = L.parse_layout(layout(), "t", icons=ICONS)
        self.assertEqual(lay.warnings, [])
        self.assertEqual(lay.weather_tiles(), ["wx"])
        items = {it["id"]: it for it in L.spec(lay, "nl")["items"]}
        self.assertIs(items["wx"]["weather"], True)
        self.assertNotIn("weather", items["temp"])
        self.assertNotIn("entity", items["wx"])  # no HA data goes to the deck
        self.assertEqual(items["wx"]["label"], "Weer")

    def test_rules(self):
        bad = [
            ({"entity": "sensor.t"}, "weather.<name>"),
            ({"type": "forecast"}, "type must be one of"),
            ({"forecast": "hourly"}, "forecast must be one of"),
            ({"format": "{value}"}, "not used by a weather tile"),
            ({"attribute": "temperature"}, "not used by a weather tile"),
        ]
        for extra, msg in bad:
            with self.subTest(extra=extra), self.assertRaisesRegex(L.LayoutError, msg):
                L.parse_layout(layout(extra), "t", icons=ICONS)
        raw = layout()
        raw["tiles"]["temp"]["forecast"] = "today"
        with self.assertRaisesRegex(L.LayoutError, 'only goes with type = "weather"'):
            L.parse_layout(raw, "t", icons=ICONS)
        for fc in L.WEATHER_FORECASTS:
            L.parse_layout(layout({"forecast": fc}), "t", icons=ICONS)

    def test_canonical_form_round_trips(self):
        lay = L.parse_layout(layout({"forecast": "none", "decimals": 1}), "t", icons=ICONS)
        text = L.format_layout(lay)
        self.assertIn('type = "weather"\nentity = "weather.home"', text)
        again = L.parse_layout(L.tomllib.loads(text), "t", icons=ICONS)
        self.assertEqual(again.raw, lay.raw)
        self.assertEqual(L.format_layout(again), text)

    def test_caps(self):
        lay = L.parse_layout(layout(), "t", icons=ICONS)
        self.assertEqual(L.check_caps(lay, {"max_rows": 3}), [])  # unknown = fine
        self.assertEqual(L.check_caps(lay, {"weather": True}), [])
        self.assertTrue(any("weather" in p for p in L.check_caps(lay, {"weather": False})))
        self.assertTrue(E.GO5000_CAPS["weather"])


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg_for(layout())
        self.spec = self.cfg.tiles["wx"]

    def st(self, state="rainy", **attrs):
        return {"state": state, "attributes": {"temperature": 12.4, **attrs}}

    def test_config(self):
        self.assertEqual((self.spec.type, self.spec.forecast, self.spec.entity),
                         ("weather", "today", WX))
        self.assertEqual(self.cfg.tiles["temp"].type, "")
        with self.assertRaisesRegex(B.ConfigError, "weather"):
            B.parse_config({"tiles": {"x": {"entity": "sensor.x", "type": "weather"}}})
        with self.assertRaisesRegex(B.ConfigError, "forecast"):
            B.parse_config({"tiles": {"x": {"entity": "sensor.x", "forecast": "today"}}})
        self.assertEqual(B.watched_entities(self.cfg), [WX, "sensor.t"])
        self.assertEqual(B.forecast_entities(self.cfg), [WX])
        none = cfg_for(layout({"forecast": "none"}))
        self.assertEqual(B.forecast_entities(none), [])

    def test_temperature_text(self):
        self.assertEqual(B.render_tile(self.spec, self.st()), "12°")
        self.assertEqual(B.render_tile(self.spec, self.st(temperature=-0.3)), "0°")  # no "-0°"
        self.assertEqual(B.render_tile(self.spec, self.st(temperature=-4.6)), "-5°")
        one = cfg_for(layout({"decimals": 1})).tiles["wx"]
        self.assertEqual(B.render_tile(one, self.st()), "12.4°")
        self.assertEqual(B.render_tile(self.spec, self.st(temperature=None)), "--")
        self.assertEqual(B.render_tile(self.spec, {"state": "unavailable"}), "--")
        self.assertEqual(B.render_tile(self.spec, None), "--")

    def test_icon_and_high_low(self):
        self.assertEqual(B.render_weather(self.spec, self.st(), (14.2, 5.6)),
                         {"icon": "rainy", "sub": "14°/6°"})
        self.assertEqual(B.render_weather(self.spec, self.st("clear-night"), None),
                         {"icon": "clear_night", "sub": ""})
        self.assertEqual(B.render_weather(self.spec, self.st("new-condition"), (3.0, None)),
                         {"icon": "", "sub": "3°"})  # unknown: the layout's icon stays
        self.assertEqual(B.render_weather(self.spec, None, (14, 6)), {"icon": "", "sub": ""})
        none = cfg_for(layout({"forecast": "none"})).tiles["wx"]
        self.assertEqual(B.render_weather(none, self.st(), (14, 6))["sub"], "")

    def test_every_condition_icon_ships(self):
        source = (ICONS_DIR / "SOURCE.md").read_text(encoding="utf-8")
        for cond, icon in B.WEATHER_ICONS.items():
            with self.subTest(cond=cond):
                self.assertTrue((ICONS_DIR / f"{icon}.png").is_file(), icon)
                self.assertTrue((ICONS_DIR / "src" / f"{icon}.svg").is_file(), icon)
                self.assertIn(f"| {icon} |", source)
                self.assertIn(cond, source)

    def test_view_and_wire_line(self):
        view = B.compute_view(self.cfg, {WX: self.st("pouring"), "sensor.t": None},
                              {WX: (9.0, 2.0)})
        self.assertEqual(view[("tile", "wx")], "12°")
        self.assertEqual(view[("weather", "wx")], {"icon": "rainy_heavy", "sub": "9°/2°"})
        self.assertNotIn(("weather", "temp"), view)
        line = B.view_line(("weather", "wx"), view[("weather", "wx")])
        self.assertTrue(line.endswith("\n"))
        self.assertEqual(json.loads(line), {"type": "weather", "id": "wx",
                                            "icon": "rainy_heavy", "sub": "9°/2°"})
        self.assertIn("°", line)  # raw UTF-8, like tile lines
        vj = B.view_json(view)
        self.assertEqual(vj["weather"], {"wx": {"icon": "rainy_heavy", "sub": "9°/2°"}})
        self.assertNotIn("weather", B.view_json({("tile", "t"): "1"}))

    def test_today_high_low(self):
        fc = daily(("2026-11-29", 1, 0), ("2026-11-30", 8, 3), ("2026-12-01", 9, 4))
        self.assertEqual(B.today_high_low(fc, TODAY), (8, 3))
        self.assertEqual(B.today_high_low(daily(("2026-12-01", 9, None)), TODAY), (9, None))
        self.assertIsNone(B.today_high_low([], TODAY))
        self.assertIsNone(B.today_high_low(None, TODAY))
        self.assertIsNone(B.today_high_low(daily(("2026-11-30", None, None)), TODAY))
        self.assertEqual(B.today_high_low([{"datetime": "junk", "temperature": 4}], TODAY),
                         (4, None))


class ForecastCacheTests(unittest.TestCase):
    def setUp(self):
        B.setup_logging("CRITICAL")
        self.now = 0.0
        self.day = TODAY
        self.calls: list[list[str]] = []
        self.fail = False
        self.cache = B.ForecastCache(self.fetch, clock=lambda: self.now, today=lambda: self.day)

    def fetch(self, ents):
        self.calls.append(ents)
        if self.fail:
            raise B.HAUnreachable("down")
        return {e: {"forecast": daily((self.day.isoformat(), 10, 2))} for e in ents}

    def test_rate_limited(self):
        self.assertEqual(self.cache.get([WX]), {WX: (10, 2)})
        self.now += 60
        self.cache.get([WX])
        self.assertEqual(len(self.calls), 1)
        self.now += B.ForecastCache.REFRESH
        self.cache.get([WX])
        self.assertEqual(len(self.calls), 2)

    def test_new_entity_and_new_day_refresh_at_once(self):
        self.cache.get([WX])
        self.cache.get([WX, "weather.other"])
        self.assertEqual(self.calls[-1], ["weather.home", "weather.other"])
        self.day = TODAY + datetime.timedelta(days=1)
        self.cache.get([WX, "weather.other"])
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.cache.get([]), {})
        self.assertEqual(len(self.calls), 3)

    def test_failure_keeps_old_values_and_retries_later(self):
        self.cache.get([WX])
        self.now += B.ForecastCache.REFRESH
        self.fail = True
        self.assertEqual(self.cache.get([WX]), {WX: (10, 2)})
        self.now += 60
        self.cache.get([WX])
        self.assertEqual(len(self.calls), 2)  # waits RETRY, doesn't hammer HA
        self.now += B.ForecastCache.RETRY
        self.fail = False
        self.cache.get([WX])
        self.assertEqual(len(self.calls), 3)


class FakeHATests(unittest.TestCase):
    def setUp(self):
        B.setup_logging("CRITICAL")
        self.ha = FakeHA(token=TOKEN, fixtures={
            WX: {"state": "sunny", "attributes": {"temperature": 7.6}},
            "sensor.t": {"state": "21.04", "attributes": {}},
        }).start()
        self.addCleanup(self.ha.close)
        self.ha.forecasts[WX] = daily((datetime.date.today().isoformat(), 11, 4))
        self.cfg = cfg_for(layout())
        self.cfg.ha_url, self.cfg.ha_timeout = self.ha.url, 2

    def test_reader_calls_get_forecasts_with_return_response(self):
        got = B.HAStateReader(self.cfg, TOKEN).forecasts([WX])
        self.assertEqual(got[WX]["forecast"][0]["temperature"], 11)
        req = self.ha.requests[-1]
        self.assertEqual(req["path"], "/api/services/weather/get_forecasts?return_response")
        self.assertEqual(req["body"], {"entity_id": [WX], "type": "daily"})
        self.ha.status_override = 401
        with self.assertRaises(B.HAAuthError):
            B.HAStateReader(self.cfg, TOKEN).forecasts([WX])

    def test_poller_shows_icon_temp_and_high_low_with_one_call(self):
        views: list[dict] = []
        p = B.StatePoller(lambda: self.cfg, B.HAStateReader(self.cfg, TOKEN), views.append)
        p.poll_once()
        p.poll_once()
        v = views[-1]
        self.assertEqual(v[("tile", "wx")], "8°")
        self.assertEqual(v[("weather", "wx")], {"icon": "sunny", "sub": "11°/4°"})
        self.assertEqual(v[("tile", "temp")], "21.0°C")
        calls = [r for r in self.ha.requests if "get_forecasts" in r["path"]]
        self.assertEqual(len(calls), 1)  # the second poll used the cache

    def test_forecast_failure_never_breaks_the_tiles(self):
        views: list[dict] = []
        p = B.StatePoller(lambda: self.cfg, B.HAStateReader(self.cfg, TOKEN), views.append)
        p.forecasts.fetch = lambda ents: (_ for _ in ()).throw(B.HAUnreachable("boom"))
        p.poll_once()
        p.poll_once()
        self.assertEqual(views[-1][("tile", "wx")], "8°")
        self.assertEqual(views[-1][("weather", "wx")], {"icon": "sunny", "sub": ""})
        self.assertEqual(p.status(), "ok")


class EditorTests(unittest.TestCase):
    def test_fields(self):
        keys = dict(E.FIELDS["tiles"])
        self.assertEqual(keys["type"], "choice:weather")
        self.assertEqual(keys["forecast"], "choice:today|none")
        vals = E.form_values("tiles", layout()["tiles"]["wx"])
        self.assertEqual((vals["type"], vals["entity"], vals["forecast"]),
                         ("weather", WX, ""))
        out = E.apply_form("tiles", layout()["tiles"]["wx"], {"forecast": "none"})
        self.assertEqual(out["forecast"], "none")

    def test_demo_shows_a_sample_forecast(self):
        lay = L.parse_layout(layout(), "t", icons=ICONS)
        d = E.Demo(E.demo_config(lay, "en"))
        v = d.view()
        self.assertEqual(v[("tile", "wx")], "12°")
        self.assertEqual(v[("weather", "wx")], {"icon": "partly_cloudy_day", "sub": "14°/6°"})

    def test_strings(self):
        import i18n
        for lang in ("en", "nl"):
            for k in ("ed_kind_weather", "ed_f_tiles_type", "ed_f_forecast"):
                self.assertIn(k, i18n.TEXT[lang], (lang, k))


@unittest.skipIf(R is None, "Pillow not installed")
class DeckRenderTests(unittest.TestCase):
    def render(self, view):
        lay = L.parse_layout(layout(), "t", icons=ICONS)
        return R.render(L.spec(lay, "en"), R.DeckState(view=view), {"screen": [480, 272]},
                        zoom=1, supersample=1)

    def test_weather_view_changes_the_tile(self):
        base = {("tile", "wx"): "12°"}
        plain = self.render(base)
        rainy = self.render({**base, ("weather", "wx"): {"icon": "rainy", "sub": "14°/6°"}})
        unknown = self.render({**base, ("weather", "wx"): {"icon": "no_such_icon", "sub": ""}})
        box = (8, 8, 80, 80)  # the weather tile (row 0, col 0)
        self.assertNotEqual(plain.crop(box).tobytes(), rainy.crop(box).tobytes())
        # an icon the deck doesn't have keeps the layout's own (same as no weather line)
        self.assertEqual(plain.crop(box).tobytes(), unknown.crop(box).tobytes())
        self.assertTrue(R.build_deck(L.spec(L.parse_layout(layout(), "t", icons=ICONS),
                                            "en")).by_id["wx"].weather)

    def test_host_view_tuples_keep_weather(self):
        from navdeck_host import render as HR
        t = HR.view_tuples({"tiles": {"wx": "1°"}, "weather": {"wx": {"icon": "sunny"}}})
        self.assertEqual(t[("weather", "wx")], {"icon": "sunny"})


if __name__ == "__main__":
    unittest.main()
