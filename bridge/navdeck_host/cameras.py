"""J13 and J23: the camera page's host side (docs/host-api.md "Cameras").

- ``GET ha/cameras``: HA's cameras and, per camera, the sensors that could make it pop up
  (camera_setup.ha_cameras: same device first, then same area; person before motion).
- ``POST layouts/cameras``: the cameras of a raw layout as the page shows them.
- ``layouts/edit`` ops ``set_camera`` / ``remove_camera`` (core.Host.layout_edit).
- ``POST camera/test``: show a camera on the deck now, as the page has it (saved or not).
- ``GET`` / ``POST camera/libs``: the camera libraries (camdeps.py): their state and size,
  and the download as a job with progress. It starts by itself once a deck's layout has a
  camera of this Home Assistant (``camera_libs_auto``, from the status poll).
"""
from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Callable, Mapping

from i18n import tr

log = logging.getLogger("navdeck.host")

AUTO_LIBS_EVERY = 15.0  # seconds between two looks for a deck that needs camera support
AUTO_LIBS_RETRY = (60.0, 300.0, 1800.0, 3600.0)  # after the 1st, 2nd, ... failed download
LICENCE_URL = "https://github.com/aiortc/aiortc/blob/main/LICENSE"


def setup_error(e: Exception) -> str:
    """A camera_setup.SetupError in plain words."""
    code = str(e)
    msg = tr("cam_err_" + code)
    return msg if msg != "cam_err_" + code else tr("cam_err_other", error=code)


class CameraMixin:
    _camlibs_job: str | None = None
    _camlibs_error: str = ""
    _camlibs_busy: bool = False   # camera_libs_tick's check or download is running
    _camlibs_next: float = 0.0
    _camlibs_fails: int = 0

    # -- Home Assistant ----------------------------------------------------------------------
    def ha_cameras(self) -> dict[str, Any]:
        import camera_setup as CS
        return CS.ha_cameras(self.ha_registry())  # type: ignore[attr-defined]

    def _ha_names(self) -> dict[str, str]:
        from .core import ApiError
        try:
            return {r["entity_id"]: r["name"]
                    for r in self.ha_registry().entity_rows(extra=True)}  # type: ignore[attr-defined]
        except ApiError:
            return {}

    def layout_cameras(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """The cameras of a raw layout (camera_setup.cameras), with HA's names when HA
        answers, the window sizes the page offers and the libraries' state."""
        import camera_setup as CS
        import camdeps
        doc = self._doc(body)  # type: ignore[attr-defined]
        cams = CS.cameras(doc)
        names = self._ha_names() if cams else {}
        for c in cams:
            c["name"] = names.get(c["entity"], "")
            c["trigger_names"] = [names.get(t, "") for t in c["trigger"]]
        return {"cameras": cams, "window_sizes": list(CS.WINDOW_SIZES),
                "durations": [10, 15, 20, 30, 60], "libs": camdeps.state(),
                "free_cell": _free(doc)}

    # -- test --------------------------------------------------------------------------------
    def camera_test(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """The page's Test: the bridge's ``camera_test`` request (camera_setup.test_spec);
        409 ``camera_libs`` while the libraries aren't there (the page offers them)."""
        import camera_setup as CS
        import camdeps
        from .core import ApiError, bad
        cam = body.get("camera")
        if not isinstance(cam, dict):
            raise bad("camera: the camera as the page has it")
        try:
            spec = CS.test_spec(cam)
        except CS.SetupError as e:
            raise ApiError(422, "bad_camera", setup_error(e)) from None
        if camdeps.state() != "ready":
            raise ApiError(409, "camera_libs", tr("cam_libs_needed"))
        values: dict[str, Any] = {"camera_test": spec}
        dev = body.get("device")
        if isinstance(dev, str) and dev:
            values["device"] = dev
        return self.deck_request(**values)  # type: ignore[attr-defined]

    # -- the camera libraries (J23) ----------------------------------------------------------
    def camera_libs(self) -> dict[str, Any]:
        import camdeps
        total = camdeps.total_bytes()
        job = self.jobs.get(self._camlibs_job or "")  # type: ignore[attr-defined]
        running = job is not None and job.state == "running"
        return {"state": "downloading" if running else camdeps.state(),
                "bytes": total, "mb": round(total / 1_000_000),
                "job": job.id if running else None, "error": self._camlibs_error or None,
                "licence_url": LICENCE_URL}

    def camera_libs_download(self, body: Mapping[str, Any], *,
                             fetch: Callable[..., Any] | None = None,
                             run: Callable[[Callable[[], None]], None] | None = None
                             ) -> dict[str, Any]:
        """Fetch the camera libraries (camdeps.fetch) as a job with ``progress``, only with
        ``confirm: true`` (the page's button, or ``camera_libs_auto``)."""
        import camdeps
        from .core import ApiError, Job, JOBS_KEPT
        if body.get("confirm") is not True:
            raise ApiError(428, "confirm", "downloading needs the user's consent")
        cur = self.jobs.get(self._camlibs_job or "")  # type: ignore[attr-defined]
        if cur is not None and cur.state == "running":
            return self.job(cur.id)  # type: ignore[attr-defined]
        st = camdeps.state()
        if st == "unsupported":
            raise ApiError(409, "unsupported", tr("cam_libs_unsupported"))
        job = Job(uuid.uuid4().hex[:12], "camera_libs")
        job.progress = {"done": 0, "total": camdeps.total_bytes()}
        with self._lock:  # type: ignore[attr-defined]
            self.jobs[job.id] = job  # type: ignore[attr-defined]
            for old in sorted(self.jobs.values(), key=lambda j: j.started)[:-JOBS_KEPT]:  # type: ignore[attr-defined]
                self.jobs.pop(old.id, None)  # type: ignore[attr-defined]
            self._camlibs_job = job.id
        self._camlibs_error = ""

        def progress(done: int, total: int) -> None:
            job.progress = {"done": done, "total": total}

        def work() -> None:
            if st == "ready":
                job.lines.append(tr("cam_libs_ready"))
                job.progress = {"done": job.progress["total"], "total": job.progress["total"]}
                job.code, job.state = 0, "done"
            else:
                try:
                    (fetch or camdeps.fetch)(camdeps.libs_dir(), progress=progress)
                    job.lines.append(tr("cam_libs_ready"))
                    job.code, job.state = 0, "done"
                except Exception as e:  # noqa: BLE001 - OSError, CameraLibsError, BadZipFile
                    self._camlibs_error = str(e)
                    job.lines.append(tr("cam_libs_failed", error=e))
                    job.code, job.state = 1, "failed"
            self.events.push("job", job=job.id, state=job.state)  # type: ignore[attr-defined]

        (run or (lambda fn: threading.Thread(target=fn, name="camera-libs",
                                             daemon=True).start()))(work)
        return self.job(job.id)  # type: ignore[attr-defined]

    def _deck_cameras(self) -> set[str]:
        """The camera entities in the layouts of the enabled decks, keys and pop-ups alike."""
        import bridge as B
        import layouts as L
        host = self.load_host()  # type: ignore[attr-defined]
        store, lib = B.DeckStore(host.decks_file), L.library(host.layouts_dir)
        out: set[str] = set()
        for name, dev in host.devices.items():
            path = lib.get(str(store.deck(name).get("layout") or dev.layout))
            if path is None:
                continue
            try:
                lay = L.load_layout(path)
            except (L.LayoutError, OSError):
                continue  # one broken layout doesn't stop the others
            rows = [*lay.group("camera").values(), *(
                b for b in lay.group("buttons").values() if b.get("type") == "camera")]
            out.update(str(r["entity"]) for r in rows if r.get("entity"))
        return out

    def camera_libs_auto(self, *, fetch: Callable[..., Any] | None = None) -> bool:
        """Download camera support when a deck needs it, so nobody has to find the button.
        Only for a camera that Home Assistant has: the example layout's sample camera costs
        nobody 34 MB. The bridge uses the libraries from the next camera on, without a restart.
        Returns when the download is done; ``True`` when there was one."""
        import camdeps
        if self.mode != "own" or camdeps.state() != "missing":  # type: ignore[attr-defined]
            return False  # a bridge run by hand fetches them itself
        cams = self._deck_cameras()
        if not cams or not cams & (self._ha_entity_ids() or set()):  # type: ignore[attr-defined]
            return False
        cur = self.jobs.get(self._camlibs_job or "")  # type: ignore[attr-defined]
        if cur is not None and cur.state == "running":
            return False  # the page's button was first
        log.info("camera support is needed on a deck: downloading it (%d MB)",
                 round(camdeps.total_bytes() / 1_000_000))
        self.camera_libs_download({"confirm": True}, fetch=fetch, run=lambda fn: fn())
        return True

    def camera_libs_tick(self, *, fetch: Callable[..., Any] | None = None,
                         run: Callable[[Callable[[], None]], None] | None = None) -> None:
        """The status poll's call: every ``AUTO_LIBS_EVERY`` s, on its own thread, and further
        and further apart while the download fails."""
        now = self.monotonic()  # type: ignore[attr-defined]
        if self._camlibs_busy or now < self._camlibs_next:
            return
        self._camlibs_next = now + AUTO_LIBS_EVERY
        self._camlibs_busy = True

        def work() -> None:
            try:
                if not self.camera_libs_auto(fetch=fetch):
                    return
                if self._camlibs_error:
                    wait = AUTO_LIBS_RETRY[min(self._camlibs_fails, len(AUTO_LIBS_RETRY) - 1)]
                    self._camlibs_fails += 1
                    self._camlibs_next = self.monotonic() + wait  # type: ignore[attr-defined]
                    log.warning("camera support download failed (%s); next try in %d s",
                                self._camlibs_error, wait)
                else:
                    self._camlibs_fails = 0
                    log.info("camera support is ready")
            except Exception:  # noqa: BLE001 - the deck works without it; tried again later
                log.exception("camera support check failed")
            finally:
                self._camlibs_busy = False

        (run or (lambda fn: threading.Thread(target=fn, name="camera-libs-auto",
                                             daemon=True).start()))(work)


def _free(doc: Any) -> list[int] | None:
    for r in range(doc.rows):
        for c in range(doc.cols):
            if doc.at(r, c) is None:
                return [r, c]
    return None
