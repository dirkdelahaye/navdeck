"""The Windows app's generated files stay in sync with their Python sources (the EN/NL
strings from i18n.py, the deck geometry from deckrender.py).

Run from the bridge/ folder:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
GEN = ROOT / "apps" / "windows" / "tools" / "gen_strings.py"


class GeneratedStringsTests(unittest.TestCase):
    def test_strings_g_cs_is_current(self):
        spec = importlib.util.spec_from_file_location("gen_strings", GEN)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["gen_strings"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        self.assertEqual(mod.OUT.read_text(encoding="utf-8"), mod.render(),
                         "run: python apps/windows/tools/gen_strings.py")


if __name__ == "__main__":
    unittest.main()


GEO = ROOT / "apps" / "windows" / "tools" / "deck_geometry.py"

try:
    import deckrender  # noqa: F401
except ImportError:
    deckrender = None


@unittest.skipIf(deckrender is None, "Pillow not installed")
class DeckGeometrySyncTests(unittest.TestCase):
    """deckrender.Geometry's numbers, as the C# DeckGeometry test reads them."""

    def test_deck_geometry_json_is_current(self):
        spec = importlib.util.spec_from_file_location("deck_geometry", GEO)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        self.assertEqual(mod.OUT.read_text(encoding="utf-8"), mod.render(),
                         "run: python apps/windows/tools/deck_geometry.py")
