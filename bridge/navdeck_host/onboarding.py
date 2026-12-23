"""The host's onboarding endpoints (docs/user-journey.md J4–J8, J26), mixed into ``Host``.

- ``GET ha/discover``: Home Assistant on the LAN (``mdns``).
- ``POST config/homeassistant/test {url?, token?}``: ``ha_override`` lets Setup check a
  pasted token before it is saved.
- ``GET adb/tools``, ``POST adb/install-tools {confirm}``: the Android connection tools
  (Google's platform-tools) and installing them with winget after the user agreed.
- ``GET adb/devices``, ``GET adb/diagnose``: what adb and Windows see (``devices``); a
  TomTom sat-nav on the USB network (RNDIS) is ``adb connect``-ed first (J9).
- ``POST decks {name, serial, layout?, language?, label?}``: add a deck.
- ``self_setup``: no endpoint; the status poll fills in what a deck that skipped *Add a
  deck* misses (its serial, its device family's settings).

Kept apart from ``core.py`` so the rest of the host stays readable; it uses ``Host``'s
config helpers (``deck_tables``, ``_config_text``, ``_config_changed``, …).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import tomllib
import uuid
from typing import Any, Callable, Mapping

import dpapi
from i18n import tr
from . import devices as dev_mod, mdns, tomlpatch

log = logging.getLogger("navdeck.host")

PLATFORM_TOOLS_URL = "https://developer.android.com/tools/releases/platform-tools"
WINGET_ID = "Google.PlatformTools"
FIRST_PORT = 7070
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
PROBE_CACHE_S = 30.0
LOCAL_HEADER = "# This machine only (git-ignored): additions to bridge.toml.\n"
SELF_SETUP_EVERY = 10.0  # seconds between two looks for a deck's missing settings


class OnboardingMixin:
    # -- the token at rest (J26) -------------------------------------------------------------
    def encrypt_token_file(self) -> bool:
        """A plain token file (NavDeck before J26) is rewritten encrypted for this Windows
        user. Only on Windows, only when this host runs the bridge (which reads both forms).
        Never raises: on any problem the plain file stays and still works."""
        if not dpapi.available():
            return False
        try:
            raw = tomllib.loads(self._config_text())
        except Exception:  # noqa: BLE001 - no or broken config: nothing to do
            return False
        tbl = raw.get("homeassistant") if isinstance(raw.get("homeassistant"), dict) else {}
        p = self._token_path(tbl)
        if p is None:
            return False
        try:
            text = p.read_text(encoding="utf-8")
            if not text.strip() or dpapi.is_encrypted(text):
                return False
            enc = dpapi.encode(text)
            if dpapi.decode(enc) != text.strip():  # never replace what we can't read back
                return False
            from .core import atomic_write
            atomic_write(p, enc)
        except (OSError, dpapi.DpapiError) as e:
            log.warning("token file left as it is (%s)", e)
            return False
        log.info("HA token file encrypted for this Windows user (%s)", p)
        return True

    # -- Home Assistant (J6) -------------------------------------------------------------------
    def ha_override(self, body: Mapping[str, Any]) -> tuple[str, str, Any, float] | None:
        """``(url, token, ssl context, timeout)`` from a Setup form that isn't saved yet:
        ``url`` and/or ``token`` from the body, the rest from the config. ``None`` = use the
        saved settings as they are."""
        from .core import ApiError, _url, bad
        url, token = body.get("url"), body.get("token")
        if url is None and token is None:
            return None
        if url is not None and (not isinstance(url, str) or _url(url.strip())):
            raise bad("url: must start with http:// or https://", "bad_value")
        if token is not None and (not isinstance(token, str) or not token.strip()
                                  or any(c.isspace() for c in token.strip())):
            raise bad("token: one line of text without spaces", "bad_value")
        verify, timeout, saved_url = True, 5.0, ""
        try:
            raw = tomllib.loads(self._config_text())
            ha = raw.get("homeassistant") if isinstance(raw.get("homeassistant"), dict) else {}
            verify = ha.get("verify_tls", True) is not False
            timeout = float(ha.get("timeout", 5))
            saved_url = str(ha.get("url", ""))
        except (ApiError, tomllib.TOMLDecodeError, TypeError, ValueError):
            pass
        url = (url or saved_url).strip().rstrip("/")
        if not url:
            raise ApiError(422, "no_url", "homeassistant.url is not set")
        if token is None:
            token = self._ha()[1]  # the saved one (ApiError no_token when there is none)
        ctx = None
        if url.startswith("https") and not verify:
            import ssl
            ctx = ssl._create_unverified_context()  # noqa: S323 - the user opted out
        return url, token.strip(), ctx, timeout

    def ha_discover(self, timeout: float = 2.0, *,
                    finder: Callable[..., list[dict[str, Any]]] | None = None) -> dict[str, Any]:
        timeout = max(0.5, min(5.0, float(timeout)))
        found = (finder or mdns.discover)(timeout)
        return {"found": found}

    # -- Android connection tools (J4, app side) ---------------------------------------------
    def adb_tools(self) -> dict[str, Any]:
        return {"adb": self.find_adb(), "winget": bool(shutil.which("winget")),
                "package": WINGET_ID, "download_url": PLATFORM_TOOLS_URL}

    def install_adb_tools(self, body: Mapping[str, Any], *,
                          runner: Callable[..., Any] | None = None,
                          run: Callable[[Callable[[], None]], None] | None = None
                          ) -> dict[str, Any]:
        """``winget install Google.PlatformTools`` as a job, only with ``confirm: true`` (the
        app has shown Google's licence and the user agreed), then look for adb again."""
        from .core import ApiError, Job, JOBS_KEPT
        if body.get("confirm") is not True:
            raise ApiError(428, "confirm", "installing needs the user's consent")
        winget = shutil.which("winget")
        if not winget:
            raise ApiError(409, "no_winget", tr("ob_tools_no_winget"))
        job = Job(uuid.uuid4().hex[:12], "tools")
        with self._lock:
            self.jobs[job.id] = job
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-JOBS_KEPT]:
                self.jobs.pop(old.id, None)
        cmd = [winget, "install", "--id", WINGET_ID, "--exact", "--source", "winget",
               "--accept-package-agreements", "--accept-source-agreements",
               "--disable-interactivity"]

        def work() -> None:
            job.lines.append("winget install --id " + WINGET_ID)
            try:
                r = (runner or subprocess.run)(
                    cmd, capture_output=True, text=True, timeout=900,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                for line in (r.stdout or "").replace("\r", "\n").splitlines():
                    line = line.strip()
                    # winget draws progress bars with block characters: keep the words
                    if line and not re.match(r"^[-\\|/\s█▒░]*[\d.]*\s*(%|[KMG]?B.*)?$", line):
                        job.lines.append(line)
                rc = r.returncode
            except (OSError, subprocess.TimeoutExpired) as e:
                job.lines.append(f"error: {e}")
                rc = 1
            found = self.find_adb()
            if found:
                self.use_found_adb()
                job.lines.append(f"adb: {found}")
                if self.mode == "own" and self.supervisor is not None:
                    self.supervisor.restart()  # it runs adb by name: give it the new PATH
            else:
                job.lines.append(f"winget exit {rc}; adb still not found")
            job.code = 0 if found else (rc or 1)
            job.state = "done" if found else "failed"
            self.events.push("job", id=job.id, state=job.state)

        (run or (lambda fn: threading.Thread(target=fn, name="tools", daemon=True).start()))(
            work)
        return self.job(job.id)

    # -- devices (J7, J8) ----------------------------------------------------------------------
    def _unbound(self, tables: Mapping[str, Mapping[str, Any]]) -> list[str]:
        """Enabled decks without a serial: the bridge reaches such a deck with plain ``adb``
        (the only device). A fresh config has one: ``deck`` (``userconfig.seed``)."""
        return [n for n, d in tables.items()
                if d.get("enabled") is not False and not d.get("serial")]

    def _deck_linked(self, name: str) -> bool:
        st = self.read_status() or {}
        devs = st.get("devices") if isinstance(st.get("devices"), dict) else {}
        d = devs.get(name) if isinstance(devs, dict) else None
        return bool(isinstance(d, dict) and d.get("link"))

    def _adb_runner(self) -> Callable[..., Any]:
        return self.adb_runner or subprocess.run

    def _rndis_discovery(self) -> dev_mod.RndisDiscovery | None:
        """The USB-network check for a NAV4 sat-nav (J9), one per host so its throttle
        holds. Off when adb is faked (tests) unless a ``net_runner`` fake is set too, and off
        Windows."""
        disc = getattr(self, "_rndis", None)
        if disc is not None:
            return disc
        net = getattr(self, "net_runner", None)
        if net is None:
            if self.adb_runner is not None or os.name != "nt":
                return None
            net = subprocess.run
        self._rndis = dev_mod.RndisDiscovery(net_runner=net, clock=self.monotonic)
        return self._rndis

    def _probe_cached(self, adb: str, serial: str) -> dict[str, Any]:
        cache = getattr(self, "_probe_cache", None)
        if cache is None:
            cache = self._probe_cache = {}
        hit = cache.get(serial)
        if hit and self.monotonic() - hit[0] < PROBE_CACHE_S:
            return hit[1]
        info = dev_mod.probe(adb, serial, self._adb_runner())
        if info:
            cache[serial] = (self.monotonic(), info)
        return info

    def adb_devices(self) -> dict[str, Any]:
        """Every device adb sees, with model, Android version, root and (when known) the
        screen, and the deck that already has it (``deck``)."""
        adb = self.find_adb()
        if not adb:
            return {"adb": None, "devices": [], "unbound": []}
        tables = self.deck_tables()
        unbound = self._unbound(tables)
        linked = unbound[0] if len(unbound) == 1 and self._deck_linked(unbound[0]) else None
        runner = self._adb_runner()

        def cached_runner(cmd: list[str], **kw: Any) -> Any:
            if len(cmd) >= 4 and cmd[1] == "-s" and cmd[3] == "shell":  # a probe: cached
                return _ProbeResult(self._probe_cached(adb, cmd[2]))
            return runner(cmd, **kw)

        devices = dev_mod.list_devices(adb, tables, linked_unbound=linked,
                                       runner=cached_runner, discover=self._rndis_discovery())
        for d in devices:  # a claimed deck's screen is known from its hello
            if d.get("deck") and not d.get("screen"):
                caps = self._deck_caps(d["deck"])
                if caps.get("screen_w") and caps.get("screen_h"):
                    d["screen"] = {"width": caps["screen_w"], "height": caps["screen_h"]}
        return {"adb": adb, "devices": devices, "unbound": unbound}

    def _deck_caps(self, name: str) -> dict[str, Any]:
        try:
            import bridge as B
            host = self.load_host()
            caps = B.DeckStore(host.decks_file).deck(name).get("caps")
            return caps if isinstance(caps, dict) else {}
        except Exception:  # noqa: BLE001 - caps are a nice-to-have here
            return {}

    def adb_diagnose(self, *, pnp: Callable[[], dict[str, Any] | None] | None = None
                     ) -> dict[str, Any]:
        """One plain state for the device-prep page (``devices.diagnose``)."""
        info = self.adb_devices()
        seen = (pnp or dev_mod.pnp_android)() if info["adb"] else None
        out = dev_mod.diagnose(info["adb"], info["devices"], seen)
        out["adb"] = info["adb"]
        out["usb"] = {k: v for k, v in (seen or {}).items() if k != "names"} or None
        return out

    # -- add a deck (J8) -----------------------------------------------------------------------
    def add_deck(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """``[devices.<name>]`` (port, layout, language, profile keys) in bridge.toml, the
        serial in bridge.local.toml (this PC only), then restart the bridge.

        A config whose one deck has no serial (a fresh one: ``deck``) gets special care:
        - that deck is linked and this is the only device: it *is* this device, so it just
          gets the serial (``adopted``);
        - it never linked (no deploy state, not linked now): it was a placeholder and is
          replaced (``replaced``);
        - otherwise 409 ``unbound_deck``: NavDeck can't tell the two apart.
        """
        from .core import ApiError, atomic_write, bad
        name, serial = body.get("name"), body.get("serial")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise bad(tr("ob_err_name"), "bad_value")
        if not isinstance(serial, str) or not serial.strip() or not serial.isprintable() \
                or any(c.isspace() for c in serial) or '"' in serial or "\\" in serial:
            raise bad("serial: the device's adb serial", "bad_value")
        layout = body.get("layout")
        language = body.get("language")
        label = body.get("label")
        if layout is not None and (not isinstance(layout, str) or not NAME_RE.match(layout)):
            raise bad("layout: a layout id", "bad_value")
        if language is not None and language not in ("en", "nl"):
            raise bad("language: en or nl", "bad_value")
        if label is not None and (not isinstance(label, str) or len(label) > 40):
            raise bad("label: up to 40 characters", "bad_value")
        text = self._config_text()
        try:
            raw = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ApiError(422, "bad_config", str(e)) from None
        if "devices" not in raw:
            raise ApiError(409, "legacy_config", tr("ob_err_legacy"))
        tables = self.deck_tables()
        for n, d in tables.items():
            if str(d.get("serial", "")) == serial:
                raise ApiError(409, "serial_used", tr("ob_err_serial_used", deck=n))

        # what the device is: refuse Android < 2.3, apply a known model's profile
        adb = self.find_adb()
        info = self._probe_cached(adb, serial) if adb else {}
        if info.get("sdk") is not None and info["sdk"] < dev_mod.MIN_SDK:
            raise ApiError(422, "too_old", tr("ob_err_too_old",
                                              android=info.get("android") or info["sdk"]))
        prof = dev_mod.profile_for({**info, "serial": serial}) if info else None

        unbound = self._unbound(tables)
        replaced = None
        if unbound:
            u = unbound[0]
            if self._deck_linked(u):
                ready = [d for d in dev_mod.adb_devices(adb, self._adb_runner())
                         if d["state"] == "device"] if adb else []
                if [d["serial"] for d in ready] == [serial]:
                    return self._adopt(u, serial, label)
                raise ApiError(409, "unbound_deck", tr("ob_err_unbound", deck=u))
            if self._deck_caps(u) or self._deployed(u):
                raise ApiError(409, "unbound_deck", tr("ob_err_unbound", deck=u))
            replaced = u
        if name in tables and name != replaced:
            raise ApiError(409, "exists", tr("ob_err_exists", deck=name))

        local = self.local_config_path()
        local_text = local.read_text(encoding="utf-8") if local.is_file() else \
            LOCAL_HEADER
        main = text
        old_layout = None
        if replaced:
            old_layout = tables.get(replaced, {}).get("layout")
            main = tomlpatch.remove_table(main, f"devices.{replaced}")
            local_text = tomlpatch.remove_table(local_text, f"devices.{replaced}")
            tables = {n: d for n, d in tables.items() if n != replaced}
        used = {d.get("port", FIRST_PORT) for d in tables.values()}
        port = FIRST_PORT
        while port in used:
            port += 1
        values: dict[str, Any] = {"port": port}
        layout = layout or old_layout or self._default_layout()
        if layout:
            values["layout"] = layout
        if language:
            values["language"] = language
        if prof:
            values.update(prof["keys"])
        try:
            main = tomlpatch.patch(main, f"devices.{name}", values)
            local_text = tomlpatch.patch(local_text, f"devices.{name}", {"serial": serial})
        except tomlpatch.PatchError as e:
            raise ApiError(422, "patch_failed", str(e)) from None
        atomic_write(self.config_path(), main)
        atomic_write(local, local_text)
        if replaced and replaced in self.settings.deck_names:
            names = {k: v for k, v in self.settings.deck_names.items() if k != replaced}
            self.put_settings({"deck_names": names})
        if label:
            self.put_settings({"deck_names": {**self.settings.deck_names, name: label}})
        log.info("deck %s added (port %s%s%s)", name, port,
                 f", profile {prof['id']}" if prof else "",
                 f", replaces {replaced}" if replaced else "")
        out = self._config_changed("add", name)
        out.update({"name": name, "port": port, "layout": layout, "replaced": replaced,
                    "adopted": False, "profile": {"id": prof["id"], "label": prof["label"]}
                    if prof else None, "root": info.get("root"),
                    "android": info.get("android")})
        return out

    def _adopt(self, name: str, serial: str, label: Any) -> dict[str, Any]:
        from .core import ApiError, atomic_write
        local = self.local_config_path()
        text = local.read_text(encoding="utf-8") if local.is_file() else \
            LOCAL_HEADER
        info = {**self._known_device(name), "serial": serial}
        try:
            new = tomlpatch.patch(text, f"devices.{name}",
                                  {"serial": serial, **self._missing_keys(name, info)})
        except tomlpatch.PatchError as e:
            raise ApiError(422, "patch_failed", str(e)) from None
        atomic_write(local, new)
        if isinstance(label, str) and label:
            self.put_settings({"deck_names": {**self.settings.deck_names, name: label}})
        log.info("deck %s now has its serial", name)
        out = self._config_changed("adopt", name)
        tbl = self.deck_tables().get(name, {})
        out.update({"name": name, "port": tbl.get("port", FIRST_PORT),
                    "layout": tbl.get("layout"), "replaced": None, "adopted": True,
                    "profile": None, "root": None, "android": None})
        return out

    # -- a deck that skipped "Add a deck" --------------------------------------------------------
    def _known_device(self, name: str) -> dict[str, Any]:
        """Manufacturer and model as the deck itself said in its last hello (decks.json), so
        a deck is recognised without adb and while it's away."""
        dev = self._deck_caps(name).get("device")
        return dict(dev) if isinstance(dev, dict) else {}

    def _missing_keys(self, name: str, info: Mapping[str, Any]) -> dict[str, Any]:
        """The device profile's keys that the deck's table doesn't have. A key that is there
        stays as it is, whatever its value (``dismiss_overlays = false`` is a choice), and a
        ``[voice] mic_gain`` for every deck wins over the profile's."""
        prof = dev_mod.profile_for(info)
        if not prof:
            return {}
        have = self.deck_tables().get(name, {})
        keys = {k: v for k, v in prof["keys"].items() if k not in have}
        if "mic_gain" in keys:
            try:
                voice = tomllib.loads(self._config_text()).get("voice")
            except tomllib.TOMLDecodeError:
                voice = None
            if isinstance(voice, dict) and voice.get("mic_gain", -1) != -1:
                del keys["mic_gain"]
        return keys

    def _self_setup_serial(self, name: str) -> str | None:
        """The serial of a deck that has none, or ``None`` when it isn't certain which device
        it is: a linked deck is the only device adb has (the bridge reached it with plain
        ``adb``); one that isn't linked must have said before that it is a TomTom sat-nav,
        whose serial is always the same. A placeholder that never linked is left for *Add a
        deck*: a phone on the USB port isn't a deck."""
        adb = self.find_adb()
        if not adb:
            return None
        runner = self._adb_runner()
        try:  # a status file left by a bridge that died says nothing about now
            fresh = self.clock() - float((self.read_status() or {}).get("ts", 0)) \
                <= self.settings.stale_after
        except (TypeError, ValueError):
            fresh = False
        linked = fresh and self._deck_linked(name)
        known = self._known_device(name)
        sat_nav = bool(known) and dev_mod.is_nav4(known)
        if not linked and not sat_nav:
            return None
        found = dev_mod.adb_devices(adb, runner)
        discover = self._rndis_discovery()
        if not linked and discover is not None and discover(adb, found, runner):
            found = dev_mod.adb_devices(adb, runner)
        ready = [d["serial"] for d in found if d["state"] == "device"]
        if sat_nav and dev_mod.RNDIS_SERIAL in ready:
            return dev_mod.RNDIS_SERIAL
        return ready[0] if linked and len(ready) == 1 else None

    def self_setup(self) -> bool:
        """Complete the config of a deck that never went through *Add a deck*. A fresh config's
        ``deck`` links by itself when adb happens to know the device, and then missed its
        serial (without it a TomTom sat-nav is gone after the next adb restart, and its app
        can't be updated) and its family's settings (``dismiss_overlays``: TomTom's "connected
        to your computer" screen stayed up). Both go in bridge.local.toml: this PC only.
        ``True`` when it changed something; the bridge is then restarted."""
        from .core import atomic_write
        if self.mode != "own" or any(j.state == "running" for j in list(self.jobs.values())):
            return False  # someone else's bridge, or an install that waits for the deck
        tables = self.deck_tables(cached=True)
        enabled = [n for n, d in tables.items() if d.get("enabled") is not False]
        try:
            raw = tomllib.loads(self._config_text())
        except tomllib.TOMLDecodeError:
            return False
        if "devices" not in raw:
            return False  # a legacy actions.toml
        if len(enabled) == 1 and self._unbound(tables) \
                and (raw.get("bridge") or {}).get("adb_forward", True) is not False:
            serial = self._self_setup_serial(enabled[0])
            if serial and all(str(d.get("serial", "")) != serial for d in tables.values()):
                self._adopt(enabled[0], serial, None)
                return True
        patches = {}
        for n in enabled:
            info = {**self._known_device(n), "serial": tables[n].get("serial")}
            keys = self._missing_keys(n, info)
            if keys:
                patches[n] = keys
        if not patches:
            return False
        local = self.local_config_path()
        text = local.read_text(encoding="utf-8") if local.is_file() else LOCAL_HEADER
        for n, keys in patches.items():
            text = tomlpatch.patch(text, f"devices.{n}", keys)
        atomic_write(local, text)
        for n, keys in patches.items():
            log.info("deck %s: settings for its model added (%s)", n, ", ".join(keys))
        self._config_changed("profile", ", ".join(patches))
        return True

    def self_setup_tick(self, *, run: Callable[[Callable[[], None]], None] | None = None
                        ) -> None:
        """The status poll's call: at most every ``SELF_SETUP_EVERY`` s and on its own thread,
        as adb can take seconds."""
        now = self.monotonic()
        if self.shutting_down or getattr(self, "_self_setup_busy", False) \
                or now < getattr(self, "_self_setup_next", 0.0):
            return
        self._self_setup_next = now + SELF_SETUP_EVERY
        self._self_setup_busy = True

        def work() -> None:
            try:
                self.self_setup()
            except Exception:  # noqa: BLE001 - tried again later; the deck works as it did
                log.exception("completing the deck's settings failed")
            finally:
                self._self_setup_busy = False

        (run or (lambda fn: threading.Thread(target=fn, name="self-setup", daemon=True).start()))(
            work)

    def _deployed(self, name: str) -> bool:
        try:
            import bridge as B
            return bool(B.DeckStore(self.load_host().decks_file).deck(name))
        except Exception:  # noqa: BLE001
            return False

    def _default_layout(self) -> str | None:
        """``example`` (fake entities, but it shows what a deck can do) until J11's starter
        layout from the user's own Home Assistant exists."""
        try:
            ids = [entry["id"] for entry in self.layouts()]
        except Exception:  # noqa: BLE001
            return None
        return "example" if "example" in ids else (ids[0] if ids else None)


class _ProbeResult:
    """Feeds a cached probe back through ``devices.probe``'s parser."""

    def __init__(self, info: Mapping[str, Any]) -> None:
        self.returncode = 0 if info else 1
        lines = []
        if info:
            for key, field in (("M", "manufacturer"), ("D", "model"), ("P", "device")):
                lines.append(f"{key}={info.get(field) or ''}")
            lines.append(f"R={info.get('android') or ''}")
            lines.append(f"S={info.get('sdk') if info.get('sdk') is not None else ''}")
            lines.append("I=uid=0(root)" if info.get("root") else "I=uid=2000(shell)")
            scr = info.get("screen")
            lines.append(f"W=Physical size: {scr['width']}x{scr['height']}" if scr else "W=")
            lines.append("B=1" if info.get("boot_anim") else "B=")
            lines.append("K=" + " ".join(f"/data/data/{p}" for p in info.get("packages") or ()))
        self.stdout = "\n".join(lines)
        self.stderr = ""
