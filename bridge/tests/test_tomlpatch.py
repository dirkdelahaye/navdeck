"""navdeck_host.tomlpatch: set/remove keys in one TOML table, keeping comments and layout.

Run from the bridge/ folder:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from navdeck_host import tomlpatch as T  # noqa: E402

SAMPLE = """# host config
[bridge]
host = "127.0.0.1"   # where decks are

[homeassistant]
url = "http://old:8123"  # the HA address
timeout = 5
# a comment inside
verify_tls = true

[voice]
enabled = true
"""


class ValueTests(unittest.TestCase):
    def test_literals(self):
        self.assertEqual(T.value(True), "true")
        self.assertEqual(T.value(3), "3")
        self.assertEqual(T.value(2.5), "2.5")
        self.assertEqual(T.value('a "q" \\ é'), '"a \\"q\\" \\\\ é"')

    def test_refused(self):
        for bad in (float("nan"), float("inf"), "a\nb", [1], None):
            with self.subTest(bad=bad), self.assertRaises(T.PatchError):
                T.value(bad)


class PatchTests(unittest.TestCase):
    def test_replace_keeps_comment_and_rest(self):
        out = T.patch(SAMPLE, "homeassistant", {"url": "https://new:8123"})
        self.assertIn('url = "https://new:8123"  # the HA address', out)
        self.assertEqual(out.replace('"https://new:8123"', '"http://old:8123"'), SAMPLE)

    def test_add_after_last_key(self):
        out = T.patch(SAMPLE, "homeassistant", {"token_file": "C:/t"})
        lines = out.splitlines()
        i = lines.index("verify_tls = true")
        self.assertEqual(lines[i + 1], 'token_file = "C:/t"')
        self.assertEqual(tomllib.loads(out)["homeassistant"]["token_file"], "C:/t")

    def test_remove(self):
        out = T.patch(SAMPLE, "homeassistant", {"timeout": None})
        self.assertNotIn("timeout", out)
        self.assertIn("# a comment inside", out)

    def test_new_table_appended(self):
        out = T.patch(SAMPLE, "state", {"source": "poll", "poll_interval": 3})
        self.assertTrue(out.endswith('[state]\nsource = "poll"\npoll_interval = 3\n'))
        self.assertEqual(tomllib.loads(out)["state"], {"source": "poll", "poll_interval": 3})

    def test_new_table_with_only_removals_is_noop(self):
        self.assertEqual(T.patch(SAMPLE, "state", {"x": None}), SAMPLE)

    def test_crlf_kept(self):
        crlf = SAMPLE.replace("\n", "\r\n")
        out = T.patch(crlf, "voice", {"mic_gain": 40})
        self.assertNotIn("\n", out.replace("\r\n", ""))
        self.assertEqual(tomllib.loads(out)["voice"]["mic_gain"], 40)

    def test_hash_inside_string_is_not_a_comment(self):
        text = '[voice]\npipeline = "a # b"  # note\n'
        out = T.patch(text, "voice", {"pipeline": "c"})
        self.assertEqual(out, '[voice]\npipeline = "c"  # note\n')

    def test_multiline_value_refused(self):
        text = '[voice]\npipeline = """\nx\n"""\n'
        with self.assertRaises(T.PatchError):
            T.patch(text, "voice", {"pipeline": "y"})

    def test_invalid_input_refused(self):
        with self.assertRaises(T.PatchError):
            T.patch("[voice\n", "voice", {"enabled": False})

    def test_bad_key_refused(self):
        with self.assertRaises(T.PatchError):
            T.patch(SAMPLE, "voice", {"a.b": 1})

    def test_dotted_table_and_other_tables_untouched(self):
        text = '[devices.bureau]\nport = 7070\n\n[voice]\nenabled = true\n'
        out = T.patch(text, "devices.bureau", {"port": 7071})
        self.assertEqual(tomllib.loads(out)["devices"]["bureau"]["port"], 7071)
        self.assertIn("[voice]\nenabled = true", out)

    def test_key_in_wrong_table_not_touched(self):
        out = T.patch(SAMPLE, "voice", {"timeout": 30})
        parsed = tomllib.loads(out)
        self.assertEqual(parsed["homeassistant"]["timeout"], 5)
        self.assertEqual(parsed["voice"]["timeout"], 30)

    def test_empty_text(self):
        out = T.patch("", "voice", {"enabled": True})
        self.assertEqual(tomllib.loads(out), {"voice": {"enabled": True}})


if __name__ == "__main__":
    unittest.main()


class RemoveTableTests(unittest.TestCase):
    TEXT = (
        "[bridge]\nhost = \"x\"\n\n"
        "# -- decks --\n\n"
        "[devices.bureau]\nport = 7070  # GO 5000\nlayout = \"office\"\n\n"
        "[devices.bureau.extra]\nk = 1\n\n"
        "# the phone\n"
        "[devices.desirez]\n# no serial here\nport = 7071\n"
    )

    def test_removes_table_and_subtables_keeps_the_rest(self):
        out = T.remove_table(self.TEXT, "devices.bureau")
        self.assertEqual(out, "[bridge]\nhost = \"x\"\n\n# -- decks --\n\n# the phone\n"
                              "[devices.desirez]\n# no serial here\nport = 7071\n")
        self.assertNotIn("bureau", tomllib.loads(out)["devices"])

    def test_last_table_and_missing_table(self):
        out = T.remove_table(self.TEXT, "devices.desirez")
        self.assertTrue(out.endswith("[devices.bureau.extra]\nk = 1\n\n# the phone\n"))
        self.assertEqual(T.remove_table(self.TEXT, "devices.nope"), self.TEXT)
        self.assertEqual(T.remove_table("a = 1\r\n[t]\nb = 2\r\n".replace("\n", "\r\n")
                                        .replace("\r\r", "\r"), "t"), "a = 1\r\n")

    def test_dotted_definition_refused(self):
        with self.assertRaises(T.PatchError):
            T.remove_table("[devices]\nbureau.port = 1\n", "devices.bureau")
