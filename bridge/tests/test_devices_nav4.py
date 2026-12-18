"""TomTom NAV4 sat-navs (J9): the family profile and finding one on the USB network (RNDIS).

Run from the bridge/ folder:  python -m unittest tests.test_devices_nav4 -v

Fakes only: no adb, no ipconfig, no sockets.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from navdeck_host import devices as D  # noqa: E402

GO5000_KEYS = {"dismiss_overlays": True, "mic_gain": 48}


class Nav4ProfileTests(unittest.TestCase):
    def test_go5000_keys_unchanged(self):
        p = D.profile_for({"manufacturer": "TomTom", "model": "TomTom GO 5000"})
        self.assertEqual(p["keys"], GO5000_KEYS)
        self.assertEqual((p["id"], p["label"]), ("tomtom-nav4", "TomTom sat-nav"))

    def test_each_trait_alone(self):
        cases = {
            "manufacturer": {"manufacturer": "TomTom", "model": "Start 52"},
            "boot animation": {"manufacturer": "unknown", "model": "x", "boot_anim": True},
            "navapp package": {"manufacturer": "", "model": "x",
                               "packages": ["com.tomtom.pnd.navapp"]},
            "RNDIS serial": {"manufacturer": None, "model": None,
                             "serial": "169.254.255.1:5555"},
        }
        for what, info in cases.items():
            with self.subTest(what):
                p = D.profile_for(info)
                self.assertIsNotNone(p)
                self.assertEqual(p["keys"], GO5000_KEYS)

    def test_not_a_tomtom(self):
        self.assertIsNone(D.profile_for({"manufacturer": "HTC", "model": "HTC Vision",
                                         "serial": "HT0AB1234567", "boot_anim": False,
                                         "packages": []}))
        # TomTom's phone app on an ordinary phone is not a sat-nav
        self.assertIsNone(D.profile_for({"manufacturer": "Google", "model": "Pixel 4a",
                                         "packages": ["com.tomtom.gplay.navapp"]}))

    def test_probe_reads_the_traits(self):
        out = ("M=unknown\nD=Via 62\nP=x\nR=4.0.3\nS=15\nI=uid=0(root)\nW=\n"
               "B=stopped/system/usr/share/tt_boot_anim\n"
               "K=/data/data/com.tomtom.pnd.navapp /data/data/com.tomtom.pnd.systemapp\n")

        def runner(cmd, **kw):
            self.assertIn("tt_boot_anim", cmd[-1])
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        info = D.probe("adb", "SER", runner)
        self.assertTrue(info["boot_anim"])
        self.assertEqual(info["packages"], ["com.tomtom.pnd.navapp", "com.tomtom.pnd.systemapp"])
        self.assertEqual(D.profile_for(info)["id"], "tomtom-nav4")
        phone = D.probe("adb", "SER", lambda cmd, **kw: SimpleNamespace(
            returncode=0, stdout="M=HTC\nD=HTC Vision\nS=10\nI=uid=2000(shell)\nB=\nK=\n",
            stderr=""))
        self.assertEqual((phone["boot_anim"], phone["packages"]), (False, []))


IPCONFIG_UP = """
Windows IP Configuration

   Host Name . . . . . . . . . . . . : pc

Ethernet adapter Ethernet 3:

   Connection-specific DNS Suffix  . :
   Description . . . . . . . . . . . : Remote NDIS Compatible Device
   Physical Address. . . . . . . . . : 02-00-00-00-00-01
   Autoconfiguration IPv4 Address. . : 169.254.255.2(Preferred)
   Subnet Mask . . . . . . . . . . . : 255.255.255.0

Wireless LAN adapter Wi-Fi:

   Description . . . . . . . . . . . : Some Wireless Adapter
   IPv4 Address. . . . . . . . . . . : 192.168.1.5(Preferred)
"""

IPCONFIG_DOWN = """
Windows IP-configuratie

Ethernet-adapter Ethernet 3:

   Mediumstatus. . . . . . . . . . . : Medium ontkoppeld
   Beschrijving. . . . . . . . . . . : Remote NDIS based Internet Sharing Device

Ethernet-adapter Ethernet:

   Beschrijving. . . . . . . . . . . : Some Wired Adapter
   Autoconfiguratie IPv4-adres . . . : 169.254.255.9(Voorkeur)
"""


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def fake_adb(listing: list[str], calls: list):
    """adb that lists ``listing`` and adds the RNDIS serial on ``connect``."""
    def runner(cmd, **kw):
        calls.append(cmd[1:])
        if cmd[1:3] == ["devices", "-l"]:
            text = "List of devices attached\n" + "".join(
                f"{s} device product:x model:{'TomTom_GO_5000' if ':' in s else 'Phone'}\n"
                for s in listing)
            return SimpleNamespace(returncode=0, stdout=text, stderr="")
        if cmd[1] == "connect":
            listing.append(cmd[2])
            return SimpleNamespace(returncode=0, stdout=f"connected to {cmd[2]}\n", stderr="")
        if cmd[1] == "-s":
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="?")
    return runner


def fake_net(text: str, calls: list):
    def runner(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=text, stderr="")
    return runner


class RndisTests(unittest.TestCase):
    def test_parse(self):
        self.assertTrue(D.rndis_up_in(IPCONFIG_UP))
        # a disconnected RNDIS adapter; another adapter's 169.254.255.x doesn't count
        self.assertFalse(D.rndis_up_in(IPCONFIG_DOWN))
        self.assertFalse(D.rndis_up_in(""))

    def test_adapter_up_connects_once(self):
        adb_calls, net_calls, clock = [], [], Clock()
        listing = ["PHONE1"]
        disc = D.RndisDiscovery(net_runner=fake_net(IPCONFIG_UP, net_calls), clock=clock,
                                tcp_probe=lambda s: True)
        out = D.list_devices("adb", {}, runner=fake_adb(listing, adb_calls), discover=disc)
        self.assertIn("169.254.255.1:5555", [d["serial"] for d in out])
        tt = next(d for d in out if d["serial"] == "169.254.255.1:5555")
        self.assertEqual(tt["transport"], "network")
        self.assertEqual(tt["profile"]["label"], "TomTom sat-nav")
        self.assertEqual([c for c in adb_calls if c[0] == "connect"],
                         [["connect", "169.254.255.1:5555"]])
        clock.t += 60
        D.list_devices("adb", {}, runner=fake_adb(listing, adb_calls), discover=disc)
        self.assertEqual(len([c for c in adb_calls if c[0] == "connect"]), 1)
        self.assertEqual(len(net_calls), 1)  # listed now: no adapter check either

    def test_adapter_absent_does_nothing(self):
        adb_calls, net_calls = [], []
        disc = D.RndisDiscovery(net_runner=fake_net(IPCONFIG_DOWN, net_calls), clock=Clock(),
                                tcp_probe=lambda s: self.fail("no probe without adapter"))
        out = D.list_devices("adb", {}, runner=fake_adb(["PHONE1"], adb_calls), discover=disc)
        self.assertEqual([d["serial"] for d in out], ["PHONE1"])
        self.assertFalse(any(c[0] == "connect" for c in adb_calls))
        self.assertEqual(len(net_calls), 1)

    def test_already_listed_no_connect(self):
        adb_calls, net_calls = [], []
        disc = D.RndisDiscovery(net_runner=fake_net(IPCONFIG_UP, net_calls), clock=Clock(),
                                tcp_probe=lambda s: True)
        D.list_devices("adb", {}, runner=fake_adb(["169.254.255.1:5555"], adb_calls),
                       discover=disc)
        self.assertFalse(any(c[0] == "connect" for c in adb_calls))
        self.assertEqual(net_calls, [])

    def test_throttled_and_probe_gated(self):
        adb_calls, net_calls, clock = [], [], Clock()
        disc = D.RndisDiscovery(net_runner=fake_net(IPCONFIG_UP, net_calls), clock=clock,
                                tcp_probe=lambda s: False, interval=10.0)
        for _ in range(3):
            D.list_devices("adb", {}, runner=fake_adb(["PHONE1"], adb_calls), discover=disc)
        self.assertEqual(len(net_calls), 1)  # within the interval: checked once
        self.assertFalse(any(c[0] == "connect" for c in adb_calls))  # link not answering
        clock.t += 11
        D.list_devices("adb", {}, runner=fake_adb(["PHONE1"], adb_calls), discover=disc)
        self.assertEqual(len(net_calls), 2)

    def test_ipconfig_runs_without_a_window(self):
        seen = {}

        def runner(cmd, **kw):
            seen.update(kw, cmd=cmd)
            return SimpleNamespace(returncode=0, stdout=IPCONFIG_UP, stderr="")
        self.assertTrue(D.rndis_up(runner))
        self.assertEqual(seen["cmd"], ["ipconfig", "/all"])
        self.assertIn("creationflags", seen)


if __name__ == "__main__":
    unittest.main()
