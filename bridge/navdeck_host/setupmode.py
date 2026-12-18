"""The host's two ways to run a deck (J31), mixed into ``Host``.

- ``GET decks/<name>/setup``: the deck's mode (``simple`` or ``full``), whether a full setup
  is possible (a root adb shell: ``devices.full_setup_for``) and what it does, as plain lines.
- ``POST decks/<name>/setup {mode}``: a job that runs the profile's steps
  (``fullsetup.py``) under the device lock, then records the mode in the deck's config:
  ``setup = "full"`` in this PC's ``bridge.local.toml`` (``simple`` removes the key).
- Status: each deck's ``setup`` and ``full_setup`` (possible: true/false, null = not known
  yet; read once per serial in the background while the deck is connected).

The bridge doesn't read the mode: the host uses it for "Turn off" and for switching decks
off at PC shutdown (``deck_off`` ``only_full``).
"""
from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Callable, Mapping

from i18n import tr
from . import devices as dev_mod, fullsetup, tomlpatch

log = logging.getLogger("navdeck.host")

# the install job's line when a replaced app's deck has to be set up fully again (the app reads
# it: Onboarding.SetupAgain)
SETUP_AGAIN = "full setup needed again"


class SetupMixin:
    # -- what a deck is, and can be ------------------------------------------------------------
    @staticmethod
    def deck_mode(table: Mapping[str, Any]) -> str:
        return "full" if table.get("setup") == "full" else "simple"

    def _deck_serial(self, name: str, tables: Mapping[str, Mapping[str, Any]],
                     adb: str | None) -> str | None:
        """The deck's adb serial; for the one serial-less deck, the only ready device while
        it is linked (as the bridge reaches it with plain ``adb``)."""
        serial = str(tables.get(name, {}).get("serial") or "")
        if serial:
            return serial
        if adb and self._deck_linked(name):
            ready = [d["serial"] for d in dev_mod.adb_devices(adb, self._adb_runner())
                     if d["state"] == "device"]
            if len(ready) == 1:
                return ready[0]
        return None

    def _setup_info(self, name: str) -> tuple[dict[str, Any], str | None, str | None]:
        """(probe info, adb, serial) of a deck; info is ``{}`` when it can't be reached."""
        tables = self._deck_or_404(name)
        adb = self.find_adb()
        serial = self._deck_serial(name, tables, adb)
        if not adb or not serial:
            return {}, adb, serial
        ready = {d["serial"] for d in dev_mod.adb_devices(adb, self._adb_runner())
                 if d["state"] == "device"}
        if serial not in ready:
            return {}, adb, serial
        info = self._probe_cached(adb, serial)
        return ({**info, "serial": serial} if info else {}), adb, serial

    @staticmethod
    def _step_list(steps: tuple[str, ...] | list[str]) -> list[dict[str, str]]:
        return [{"id": s, "label": tr(f"fs_step_{s}")} for s in steps]

    def deck_setup(self, name: str) -> dict[str, Any]:
        tables = self._deck_or_404(name)
        mode = self.deck_mode(tables[name])
        info, _, _ = self._setup_info(name)
        steps = dev_mod.full_setup_for(info) if info else ()
        if info:
            self._remember_full(name, info.get("serial"), bool(steps))
        return {"deck": name, "mode": mode, "connected": bool(info),
                "available": bool(steps), "steps": self._step_list(steps)}

    # -- running it ------------------------------------------------------------------------------
    def set_deck_setup(self, name: str, body: Mapping[str, Any], *,
                       run: Callable[[Callable[[], None]], None] | None = None) -> dict[str, Any]:
        """Full setup (``mode: full``) or "Restore the original setup" (``mode: simple``) as a
        job. Refused when the deck isn't connected, or (full) can't have a full setup."""
        import deckapp
        from .core import ApiError, Job, JOBS_KEPT, bad
        mode = body.get("mode") if isinstance(body, Mapping) else None
        if mode not in fullsetup.MODES:
            raise bad("expected {\"mode\": \"full\"|\"simple\"}")
        self._deck_or_404(name)
        info, adb, serial = self._setup_info(name)
        if not info or not adb or not serial:
            raise ApiError(409, "not_connected", tr("fs_err_not_connected"))
        steps = dev_mod.full_setup_for(info)
        if mode == "full" and not steps:
            raise ApiError(409, "not_possible", tr("fs_err_not_possible"))
        if mode == "simple" and not steps:
            # undo what a full setup does on this kind of device, root or not now
            steps = dev_mod.full_setup_for({**info, "root": True})
        job = Job(uuid.uuid4().hex[:12], "setup")
        job.progress = {"done": 0, "total": len(steps), "mode": mode}
        with self._lock:
            self.jobs[job.id] = job
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-JOBS_KEPT]:
                self.jobs.pop(old.id, None)
        lock = deckapp.DeviceLock(self.lock_dir or deckapp.default_lock_dir(), "NavDeck app",
                                  f"{'full setup' if mode == 'full' else 'restore setup'} {name}")
        prof = dev_mod.profile_for(info) or {}
        ctx = fullsetup.Context(fullsetup.Adb(adb, serial, self._adb_runner()),
                                prof.get("splash_dir"), job.lines.append)

        def work() -> None:
            ok = False
            try:
                lock.acquire()
                try:
                    order = list(steps) if mode == "full" else list(reversed(steps))
                    for i, sid in enumerate(order):
                        job.progress = {**job.progress, "step": sid}
                        step = fullsetup.STEPS[sid]
                        (step.apply if mode == "full" else step.restore)(ctx)
                        job.progress = {**job.progress, "done": i + 1}
                finally:
                    lock.release()
                self._write_mode(name, mode)
                job.lines.append(f"done: {name} is now {'fully set up' if mode == 'full' else 'simple'}")
                ok = True
            except deckapp.LockBusy as e:
                job.lines.append(str(e))
            except fullsetup.StepError as e:
                job.lines.append(f"error: {e}")
            except Exception as e:  # noqa: BLE001 - shown to the user
                job.lines.append(f"error: {e}")
            job.code = 0 if ok else 1
            job.state = "done" if ok else "failed"
            log.info("deck %s setup %s: %s", name, mode, job.state)
            self.record_history("setup", ok, job.lines, deck=name, mode=mode)
            self.events.push("job", job=job.id, state=job.state)

        (run or (lambda fn: threading.Thread(target=fn, name="setup", daemon=True).start()))(
            work)
        return self.job(job.id)

    def _write_mode(self, name: str, mode: str) -> None:
        """``setup = "full"`` in bridge.local.toml (this PC's, next to the serial); simple
        removes it from both files. No bridge restart: the bridge doesn't use it."""
        from .core import ApiError, atomic_write
        table = f"devices.{name}"
        local = self.local_config_path()
        try:
            text = local.read_text(encoding="utf-8") if local.is_file() else \
                "# This machine only (git-ignored): additions to bridge.toml.\n"
            new_local = tomlpatch.patch(text, table, {"setup": "full" if mode == "full" else None})
            main = self._config_text()
            new_main = tomlpatch.patch(main, table, {"setup": None})
        except tomlpatch.PatchError as e:
            raise ApiError(422, "patch_failed", str(e)) from None
        if new_local != text or not local.is_file():
            atomic_write(local, new_local)
        if new_main != main:
            atomic_write(self.config_path(), new_main)
        self._deck_tables_cache = None
        self.events.push("config", table="devices", what="setup", deck=name)

    # -- after the deck app was replaced (another signing key: uninstall, then install) -------
    def reapply_after_replace(self, name: str, adb: str, serial: str,
                              say: Callable[[str], None]) -> bool:
        """An uninstall resets what a full setup set *in the app*: its boot receiver's ``pm
        enable`` (``boot_start``, per install). The other steps live outside the app (the
        boot screen's file, switching off from the PC) and stay. A deck in full setup gets
        ``boot_start`` again here (the caller holds the device lock); a simple deck needs
        nothing. Never raises: when it doesn't take, the deck is recorded as simple so its
        menu offers "Set up fully…" again, and the log says to run it. Returns False then."""
        tables = self.deck_tables()
        if self.deck_mode(tables.get(name, {})) != "full":
            return True
        info = self._probe_cached(adb, serial) if adb and serial else {}
        # what the full setup applied on this kind of device (it ran with root, whatever the
        # shell is now); every full setup has boot_start, so without a probe, re-apply it
        steps = dev_mod.full_setup_for({**info, "serial": serial, "root": True}) if info else ()
        if info and fullsetup.BootStart.id not in steps:
            return True
        ctx = fullsetup.Context(fullsetup.Adb(adb, serial, self._adb_runner()), None, say)
        try:
            fullsetup.STEPS[fullsetup.BootStart.id].apply(ctx)
            say("full setup: starting with the device is on again")
            return True
        except fullsetup.StepError as e:
            say(f"full setup: starting with the device couldn't be switched on again ({e})")
        try:
            self._write_mode(name, "simple")
        except Exception as e:  # noqa: BLE001 - the install itself went fine
            log.warning("deck %s: setup mode not reset (%s)", name, e)
        say(f"{SETUP_AGAIN}: {name} is simple now; choose Set up fully in its menu")
        log.warning("deck %s: full setup lost its boot start after the app was replaced", name)
        return False

    # -- for the status: possible or not, read once per serial in the background --------------
    def _remember_full(self, name: str, serial: Any, possible: bool) -> None:
        cache = self.__dict__.setdefault("_full_cache", {})
        cache[name] = (str(serial or ""), possible)

    def full_setup_known(self, name: str, linked: bool) -> bool | None:
        """Whether ``name`` allows a full setup; ``None`` while not known. Asks the device
        (one ``adb shell``, read only) in the background the first time it is linked."""
        tables = self.deck_tables(cached=True)
        serial = str(tables.get(name, {}).get("serial") or "")
        cache = self.__dict__.setdefault("_full_cache", {})
        hit = cache.get(name)
        if hit is not None and (not serial or hit[0] == serial):
            return hit[1]
        if not linked:
            return None
        busy = self.__dict__.setdefault("_full_probing", set())
        if name in busy:
            return None
        busy.add(name)

        def probe() -> None:
            try:
                if not serial:  # a fresh install's deck: it is the device it's linked to
                    self.claim_linked_deck(name)
                info, _, serial2 = self._setup_info(name)
                if info:
                    self._remember_full(name, serial2, bool(dev_mod.full_setup_for(info)))
            except Exception as e:  # noqa: BLE001 - a status nicety, never fatal
                log.debug("full setup probe for %s failed: %s", name, e)
            finally:
                busy.discard(name)

        starter = getattr(self, "probe_runner", None)
        (starter or (lambda fn: threading.Thread(target=fn, name="setup-probe",
                                                 daemon=True).start()))(probe)
        hit = cache.get(name)  # known already when the probe ran inline (tests)
        return hit[1] if hit is not None else None

    def _with_setup(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        tables = self.deck_tables(cached=True)
        for e in entries:
            name = e.get("name") or ""
            e["setup"] = self.deck_mode(tables.get(name, {}))
            e["full_setup"] = self.full_setup_known(name, bool(e.get("link"))) \
                if name and not e.get("disabled") else None
        return entries

    def full_decks(self) -> list[str]:
        """The decks in full setup (switched off at PC shutdown)."""
        return [n for n, t in self.deck_tables().items()
                if t.get("enabled") is not False and self.deck_mode(t) == "full"]
