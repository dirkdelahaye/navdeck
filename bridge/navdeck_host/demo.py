"""The virtual demo deck behind the API: ``layout_editor.Demo`` plus what the tkinter window
kept itself (the last valid config while the layout has errors, the event log, the live
poll thread). The app draws the deck and handles gestures; it sends presses, dimmer levels
and thermostat changes here (it throttles fader drags itself, like ``dimmer.Throttle``, and
debounces thermostat -/+ like ``climate.ClimateControl``).
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

import bridge as B
import layout_editor as E
import layouts as L
from i18n import tr

LOG_KEPT = 100
LIVE_POLL_S = 2.0


view_json = B.view_json


class DemoSession:
    def __init__(self, doc: E.EditorDoc, lang: str, host: B.Host | None, icons: set[str], *,
                 client_factory: Callable[[B.Config], Any] | None = None,
                 reader_factory: Callable[[B.Config], Any] | None = None,
                 poll_every: float = LIVE_POLL_S) -> None:
        self.layout_id = doc.id
        self.client_factory, self.reader_factory = client_factory, reader_factory
        self.poll_every = poll_every
        self.lock = threading.RLock()
        self.demo: E.Demo | None = None
        self.spec: dict[str, Any] | None = None
        self.errors: list[str] = []
        self.lang = lang
        self.log: list[dict[str, Any]] = []
        self.seq = 0
        self._stop = threading.Event()
        self._poller: threading.Thread | None = None
        # the Windows app's "PC keys" switch (settings.json pc_keys); bridge.toml's is in cfg
        self.pc_keys: Callable[[], bool] = lambda: True
        self.update(doc, lang, host, icons)

    # -- config ------------------------------------------------------------------------------
    def update(self, doc: E.EditorDoc, lang: str, host: B.Host | None, icons: set[str]) -> None:
        """A new version of the layout: keep the demo (and its states) if it is valid, else
        keep showing the last valid version."""
        v = E.validate(doc, icons)
        with self.lock:
            self.lang = lang
            self.errors = [i.message for i in v.errors]
            if v.errors or v.layout is None:
                return
            try:
                cfg = E.demo_config(v.layout, lang, host)
            except B.ConfigError as e:
                self.errors = [str(e)]
                return
            self.spec = L.spec(v.layout, lang)
            if self.demo is None:
                self.demo = E.Demo(cfg, client_factory=self.client_factory,
                                   reader_factory=self.reader_factory)
            else:
                self.demo.set_config(cfg)

    def close(self) -> None:
        self._stop.set()
        with self.lock:
            if self.demo is not None and self.demo.live:
                self.demo.set_live(False)

    def say(self, text: str, level: str = "info") -> None:
        self.seq += 1
        self.log.append({"id": self.seq, "ts": time.time(), "level": level, "text": text})
        del self.log[:-LOG_KEPT]

    # -- read --------------------------------------------------------------------------------
    def unknown(self) -> set[str]:
        with self.lock:
            return set(self.demo.unknown) if self.demo else set()

    def dimmer_warnings(self) -> list[str]:
        with self.lock:
            return self.demo.dimmer_warnings() if self.demo else []

    def state(self) -> dict[str, Any]:
        with self.lock:
            d = self.demo
            return {
                "layout": self.layout_id, "lang": self.lang,
                "ok": not self.errors, "errors": list(self.errors),
                "stale": bool(self.errors) and d is not None,
                "live": bool(d and d.live), "light": d.light() if d else "green",
                "ha_ok": d.ha_ok if d else None,
                "spec": self.spec,
                "view": view_json(d.view()) if d else {"tiles": {}, "states": {}, "levels": {}},
                "unknown": sorted(d.unknown) if d else [],
                "dimmer_warnings": d.dimmer_warnings() if d else [],
                "log": list(self.log),
            }

    def _need(self) -> E.Demo:
        if self.demo is None:
            from .core import ApiError
            raise ApiError(409, "demo_invalid", tr("ed_demo_stale"))
        return self.demo

    # -- act ---------------------------------------------------------------------------------
    def _result(self, res: E.PressResult) -> dict[str, Any]:
        call, button = res.call, res.button
        if res.event == "hold":  # the log names it "lamp (hold)"
            res = E.PressResult(tr("ed_held", button=res.button), res.event, res.outcome,
                                res.call, res.status)
        if res.outcome == "preview" and call:
            self.say(tr("ed_would_call", button=res.button, call=E.describe_call(call, tr)))
        elif res.outcome == "pc" and call and not (self.pc_keys() and self.demo is not None
                                                     and self.demo.cfg.pc_keys):
            self.say(f"{res.button}: {tr('ed_would_pc_off')}")
        elif res.outcome in ("voice", "backlight", "pc") and call:
            self.say(f"{res.button}: {E.describe_call(call, tr)}")
        elif res.outcome == "sent" and call:
            self.say(tr("ed_called", button=res.button, call=E.describe_call(call, tr),
                        status=res.status))
        elif res.outcome == "error" and call:
            self.say(tr("ed_call_failed", button=res.button, call=E.describe_call(call, tr),
                        error=call.get("error")), "error")
        elif res.outcome == "cooldown":
            self.say(tr("ed_cooldown", button=res.button))
        elif res.outcome == "unconfirmed":
            self.say(tr("ed_unconfirmed", button=res.button), "error")
        return {"button": button, "event": res.event, "outcome": res.outcome,
                "call": call, "status": res.status, "state": self.state()}

    def press(self, button: str, event: str = "press", confirmed: bool = False
              ) -> dict[str, Any]:
        with self.lock:
            return self._result(self._need().press(button, event, confirmed=confirmed))

    def note(self, text: str) -> dict[str, Any]:
        """A line for the demo log from the app's own UI (confirm asked / cancelled)."""
        with self.lock:
            self.say(text)
            return self.state()

    def dimmer(self, button: str, level: int | None = None, on: bool | None = None, *,
               kelvin: int | None = None, rgb: str | None = None) -> dict[str, Any]:
        with self.lock:
            return self._result(self._need().dimmer(button, level=level, on=on, kelvin=kelvin,
                                                    rgb=rgb))

    def climate(self, button: str, kind: str, value: Any) -> dict[str, Any]:
        with self.lock:
            return self._result(self._need().climate(button, kind, value))

    def reset(self) -> dict[str, Any]:
        with self.lock:
            d = self._need()
            if not d.live:
                d.states = E.sample_states(d.cfg)
            d.mapper = B.Mapper(d.cfg, d.clock)
            self.log.clear()
            return self.state()

    def set_live(self, on: bool) -> dict[str, Any]:
        with self.lock:
            d = self._need()
            try:
                d.set_live(on)
            except (B.ConfigError, OSError) as e:
                from .core import ApiError
                raise ApiError(422, "live_unavailable",
                               tr("ed_live_failed", error=e)) from None
            self.say(tr("ed_mode_live") if on else tr("ed_mode_looks"))
        if on:
            self._start_poller()
        return self.state()

    def poll(self) -> dict[str, Any]:
        d = self._need()
        d.poll()  # network; outside the lock (Demo.poll swaps whole dicts)
        return self.state()

    def _start_poller(self) -> None:
        if self._poller is not None and self._poller.is_alive():
            return

        def run() -> None:
            while not self._stop.is_set():
                d = self.demo
                if d is None or not d.live:
                    return
                try:
                    d.poll()
                except Exception:  # noqa: BLE001 - the next round retries
                    pass
                self._stop.wait(self.poll_every)

        self._poller = threading.Thread(target=run, name="demo-poll", daemon=True)
        self._poller.start()
