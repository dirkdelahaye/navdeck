"""J28: a deck that drops off on battery right after a link is "Asleep: press its power
button", not "Not connected" (docs/user-journey.md J28). Pure function, no host, no deck."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import i18n  # noqa: E402
from navdeck_host import core  # noqa: E402

TS = 1_800_000_000.0


def deck(link=False, on_battery=True, age=30.0, **extra):
    return {"link": link, "power": {"on_battery": on_battery, "level": 60, "at": TS - age}, **extra}


class AsleepTests(unittest.TestCase):
    def asleep(self, d):
        return core.deck_asleep(d, {"ts": TS})

    def test_dropped_on_battery_just_now_is_asleep(self):
        self.assertTrue(self.asleep(deck()))
        self.assertTrue(self.asleep(deck(age=core.ASLEEP_WINDOW)))

    def test_everything_else_is_not_connected(self):
        self.assertFalse(self.asleep(deck(link=True)))               # linked: just Connected
        self.assertFalse(self.asleep(deck(on_battery=False)))        # on USB power: cable/PC
        self.assertFalse(self.asleep(deck(age=core.ASLEEP_WINDOW + 1)))  # long ago
        self.assertFalse(self.asleep(deck(booting=True)))            # starting up
        self.assertFalse(self.asleep(deck(powered_off=True)))        # switched off on purpose
        self.assertFalse(self.asleep({"link": False}))               # never reported power
        self.assertFalse(self.asleep(deck(age=-5)))                  # clock skew: no guess

    def test_status_entry_carries_it(self):
        e = core.Host._deck_entry("bureau", deck(), {"ts": TS})
        self.assertTrue(e["asleep"])
        self.assertFalse(core.Host._deck_entry("bureau", deck(link=True), {"ts": TS})["asleep"])

    def test_text(self):
        self.assertEqual(i18n.tr("app_asleep", "en"), "Asleep: press its power button")
        self.assertNotIn("app_wake", i18n.TEXT["en"])  # J28: no Wake screen anywhere


if __name__ == "__main__":
    unittest.main()
