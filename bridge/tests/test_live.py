"""Live state over HA's websocket API, the REST fallback, and token (auth) errors.

Fixtures only: ``fake_ha.FakeHA`` plays Home Assistant (REST + websocket) on localhost.
"""

from __future__ import annotations

import copy
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import bridge as B  # noqa: E402
from fake_ha import OFFICE_FIXTURES, FakeHA  # noqa: E402
from i18n import set_language  # noqa: E402
from navdeck_host import status as tray_status  # noqa: E402

TOKEN = "live-test-token-0123456789"
NOTIFY = "input_text.navdeck_notificatie"
TEMP = "sensor.office_temperature"
OFFICE = HERE / "fixtures" / "actions.test.toml"


def wait_until(cond, timeout=5.0, step=0.02) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


def fixtures() -> dict:
    fx = copy.deepcopy(OFFICE_FIXTURES)
    fx[NOTIFY] = {"state": "baseline", "attributes": {}}
    return fx


class LiveBase(unittest.TestCase):
    token = TOKEN

    def setUp(self) -> None:
        B.setup_logging("CRITICAL")
        self.ha = FakeHA(token=TOKEN, fixtures=fixtures()).start()
        self.addCleanup(self.ha.close)
        self.cfg = B.load_config(OFFICE)
        self.cfg.ha_url, self.cfg.ha_timeout = self.ha.url, 2
        self.cfg.poll_interval = 0.2
        self.views: list[dict] = []
        self.notifies: list[str] = []
        self.poller: B.StatePoller | None = None

    def start(self, token: str | None = None, tokens: B.TokenSource | None = None,
              **attrs) -> B.StatePoller:
        tok = self.token if token is None else token
        p = B.StatePoller(lambda: self.cfg, B.HAStateReader(self.cfg, tok), self.views.append,
                          on_notify=self.notifies.append, tokens=tokens)
        p.WS_RETRY_MIN, p.WS_RETRY_MAX, p.TICK = 0.05, 0.2, 0.05
        for k, v in attrs.items():
            setattr(p, k, v)
        self.poller = p
        p.start()
        self.addCleanup(p.stop)
        return p

    def view(self) -> dict:
        return self.views[-1] if self.views else {}

    def tile(self, tid: str) -> str | None:
        return self.view().get(("tile", tid))


class WebsocketTests(LiveBase):
    def test_subscribe_and_initial_state(self):
        p = self.start()
        self.assertTrue(wait_until(lambda: p.live and self.views))
        self.assertEqual(self.ha.ws_subscriptions, [B.watched_entities(self.cfg)])
        self.assertEqual(self.tile("temp"), "19.0°C")
        self.assertEqual(self.tile("ac_status"), "Uit")
        self.assertEqual(self.view()[B.STATUS_KEY], "ok")
        self.assertEqual(p.status(), "ok")
        self.assertEqual(self.ha.state_requests, [])  # no REST polling while live
        self.assertEqual(self.notifies, [])  # the initial state is only a baseline

    def test_state_change_is_pushed(self):
        p = self.start()
        self.assertTrue(wait_until(lambda: p.live))
        t0 = time.monotonic()
        self.ha.set_state(TEMP, "21.5")
        self.assertTrue(wait_until(lambda: self.tile("temp") == "21.5°C", timeout=2))
        self.assertLess(time.monotonic() - t0, 0.5)  # pushed, not the next poll round
        # attribute-only change (the climate's target temperature) and a state change
        self.ha.set_state("climate.office", "heat", temperature=21)
        self.assertTrue(wait_until(lambda: self.tile("ac_status") == "Heat 21°"))
        self.assertTrue(self.view()[("state", "ac_21")])
        self.ha.set_state("climate.office", "heat", temperature=23)
        self.assertTrue(wait_until(lambda: self.tile("ac_status") == "Heat 23°"))
        self.assertEqual((self.view()[("state", "ac_21")], self.view()[("state", "ac_23")]),
                         (False, True))
        # an entity that disappears shows --
        self.ha.remove_state(TEMP)
        self.assertTrue(wait_until(lambda: self.tile("temp") == "--"))
        self.assertEqual(self.ha.state_requests, [])

    def test_reconnect_after_drop(self):
        p = self.start()
        self.assertTrue(wait_until(lambda: p.live))
        self.ha.drop_ws()
        self.assertTrue(wait_until(lambda: self.ha.ws_auth_ok >= 2 and p.live))
        self.ha.set_state(TEMP, "23.0")
        self.assertTrue(wait_until(lambda: self.tile("temp") == "23.0°C"))
        self.assertEqual(p.status(), "ok")

    def test_resubscribe_when_layout_entities_change(self):
        p = self.start()
        self.assertTrue(wait_until(lambda: p.live))
        new = B.load_config(OFFICE)
        new.ha_url, new.ha_timeout, new.poll_interval = self.ha.url, 2, 0.2
        del new.tiles["humidity"]
        new.tiles["power2"] = B.TileSpec(entity="sensor.new_power", suffix=" W")
        self.ha.set_state("sensor.new_power", "42")
        self.cfg = new  # what a live layout reload does
        self.assertTrue(wait_until(lambda: len(self.ha.ws_subscriptions) == 2))
        self.assertTrue(wait_until(lambda: self.tile("power2") == "42 W"))
        self.assertNotIn(("tile", "humidity"), self.view())
        self.assertEqual(self.ha.ws_unsubscribes, 1)
        self.assertIn("sensor.new_power", self.ha.ws_subscriptions[-1])
        self.ha.set_state("sensor.new_power", "43")
        self.assertTrue(wait_until(lambda: self.tile("power2") == "43 W"))
        self.assertEqual(self.notifies, [])

    def test_ping_keeps_a_quiet_link_checked(self):
        p = self.start(WS_PING_AFTER=0.1)
        self.assertTrue(wait_until(lambda: p.live))
        self.assertTrue(wait_until(lambda: self.ha.ws_pings >= 2))
        self.assertTrue(p.live)

    def test_notify_only_on_real_changes(self):
        p = self.start()
        self.assertTrue(wait_until(lambda: p.live))
        self.ha.set_state(NOTIFY, "first")
        self.assertTrue(wait_until(lambda: self.notifies == ["first"]))
        # an outage: a value that changed while HA was unreachable is a baseline on reconnect
        self.ha.status_override = 503
        self.ha.drop_ws()
        self.assertTrue(wait_until(lambda: p.status() == "down"))
        self.ha.set_state(NOTIFY, "during the outage")
        self.ha.status_override = None
        self.assertTrue(wait_until(lambda: p.live and p.status() == "ok"))
        self.ha.drop_ws()  # and once more, plain reconnect
        self.assertTrue(wait_until(lambda: p.live and self.ha.ws_auth_ok >= 3))
        time.sleep(0.2)
        self.assertEqual(self.notifies, ["first"])
        self.ha.set_state(NOTIFY, "second")
        self.assertTrue(wait_until(lambda: self.notifies == ["first", "second"]))
        time.sleep(0.2)
        self.assertEqual(self.notifies, ["first", "second"])  # once, not resent


class FallbackTests(LiveBase):
    def test_falls_back_to_polling_and_back(self):
        self.ha.ws_enabled = False  # e.g. a proxy without websocket upgrades
        p = self.start(WS_RETRY_MIN=0.3, WS_RETRY_MAX=0.3)
        self.assertTrue(wait_until(lambda: len(self.ha.state_requests) >= 14))
        self.assertFalse(p.live)
        self.assertEqual(p.status(), "ok")
        self.ha.set_state(TEMP, "20.5")
        self.assertTrue(wait_until(lambda: self.tile("temp") == "20.5°C"))
        self.ha.ws_enabled = True
        self.assertTrue(wait_until(lambda: p.live))
        n = len(self.ha.state_requests)
        time.sleep(0.5)
        self.assertEqual(len(self.ha.state_requests), n)  # polling stopped once live

    def test_forced_polling(self):
        self.cfg.state_source = "poll"
        p = self.start()
        self.assertTrue(wait_until(lambda: len(self.ha.state_requests) >= 14))
        self.assertEqual(self.ha.ws_connects, 0)
        self.assertFalse(p.live)
        self.assertEqual(self.tile("temp"), "19.0°C")

    def test_ha_down_shows_dashes_then_recovers(self):
        p = self.start()
        self.assertTrue(wait_until(lambda: p.live))
        self.ha.status_override = 503
        self.ha.drop_ws()
        self.assertTrue(wait_until(lambda: p.status() == "down"))
        self.assertEqual(self.tile("temp"), "--")
        self.assertFalse(self.view()[("state", "ac_off")])
        self.assertEqual(self.view()[B.STATUS_KEY], "down")
        self.ha.status_override = None
        self.assertTrue(wait_until(lambda: p.live and p.status() == "ok"))
        self.assertEqual(self.tile("temp"), "19.0°C")
        self.assertEqual(self.notifies, [])

    def test_ha_down_logs_one_line(self):
        records = []

        class H(B.logging.Handler):
            def emit(self, r):
                records.append(r)

        h = H(B.logging.WARNING)
        self.addCleanup(setattr, B.log, "handlers", B.log.handlers)
        self.addCleanup(B.log.setLevel, B.log.level)
        B.log.handlers = [h]
        B.log.setLevel(B.logging.WARNING)
        self.ha.status_override = 503
        p = self.start()
        self.assertTrue(wait_until(lambda: p.status() == "down"))
        time.sleep(0.8)  # several failed websocket retries and REST polls
        msgs = [r.getMessage() for r in records]
        self.assertEqual(msgs, ["HA state poll failed; tiles show --"])

    def test_config(self):
        self.assertEqual(B.parse_config({}).state_source, "auto")
        self.assertEqual(B.parse_config({"state": {"source": "poll"}}).state_source, "poll")
        with self.assertRaises(B.ConfigError):
            B.parse_config({"state": {"source": "push"}})
        self.assertEqual(B.parse_config({"state": {"auth_retry": 1}}).auth_retry, 5.0)
        self.assertEqual(B.parse_config({}).auth_retry, 300.0)


class AuthTests(LiveBase):
    def test_websocket_auth_invalid(self):
        p = self.start(token="wrong-token")
        self.assertTrue(wait_until(lambda: p.status() == "auth"))
        self.assertEqual(self.ha.ws_auth_invalid, 1)
        self.assertEqual(self.tile("temp"), "--")
        self.assertEqual(self.view()[B.STATUS_KEY], "down")  # the deck: amber, as for down
        time.sleep(0.6)  # slow retry: HA is left alone (auth_retry = 300 s)
        self.assertEqual((self.ha.ws_connects, self.ha.unauthorized), (1, 0))

    def test_rest_401_when_polling(self):
        self.cfg.state_source = "poll"
        p = self.start(token="wrong-token")
        self.assertTrue(wait_until(lambda: p.status() == "auth"))
        time.sleep(0.6)
        self.assertEqual(self.ha.unauthorized, 1)  # one 401, then quiet

    def test_retry_after_auth_retry(self):
        self.cfg.auth_retry = 0.3
        p = self.start(token="wrong-token")
        self.assertTrue(wait_until(lambda: self.ha.ws_auth_invalid >= 3, timeout=5))
        self.assertEqual(p.status(), "auth")

    def test_token_file_fixed_is_picked_up(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "ha_token"
            f.write_text("wrong-token", encoding="utf-8")
            self.cfg.token_file = str(f)
            tokens = B.TokenSource(self.cfg, env={})
            self.assertEqual(tokens.load(), "wrong-token")
            got: list = []
            tokens.listeners.append(got.append)
            p = self.start(token="", tokens=tokens)
            self.assertTrue(wait_until(lambda: p.status() == "auth"))
            self.assertEqual(tokens.hint(), str(f))
            f.write_text(TOKEN + "\n", encoding="utf-8")
            self.assertTrue(wait_until(lambda: p.live and p.status() == "ok", timeout=5))
            self.assertEqual(self.tile("temp"), "19.0°C")
            self.assertEqual(got, [TOKEN])  # the service client / voice get the new token
            p.stop()
            p.thread.join(2)

    def test_missing_token_is_a_clean_auth_status(self):
        with tempfile.TemporaryDirectory() as d:
            self.cfg.token_file = str(Path(d) / "nope")
            tokens = B.TokenSource(self.cfg, env={})
            self.assertIsNone(tokens.load())
            self.assertIn("cannot read token_file", tokens.error)
            p = self.start(token="", tokens=tokens)
            self.assertTrue(wait_until(lambda: p.status() == "auth"))
            time.sleep(0.3)
            self.assertEqual((self.ha.ws_connects, self.ha.unauthorized), (0, 0))
            self.assertEqual(self.tile("temp"), "--")
            # status.json -> tray: amber, names the token file, one notification
            br = B.Bridge(self.cfg, dispatcher=None, use_adb=False)  # type: ignore[arg-type]
            br.connected.set()
            sf = B.StatusFile(Path(d) / "status.json", br, p.status, token_hint=tokens.hint())
            snap = sf.snapshot()
            self.assertEqual((snap["ha"], snap["token_file"]), ("auth", tokens.hint()))
            self.assertNotIn(TOKEN, repr(snap))
            set_language("en")
            s = tray_status.evaluate(snap, snap["ts"], 10)
            self.assertEqual((s.state, s.kind), ("amber", "auth"))
            # J27: plain words, and no token path in what a user reads
            self.assertEqual(s.detail, "Home Assistant refused access – renew it in "
                                       "Settings › Home Assistant")
            p.stop()
            p.thread.join(2)

    def test_token_never_in_status_without_auth(self):
        br = B.Bridge(self.cfg, dispatcher=None, use_adb=False)  # type: ignore[arg-type]
        sf = B.StatusFile(Path(tempfile.gettempdir()) / "x.json", br, lambda: "ok",
                          token_hint="~/.config/navdeck/ha_token")
        self.assertNotIn("token_file", sf.snapshot())

    def test_env_token_hint(self):
        tokens = B.TokenSource(self.cfg, env={"HA_TOKEN": TOKEN})
        self.assertEqual(tokens.load(), TOKEN)
        self.assertEqual(tokens.hint(), "HA_TOKEN")
        self.assertFalse(tokens.changed())


class TrayAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        set_language("en")
        self.mode = "problems"
        self.d = tray_status.Debouncer(lambda: self.mode)

    def st(self, ha: str, link: bool = True) -> tray_status.Status:
        return tray_status.evaluate({"ts": 100, "link": link, "ha": ha,
                                     "token_file": "~/.config/navdeck/ha_token"}, 100, 10)

    def test_texts(self):
        s = self.st("auth")
        self.assertEqual(s.detail, "Home Assistant refused access – renew it in "
                                   "Settings › Home Assistant")
        self.assertLessEqual(len(s.tooltip()), 127)
        self.assertNotIn("ha_token", s.tooltip())
        self.assertEqual(self.st("auth", link=False).state, "red")
        set_language("nl")
        self.assertIn("weigert de toegang", self.st("auth").detail)

    def test_one_notification_even_at_startup(self):
        self.assertEqual(self.d.update(self.st("auth")), (True, True))
        for _ in range(3):
            self.assertEqual(self.d.update(self.st("auth"))[1], False)
        self.d.update(self.st("ok"))
        self.d.update(self.st("ok"))
        self.assertEqual(self.d.shown, "green")
        # the token broke again later: notified again, once
        self.assertEqual([self.d.update(self.st("auth"))[1] for _ in range(3)],
                         [True, False, False])

    def test_auth_replaces_the_colour_notification(self):
        self.d.update(self.st("ok"))
        n = [self.d.update(self.st("auth"))[1] for _ in range(4)]
        self.assertEqual(n, [True, False, False, False])

    def test_off_means_off(self):
        self.mode = "off"
        self.assertEqual(self.d.update(self.st("auth")), (True, False))


if __name__ == "__main__":
    unittest.main()
