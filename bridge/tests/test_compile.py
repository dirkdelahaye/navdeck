"""Every Python file in bridge/ must at least compile.

Some modules (the tray app's GUI parts) are only imported when the app starts, so a syntax
error there passed every other test and only showed up as a tray app that wouldn't launch.
"""

import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent


class CompileAllTests(unittest.TestCase):
    def test_every_module_compiles(self):
        files = [p for p in BRIDGE.rglob("*.py") if "__pycache__" not in p.parts]
        files += list(BRIDGE.glob("*.pyw"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=str(path.relative_to(BRIDGE))):
                compile(path.read_text(encoding="utf-8"), str(path), "exec")


if __name__ == "__main__":
    unittest.main()
