"""The project's old name must not come back: not in a tracked file's content, nor in its path.

The name is built from two halves here, so this file doesn't trip its own check.
"""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OLD = ("tom" + "deck").encode()


def tracked() -> list[str] | None:
    if not shutil.which("git") or not (ROOT / ".git").exists():
        return None
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True,
                         check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


class OldNameTest(unittest.TestCase):
    def setUp(self) -> None:
        self.files = tracked()
        if self.files is None:
            self.skipTest("not a git checkout")

    def test_not_in_paths(self) -> None:
        bad = [p for p in self.files if OLD in p.lower().encode()]
        self.assertEqual(bad, [])

    def test_not_in_content(self) -> None:
        bad = []
        for p in self.files:
            f = ROOT / p
            if f.is_file() and OLD in f.read_bytes().lower():
                bad.append(p)
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
