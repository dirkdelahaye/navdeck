"""The Windows app's API host (navdeck_host): security, every endpoint, the poll loop.

Run from the bridge/ folder:  python -m unittest discover -s tests -v

Fixtures only: a temp runtime folder, a fixture bridge.toml (test_layouts.FixtureHost) with a
temp copy of tests/fixtures/layouts, a fake supervisor (no bridge is ever started) and a fake
HA (urlopen). The server runs on 127.0.0.1 port 0.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_layouts import FIXTURE_LAYOUTS, FixtureHost, quiet_logs  # noqa: E402

import dpapi  # noqa: E402
import i18n  # noqa: E402
import layouts as L  # noqa: E402
from navdeck_host import core as C  # noqa: E402
from navdeck_host.server import ApiServer  # noqa: E402

TOKEN = "t" * 32


class FakeSupervisor:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.proc = SimpleNamespace(pid=4242)
        self.started_at = 0.0
        self.why: str | None = None
        self.up = True

    def start(self): self.calls.append("start")
    def stop(self): self.calls.append("stop")
    def restart(self): self.calls.append("restart")
    def running(self): return self.up
    def describe(self): return self.why


class FakeResponse:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeHA:
    """urlopen for HA's REST API; records every request."""

    def __init__(self) -> None:
        self.requests: list = []
        self.fail: Exception | None = None
        self.states = [
            {"entity_id": "light.kitchen", "state": "on",
             "attributes": {"friendly_name": "Kitchen light"}},
            {"entity_id": "sensor.temp", "state": "21.5",
             "attributes": {"friendly_name": "Temperature"}},
        ]

    def __call__(self, req, timeout=None, context=None):
        self.requests.append(req)
        if self.fail:
            raise self.fail
        path = req.full_url.split("8123", 1)[1]
        if path == "/api/":
            return FakeResponse({"message": "API running."})
        if path == "/api/config":
            return FakeResponse({"version": "2026.11.0"})
        if path == "/api/states":
            return FakeResponse(self.states)
        if path == "/api/services":
            return FakeResponse([{"domain": "light", "services": {
                "toggle": {"name": "Toggle"}, "turn_on": {"name": "Turn on"}}}])
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)


def status_doc(now: float, **kw) -> dict:
    st = {"ts": now, "pid": os.getpid(), "link": True, "ha": "ok",
          "deck": {"sounds": ["notifications/Altair.ogg", "ui/Tick.ogg"],
                   "sound_defaults": {"notify_sound": "notifications/Altair.ogg",
                                      "click_sound": "ui/Tick.ogg"},
                   "build": {"commit": "abc1234567", "time": "2026-11-29T10:00:00Z"}},
          "devices": {"bureau": {"link": True, "layout": "alpha", "rev": "r1",
                                 "power": {"on_battery": False, "level": 87, "live": True},
                                 "screen": {"level": 100, "bright": 80},
                                 "volume": {"level": 55}}}}
    if "link" in kw and "devices" not in kw:  # one deck: the bridge writes both in step
        st["devices"]["bureau"]["link"] = kw["link"]
    st.update(kw)
    return st


class HostCase(unittest.TestCase):
    """A Host on fixtures, plus a running ApiServer."""

    mode = "own"

    def setUp(self):
        quiet_logs()
        i18n.set_language("en")
        self.addCleanup(i18n.set_language, i18n.DEFAULT_LANG)  # other test files expect it
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.lay_dir = root / "layouts"
        shutil.copytree(FIXTURE_LAYOUTS, self.lay_dir)
        self.fx = FixtureHost({"bureau": {"serial": "SER1", "port": 7070, "layout": "alpha"}},
                              layouts_dir=self.lay_dir)
        self.addCleanup(self.fx.close)
        self.paths = C.Paths(root / "rt", root / "roaming" / "settings.json", self.fx.path,
                             L.DEFAULT_ICONS_DIR)
        self.paths.runtime_dir.mkdir(parents=True)
        self.paths.settings_file.parent.mkdir(parents=True)
        self.paths.settings_file.write_text('{"language": "en"}', encoding="utf-8")
        self.now = 1_000_000.0
        self.mono = 100.0
        self.sup = FakeSupervisor()
        self.ha = FakeHA()
        self.host = C.Host(self.paths, mode=self.mode, supervisor=self.sup,
                           clock=lambda: self.now, monotonic=lambda: self.mono,
                           main_head=lambda: "abc1234567", same_app=lambda c: True,
                           urlopen=self.ha)
        self.server = ApiServer(self.host, TOKEN)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def write_status(self, **kw) -> dict:
        st = status_doc(self.now, **kw)
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        return st

    def req(self, method, path, body=None, *, token=TOKEN, headers=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}"}
        if token is not None:
            h["Authorization"] = f"Bearer {token}"
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        c.request(method, "/v1/" + path, body=data, headers=h)
        r = c.getresponse()
        payload = r.read()
        c.close()
        ctype = r.getheader("Content-Type", "")
        return r.status, (json.loads(payload) if "json" in ctype else payload)

    def ok(self, method, path, body=None):
        status, out = self.req(method, path, body)
        self.assertEqual(status, 200, out)
        return out


# --------------------------------------------------------------------------------------------

class SecurityTests(HostCase):
    def test_health_with_token(self):
        self.assertEqual(self.ok("GET", "health")["mode"], "own")

    def test_no_or_wrong_token(self):
        self.assertEqual(self.req("GET", "health", token=None)[0], 401)
        self.assertEqual(self.req("GET", "health", token="x" * 32)[0], 401)

    def test_foreign_host_header(self):
        s, out = self.req("GET", "health", headers={"Host": "evil.example:80"})
        self.assertEqual((s, out["error"]["code"]), (403, "bad_host"))
        self.assertEqual(self.req("GET", "health",
                                  headers={"Host": f"localhost:{self.port}"})[0], 200)

    def test_any_origin_refused(self):
        s, _ = self.req("GET", "health", headers={"Origin": "http://127.0.0.1"})
        self.assertEqual(s, 403)

    def test_body_cap(self):
        s, out = self.req("POST", "layouts/edit", raw=b"{}",
                          headers={"Content-Length": str(2 * 1024 * 1024 + 1)})
        self.assertEqual((s, out["error"]["code"]), (413, "too_large"))

    def test_not_found_and_method(self):
        self.assertEqual(self.req("GET", "nope")[0], 404)
        self.assertEqual(self.req("POST", "status", {})[0], 405)

    def test_bad_json(self):
        s, out = self.req("PUT", "settings", raw=b"{nope")
        self.assertEqual((s, out["error"]["code"]), (400, "bad_json"))
        s, out = self.req("PUT", "settings", [1, 2])
        self.assertEqual(s, 400)

    def test_short_token_refused(self):
        with self.assertRaises(ValueError):
            ApiServer(self.host, "short")

    def test_binds_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_api_file_roundtrip(self):
        p = self.paths.api_file
        self.assertTrue(C.write_api_file(p, "http://127.0.0.1:1", TOKEN, 123, alive=lambda _: True))
        # a second host leaves a live host's file alone, but replaces a dead one's
        self.assertFalse(C.write_api_file(p, "http://127.0.0.1:2", TOKEN, 456, alive=lambda _: True))
        self.assertEqual(json.loads(p.read_text())["pid"], 123)
        self.assertTrue(C.write_api_file(p, "http://127.0.0.1:2", TOKEN, 456, alive=lambda _: False))
        C.write_api_file(p, "http://127.0.0.1:1", TOKEN, 123, alive=lambda _: False)
        self.assertEqual(json.loads(p.read_text())["token"], TOKEN)
        C.remove_api_file(p, 999)  # someone else's: kept
        self.assertTrue(p.exists())
        C.remove_api_file(p, 123)
        self.assertFalse(p.exists())


class StatusTests(HostCase):
    def test_green_with_details(self):
        self.write_status()
        self.host.poll_once()
        st = self.ok("GET", "status")
        self.assertEqual((st["state"], st["detail"]),
                         ("green", "deck connected · Home Assistant ok"))
        self.assertEqual(st["volume"], 55)
        self.assertEqual(st["brightness"], 80)
        self.assertIn("USB power, 87 %", st["power_line"])
        self.assertEqual(st["bridge"], {"mode": "own", "running": True, "pid": 4242,
                                        "uptime_s": 100.0, "why": None})
        self.assertEqual(st["decks"][0]["name"], "bureau")
        self.assertEqual(st["decks"][0]["volume"], 55)
        self.assertFalse(st["build"]["differs"])

    def test_unplugged_second_deck_is_not_a_fault(self):
        # one USB cable, two decks: the connected one is healthy, the other simply unplugged
        devs = status_doc(self.now)["devices"]
        devs["bureau"]["link"] = False
        devs["desirez"] = {"link": True, "ha": "ok", "layout": "alpha"}
        self.write_status(link=False, devices=devs)  # top level = the first deck
        self.host.poll_once()
        st = self.ok("GET", "status")
        self.assertEqual(st["state"], "green")
        by = {d["name"]: d for d in st["decks"]}
        self.assertEqual((by["bureau"]["link"], by["desirez"]["link"]), (False, True))
        self.assertEqual(by["desirez"]["ha"], "ok")
        devs["desirez"]["ha"] = "down"  # a real problem on the connected deck still shows
        self.write_status(link=False, devices=devs)
        self.host.poll_once()
        self.host.poll_once()
        self.assertEqual(self.ok("GET", "status")["state"], "amber")

    def test_deck_names_are_display_only(self):
        self.ok("PUT", "settings", {"deck_names": {"bureau": "  Bureau TomTom ", "x": "  "}})
        self.assertEqual(self.ok("GET", "settings")["deck_names"], {"bureau": "Bureau TomTom"})
        self.write_status()
        d = self.ok("GET", "status")["decks"][0]
        self.assertEqual((d["name"], d["label"]), ("bureau", "Bureau TomTom"))
        self.assertEqual(self.req("PUT", "settings", {"deck_names": "nope"})[0], 200)
        self.assertEqual(self.ok("GET", "settings")["deck_names"], {})  # bad value -> none

    def two_decks(self):
        devs = status_doc(self.now)["devices"]
        self.fx.path.write_text(self.fx.path.read_text(encoding="utf-8") +
                                '\n# the phone\n[devices.desirez]\nport = 7071\n'
                                'layout = "alpha"\n', encoding="utf-8")
        local = self.fx.path.with_name("bridge.local.toml")
        local.write_text('[devices.desirez]\nserial = "S2"\n', encoding="utf-8")
        self.write_status(devices=devs)  # desirez enabled but never seen: absent
        return local

    def test_disable_enable_delete_deck(self):
        local = self.two_decks()
        out = self.ok("POST", "decks/desirez/enabled", {"enabled": False})
        self.assertEqual(out, {"ok": True, "restarted": True})
        self.assertEqual(self.sup.calls[-1], "restart")
        self.assertIn("enabled = false", local.read_text(encoding="utf-8"))
        self.assertNotIn("enabled", self.fx.path.read_text(encoding="utf-8"))  # shared file
        decks = self.ok("GET", "status")["decks"]
        self.assertEqual([(d["name"], d.get("disabled", False)) for d in decks],
                         [("bureau", False), ("desirez", True)])
        # the last enabled deck: refused, unless the app asked twice
        st, err = self.req("POST", "decks/bureau/enabled", {"enabled": False})
        self.assertEqual((st, err["error"]["code"]), (409, "last_deck"))
        st, err = self.req("DELETE", "decks/bureau")
        self.assertEqual((st, err["error"]["code"]), (409, "last_deck"))
        self.ok("POST", "decks/desirez/enabled", {"enabled": True})
        self.assertNotIn("enabled", local.read_text(encoding="utf-8"))
        self.assertEqual(self.req("POST", "decks/nope/enabled", {"enabled": True})[0], 404)
        self.assertEqual(self.req("POST", "decks/desirez/enabled", {"enabled": 0})[0], 400)
        # delete: gone from both files and from the display names; the rest stays
        self.ok("PUT", "settings", {"deck_names": {"desirez": "Desire Z", "bureau": "B"}})
        self.ok("DELETE", "decks/desirez")
        main = self.fx.path.read_text(encoding="utf-8")
        self.assertNotIn("desirez", main.replace("# the phone", ""))
        self.assertIn("[devices.bureau]", main)
        self.assertIn("# the phone", main)  # comments stay
        self.assertNotIn("desirez", local.read_text(encoding="utf-8"))
        self.assertEqual(self.ok("GET", "settings")["deck_names"], {"bureau": "B"})
        self.assertEqual(self.req("DELETE", "decks/desirez")[0], 404)
        self.ok("DELETE", "decks/bureau?force=1")  # with the warning confirmed
        self.assertNotIn("[devices.bureau]", self.fx.path.read_text(encoding="utf-8"))

    def test_missing_file_and_supervisor_reason(self):
        self.sup.up = False
        self.sup.why = "bridge stopped (code 3), restarting in 4 s"
        self.host.poll_once()
        st = self.ok("GET", "status")
        self.assertEqual((st["state"], st["detail"]), ("red", self.sup.why))

    def test_debounce_and_toasts(self):
        self.write_status()
        self.host.poll_once()  # first state: shown, never notified
        self.mono += 20  # past the quiet period
        self.write_status(ha="down")
        self.host.poll_once()  # candidate
        self.assertEqual(self.host.current.state, "green")
        self.host.poll_once()  # held two polls: switch + toast
        self.assertEqual(self.host.current.state, "amber")
        evs = self.ok("GET", "events?after=0")["events"]
        toasts = [e for e in evs if e["kind"] == "toast"]
        self.assertEqual(len(toasts), 1)
        self.assertEqual(toasts[0]["severity"], "amber")
        self.assertEqual(toasts[0]["action"], "show_deck")

    def test_build_toast_can_be_switched_off(self):
        self.ok("PUT", "settings", {"notify_build": False})
        self.host._main_head_fn = lambda: "fffffff000"
        self.host._same_app_fn = lambda c: False
        self.mono += 20
        self.write_status()
        self.host.poll_once()
        self.host.poll_once()
        actions = [e["action"] for e in self.host.events.items if e["kind"] == "toast"]
        self.assertNotIn("install_update", actions)
        self.assertTrue(self.ok("GET", "status")["build"]["differs"])  # still shown, just no toast
        self.assertEqual(self.req("PUT", "settings", {"notify_build": "x"})[0], 200)
        self.assertTrue(self.ok("GET", "settings")["notify_build"])  # bad value -> default

    def test_token_problem_toast_once_even_while_quiet(self):
        self.write_status(ha="auth", token_file="C:/x/ha_token")
        self.host.poll_once()
        self.host.poll_once()
        toasts = [e for e in self.host.events.items if e["kind"] == "toast"]
        self.assertEqual(len(toasts), 1)
        self.assertEqual(toasts[0]["action"], "replace_token")

    def test_battery_toasts_and_no_build_toast(self):
        self.host._main_head_fn = lambda: "fffffff000"
        self.host._same_app_fn = lambda c: False
        self.mono += 20
        st = self.write_status()
        st["devices"]["bureau"]["power"] = {"on_battery": True, "level": 15, "live": True}
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        self.host.poll_once()
        self.host.poll_once()
        actions = [e["action"] for e in self.host.events.items if e["kind"] == "toast"]
        self.assertEqual(actions.count("install_update"), 0)  # J16: no out-of-date toast
        self.assertEqual(actions.count("show_deck"), 2)  # on battery + low

    def test_events_long_poll_wakes(self):
        last = self.ok("GET", "events?after=0")["last"]
        threading.Timer(0.2, lambda: self.host.events.push("x")).start()
        t0 = time.monotonic()
        out = self.ok("GET", f"events?after={last}&wait=5")
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual([e["kind"] for e in out["events"]], ["x"])

    def test_restart(self):
        self.ok("POST", "bridge/restart", {})
        self.assertEqual(self.sup.calls[-1], "restart")


class AttachTests(HostCase):
    mode = "attach"

    def test_attach_never_restarts(self):
        s, out = self.req("POST", "bridge/restart", {})
        self.assertEqual((s, out["error"]["code"]), (409, "attached"))
        self.assertEqual(self.sup.calls, [])

    def test_auto_attaches_to_a_live_bridge(self):
        st = self.write_status()
        st["pid"] = os.getppid()  # a live process that isn't us
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        h = C.Host(self.paths, mode="auto", supervisor=self.sup, clock=lambda: self.now)
        self.assertEqual(h.mode, "attach")
        st["ts"] = self.now - 60  # stale: run our own
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        h = C.Host(self.paths, mode="auto", supervisor=self.sup, clock=lambda: self.now)
        self.assertEqual(h.mode, "own")

    def test_pid_alive(self):
        self.assertTrue(C.pid_alive(os.getpid()))
        self.assertFalse(C.pid_alive(0))
        self.assertFalse(C.pid_alive(True))


class SettingsTests(HostCase):
    def test_get_defaults(self):
        s = self.ok("GET", "settings")
        self.assertEqual(s["notify"], "problems")
        self.assertNotIn("autostart", s)
        self.assertEqual(s["config_default"], str(self.fx.path))

    def test_put_partial_and_clamped(self):
        s = self.ok("PUT", "settings", {"backlight_dim": 300, "notify": "all"})
        self.assertEqual((s["backlight_dim"], s["notify"]), (100, "all"))
        saved = json.loads(self.paths.settings_file.read_text())
        self.assertEqual(saved["backlight_dim"], 100)
        self.assertEqual(self.sup.calls, [])  # no restart for these

    def test_unknown_key(self):
        s, out = self.req("PUT", "settings", {"nope": 1})
        self.assertEqual((s, out["error"]["code"]), (400, "unknown_key"))

    def test_language_switch(self):
        self.write_status()
        self.host.poll_once()
        self.ok("PUT", "settings", {"language": "nl"})
        self.assertEqual(i18n.language(), "nl")
        self.assertEqual(self.ok("GET", "status")["detail"],
                         i18n.tr("st_ha_ok", "nl", dot="·"))
        self.assertTrue(any(e["kind"] == "language" for e in self.host.events.items))

    def test_bridge_args_restart(self):
        self.ok("PUT", "settings", {"bridge_args": "--dry-run"})
        self.assertEqual(self.sup.calls, ["restart"])

    def test_autostart_is_not_a_host_setting(self):
        # the Windows app owns the Run key (NavDeck.Core.Autostart); the host refuses the key
        self.assertEqual(self.req("PUT", "settings", {"autostart": True})[0], 400)


class DeckRequestTests(HostCase):
    def test_sounds(self):
        self.write_status()
        out = self.ok("GET", "sounds")
        ch = out["pickers"]["notify_sound"]["choices"]
        self.assertEqual(ch[0]["id"], "")
        self.assertEqual(ch[1]["id"], "notifications/Altair.ogg")
        self.assertEqual(out["note"], "")

    def test_haptics_switch_only_for_a_deck_that_can_vibrate(self):
        self.write_status()  # a deck that doesn't report caps.haptics (the NAV4, older apps)
        self.assertEqual(self.ok("GET", "sounds")["haptics"], {"available": False, "on": True})
        st = status_doc(self.now)
        st["deck"]["haptics"] = True
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        self.ok("PUT", "settings", {"haptics": False})
        self.assertEqual(self.ok("GET", "sounds")["haptics"], {"available": True, "on": False})
        self.assertIs(json.loads(self.paths.settings_file.read_text("utf-8"))["haptics"], False)

    def test_sounds_without_deck(self):
        self.assertEqual(self.ok("GET", "sounds")["note"], i18n.tr("snd_no_list"))

    def test_no_link(self):
        self.write_status(link=False)
        s, out = self.req("POST", "deck/sound", {"sound": "ui/Tick.ogg", "key": "click_sound"})
        self.assertEqual((s, out["error"]["code"]), (409, "no_link"))
        self.assertFalse(self.paths.play_request.exists())

    def test_requests_merge(self):
        self.write_status()
        self.ok("POST", "deck/sound", {"sound": "", "key": "click_sound"})
        self.ok("POST", "deck/volume", {"level": 140})
        self.ok("POST", "deck/wake", {})
        req = json.loads(self.paths.play_request.read_text())
        self.assertEqual(req["sound"], "ui/Tick.ogg")  # "" = the deck's default
        self.assertEqual(req["volume"], 100)
        self.assertEqual(req["backlight"], {"level": None})

    def test_camera_request(self):
        self.write_status()
        self.ok("POST", "deck/camera", {"camera": "garage", "device": "bureau"})
        req = json.loads(self.paths.play_request.read_text())
        self.assertEqual((req["camera"], req["device"]), ("garage", "bureau"))
        self.assertEqual(self.req("POST", "deck/camera", {"camera": "../x"})[0], 400)
        self.assertEqual(self.ok("GET", "cameras"), {"cameras": []})

    def test_stale_request_not_merged(self):
        self.write_status()
        self.paths.play_request.write_text(json.dumps({"sound": "x", "ts": self.now - 60}))
        self.ok("POST", "deck/volume", {"level": 30})
        self.assertNotIn("sound", json.loads(self.paths.play_request.read_text()))

    def test_brightness_is_a_setting(self):
        self.assertEqual(self.ok("POST", "deck/brightness", {"level": 5})["level"], 10)
        self.assertEqual(json.loads(self.paths.settings_file.read_text())["backlight_bright"],
                         10)

    def test_bad_level(self):
        self.write_status()
        self.assertEqual(self.req("POST", "deck/volume", {"level": "x"})[0], 400)
        self.assertEqual(self.req("POST", "deck/volume", {"level": True})[0], 400)


class ConfigTests(HostCase):
    def test_get(self):
        out = self.ok("GET", "config/homeassistant")
        self.assertEqual(out["values"], {"url": "http://ha.example:8123/"})
        self.assertEqual(out["token"]["source"], "none")
        self.assertEqual(self.ok("GET", "config/voice")["values"], {})

    def test_put_keeps_rest_and_restarts(self):
        before = self.fx.path.read_text()
        self.ok("PUT", "config/voice", {"values": {"mic_gain": 40, "pipeline": "p1"}})
        raw = tomllib.loads(self.fx.path.read_text())
        self.assertEqual(raw["voice"], {"mic_gain": 40, "pipeline": "p1"})
        self.assertEqual(raw["devices"]["bureau"]["serial"], "SER1")
        self.assertIn(before.split("[homeassistant]")[0], self.fx.path.read_text())
        self.assertEqual(self.sup.calls, ["restart"])

    def test_validation(self):
        for body in ({"mic_gain": 99}, {"mic_gain": "4"}, {"enabled": 1}, {"what": 1},
                     {"tts_format": "aac"}):
            with self.subTest(body=body):
                s, _ = self.req("PUT", "config/voice", {"values": body})
                self.assertEqual(s, 400)
        s, _ = self.req("PUT", "config/homeassistant", {"values": {"url": "ftp://x"}})
        self.assertEqual(s, 400)

    def test_token_written_to_file_never_returned(self):
        out = self.ok("PUT", "config/homeassistant", {"values": {"token": "abc.def-123"}})
        self.assertNotIn("abc.def-123", json.dumps(out))
        p = self.paths.default_token_file
        # encrypted for this Windows user (J26); plain elsewhere
        self.assertEqual(dpapi.decode(p.read_text()), "abc.def-123")
        self.assertEqual(dpapi.is_encrypted(p.read_text()), dpapi.available())
        if dpapi.available():
            self.assertNotIn("abc.def-123", p.read_text())
        self.assertEqual(out["token"], {"source": "file", "path": str(p), "present": True,
                                        "encrypted": dpapi.available()})
        self.assertNotIn("abc.def-123", self.fx.path.read_text())

    def test_token_with_spaces_refused(self):
        s, _ = self.req("PUT", "config/homeassistant", {"values": {"token": "a b"}})
        self.assertEqual(s, 400)

    def test_ha_test_ok_and_failures(self):
        self.ok("PUT", "config/homeassistant", {"values": {"token": "tok"}})
        out = self.ok("POST", "config/homeassistant/test", {})
        self.assertEqual((out["ok"], out["version"]), (True, "2026.11.0"))
        self.assertEqual(self.ha.requests[0].get_header("Authorization"), "Bearer tok")
        self.ha.fail = urllib.error.HTTPError("u", 401, "no", {}, None)
        out = self.ok("POST", "config/homeassistant/test", {})
        self.assertEqual((out["ok"], out["code"]), (False, "ha_auth"))
        self.ha.fail = urllib.error.URLError("refused")
        self.assertEqual(self.ok("POST", "config/homeassistant/test", {})["code"],
                         "ha_unreachable")

    def test_ha_test_without_token(self):
        os.environ.pop("HA_TOKEN", None)
        out = self.ok("POST", "config/homeassistant/test", {})
        self.assertEqual((out["ok"], out["code"]), (False, "no_token"))

    def test_pickers(self):
        self.ok("PUT", "config/homeassistant", {"values": {"token": "tok"}})
        ents = self.ok("GET", "ha/entities?q=kitch")["entities"]
        self.assertEqual([e["entity_id"] for e in ents], ["light.kitchen"])
        svcs = self.ok("GET", "ha/services?q=turn")["services"]
        self.assertEqual(svcs, [{"service": "light.turn_on", "name": "Turn on"}])
        n = len(self.ha.requests)
        self.ok("GET", "ha/entities?q=temp")  # cached
        self.assertEqual(len(self.ha.requests), n)

    def test_missing_config(self):
        self.fx.path.unlink()
        s, out = self.req("GET", "config/voice")
        self.assertEqual((s, out["error"]["code"]), (404, "no_config"))


class FilesTests(HostCase):
    def test_paths(self):
        out = self.ok("GET", "paths")
        self.assertEqual(out["config"], str(self.fx.path))
        self.assertEqual(out["layouts_dir"], str(self.lay_dir))

    def test_logs_parse_filter_search(self):
        self.paths.bridge_log.write_text(
            "\n--- 2026-11-30 10:00:00 starting bridge ---\n"
            '2026-11-30T10:00:01.123 INFO    link up device=bureau port=7070\n'
            '2026-11-30T10:00:02.000 WARNING ha slow ms=900 note="a b"\n'
            "2026-11-30T10:00:03.000 ERROR   boom\n"
            "Traceback (most recent call last):\n", encoding="utf-8")
        out = self.ok("GET", "logs?name=bridge&lines=10")["entries"]
        e = out[2]
        self.assertEqual((e["level"], e["msg"]), ("INFO", "link up"))
        self.assertEqual(e["fields"], {"device": "bureau", "port": "7070"})
        self.assertEqual(out[3]["fields"]["note"], "a b")
        warn = self.ok("GET", "logs?level=warning")["entries"]
        self.assertEqual([x["msg"] for x in warn],
                         ["ha slow", "boom", "Traceback (most recent call last):"])
        self.assertEqual(len(self.ok("GET", "logs?q=BOOM")["entries"]), 1)
        self.assertEqual(self.req("GET", "logs?name=etc")[0], 400)

    def test_decks(self):
        self.write_status()
        d = self.ok("GET", "decks")["decks"]
        self.assertEqual([x["name"] for x in d], ["bureau"])
        self.assertEqual(d[0]["layout"], "alpha")
        self.assertEqual(d[0]["caps"]["screen"], [480, 272])
        self.assertTrue(d[0]["status"]["link"])

    def test_icons(self):
        icons = self.ok("GET", "icons")["icons"]
        self.assertIn("lightbulb", icons)
        s, png = self.req("GET", "icons/lightbulb.png")
        self.assertEqual((s, png[:4]), (200, b"\x89PNG"))
        self.assertEqual(self.req("GET", "icons/nope_nope.png")[0], 404)


class LayoutTests(HostCase):
    def test_list_and_get(self):
        ids = [x["id"] for x in self.ok("GET", "layouts")["layouts"]]
        self.assertEqual(ids, ["alpha", "beta"])
        lay = self.ok("GET", "layouts/alpha")
        self.assertEqual(lay["raw"]["layout"]["rows"], 3)
        self.assertEqual(lay["decks"], ["bureau"])
        self.assertEqual(self.req("GET", "layouts/zeta")[0], 404)

    def test_edit_ops(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.ok("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "set_item", "group": "tiles", "id": "t_new",
             "values": {"label.en": "New", "entity": "sensor.x", "row": "2", "col": "4"}},
            {"op": "move", "id": "t_temp", "row": 0, "col": 4},
            {"op": "set_field", "key": "title", "value": {"en": "A2", "nl": "A2"}},
            {"op": "unique_id", "base": "t_new"}]})
        self.assertEqual(out["raw"]["tiles"]["t_new"]["entity"], "sensor.x")
        self.assertEqual(out["raw"]["tiles"]["t_temp"]["col"], 4)
        self.assertEqual(out["unique_id"], "t_new_2")
        s, err = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "move", "id": "t_temp", "row": 9, "col": 0}]})
        self.assertEqual((s, err["error"]["code"]), (422, "bad_edit"))
        s, _ = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw,
                                                 "ops": [{"op": "zap"}]})
        self.assertEqual(s, 400)

    def test_set_grid(self):
        """The editor's Rows x Columns (GridResize.Ops): keys outside go first, then the size;
        the result checks clean and saves rows/cols."""
        import layouts as L
        raw = self.ok("GET", "layouts/alpha")["raw"]
        rows, cols = 2, 2
        outside = [i for g in ("tiles", "buttons", "pickers") for i, t in (raw.get(g) or {}).items()
                   if "row" in t and (t["row"] >= rows or t["col"] >= cols)]
        self.assertTrue(outside)
        ops = [{"op": "delete", "id": i} for i in outside] + [
            {"op": "set_grid", "rows": rows, "cols": cols}]
        out = self.ok("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": ops})
        self.assertEqual((out["raw"]["layout"]["rows"], out["raw"]["layout"]["cols"]), (rows, cols))
        self.assertTrue(self.ok("POST", "layouts/check", {"id": "alpha", "raw": out["raw"]})["ok"])
        grown = self.ok("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "set_grid", "rows": 4, "cols": 6}]})["raw"]
        self.assertTrue(self.ok("POST", "layouts/check", {"id": "alpha", "raw": grown})["ok"])
        for bad in ((0, 5), (3, L.MAX_GRID + 1)):
            s, _ = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
                {"op": "set_grid", "rows": bad[0], "cols": bad[1]}]})
            self.assertEqual(s, 400)
        # the app's NumberBoxes use the same bounds (apps/windows GridResize.Max)
        cs = (Path(__file__).resolve().parents[2] / "apps" / "windows" / "src" / "NavDeck.Core"
              / "GridResize.cs").read_text(encoding="utf-8")
        self.assertIn(f"Min = 1, Max = {L.MAX_GRID};", cs)

    def test_item_form(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.ok("POST", "layouts/item", {"id": "alpha", "raw": raw, "item": "b_light"})
        self.assertEqual(out["kind"], "button")
        self.assertEqual(out["values"]["service"], "light.toggle")
        self.assertEqual(out["values"]["label.nl"], "Licht")

    def test_check(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.ok("POST", "layouts/check", {"id": "alpha", "raw": raw, "deck": "bureau"})
        self.assertTrue(out["ok"])
        self.assertEqual(set(out["specs"]), {"en", "nl"})
        self.assertIsNotNone(out["text"])
        raw["tiles"]["t_temp"]["entity"] = "nodot"
        out = self.ok("POST", "layouts/check", {"id": "alpha", "raw": raw})
        self.assertFalse(out["ok"])
        self.assertTrue(any(i["level"] == "error" and i["item"] == "t_temp"
                            for i in out["issues"]))
        self.assertIn("items", out["loose_spec"])

    def test_save_and_new(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        raw["layout"]["rows"] = 3
        self.ok("POST", "layouts/save", {"id": "alpha", "raw": raw})
        new = self.ok("POST", "layouts/new", {"id": "gamma", "copy_of": "alpha"})
        self.assertEqual(self.req("POST", "layouts/new", {"id": "beta"})[0], 409)
        self.ok("POST", "layouts/save", {"id": "gamma", "raw": new["raw"], "new": True})
        self.assertTrue((self.lay_dir / "gamma.toml").exists())
        s, _ = self.req("POST", "layouts/save", {"id": "gamma", "raw": new["raw"], "new": True})
        self.assertEqual(s, 409)
        bad = dict(new["raw"], layout={"rows": 99, "cols": 1})
        self.assertEqual(self.req("POST", "layouts/save", {"id": "gamma", "raw": bad})[0], 422)
        self.assertEqual(self.req("POST", "layouts/save", {"id": "../x", "raw": {}})[0], 400)

    def test_deploy_job(self):
        pushed = []

        def push(cfg, msg, **kw):
            pushed.append(msg["layout"] if "layout" in msg else msg)
            return True, {"type": "hello"}, ""
        out = self.host.deploy({"layout": "beta", "deck": "bureau"}, push=push,
                               run=lambda fn: fn())
        job = self.ok("GET", f"jobs/{out['id']}")
        self.assertEqual(job["state"], "done", job["lines"])
        self.assertTrue(pushed)
        self.assertEqual(self.req("GET", "jobs/abc")[0], 404)
        self.assertEqual(self.req("POST", "deploy", {"layout": "beta"})[0], 400)


class FakeClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = []

    def call(self, action, ev):
        self.calls.append((action.domain, action.service))
        return 200


class FakeReader:
    def __init__(self, cfg):
        self.cfg = cfg

    def fetch(self, entity):
        return None if entity == "sensor.fixture_temp" else {"state": "on", "attributes": {}}


class DemoTests(HostCase):
    def load(self, **kw):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        self.clients = []

        def cf(cfg):
            c = FakeClient(cfg)
            self.clients.append(c)
            return c
        return self.host.demo_load({"id": "alpha", "raw": raw, "lang": "nl"},
                                   client_factory=cf, reader_factory=FakeReader), raw

    def test_load_and_press_looks_only(self):
        st, _ = self.load()
        self.assertTrue(st["ok"])
        self.assertEqual(st["light"], "green")
        self.assertIn("t_temp", st["view"]["tiles"])
        out = self.ok("POST", "demo/press", {"button": "b_light"})
        self.assertEqual(out["outcome"], "preview")
        self.assertEqual(out["call"]["service"], "toggle")
        self.assertTrue(out["state"]["view"]["states"]["b_light"])
        self.assertIn("light.toggle", out["state"]["log"][-1]["text"])
        self.assertEqual(self.clients, [])  # looks only never creates a client

    def test_live_needs_confirm(self):
        self.load()
        s, out = self.req("POST", "demo/live", {"on": True})
        self.assertEqual((s, out["error"]["code"]), (428, "confirm"))
        st = self.ok("POST", "demo/live", {"on": True, "confirm": True})
        self.assertTrue(st["live"])
        out = self.ok("POST", "demo/press", {"button": "b_light"})
        self.assertEqual((out["outcome"], out["status"]), ("sent", 200))
        self.assertEqual(self.clients[0].calls, [("light", "toggle")])
        st = self.ok("POST", "demo/poll", {})
        self.assertIn("sensor.fixture_temp", st["unknown"])
        self.assertFalse(self.ok("POST", "demo/live", {"on": False})["live"])

    def test_invalid_layout_keeps_last_valid(self):
        _, raw = self.load()
        raw["tiles"]["t_temp"]["entity"] = "nodot"
        st = self.host.demo_load({"id": "alpha", "raw": raw})
        self.assertFalse(st["ok"])
        self.assertTrue(st["stale"])
        self.assertIsNotNone(st["spec"])

    def test_reset_and_no_demo(self):
        self.assertEqual(self.req("GET", "demo")[0], 409)
        self.load()
        self.ok("POST", "demo/press", {"button": "b_light"})
        st = self.ok("POST", "demo/reset", {})
        self.assertEqual(st["log"], [])
        self.assertEqual(self.req("POST", "demo/press", {})[0], 400)

    def test_hold_and_confirm(self):
        _, raw = self.load()
        raw["buttons"]["b_light"]["hold"] = {"type": "service", "service": "light.turn_on",
                                             "confirm": True}
        self.assertTrue(self.host.demo_load({"id": "alpha", "raw": raw})["ok"])
        out = self.ok("POST", "demo/press", {"button": "b_light", "event": "hold"})
        self.assertEqual(out["outcome"], "unconfirmed")
        out = self.ok("POST", "demo/press", {"button": "b_light", "event": "hold",
                                             "confirmed": True})
        self.assertEqual((out["outcome"], out["button"], out["call"]["service"]),
                         ("preview", "b_light", "turn_on"))
        self.assertIn("b_light", out["state"]["log"][-1]["text"])
        self.assertEqual(self.req("POST", "demo/press", {"button": "b_light",
                                                         "event": "double"})[0], 400)
        st = self.ok("POST", "demo/note", {"text": "b_light: cancelled"})
        self.assertEqual(st["log"][-1]["text"], "b_light: cancelled")
        self.assertEqual(self.req("POST", "demo/note", {})[0], 400)

    def test_unknown_button(self):
        self.load()
        self.assertEqual(self.ok("POST", "demo/press", {"button": "zz"})["outcome"], "none")
        self.assertEqual(self.ok("POST", "demo/dimmer", {"button": "zz", "level": 3})["outcome"],
                         "none")
        self.assertEqual(self.req("POST", "demo/dimmer", {"button": "zz", "level": "3"})[0],
                         400)
        self.assertEqual(self.ok("POST", "demo/dimmer", {"button": "zz", "kelvin": 2700})
                         ["outcome"], "none")
        self.assertEqual(self.ok("POST", "demo/dimmer", {"button": "zz", "rgb": "#0a84ff"})
                         ["outcome"], "none")
        self.assertEqual(self.req("POST", "demo/dimmer", {"button": "zz", "kelvin": "warm"})[0],
                         400)
        self.assertEqual(self.req("POST", "demo/dimmer", {"button": "zz", "rgb": "blue"})[0],
                         400)


class LogLineTests(unittest.TestCase):
    def test_app_log_format(self):
        e = C.parse_log_line("2026-11-30 10:00:00,123 WARNING bridge exited code=1")
        self.assertEqual((e["level"], e["msg"], e["fields"]), ("WARNING", "bridge exited",
                                                               {"code": "1"}))

    def test_other_lines(self):
        self.assertEqual(C.parse_log_line("--- x ---")["level"], "")


if __name__ == "__main__":
    unittest.main()


try:
    import deckrender as _R  # noqa: F401
except ImportError:  # Pillow missing: the render tests are skipped
    _R = None


@unittest.skipIf(_R is None, "Pillow not installed")
class RenderTests(HostCase):
    def test_mirror_uses_the_bridges_view(self):
        st = self.write_status()
        st["devices"]["bureau"]["view"] = {"tiles": {"t_temp": "21.5°C"},
                                           "states": {"b_light": True}, "levels": {}}
        st["devices"]["bureau"]["ha"] = "ok"
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        s, png = self.req("GET", "render?deck=bureau&zoom=1")
        self.assertEqual((s, png[:4]), (200, b"\x89PNG"))
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(png))
        self.assertEqual(img.size, (480, 272))
        # same bytes as deckrender draws for that spec and view (one renderer)
        s2, png2 = self.req("GET", "render?deck=bureau&zoom=1")
        self.assertEqual(png, png2)
        st["devices"]["bureau"]["view"]["tiles"]["t_temp"] = "22.0°C"
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        self.assertNotEqual(self.req("GET", "render?deck=bureau&zoom=1")[1], png)

    def test_unknown_deck(self):
        self.write_status()
        self.assertEqual(self.req("GET", "render?deck=nope")[0], 404)

    def test_post_spec(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        spec = self.ok("POST", "layouts/check", {"id": "alpha", "raw": raw})["specs"]["en"]
        s, png = self.req("POST", "render", {"spec": spec, "zoom": 1, "light": "amber",
                                             "pressed": "b_light", "deck": "bureau"})
        self.assertEqual((s, png[:4]), (200, b"\x89PNG"))
        self.assertEqual(self.req("POST", "render", {"zoom": 1})[0], 400)


class DeckOffTests(HostCase):
    """POST deck/off: adb shell reboot -p from the host (fake runner), the bridge told, and
    no toasts for a deck switched off on purpose or while Windows shuts down."""

    def setUp(self):
        super().setUp()
        import bridge as B
        B._POWERED_OFF.clear()
        self.addCleanup(B._POWERED_OFF.clear)
        text = self.fx.path.read_text(encoding="utf-8").replace(
            "[bridge]\n", f"[bridge]\nadb_path = {json.dumps(sys.executable)}\n", 1)
        self.fx.path.write_text(text, encoding="utf-8")
        self.adb = []

        def runner(cmd, **kw):
            self.adb.append(cmd[1:])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        self.host.adb_runner = runner

    def test_off_runs_reboot_and_tells_the_bridge(self):
        out = self.ok("POST", "deck/off", {})
        self.assertTrue(out["ok"])
        self.assertEqual(self.adb[0][:6], ["-s", "SER1", "shell", "am", "start", "-a"])
        self.assertIn("android.intent.action.ACTION_REQUEST_SHUTDOWN", self.adb[0])
        req = json.loads(self.paths.play_request.read_text())
        self.assertEqual((req["deck_off"], req["done"]), (True, True))
        self.assertTrue(any(e["kind"] == "deck_off" for e in self.host.events.items))

    def test_unknown_deck(self):
        self.assertEqual(self.req("POST", "deck/off", {"deck": "nope"})[0], 404)

    def test_failed_deck_still_marked_as_before_but_not_a_rootless_one(self):
        denied = ("java.lang.SecurityException: Permission Denial: starting Intent { ... } "
                  "requires android.permission.SHUTDOWN")
        self.host.adb_runner = lambda cmd, **kw: SimpleNamespace(
            returncode=0, stderr="", stdout="Error: Activity not started")
        out = self.ok("POST", "deck/off", {})
        self.assertFalse(out["ok"])
        req = json.loads(self.paths.play_request.read_text())
        self.assertEqual(req["decks"], list(out["results"]))  # the TomTom's old behaviour
        self.assertIsNotNone(self.host.switched_off_at)
        self.paths.play_request.unlink()
        self.host.switched_off_at = None
        self.host.adb_runner = lambda cmd, **kw: SimpleNamespace(
            returncode=0, stderr="", stdout=denied)
        out = self.ok("POST", "deck/off", {})
        self.assertTrue(all(r.get("unsupported") for r in out["results"].values()))
        self.assertEqual(json.loads(self.paths.play_request.read_text())["decks"], [])
        self.assertIsNone(self.host.switched_off_at)

    def test_switched_off_is_quiet(self):
        self.write_status()
        self.host.poll_once()
        self.mono += 20
        self.ok("POST", "deck/off", {})
        self.write_status(link=False)
        for _ in range(3):
            self.host.poll_once()
        st = self.ok("GET", "status")
        self.assertEqual(st["kind"], "off")
        self.assertEqual(st["detail"], i18n.tr("app_deck_off_detail"))
        self.assertFalse([e for e in self.host.events.items if e["kind"] == "toast"])
        self.write_status()  # a link while it is still shutting down is not news
        self.host.poll_once()
        self.assertIsNotNone(self.host.switched_off_at)
        self.now += 100  # switched on again later: back to normal
        self.write_status()
        self.host.poll_once()
        self.assertIsNone(self.host.switched_off_at)

    def test_bridge_powered_off_flag_is_quiet_too(self):
        self.write_status()
        self.host.poll_once()
        self.mono += 20
        st = self.write_status(link=False)
        st["devices"]["bureau"]["powered_off"] = True
        st["devices"]["bureau"]["link"] = False
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        for _ in range(3):
            self.host.poll_once()
        self.assertEqual(self.host.current.kind, "off")
        self.assertFalse([e for e in self.host.events.items if e["kind"] == "toast"])

    def test_booting_after_off_is_quiet_and_says_so(self):
        self.write_status()
        self.host.poll_once()
        self.mono += 20
        self.ok("POST", "deck/off", {})
        self.now += 100  # switched on again with its power button: adb sees it, no hello yet
        st = self.write_status(link=False)
        st["devices"]["bureau"].update(link=False, powered_off=True, booting=True)
        self.paths.status_file.write_text(json.dumps(st), encoding="utf-8")
        for _ in range(3):
            self.host.poll_once()
        out = self.ok("GET", "status")
        self.assertEqual((out["state"], out["kind"]), ("amber", "booting"))
        self.assertEqual(out["title"], i18n.tr("title_booting"))
        self.assertTrue(out["decks"][0]["booting"])
        self.assertFalse([e for e in self.host.events.items if e["kind"] == "toast"])

    def test_shutdown_silences_everything(self):
        self.write_status()
        self.host.poll_once()
        self.mono += 20
        self.ok("POST", "deck/off", {"shutdown": True})
        self.write_status(ha="down")
        for _ in range(3):
            self.host.poll_once()
        self.assertFalse([e for e in self.host.events.items if e["kind"] == "toast"])


class InstallAndHistoryTests(HostCase):
    """POST deck/install runs deckapp.Installer as a job (a fake here: never a real adb, WSL
    or device lock), and deploys and installs land in history.json."""

    def setUp(self):
        super().setUp()
        self.host.lock_dir = Path(self.tmp.name) / "lock"
        self.made = []
        test = self

        class FakeInstaller:
            def __init__(self, plan, lock, say):
                self.plan, self.lock, self.say = plan, lock, say
                test.made.append(self)

            def run(self):
                self.say("building …")
                if test.fail:
                    import deckapp
                    raise deckapp.InstallError("build failed (exit 1)")
                return {"commit": "abcdef1234", "time": "2026-11-30T23:50:00Z"}

        self.fail = False
        self.host.installer_factory = FakeInstaller
        self.run_now = lambda fn: fn()

    def test_install_job_and_history(self):
        out = self.host.install({"deck": "bureau"}, run=self.run_now)
        job = self.ok("GET", f"jobs/{out['id']}")
        self.assertEqual((job["kind"], job["state"]), ("install", "done"))
        self.assertIn("building …", job["lines"])
        self.assertTrue(job["lines"][-1].startswith("done: bureau runs abcdef1234"))
        plan = self.made[0].plan
        self.assertEqual((plan.serial, plan.device, plan.build), ("SER1", "bureau", True))
        self.assertEqual(plan.status_files[0], self.paths.status_file)
        self.assertEqual(self.made[0].lock.path, Path(self.tmp.name) / "lock")
        hist = self.ok("GET", "history")["history"]
        self.assertEqual((hist[0]["kind"], hist[0]["ok"], hist[0]["deck"]), ("install", True, "bureau"))

    def test_install_failure_and_no_build(self):
        self.fail = True
        out = self.host.install({"deck": "bureau", "build": False}, run=self.run_now)
        job = self.host.job(out["id"])
        self.assertEqual(job["state"], "failed")
        self.assertIn("error: build failed (exit 1)", job["lines"])
        self.assertFalse(self.made[0].plan.build)
        self.assertFalse(self.host.history()[0]["ok"])

    def test_unknown_deck(self):
        s, out = self.req("POST", "deck/install", {"deck": "nope"})
        self.assertEqual((s, out["error"]["code"]), (422, "bad_deck"))

    def test_deploys_are_in_history_newest_first(self):
        def push(cfg, msg, **kw):
            return True, {"type": "hello"}, ""
        self.host.deploy({"layout": "beta", "deck": "bureau"}, push=push, run=self.run_now)
        self.now += 10
        self.host.deploy({"layout": "alpha", "deck": "bureau"}, push=push, run=self.run_now)
        hist = self.ok("GET", "history")["history"]
        self.assertEqual([h["layout"] for h in hist], ["alpha", "beta"])
        self.assertTrue(all(h["kind"] == "deploy" for h in hist))


class EventQueueTests(unittest.TestCase):
    def test_data_never_replaces_the_event_id(self):
        """A pushed "id" (a layout's, a camera's) once replaced the sequence number with a
        string, and every later /events poll failed comparing str and int."""
        from navdeck_host.core import EventQueue
        q = EventQueue()
        q.push("layout_saved", id="office")
        q.push("toast", ts="no", title="t")
        got, last = q.after(0)
        self.assertEqual([e["id"] for e in got], [1, 2])
        self.assertEqual([e["kind"] for e in got], ["layout_saved", "toast"])
        self.assertIsInstance(got[1]["ts"], float)
        self.assertEqual(q.after(1)[0][0]["title"], "t")
        self.assertEqual(last, 2)

# --------------------------------------------------------------------------------------------
class AiLayoutTests(HostCase):
    """J11 starter layout, J29 text check (layout_ai.py)."""

    def setUp(self):
        super().setUp()
        import fake_registry
        self.reads = 0

        def reader():
            self.reads += 1
            return fake_registry.registry()
        self.host.ha_registry_reader = reader
        self.ok("PUT", "config/homeassistant", {"values": {"token": "tok-secret-123"}})

    def test_areas(self):
        areas = self.ok("GET", "ha/areas")["areas"]
        self.assertEqual([a["name"] for a in areas], ["Garage", "Kitchen", "Living Room"])
        self.assertEqual({a["id"]: a["count"] for a in areas},
                         {"garage": 1, "kitchen": 7, "living_room": 4})
        self.ok("GET", "ha/areas")
        self.assertEqual(self.reads, 1)  # cached

    def test_starter(self):
        out = self.ok("POST", "layouts/starter", {"areas": ["kitchen"]})
        self.assertEqual((out["id"], out["rows"], out["cols"]), ("kitchen", 3, 5))
        self.assertFalse(out["exists"])
        self.assertTrue(out["text"].startswith("#:schema"))
        self.assertIn("light.kitchen", out["text"])
        pick = [c["id"] for c in out["candidates"] if c["kind"] == "light"]
        out = self.ok("POST", "layouts/starter", {"areas": ["kitchen"], "pick": pick,
                                                 "title": "Cook", "id": "cook"})
        self.assertEqual(set(out["raw"]["buttons"]), set(pick))
        self.assertEqual(out["raw"]["layout"]["title"], "Cook")
        # saved like any new layout
        self.ok("POST", "layouts/save", {"id": "cook", "raw": out["raw"], "new": True})
        self.assertTrue((self.lay_dir / "cook.toml").read_text(encoding="utf-8")
                        .startswith("#:schema "))
        again = self.ok("POST", "layouts/starter", {"areas": ["kitchen"], "title": "Cook"})
        self.assertEqual((again["id"], again["exists"]), ("cook_2", False))  # a free id
        self.assertEqual(self.req("POST", "layouts/starter", {"areas": []})[0], 400)
        self.assertEqual(self.req("POST", "layouts/starter",
                                  {"areas": ["kitchen"], "rows": 0})[0], 400)

    def test_starter_fits_the_deck(self):
        import bridge as B
        B.DeckStore(self.fx.store.path).update_deck("bureau", caps={"max_rows": 2, "max_cols": 4})
        out = self.ok("POST", "layouts/starter", {"areas": ["kitchen", "living_room"],
                                                 "deck": "bureau"})
        self.assertEqual((out["rows"], out["cols"]), (2, 4))
        placed = [i for g in ("tiles", "buttons") for i in out["raw"].get(g, {})]
        self.assertEqual(len(placed), 8)
        self.assertTrue(any(not c["checked"] for c in out["candidates"]))

    def test_text(self):
        self.ha.states += [{"entity_id": e, "state": "on", "attributes": {}} for e in (
            "input_text.fixture_notify", "sensor.fixture_temp", "climate.fixture",
            "light.fixture")]
        raw = self.ok("GET", "layouts/alpha")["raw"]
        text = self.ok("POST", "layouts/check", {"id": "alpha", "raw": raw})["text"]
        out = self.ok("POST", "layouts/text", {"id": "alpha", "text": text})
        self.assertTrue(out["ok"], out["problems"])
        self.assertEqual(out["raw"], raw)
        self.assertTrue(out["ha_checked"])
        bad = text.replace('state_entity = "light.fixture"', 'state_entity = "light.fixtur"')
        out = self.ok("POST", "layouts/text", {"id": "alpha", "text": bad, "deck": "bureau"})
        self.assertEqual(out["text"], bad)
        warn = [p for p in out["problems"] if "isn't in Home Assistant" in p["message"]]
        self.assertEqual(len(warn), 1, out["problems"])
        self.assertEqual(bad.split("\n")[warn[0]["line"] - 1], 'state_entity = "light.fixtur"')
        self.assertIn("Did you mean “light.fixture”?", warn[0]["message"])
        out = self.ok("POST", "layouts/text", {"id": "alpha", "text": "[layout]\nrows = 9\n"
                                                                     "cols = 2\n",
                                              "deck": "bureau"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["problems"][0]["line"], 2)
        self.assertIn("don't fit this deck", out["problems"][0]["message"])

    def test_text_without_ha(self):
        self.ha.fail = urllib.error.URLError("refused")
        raw = self.ok("GET", "layouts/alpha")["raw"]
        text = self.ok("POST", "layouts/check", {"id": "alpha", "raw": raw})["text"]
        out = self.ok("POST", "layouts/text", {"id": "alpha", "text": text})
        self.assertTrue(out["ok"])
        self.assertFalse(out["ha_checked"])

    def test_registry_over_the_websocket(self):
        """The real reader against the fake HA: four read-only list commands."""
        import fake_ha
        import fake_registry
        fha = fake_ha.FakeHA(token="tok-secret-123").start()
        self.addCleanup(fha.close)
        reg = fake_registry.registry()
        fha.registry = {k: reg[k] for k in ("areas", "devices", "entities")}
        fha.states = {s["entity_id"]: {k: v for k, v in s.items() if k != "entity_id"}
                      for s in reg["states"]}
        self.ok("PUT", "config/homeassistant",
                {"values": {"url": f"http://127.0.0.1:{fha.port}/"}})
        self.host.ha_registry_reader = None
        self.host._ha_cache.clear()
        areas = self.ok("GET", "ha/areas")["areas"]
        self.assertEqual(len(areas), 3)
        self.assertEqual(sorted(fha.ws_commands), sorted([
            "config/area_registry/list", "config/device_registry/list",
            "config/entity_registry/list", "get_states"]))
        self.assertEqual(fha.requests, [])  # nothing called, nothing changed
