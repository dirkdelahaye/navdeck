"""Setup and *Add a deck* (docs/user-journey.md J4–J8, J26): the host's onboarding endpoints,
the mDNS parser, the device listing and diagnosis, the token at rest.

Run from the bridge/ folder:  python -m unittest tests.test_onboarding -v

Fakes only: no network, no adb, no winget, no PowerShell (``HostCase`` from test_host).
"""
from __future__ import annotations

import json
import os
import struct
import sys
import tomllib
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_host import FakeResponse, HostCase  # noqa: E402

import bridge as B  # noqa: E402
import dpapi  # noqa: E402
from navdeck_host import devices as D  # noqa: E402
from navdeck_host import mdns  # noqa: E402


# -- mDNS --------------------------------------------------------------------------------------

def _rr(name: bytes, rtype: int, rdata: bytes) -> bytes:
    return name + struct.pack("!HHIH", rtype, 0x8001, 120, len(rdata)) + rdata


def _label(s: str) -> bytes:
    return mdns._name(s)


def ha_answer(location="Home", version="2026.11.3", internal_url="", host="ha-box",
              addr=(192, 168, 1, 20), port=8123) -> bytes:
    """What Home Assistant's zeroconf sends back: PTR + SRV + TXT + A, with name
    compression in the SRV target like the real one."""
    inst = f"{location}._home-assistant._tcp.local"
    header = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 3)
    ptr = _rr(_label(mdns.SERVICE), mdns.T_PTR, _label(inst))
    txt_items = [f"location_name={location}", f"version={version}", "uuid=abc",
                 "base_url=" + (f"http://{'.'.join(map(str, addr))}:{port}")]
    if internal_url:
        txt_items.append(f"internal_url={internal_url}")
    txt = b"".join(bytes([len(t.encode())]) + t.encode() for t in txt_items)
    host_name = _label(f"{host}.local")
    srv = _rr(_label(inst), mdns.T_SRV, struct.pack("!HHH", 0, 0, port) + host_name)
    msg = header + ptr + srv + _rr(_label(inst), mdns.T_TXT, txt)
    # an A record whose name is a pointer to the SRV target (offset of host_name in msg)
    off = msg.index(host_name)
    a = struct.pack("!H", 0xC000 | off) + struct.pack("!HHIH", mdns.T_A, 0x8001, 120, 4) + \
        bytes(addr)
    return msg + a


class MdnsTests(unittest.TestCase):
    def test_query_asks_ptr_with_unicast_bit(self):
        q = mdns.build_query()
        self.assertEqual(struct.unpack("!H", q[4:6])[0], 1)  # one question
        self.assertTrue(q.endswith(struct.pack("!HH", mdns.T_PTR, 0x8001)))
        self.assertIn(b"\x0f_home-assistant\x04_tcp\x05local\x00", q)

    def test_parse_answer(self):
        found = mdns.instances(mdns.parse_message(ha_answer()))
        self.assertEqual(found, [{"name": "Home", "url": "http://192.168.1.20:8123",
                                  "version": "2026.11.3", "host": "ha-box.local",
                                  "address": "192.168.1.20", "port": 8123}])

    def test_internal_url_wins_and_duplicates_merge(self):
        recs = mdns.parse_message(ha_answer(internal_url="http://homeassistant.local:8123/"))
        recs += mdns.parse_message(ha_answer(internal_url="http://homeassistant.local:8123/"))
        found = mdns.instances(recs)
        self.assertEqual([f["url"] for f in found], ["http://homeassistant.local:8123"])

    def test_garbage_is_ignored(self):
        self.assertEqual(mdns.parse_message(b"\x00" * 5), [])
        with self.assertRaises(ValueError):
            mdns._read_name(b"\xc0\x00", 0)  # a pointer to itself

    def test_discover_collects_answers_from_fake_sockets(self):
        answer = ha_answer()

        class Sock:
            def __init__(self, addr):
                self.sent, self.queue = [], [answer]

            def sendto(self, data, dest):
                self.sent.append((data, dest))

            def recvfrom(self, n):
                return self.queue.pop(), ("192.168.1.20", 5353)

            def fileno(self):
                return -1

            def close(self):
                pass

        socks = []

        def factory(addr):
            socks.append(Sock(addr))
            return socks[-1]
        import select as sel
        real = sel.select
        sel.select = lambda r, w, x, t: ([s for s in r if s.queue], [], [])
        try:
            t = [0.0]

            def clock():
                t[0] += 0.3
                return t[0]
            found = mdns.discover(1.0, sock_factory=factory, addresses=["192.168.1.5"],
                                  clock=clock)
        finally:
            sel.select = real
        self.assertEqual([f["name"] for f in found], ["Home"])
        self.assertEqual(socks[0].sent[0][1], mdns.MDNS_ADDR)


# -- devices -----------------------------------------------------------------------------------

ADB_L = """List of devices attached
HT0AB1234567           device usb:1-1 product:htc_vision model:HTC_Vision device:vision transport_id:3
169.254.255.1:5555     device product:am335x model:TomTom_GO_5000 device:am335x transport_id:15
ZX1G22                 unauthorized usb:1-2 transport_id:4
OLD123                 offline transport_id:5
"""

PROBES = {
    "HT0AB1234567": "M=HTC\nD=HTC Vision\nP=vision\nR=2.3.3\nS=10\nI=uid=2000(shell) gid=2000\nW=\n",
    "169.254.255.1:5555": "M=TomTom\nD=TomTom GO 5000\nP=am335x\nR=25.100.0001.311\nS=15\n"
                          "I=uid=0(root) gid=0(root)\nW=\n",
    "G1": "M=HTC\nD=T-Mobile G1\nP=dream\nR=1.6\nS=4\nI=uid=2000(shell)\nW=\n",
    "PX": "M=Google\nD=Pixel 4a\nP=sunfish\nR=13\nS=33\nI=uid=2000(shell)\nW=Physical size: 1080x2340\n",
}


def fake_adb(devices_text=ADB_L, probes=PROBES, calls=None):
    def runner(cmd, **kw):
        if calls is not None:
            calls.append(cmd[1:])
        if cmd[1:3] == ["devices", "-l"]:
            return SimpleNamespace(returncode=0, stdout=devices_text, stderr="")
        if cmd[1] == "-s" and cmd[3] == "shell":
            out = probes.get(cmd[2])
            return SimpleNamespace(returncode=0 if out else 1, stdout=out or "", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="?")
    return runner


class DeviceTests(unittest.TestCase):
    def test_parse_adb_devices(self):
        devs = D.parse_adb_devices(ADB_L + "* daemon started successfully\n")
        self.assertEqual([(d["serial"], d["state"], d["transport"]) for d in devs], [
            ("HT0AB1234567", "device", "usb"), ("169.254.255.1:5555", "device", "network"),
            ("ZX1G22", "unauthorized", "usb"), ("OLD123", "offline", "usb")])
        self.assertEqual(devs[0]["model"], "HTC Vision")

    def test_probe_reads_version_root_and_screen(self):
        tt = D.probe("adb", "169.254.255.1:5555", fake_adb())
        self.assertEqual((tt["android"], tt["sdk"], tt["root"]), ("4.0.3", 15, True))
        px = D.probe("adb", "PX", fake_adb())
        self.assertEqual(px["screen"], {"width": 2340, "height": 1080})  # landscape
        self.assertFalse(px["root"])
        self.assertEqual(D.probe("adb", "nope", fake_adb()), {})

    def test_list_marks_decks_profiles_and_old_android(self):
        decks = {"bureau": {"serial": "169.254.255.1:5555", "port": 7070}}
        text = ADB_L + "G1                     device usb:1-3\n"
        out = {d["serial"]: d for d in D.list_devices("adb", decks, runner=fake_adb(text))}
        self.assertEqual(out["169.254.255.1:5555"]["deck"], "bureau")
        self.assertEqual(out["169.254.255.1:5555"]["profile"]["id"], "tomtom-nav4")
        hz = out["HT0AB1234567"]
        self.assertEqual((hz["deck"], hz["supported"], hz["root"], hz["profile"]),
                         (None, True, False, None))
        self.assertEqual(hz["suggested_name"], "vision")
        self.assertIs(out["G1"]["supported"], False)
        self.assertIsNone(out["ZX1G22"]["supported"])  # unknown until it's allowed

    def test_one_serialless_linked_deck_owns_the_only_device(self):
        text = "List of devices attached\nHT0AB1234567 device usb:1\n"
        out = D.list_devices("adb", {"deck": {"port": 7070}}, linked_unbound="deck",
                             runner=fake_adb(text))
        self.assertEqual(out[0]["deck"], "deck")

    def test_suggest_name(self):
        self.assertEqual(D.suggest_name("HTC Desire Z", set()), "desire-z")
        self.assertEqual(D.suggest_name("TomTom GO 5000", {"go-5000"}), "go-5000-2")
        self.assertEqual(D.suggest_name(None, {"deck"}), "deck-2")

    def test_profile_hook(self):
        p = D.profile_for({"manufacturer": "TomTom", "model": "TomTom GO 5000"})
        self.assertEqual(p["keys"], {"dismiss_overlays": True, "mic_gain": 48})
        # the keys are ones the bridge accepts
        raw = {"devices": {"x": {"port": 7070, **p["keys"]}}}
        self.assertTrue(B.parse_host(raw, Path("bridge.toml")).devices["x"].dismiss_overlays)
        self.assertIsNone(D.profile_for({"manufacturer": "HTC", "model": "HTC Vision"}))

    def test_classify_pnp(self):
        rows = [
            {"Name": "Android ADB Interface", "PNPClass": "AndroidUsbDeviceClass",
             "ConfigManagerErrorCode": 0, "CompatibleID": None, "HardwareID": ["USB\\VID_0BB4"]},
            {"Name": "Desire Z", "PNPClass": "", "ConfigManagerErrorCode": 28,
             "CompatibleID": ["USB\\Class_ff&SubClass_42&Prot_01", "USB\\Class_ff"],
             "HardwareID": ["USB\\VID_0BB4&PID_0C99&MI_01"]},
            {"Name": "Pixel", "PNPClass": "WPD", "ConfigManagerErrorCode": 0,
             "CompatibleID": ["USB\\MS_COMP_MTP"], "HardwareID": []},
            {"Name": "Mouse", "PNPClass": "HIDClass", "ConfigManagerErrorCode": 0,
             "CompatibleID": ["USB\\Class_03"], "HardwareID": []},
        ]
        c = D.classify_pnp(rows)
        self.assertEqual((c["adb_ok"], c["adb_no_driver"], c["file_transfer"]), (1, 1, 1))
        self.assertIsNone(D.pnp_android(lambda: (_ for _ in ()).throw(OSError("not here"))))

    def test_diagnose_order(self):
        dev = lambda **kw: {"serial": "S", "state": "device", "deck": None,  # noqa: E731
                            "supported": True, **kw}
        cases = [
            ((None, [], None), "no_tools"),
            (("adb", [], {"adb_ok": 0, "adb_no_driver": 0, "file_transfer": 0}), "no_usb"),
            (("adb", [], {"adb_ok": 0, "adb_no_driver": 0, "file_transfer": 1}),
             "debugging_off"),
            (("adb", [], {"adb_ok": 0, "adb_no_driver": 1, "file_transfer": 1}), "no_driver"),
            (("adb", [dev(state="unauthorized")], None), "unauthorized"),
            (("adb", [dev(state="offline")], None), "offline"),
            (("adb", [dev(supported=False)], None), "too_old"),
            (("adb", [dev(deck="bureau")], None), "claimed"),
            (("adb", [dev(state="unauthorized"), dev(serial="T")], None), "ready"),
            (("adb", [], None), "no_usb"),  # off Windows: no PnP view
        ]
        for args, want in cases:
            with self.subTest(want=want):
                self.assertEqual(D.diagnose(*args)["state"], want)


# -- the token at rest (J26) -------------------------------------------------------------------

class DpapiTests(unittest.TestCase):
    def test_plain_text_passes_through(self):
        self.assertEqual(dpapi.decode("abc.def\n"), "abc.def")
        self.assertFalse(dpapi.is_encrypted("abc.def"))

    @unittest.skipUnless(dpapi.available(), "DPAPI is Windows only")
    def test_roundtrip_and_damage(self):
        line = dpapi.encode("secret.tok-en")
        self.assertTrue(line.startswith(dpapi.PREFIX))
        self.assertNotIn("secret", line)
        self.assertEqual(dpapi.decode(line), "secret.tok-en")
        with self.assertRaises(dpapi.DpapiError):
            dpapi.decode(dpapi.PREFIX + "AAAA")

    @unittest.skipUnless(dpapi.available(), "DPAPI is Windows only")
    def test_bridge_reads_both_forms(self):
        tmp = Path(self._tmpdir()) / "ha_token"
        cfg = B.Config(token_file=str(tmp))
        tmp.write_text("plain-token\n", encoding="utf-8")
        self.assertEqual(B.load_token(cfg, env={}, forbidden_roots=()), "plain-token")
        tmp.write_text(dpapi.encode("enc-token"), encoding="utf-8")
        self.assertEqual(B.load_token(cfg, env={}, forbidden_roots=()), "enc-token")
        tmp.write_text(dpapi.PREFIX + "!!!\n", encoding="utf-8")
        with self.assertRaises(B.ConfigError):
            B.load_token(cfg, env={}, forbidden_roots=())

    def _tmpdir(self) -> str:
        import tempfile
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return d.name


# -- the endpoints -----------------------------------------------------------------------------

class OnboardingHostCase(HostCase):
    def setUp(self):
        super().setUp()
        # adb "found": the test interpreter stands in for adb.exe (an existing file)
        text = self.fx.path.read_text(encoding="utf-8").replace(
            "[bridge]\n", f"[bridge]\nadb_path = {json.dumps(sys.executable)}\n", 1)
        self.fx.path.write_text(text, encoding="utf-8")
        self.adb_calls: list = []
        self.host.adb_runner = fake_adb(calls=self.adb_calls)

    def local(self) -> dict:
        p = self.fx.path.with_name("bridge.local.toml")
        return tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def main(self) -> dict:
        return tomllib.loads(self.fx.path.read_text(encoding="utf-8"))

    def make_seeded(self) -> None:
        """A fresh install's config: one deck ``deck`` with no serial (userconfig.seed)."""
        text = self.fx.path.read_text(encoding="utf-8").split("[devices.")[0]
        self.fx.path.write_text(text + '[devices.deck]\nport = 7070\nlayout = "alpha"\n',
                                encoding="utf-8")
        self.host._deck_tables_cache = None


class HaSetupTests(OnboardingHostCase):
    def test_check_a_pasted_token_before_saving(self):
        self.ha_config = {"version": "2026.11.3", "location_name": "Home"}
        orig = self.ha.__call__

        def call(req, timeout=None, context=None):
            if req.full_url.endswith("/api/config"):
                self.ha.requests.append(req)
                return FakeResponse(self.ha_config)
            return orig(req, timeout, context)
        self.host.urlopen = call
        out = self.ok("POST", "config/homeassistant/test",
                      {"url": "http://other.example:8123", "token": "pasted"})
        self.assertEqual((out["ok"], out["name"], out["version"]), (True, "Home", "2026.11.3"))
        self.assertEqual(self.ha.requests[-1].full_url, "http://other.example:8123/api/config")
        self.assertEqual(self.ha.requests[-1].get_header("Authorization"), "Bearer pasted")
        self.assertFalse(self.paths.default_token_file.exists())  # nothing saved
        self.assertIn("ha.example", self.fx.path.read_text())
        out = self.ok("POST", "config/homeassistant/test", {"url": "ftp://x", "token": "t"})
        self.assertEqual((out["ok"], out["code"]), (False, "bad_value"))
        self.ha.fail = urllib.error.HTTPError("u", 401, "no", {}, None)
        out = self.ok("POST", "config/homeassistant/test",
                      {"url": "http://other.example:8123", "token": "bad"})
        self.assertEqual(out["code"], "ha_auth")

    def test_discover(self):
        self.host.ha_discover = lambda timeout=2.0: {"found": [{"name": "Home"}]}
        self.assertEqual(self.ok("GET", "ha/discover?timeout=1")["found"][0]["name"], "Home")
        self.assertEqual(self.host.__class__.ha_discover(
            self.host, 9, finder=lambda t: [{"t": t}])["found"], [{"t": 5.0}])

    @unittest.skipUnless(dpapi.available(), "DPAPI is Windows only")
    def test_plain_token_file_encrypted_at_start(self):
        p = self.paths.default_token_file
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("old-plain\n", encoding="utf-8")
        text = self.fx.path.read_text(encoding="utf-8").replace(
            "[homeassistant]\n", f"[homeassistant]\ntoken_file = {json.dumps(str(p))}\n")
        self.fx.path.write_text(text, encoding="utf-8")
        self.host.start()
        self.assertTrue(dpapi.is_encrypted(p.read_text()))
        self.assertEqual(dpapi.decode(p.read_text()), "old-plain")
        self.assertFalse(self.host.encrypt_token_file())  # once


class ToolsTests(OnboardingHostCase):
    def test_tools_info(self):
        out = self.ok("GET", "adb/tools")
        self.assertEqual(out["adb"], sys.executable)
        self.assertEqual(out["package"], "Google.PlatformTools")
        self.assertTrue(out["download_url"].startswith("https://developer.android.com/"))

    def test_install_needs_consent_and_winget(self):
        s, out = self.req("POST", "adb/install-tools", {})
        self.assertEqual((s, out["error"]["code"]), (428, "confirm"))
        import shutil
        real = shutil.which
        shutil.which = lambda name: None if name == "winget" else real(name)
        try:
            s, out = self.req("POST", "adb/install-tools", {"confirm": True})
        finally:
            shutil.which = real
        self.assertEqual((s, out["error"]["code"]), (409, "no_winget"))

    def test_install_runs_winget_then_finds_adb(self):
        import shutil
        real = shutil.which
        shutil.which = lambda name: "C:/winget.exe" if name == "winget" else real(name)
        ran = []

        def runner(cmd, **kw):
            ran.append(cmd)
            return SimpleNamespace(returncode=0, stdout="Found Android SDK Platform-Tools\r"
                                   "  ██████████▒▒▒  5.00 MB / 6.00 MB\nSuccessfully installed\n",
                                   stderr="")
        try:
            out = self.host.install_adb_tools({"confirm": True}, runner=runner,
                                              run=lambda fn: fn())
        finally:
            shutil.which = real
        self.assertIn("--accept-package-agreements", ran[0])
        self.assertEqual(ran[0][1:4], ["install", "--id", "Google.PlatformTools"])
        job = self.ok("GET", f"jobs/{out['id']}")
        self.assertEqual(job["state"], "done")
        self.assertIn("Successfully installed", job["lines"])
        self.assertFalse(any("MB /" in ln for ln in job["lines"]))
        self.assertIn("restart", self.sup.calls)


class AdbDeviceEndpointTests(OnboardingHostCase):
    def test_devices(self):
        out = self.ok("GET", "adb/devices")
        by = {d["serial"]: d for d in out["devices"]}
        self.assertIsNone(by["HT0AB1234567"]["deck"])
        self.assertEqual(by["HT0AB1234567"]["android"], "2.3.3")
        self.assertEqual(out["unbound"], [])
        n = len(self.adb_calls)
        self.ok("GET", "adb/devices")  # probes are cached; only adb devices again
        self.assertEqual(len(self.adb_calls), n + 1)

    def test_devices_connects_a_sat_nav_on_the_usb_network(self):
        """J9: a Remote NDIS adapter with 169.254.255.x → ``adb connect`` once, then listed."""
        listed = ["List of devices attached\nHT0AB1234567 device model:HTC_Vision\n"]
        calls: list = []
        base = fake_adb(calls=calls)

        def adb(cmd, **kw):
            if cmd[1:3] == ["devices", "-l"]:
                calls.append(cmd[1:])
                return SimpleNamespace(returncode=0, stdout=listed[0], stderr="")
            if cmd[1] == "connect":
                calls.append(cmd[1:])
                listed[0] += "169.254.255.1:5555 device model:TomTom_GO_5000\n"
                return SimpleNamespace(returncode=0, stdout="connected to x\n", stderr="")
            return base(cmd, **kw)
        self.host.adb_runner = adb
        self.host.net_runner = lambda cmd, **kw: SimpleNamespace(
            returncode=0, stderr="", stdout="Ethernet adapter E:\n   Description : Remote NDIS "
            "Compatible Device\n   IPv4 Address : 169.254.255.2(Preferred)\n")
        real = D._tcp_probe
        D._tcp_probe = lambda s: True
        try:
            out = self.ok("GET", "adb/devices")
            self.ok("GET", "adb/devices")
        finally:
            D._tcp_probe = real
        by = {d["serial"]: d for d in out["devices"]}
        self.assertEqual(by["169.254.255.1:5555"]["profile"]["label"], "TomTom sat-nav")
        self.assertEqual(by["169.254.255.1:5555"]["transport"], "network")
        self.assertEqual([c for c in calls if c[0] == "connect"],
                         [["connect", "169.254.255.1:5555"]])

    def test_no_usb_network_check_with_a_fake_adb(self):
        self.assertIsNone(self.host._rndis_discovery())  # tests never run ipconfig

    def test_diagnose(self):
        self.host.adb_runner = fake_adb("List of devices attached\nZX1G22 unauthorized usb:1\n")
        out = self.host.adb_diagnose(pnp=lambda: {"adb_ok": 1, "adb_no_driver": 0,
                                                  "file_transfer": 0})
        self.assertEqual(out["state"], "unauthorized")
        self.assertEqual(out["usb"]["adb_ok"], 1)

    def test_diagnose_without_tools(self):
        text = self.fx.path.read_text(encoding="utf-8").replace(
            json.dumps(sys.executable), json.dumps("C:/nowhere/adb.exe"))
        self.fx.path.write_text(text, encoding="utf-8")
        self.assertEqual(self.ok("GET", "adb/diagnose")["state"], "no_tools")


class AddDeckTests(OnboardingHostCase):
    def test_add_writes_both_files_and_restarts(self):
        out = self.ok("POST", "decks", {"name": "desire-z", "serial": "HT0AB1234567",
                                        "label": "Kitchen"})
        self.assertEqual((out["port"], out["layout"], out["restarted"]), (7071, "alpha", True))
        self.assertEqual(out["android"], "2.3.3")
        self.assertFalse(out["root"])
        main = self.main()["devices"]["desire-z"]
        self.assertEqual(main, {"port": 7071, "layout": "alpha"})
        self.assertNotIn("HT0AB1234567", self.fx.path.read_text())  # serial: this PC only
        self.assertEqual(self.local()["devices"]["desire-z"], {"serial": "HT0AB1234567"})
        self.assertIn("restart", self.sup.calls)
        self.assertEqual(self.host.settings.deck_names["desire-z"], "Kitchen")
        host = B.load_host(self.fx.path)  # the bridge accepts the result
        self.assertEqual(host.devices["desire-z"].serial, "HT0AB1234567")
        self.assertEqual(host.devices["desire-z"].port, 7071)

    def test_profile_keys_for_a_known_model(self):
        self.host.adb_runner = fake_adb()
        out = self.ok("POST", "decks", {"name": "tomtom", "serial": "169.254.255.1:5555"})
        self.assertEqual(out["profile"]["id"], "tomtom-nav4")
        tbl = self.main()["devices"]["tomtom"]
        self.assertEqual((tbl["dismiss_overlays"], tbl["mic_gain"]), (True, 48))

    def test_refusals(self):
        cases = [
            ({"name": "bad name", "serial": "X"}, 400, "bad_value"),
            ({"name": "ok", "serial": "a b"}, 400, "bad_value"),
            ({"name": "bureau", "serial": "NEW"}, 409, "exists"),
            ({"name": "x", "serial": "SER1"}, 409, "serial_used"),
            ({"name": "x", "serial": "NEW", "language": "de"}, 400, "bad_value"),
        ]
        for body, status, code in cases:
            with self.subTest(body=body):
                s, out = self.req("POST", "decks", body)
                self.assertEqual((s, out["error"]["code"]), (status, code))
        self.host.adb_runner = fake_adb("List of devices attached\nG1 device\n")
        s, out = self.req("POST", "decks", {"name": "g1", "serial": "G1"})
        self.assertEqual((s, out["error"]["code"]), (422, "too_old"))
        self.assertIn("1.6", out["error"]["message"])
        self.assertNotIn("g1", self.main()["devices"])

    def test_seeded_placeholder_is_replaced(self):
        self.make_seeded()
        out = self.ok("POST", "decks", {"name": "desire-z", "serial": "HT0AB1234567"})
        self.assertEqual((out["replaced"], out["port"], out["layout"]), ("deck", 7070, "alpha"))
        self.assertEqual(list(self.main()["devices"]), ["desire-z"])
        self.assertEqual(B.load_host(self.fx.path).devices["desire-z"].serial, "HT0AB1234567")

    def test_linked_serialless_deck_adopts_its_device(self):
        self.make_seeded()
        self.write_status(devices={"deck": {"link": True}})
        self.host.adb_runner = fake_adb("List of devices attached\nHT0AB1234567 device usb:1\n")
        listed = self.ok("GET", "adb/devices")
        self.assertEqual(listed["devices"][0]["deck"], "deck")
        out = self.ok("POST", "decks", {"name": "whatever", "serial": "HT0AB1234567"})
        self.assertEqual((out["name"], out["adopted"]), ("deck", True))
        self.assertEqual(self.local()["devices"]["deck"]["serial"], "HT0AB1234567")
        self.assertEqual(list(self.main()["devices"]), ["deck"])

    def test_serialless_deck_that_was_used_is_not_replaced(self):
        self.make_seeded()
        # it said hello once (caps in decks.json): a real deck, unplugged now
        self.fx.store.update(lambda d: d.setdefault("decks", {}).update(
            {"deck": {"caps": {"screen_w": 800, "screen_h": 480}}}))
        s, out = self.req("POST", "decks", {"name": "desire-z", "serial": "HT0AB1234567"})
        self.assertEqual((s, out["error"]["code"]), (409, "unbound_deck"))

    def test_attach_mode_writes_but_does_not_restart(self):
        self.host.mode = "attach"
        out = self.ok("POST", "decks", {"name": "desire-z", "serial": "HT0AB1234567"})
        self.assertFalse(out["restarted"])
        self.assertNotIn("restart", self.sup.calls)


TT = "169.254.255.1:5555"
TT_ONLY = f"List of devices attached\n{TT} device model:TomTom_GO_5000\n"
TT_DEVICE = {"manufacturer": "TomTom", "model": "TomTom GO 5000", "sdk": 15}


class SelfSetupTests(OnboardingHostCase):
    """A deck that linked without *Add a deck* gets its serial and settings by itself."""

    def setUp(self):
        super().setUp()
        self.make_seeded()
        text = self.fx.path.read_text(encoding="utf-8")  # the fixture's bridge has adb off
        self.fx.path.write_text(text.replace("adb_forward = false", "adb_forward = true"),
                                encoding="utf-8")

    def said_hello(self, device):
        self.fx.store.update(lambda d: d.setdefault("decks", {}).update(
            {"deck": {"caps": {"device": device}}}))

    def test_linked_sat_nav_gets_serial_and_settings(self):
        self.said_hello(TT_DEVICE)
        self.write_status(devices={"deck": {"link": True}})
        self.host.adb_runner = fake_adb(TT_ONLY)
        before = self.fx.path.read_text(encoding="utf-8")
        self.assertTrue(self.host.self_setup())
        self.assertEqual(self.local()["devices"]["deck"],
                         {"serial": TT, "dismiss_overlays": True, "mic_gain": 48})
        self.assertEqual(self.fx.path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.sup.calls.count("restart"), 1)
        dev = B.load_host(self.fx.path).devices["deck"]
        self.assertEqual((dev.serial, dev.dismiss_overlays), (TT, True))
        self.assertFalse(self.host.self_setup())  # complete: no second restart
        self.assertEqual(self.sup.calls.count("restart"), 1)

    def test_sat_nav_that_adb_lost_is_found_again(self):
        """After an adb restart the serial-less deck is away: connect it and keep its serial."""
        self.said_hello(TT_DEVICE)
        self.write_status(devices={"deck": {"link": False}})
        listed = ["List of devices attached\n"]

        def adb(cmd, **kw):
            if cmd[1] == "connect":
                listed[0] = TT_ONLY
                return SimpleNamespace(returncode=0, stdout=f"connected to {TT}", stderr="")
            return fake_adb(listed[0])(cmd, **kw)
        self.host.adb_runner = adb
        ipconfig = ("Ethernet adapter Ethernet 2:\n\n   Description : Remote NDIS Compatible "
                    "Device\n   IPv4 Address : 169.254.255.2(Preferred)\n")
        self.host._rndis = D.RndisDiscovery(
            net_runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=ipconfig),
            clock=lambda: 100.0, tcp_probe=lambda serial: True)
        self.assertTrue(self.host.self_setup())
        self.assertEqual(self.local()["devices"]["deck"]["serial"], TT)

    def test_a_deck_with_a_serial_gets_the_missing_settings_only(self):
        self.said_hello(TT_DEVICE)
        text = self.fx.path.read_text(encoding="utf-8")
        self.fx.path.write_text(text + f'serial = "{TT}"\ndismiss_overlays = false\n',
                                encoding="utf-8")
        self.host._deck_tables_cache = None
        self.assertTrue(self.host.self_setup())
        self.assertEqual(self.local()["devices"]["deck"], {"mic_gain": 48})  # false is a choice
        self.assertFalse(self.host.self_setup())

    def test_voice_mic_gain_wins(self):
        self.said_hello(TT_DEVICE)
        text = self.fx.path.read_text(encoding="utf-8")
        self.fx.path.write_text(text + f'serial = "{TT}"\n[voice]\nmic_gain = 20\n',
                                encoding="utf-8")
        self.host._deck_tables_cache = None
        self.assertTrue(self.host.self_setup())
        self.assertEqual(self.local()["devices"]["deck"], {"dismiss_overlays": True})

    def test_left_alone(self):
        phone = "List of devices attached\nPX device usb:1\n"
        for what, device, link, listed in (
                ("a phone next to the placeholder", None, False, phone),
                ("a phone while the sat-nav is away", TT_DEVICE, False, phone),
                ("linked, but two devices", None, True, phone + "HT0AB1234567 device usb:2\n")):
            with self.subTest(what):
                self.said_hello(device)
                self.write_status(devices={"deck": {"link": link}})
                self.host.adb_runner = fake_adb(listed)
                self.host.self_setup()
                self.assertNotIn("serial", self.local().get("devices", {}).get("deck", {}))

    def test_stale_status_is_not_a_link(self):
        self.write_status(devices={"deck": {"link": True}})
        self.host.adb_runner = fake_adb("List of devices attached\nPX device usb:1\n")
        self.now += 60
        self.assertFalse(self.host.self_setup())
        self.now -= 60
        self.assertTrue(self.host.self_setup())
        self.assertEqual(self.local()["devices"]["deck"], {"serial": "PX"})

    def test_not_in_attach_mode_or_during_an_install(self):
        from navdeck_host.core import Job
        self.said_hello(TT_DEVICE)
        self.write_status(devices={"deck": {"link": True}})
        self.host.adb_runner = fake_adb(TT_ONLY)
        self.host.jobs["j"] = Job("j", "install")
        self.assertFalse(self.host.self_setup())
        self.host.jobs["j"].state = "done"
        self.host.mode = "attach"
        self.assertFalse(self.host.self_setup())
        self.assertEqual(self.local(), {})

    def test_tick_is_throttled(self):
        calls = []
        self.host.self_setup = lambda: calls.append(1)
        self.host.self_setup_tick(run=lambda fn: fn())
        self.host.self_setup_tick(run=lambda fn: fn())
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
