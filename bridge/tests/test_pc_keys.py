"""PC keys (``type = "pc"``, pcaction.py): parsing, the worker, the lit mute keys, the
dispatcher route and the demo's preview. A fake backend stands in for the PC; one
Windows-only test checks the real Core Audio calls answer (a bool, or "no device")."""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import bridge as B  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402
import pcaction as PC  # noqa: E402


class FakePc(PC.Backend):
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.mute = {"mic": False, "speakers": False}

    def open(self, target):
        self.calls.append(("open", target))

    def run(self, program, args):
        self.calls.append(("run", program, args))

    def press(self, vks):
        self.calls.append(("press", vks))

    def get_mute(self, device):
        return self.mute[device]

    def set_mute(self, device, mute):
        self.calls.append(("set_mute", device, mute))
        self.mute[device] = mute


class NoAudio(FakePc):
    def get_mute(self, device):
        raise PC.Unsupported("audio needs Windows")


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class ParseTests(unittest.TestCase):
    def test_actions(self):
        a = PC.parse({"action": "open", "open": " discord:// "}, "k")
        self.assertEqual((a.action, a.target), ("open", "discord://"))
        a = PC.parse({"action": "run", "run": "C:/Tools/app.exe", "args": ["-x", "y"]}, "k")
        self.assertEqual(a.args, ("-x", "y"))
        self.assertEqual(PC.parse({"action": "volume_down", "steps": 5}, "k").steps, 5)
        self.assertEqual(PC.parse({"action": "mic_mute"}, "k").describe(), "pc mic_mute")

    def test_keys(self):
        self.assertEqual(PC.parse_keys("Ctrl+Shift+M", "k"), (0xA2, 0xA0, ord("M")))
        self.assertEqual(PC.parse_keys("f13", "k"), (0x7C,))
        self.assertEqual(PC.parse_keys("win+alt+left", "k"), (0x5B, 0xA4, 0x25))
        for bad in ("", "ctrl+", "ctrl+ctrl+a", "a+b", "hyper+a", 3):
            with self.assertRaises(PC.PcConfigError, msg=repr(bad)):
                PC.parse_keys(bad, "k")

    def test_refused(self):
        for tbl in ({"action": "nope"}, {}, {"action": "open"}, {"action": "open", "open": ""},
                    {"action": "run", "run": "x", "args": "--flag"},
                    {"action": "volume_up", "steps": 0}, {"action": "volume_up", "steps": True},
                    {"action": "mic_mute", "open": "x"}, {"action": "keys", "keys": "a",
                                                          "steps": 2}):
            with self.assertRaises(PC.PcConfigError, msg=repr(tbl)):
                PC.parse(tbl, "k")

    def test_expand(self):
        self.assertEqual(PC.expand("discord://"), "discord://")
        self.assertEqual(PC.expand("ms-settings:sound"), "ms-settings:sound")
        self.assertTrue(PC.expand("~/x").endswith("x"))
        self.assertNotIn("~", PC.expand("~/x"))


class ControlTests(unittest.TestCase):
    def make(self, buttons=None, backend=None, **kw):
        self.changes = 0

        def changed():
            self.changes += 1
        fake = backend or FakePc()
        pc = PC.PcControl(lambda: buttons or {}, changed, backend=fake, poll=0.02, **kw)
        pc.start()
        self.addCleanup(pc.stop)
        return pc, fake

    def test_does_each_action(self):
        pc, fake = self.make()
        pc.submit("a", PC.parse({"action": "open", "open": "discord://"}, "k"))
        pc.submit("b", PC.parse({"action": "run", "run": "app", "args": ["-q"]}, "k"))
        pc.submit("c", PC.parse({"action": "keys", "keys": "ctrl+m"}, "k"))
        pc.submit("d", PC.parse({"action": "volume_up", "steps": 3}, "k"))
        pc.submit("e", PC.parse({"action": "play_pause"}, "k"))
        pc.submit("f", PC.parse({"action": "mic_mute"}, "k"))
        self.assertTrue(wait_for(lambda: pc.done == 6))
        self.assertEqual(fake.calls, [
            ("open", "discord://"), ("run", "app", ("-q",)), ("press", (0xA2, ord("M"))),
            ("press", (0xAF,)), ("press", (0xAF,)), ("press", (0xAF,)), ("press", (0xB3,)),
            ("set_mute", "mic", True)])

    def test_mute_key_lit_and_follows_outside_changes(self):
        pc, fake = self.make({"mic": "mic", "spk": "speakers"})
        self.assertTrue(wait_for(lambda: len(pc.muted) == 2))
        self.assertEqual(pc.overlay({}), {("state", "mic"): False, ("state", "spk"): False})
        pc.submit("mic", PC.parse({"action": "mic_mute"}, "k"))
        self.assertTrue(wait_for(lambda: pc.overlay({}).get(("state", "mic")) is True))
        before = self.changes
        fake.mute["speakers"] = True  # muted in Windows, not from the deck
        self.assertTrue(wait_for(lambda: pc.overlay({}).get(("state", "spk")) is True))
        self.assertGreater(self.changes, before)
        pc.submit("mic", PC.parse({"action": "mic_mute"}, "k"))  # and back
        self.assertTrue(wait_for(lambda: pc.overlay({}).get(("state", "mic")) is False))

    def test_no_audio_is_unlit_and_warned_once(self):
        pc, _ = self.make({"mic": "mic"}, backend=NoAudio())
        with self.assertLogs("bridge", "WARNING") as logs:
            pc.submit("mic", PC.parse({"action": "mic_mute"}, "k"))
            pc.submit("mic", PC.parse({"action": "mic_mute"}, "k"))
            self.assertTrue(wait_for(lambda: pc.done == 2))
        self.assertEqual(pc.overlay({}), {("state", "mic"): False})
        self.assertEqual(sum("can't do that here" in m for m in logs.output), 1)  # once

    def test_dry_run_does_nothing(self):
        pc, fake = self.make(dry_run=True)
        pc.submit("a", PC.parse({"action": "open", "open": "discord://"}, "k"))
        self.assertTrue(wait_for(lambda: pc.done == 1))
        self.assertEqual(fake.calls, [])

    def test_a_failing_action_keeps_the_worker(self):
        class Boom(FakePc):
            def open(self, target):
                raise FileNotFoundError("no such program")
        pc, fake = self.make(backend=Boom())
        with self.assertLogs("bridge", "ERROR"):
            pc.submit("a", PC.parse({"action": "open", "open": "x.exe"}, "k"))
            self.assertTrue(wait_for(lambda: pc.done == 1))
        pc.submit("b", PC.parse({"action": "next_track"}, "k"))
        self.assertTrue(wait_for(lambda: pc.done == 2))
        self.assertEqual(fake.calls, [("press", (0xB0,))])


class SwitchTests(unittest.TestCase):
    """The owner's off switch: bridge.toml [bridge] pc_keys and the app's settings.json
    pc_keys. Either off: presses do nothing and the PC's audio isn't read."""

    def make(self, allowed=True):
        self.changes = 0

        def changed():
            self.changes += 1
        self.allow = allowed
        fake = FakePc()
        fake.mute["mic"] = True
        pc = PC.PcControl(lambda: {"mic": "mic"}, changed, backend=fake, poll=0.02,
                          allowed=lambda: self.allow)
        pc.start()
        self.addCleanup(pc.stop)
        return pc, fake

    def test_bridge_toml_off(self):
        class Counting(FakePc):
            reads = 0

            def get_mute(self, device):
                Counting.reads += 1
                return True
        pc = PC.PcControl(lambda: {"mic": "mic"}, backend=Counting(), poll=0.02,
                          allowed=lambda: False)
        pc.start()
        self.addCleanup(pc.stop)
        with self.assertLogs("bridge", "INFO") as logs:
            pc.submit("d", PC.parse({"action": "open", "open": "discord://"}, "k"))
        self.assertIn("PC keys are off", logs.output[0])
        time.sleep(0.1)
        self.assertEqual(pc.backend.calls, [])
        self.assertEqual(Counting.reads, 0)  # the audio isn't even looked at
        self.assertEqual(pc.overlay({}), {("state", "mic"): False})

    def test_app_switch_live(self):
        pc, fake = self.make()
        self.assertTrue(wait_for(lambda: pc.overlay({}) == {("state", "mic"): True}))
        pc.set_app_on(False)
        self.assertEqual(pc.overlay({}), {("state", "mic"): False})  # unlit at once
        n = self.changes
        self.assertTrue(wait_for(lambda: self.changes > n))  # and the deck is redrawn
        pc.submit("m", PC.parse({"action": "mic_mute"}, "k"))
        pc.submit("v", PC.parse({"action": "volume_up"}, "k"))
        time.sleep(0.1)
        self.assertEqual(fake.calls, [])
        pc.set_app_on(True)
        self.assertTrue(wait_for(lambda: pc.overlay({}) == {("state", "mic"): True}))
        pc.submit("v", PC.parse({"action": "volume_up"}, "k"))
        self.assertTrue(wait_for(lambda: fake.calls == [("press", (0xAF,))]))

    def test_queued_press_dropped_when_switched_off(self):
        pc, fake = self.make()
        gate = threading.Event()
        fake.open = lambda target: gate.wait(1) or fake.calls.append(("open", target))
        pc.submit("a", PC.parse({"action": "open", "open": "x"}, "k"))  # worker busy here
        pc.submit("b", PC.parse({"action": "next_track"}, "k"))         # waits in the queue
        pc.set_app_on(False)
        gate.set()
        time.sleep(0.15)
        self.assertNotIn(("press", (0xB0,)), fake.calls)

    def test_config(self):
        self.assertTrue(B.parse_config({}).pc_keys)
        self.assertFalse(B.parse_config({"bridge": {"pc_keys": False}}).pc_keys)
        with self.assertRaises(B.ConfigError):
            B.parse_config({"bridge": {"pc_keys": "no"}})
        self.assertTrue(B.pc_keys_from({}))
        self.assertTrue(B.pc_keys_from({"pc_keys": "off"}))  # not a bool: the default
        self.assertFalse(B.pc_keys_from({"pc_keys": False}))

    def test_a_layout_cant_turn_it_on(self):
        raw = {**RAW, "bridge": {"pc_keys": True}}
        lay = L.parse_layout(raw, "pc")
        self.assertNotIn("bridge", L.ha_tables(lay, "en"))  # host-only, never from a layout

    def test_watcher_applies_the_app_setting(self):
        import tempfile
        d = Path(tempfile.mkdtemp())
        f = d / "settings.json"
        f.write_text(json.dumps({"pc_keys": False}), encoding="utf-8")
        cfg = B.parse_config({"buttons": RAW["buttons"]})
        br = B.Bridge(cfg, B.Dispatcher(B.Mapper(cfg), None), use_adb=False)
        br.pc = PC.PcControl(lambda: {}, backend=FakePc())
        B.DeckSettingsWatcher(br, f, None).check()
        self.assertFalse(br.pc.enabled)

    def test_settings_file_key(self):
        from navdeck_host import settings as S
        self.assertTrue(S.Settings().pc_keys)
        self.assertTrue(S.Settings(pc_keys="x").validated().pc_keys)
        self.assertFalse(S.Settings(pc_keys=False).validated().pc_keys)


RAW = {"layout": {"rows": 1, "cols": 4}, "buttons": {
    "discord": {"row": 0, "col": 0, "icon": "forum", "type": "pc", "action": "open",
                "open": "discord://"},
    "mic": {"row": 0, "col": 1, "icon": "mic_off", "type": "pc", "action": "mic_mute"},
    "vol": {"row": 0, "col": 2, "icon": "volume_up", "type": "pc", "action": "volume_up",
            "steps": 2, "hold": {"type": "pc", "action": "volume_mute"}},
    "own": {"row": 0, "col": 3, "type": "pc", "action": "volume_mute",
            "state_entity": "input_boolean.x"}}}


class BridgeTests(unittest.TestCase):
    def cfg(self):
        return B.parse_config({"buttons": RAW["buttons"]})

    def test_layout_and_config(self):
        lay = L.parse_layout(RAW, "pc", icons={"forum", "mic_off", "volume_up"})
        self.assertEqual(lay.warnings, [])
        cfg = self.cfg()
        self.assertEqual(cfg.buttons["vol"].actions["hold"].describe(), "pc volume_mute")
        # lit from the PC: the mute keys without a state_entity of their own (tap only)
        self.assertEqual(B.pc_mute_buttons(cfg), {"mic": "mic"})
        with self.assertRaises(B.ConfigError):
            B.parse_config({"buttons": {"x": {"type": "pc", "action": "explode"}}})

    def test_dispatcher_routes_to_the_pc_not_ha(self):
        cfg = self.cfg()

        class NoHA:
            def call(self, action, ev):
                raise AssertionError("a PC key must not reach Home Assistant")
        disp = B.Dispatcher(B.Mapper(cfg), NoHA())
        got = []
        disp.pc = lambda ev, a: got.append((ev.button, ev.event, a.pc.action))
        disp.submit(B.Event("discord", "press"))
        disp.submit(B.Event("vol", "hold"))
        self.assertEqual(got, [("discord", "press", "open"), ("vol", "hold", "volume_mute")])
        self.assertTrue(disp.q.empty())

    def test_change_view_keeps_the_rest(self):
        cfg = self.cfg()
        br = B.Bridge(cfg, B.Dispatcher(B.Mapper(cfg), None), use_adb=False)
        br.set_view({("tile", "t"): "19°"})
        pc = PC.PcControl(lambda: {"mic": "mic"}, backend=FakePc())
        pc.muted["mic"] = True
        br.change_view(pc.overlay)
        self.assertEqual(br._view, {("tile", "t"): "19°", ("state", "mic"): True})

    def test_demo_only_says_it(self):
        demo = E.Demo(self.cfg())
        res = demo.press("discord")
        self.assertEqual(res.outcome, "pc")
        self.assertEqual(E.describe_call(res.call, lambda k, **f: f"{k}:{f}"),
                         "ed_would_pc:{'what': 'pc open discord://'}")

    def test_schema_knows_pc_keys(self):
        schema = L.json_schema()
        props = schema["properties"]["buttons"]["additionalProperties"]["properties"]
        self.assertIn("pc", props["type"]["enum"])
        self.assertEqual(props["action"]["enum"], list(PC.ACTIONS))


sys.path.insert(0, str(HERE))
from test_host import HostCase  # noqa: E402


class HostSettingTests(HostCase):
    def test_the_app_saves_the_switch_where_the_bridge_reads_it(self):
        self.assertTrue(self.ok("GET", "settings")["pc_keys"])
        self.ok("PUT", "settings", {"pc_keys": False})
        self.assertIs(json.loads(self.paths.settings_file.read_text("utf-8"))["pc_keys"], False)
        self.assertFalse(B.pc_keys_from(json.loads(self.paths.settings_file.read_text("utf-8"))))


@unittest.skipUnless(sys.platform == "win32", "Core Audio is Windows only")
class WindowsAudioTests(unittest.TestCase):
    """The vtable calls themselves: a bool, or Unsupported on a PC without that device
    (a CI runner). A wrong slot or GUID would crash or raise something else."""

    def test_get_mute_answers(self):
        be = PC.WindowsBackend()
        be.init_thread()
        for dev in ("speakers", "mic"):
            try:
                self.assertIsInstance(be.get_mute(dev), bool)
            except PC.Unsupported:
                pass


if __name__ == "__main__":
    unittest.main()
