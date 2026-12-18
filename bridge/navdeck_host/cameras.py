"""J13 and J23: the camera page's host side (docs/host-api.md "Cameras").

- ``GET ha/cameras``: HA's cameras and, per camera, the sensors that could make it pop up
  (camera_setup.ha_cameras: same device first, then same area; person before motion).
- ``POST layouts/cameras``: the cameras of a raw layout as the page shows them.
- ``layouts/edit`` ops ``set_camera`` / ``remove_camera`` (core.Host.layout_edit).
- ``POST camera/test``: show a camera on the deck now, as the page has it (saved or not).
- ``GET`` / ``POST camera/libs``: the camera libraries (camdeps.py): their state and size,
  and the download, only with the user's yes, as a job with progress.
"""
from __future__ import annotations

import threading
import uuid
from typing import Any, Callable, Mapping

from i18n import tr

LICENCE_URL = "https://github.com/aiortc/aiortc/blob/main/LICENSE"


def setup_error(e: Exception) -> str:
    """A camera_setup.SetupError in plain words."""
    code = str(e)
    msg = tr("cam_err_" + code)
    return msg if msg != "cam_err_" + code else tr("cam_err_other", error=code)


class CameraMixin:
    _camlibs_job: str | None = None
    _camlibs_error: str = ""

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
        ``confirm: true`` (the app has said what and how big, and the user agreed)."""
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


def _free(doc: Any) -> list[int] | None:
    for r in range(doc.rows):
        for c in range(doc.cols):
            if doc.at(r, c) is None:
                return [r, c]
    return None
