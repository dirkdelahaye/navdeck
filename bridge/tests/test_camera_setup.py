"""J13 the camera page (camera_setup.py, host endpoints) and J23 the camera libraries' download
(camdeps.py progress and consent, host camera/libs).

Run from the bridge/ folder:  python -m unittest discover -s tests -v
Fixtures only: a fake HA registry, a temp layouts folder, fake downloads. No deck, no network.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import camdeps  # noqa: E402
import camera as CAM  # noqa: E402
import camera_setup as CS  # noqa: E402
import fake_registry  # noqa: E402
import layout_ai as A  # noqa: E402
import layout_editor as E  # noqa: E402
import layouts as L  # noqa: E402
from test_host import HostCase  # noqa: E402


def registry() -> dict:
    """fake_registry plus a garage camera's own person and motion sensors, a sensor in the
    same area and one elsewhere."""
    r = fake_registry.registry()
    r["devices"].append({"id": "dev_front_cam", "area_id": "kitchen"})
    r["entities"] += [
        {"entity_id": "binary_sensor.garage_person", "device_id": "dev_garage_cam"},
        {"entity_id": "binary_sensor.garage_motion", "device_id": "dev_garage_cam"},
        {"entity_id": "binary_sensor.garage_door_motion", "area_id": "garage"},
        {"entity_id": "binary_sensor.kitchen_occupancy", "area_id": "kitchen"},
        {"entity_id": "binary_sensor.kitchen_window", "area_id": "kitchen"},
        {"entity_id": "camera.front", "device_id": "dev_front_cam"},
    ]
    r["states"] += [
        {"entity_id": "binary_sensor.garage_person", "state": "off",
         "attributes": {"friendly_name": "Garage Person"}},
        {"entity_id": "binary_sensor.garage_motion", "state": "off",
         "attributes": {"friendly_name": "Garage Motion", "device_class": "motion"}},
        {"entity_id": "binary_sensor.garage_door_motion", "state": "off",
         "attributes": {"friendly_name": "Garage Door Movement", "device_class": "motion"}},
        {"entity_id": "binary_sensor.kitchen_occupancy", "state": "off",
         "attributes": {"friendly_name": "Kitchen", "device_class": "occupancy"}},
        {"entity_id": "binary_sensor.kitchen_window", "state": "off",
         "attributes": {"friendly_name": "Kitchen Window", "device_class": "window"}},
        {"entity_id": "camera.front", "state": "idle",
         "attributes": {"friendly_name": "Front Door"}},
    ]
    return r


def doc(raw: dict | None = None) -> E.EditorDoc:
    return E.EditorDoc("cams", raw or {"layout": {"title": "Cams", "rows": 2, "cols": 3},
                                       "buttons": {"lamp": {"row": 0, "col": 0, "label": "Lamp",
                                                            "type": "service", "service": "light.toggle"}}})


def valid(d: E.EditorDoc) -> dict:
    """Saved the way the app saves (canonical TOML), read back: the layout parser agrees."""
    with tempfile.TemporaryDirectory() as t:
        p = d.save(Path(t) / "cams.toml")
        L.load_layout(p)
        return tomllib.loads(p.read_text(encoding="utf-8"))


class SetupTests(unittest.TestCase):
    def test_new_popup_with_key(self):
        d = doc()
        cid = CS.apply(d, {"entity": "camera.garage", "trigger": ["binary_sensor.garage_person"],
                           "duration": 20, "sound": True, "window": 1.0, "key": True})
        self.assertEqual(cid, "garage")
        saved = valid(d)
        self.assertEqual(saved["camera"]["garage"], {
            "entity": "camera.garage", "trigger": "binary_sensor.garage_person",
            "duration": 20, "window": 1.0})
        key = saved["buttons"]["garage"]
        self.assertEqual((key["type"], key["camera"], key["row"], key["col"]),
                         ("camera", "garage", 0, 1))  # the first free cell
        self.assertNotIn("entity", key)
        [cam] = CS.cameras(d)
        self.assertEqual((cam["kind"], cam["trigger"], cam["duration"], cam["sound"],
                          cam["window"], cam["keys"], cam["key_cells"]),
                         ("popup", ["binary_sensor.garage_person"], 20, True, 1.0, ["garage"],
                          [[0, 1]]))

    def test_key_only_and_back(self):
        d = doc()
        kid = CS.apply(d, {"entity": "camera.garage", "trigger": [], "duration": 15,
                           "window": 0.75, "key": False})  # no trigger: a key all the same
        saved = valid(d)
        self.assertNotIn("camera", saved)
        self.assertEqual(saved["buttons"][kid]["entity"], "camera.garage")
        self.assertEqual(saved["buttons"][kid]["window"], 0.75)
        self.assertNotIn("duration", saved["buttons"][kid])  # the default
        [cam] = CS.cameras(d)
        self.assertEqual((cam["id"], cam["kind"], cam["window"]), (kid, "key", 0.75))
        # now with a sensor: the same key opens the new table
        cid = CS.apply(d, {"id": kid, "entity": "camera.garage",
                           "trigger": ["binary_sensor.garage_motion"], "duration": 15,
                           "sound": False, "window": 0.75, "key": True})
        saved = valid(d)
        self.assertEqual(saved["camera"][cid]["sound"], "none")
        self.assertEqual(saved["buttons"][kid], {**saved["buttons"][kid], "camera": cid})
        self.assertNotIn("entity", saved["buttons"][kid])
        self.assertEqual(len([b for b in saved["buttons"].values()
                              if b.get("type") == "camera"]), 1)
        # and back to key only: the table goes, the key keeps its place
        cell = (saved["buttons"][kid]["row"], saved["buttons"][kid]["col"])
        kid2 = CS.apply(d, {"id": cid, "entity": "camera.garage", "trigger": [],
                            "duration": 30, "window": 0.9})
        saved = valid(d)
        self.assertEqual(kid2, kid)
        self.assertNotIn("camera", saved)
        self.assertEqual((saved["buttons"][kid]["row"], saved["buttons"][kid]["col"]), cell)
        self.assertEqual(saved["buttons"][kid]["duration"], 30)

    def test_hand_made_settings_survive(self):
        d = doc()
        d.raw["camera"] = {"garage": {"entity": "camera.garage", "trigger": "binary_sensor.x",
                                      "quiet_hours": "23:00-07:00", "crop": [0, 0, 0.5, 1],
                                      "sound": "notifications/Altair.ogg", "window": 0.98}}
        [cam] = CS.cameras(d)
        self.assertEqual((cam["window"], cam["sound"], cam["keys"]), (0.98, True, []))
        self.assertEqual(cam["custom"], ["crop", "quiet_hours"])
        CS.apply(d, {"id": "garage", "entity": "camera.garage",
                     "trigger": ["binary_sensor.garage_person"], "duration": 15,
                     "sound": True, "window": 0.98, "key": False})
        t = valid(d)["camera"]["garage"]
        self.assertEqual(t["quiet_hours"], "23:00-07:00")
        self.assertEqual(t["sound"], "notifications/Altair.ogg")  # a chosen sound stays
        CS.apply(d, {"id": "garage", "entity": "camera.garage", "trigger": ["binary_sensor.x"],
                     "sound": False, "window": 0.98, "key": False})
        self.assertEqual(valid(d)["camera"]["garage"]["sound"], "none")
        CS.apply(d, {"id": "garage", "entity": "camera.garage", "trigger": ["binary_sensor.x"],
                     "sound": True, "window": 0.98, "key": False})
        self.assertNotIn("sound", valid(d)["camera"]["garage"])  # the chime again

    def test_key_off_and_remove(self):
        d = doc()
        cid = CS.apply(d, {"entity": "camera.garage", "trigger": ["binary_sensor.x"]})
        self.assertEqual(len(CS.cameras(d)[0]["keys"]), 1)
        CS.apply(d, {"id": cid, "entity": "camera.garage", "trigger": ["binary_sensor.x"],
                     "key": False})
        self.assertEqual(CS.cameras(d)[0]["keys"], [])
        self.assertEqual(set(d.group("buttons")), {"lamp"})
        CS.apply(d, {"id": cid, "entity": "camera.garage", "trigger": ["binary_sensor.x"]})
        CS.remove(d, cid)
        self.assertEqual(CS.cameras(d), [])
        self.assertNotIn("camera", d.raw)
        self.assertEqual(set(d.group("buttons")), {"lamp"})

    def test_two_cameras_get_their_own_ids(self):
        d = doc()
        a = CS.apply(d, {"entity": "camera.garage", "trigger": ["binary_sensor.x"]})
        b = CS.apply(d, {"entity": "camera.garage", "trigger": ["binary_sensor.y"]})
        self.assertEqual((a, b), ("garage", "garage_2"))
        valid(d)

    def test_refusals(self):
        full = doc({"layout": {"rows": 1, "cols": 1},
                    "buttons": {"lamp": {"row": 0, "col": 0, "type": "service", "service": "light.toggle"}}})
        with self.assertRaisesRegex(CS.SetupError, "no_free_cell"):
            CS.apply(full, {"entity": "camera.garage", "trigger": []})
        # a pop-up without a key needs no room
        CS.apply(full, {"entity": "camera.garage", "trigger": ["binary_sensor.x"], "key": False})
        for bad, code in (({"entity": "light.x"}, "entity"),
                          ({"entity": "camera.g", "duration": 1}, "duration"),
                          ({"entity": "camera.g", "window": 0.2}, "window"),
                          ({"entity": "camera.g", "trigger": ["nope"]}, "trigger"),
                          ({"id": "gone", "entity": "camera.g"}, "gone")):
            with self.assertRaisesRegex(CS.SetupError, code):
                CS.apply(doc(), bad)

    def test_test_spec(self):
        spec = CS.test_spec({"entity": "camera.garage", "duration": 10, "window": 1.0,
                             "sound": False, "label": "Garage"})
        self.assertEqual(spec, {"entity": "camera.garage", "duration": 10, "window": 1.0,
                                "sound": "none", "label": "Garage"})
        # the bridge reads it with a placeholder trigger (bridge.py camera_test)
        self.assertEqual(CAM.parse_camera("test", {**spec, "trigger": "binary_sensor.t"})
                         .sound, "none")
        with self.assertRaises(CS.SetupError):
            CS.test_spec({"entity": "camera.garage", "duration": 999})


class SuggestTests(unittest.TestCase):
    def test_same_device_then_area_person_first(self):
        out = CS.ha_cameras(A.HAData.from_json(registry()))
        by = {c["entity_id"]: c for c in out["cameras"]}
        g = by["camera.garage"]
        self.assertEqual(g["suggested"], ["binary_sensor.garage_person",
                                          "binary_sensor.garage_motion",
                                          "binary_sensor.garage_door_motion"])
        self.assertEqual(g["triggers"][-1], "binary_sensor.kitchen_occupancy")
        self.assertEqual(by["camera.front"]["suggested"], ["binary_sensor.kitchen_occupancy"])
        sensors = {s["entity_id"] for s in out["sensors"]}
        self.assertNotIn("binary_sensor.kitchen_window", sensors)  # a window says nobody's there
        self.assertEqual(g["area"], "Garage")


class CamdepsConsentTests(unittest.TestCase):
    def _wheel(self) -> tuple[str, bytes]:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("fakepkg/__init__.py", "X = 1\n" + "#" * 300_000)
        return "fakepkg-1.0-py3-none-any.whl", buf.getvalue()

    def test_progress_reaches_the_total(self):
        name, data = self._wheel()
        wheels = ((name, "https://example.invalid/w", hashlib.sha256(data).hexdigest()),)
        seen = []
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(camdeps.SIZES, {name: len(data)}):
            camdeps.fetch(Path(d) / "libs", opener=lambda u, timeout: io.BytesIO(data),
                          wheels=wheels, progress=lambda a, b: seen.append((a, b)))
        self.assertGreater(len(seen), 1)
        self.assertEqual(seen[-1], (len(data), len(data)))
        self.assertEqual([a for a, _ in seen], sorted(a for a, _ in seen))

    def test_size_is_known(self):
        self.assertEqual(set(camdeps.SIZES), {n for n, _, _ in camdeps.WHEELS})
        self.assertTrue(30_000_000 < camdeps.total_bytes() < 40_000_000)

    def test_asked_bridge_never_downloads(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"NAVDECK_CAMERA_LIBS": d,
                                             camdeps.ASK_ENV: "1"}), \
                mock.patch.object(camdeps, "_importable", return_value=False), \
                mock.patch.object(camdeps, "supported_here", return_value=True), \
                mock.patch.object(camdeps, "fetch") as fetch:
            self.assertFalse(camdeps.download_allowed())
            with self.assertRaisesRegex(camdeps.CameraLibsError, "Cameras"):
                camdeps.ensure()
            fetch.assert_not_called()

    def test_state(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"NAVDECK_CAMERA_LIBS": d}), \
                mock.patch.object(camdeps, "_findable", return_value=False):
            with mock.patch.object(camdeps, "supported_here", return_value=False):
                self.assertEqual(camdeps.state(), "unsupported")
            with mock.patch.object(camdeps, "supported_here", return_value=True):
                self.assertEqual(camdeps.state(), "missing")
                for m in camdeps.MODULES:
                    (Path(d) / m).mkdir()
                self.assertEqual(camdeps.state(), "ready")

    def test_host_starts_its_bridge_asking(self):
        src = (HERE.parent / "navdeck_host" / "supervisor.py").read_text(encoding="utf-8")
        self.assertIn('NAVDECK_CAMERA_LIBS_ASK="1"', src)


class CameraHostTests(HostCase):
    def setUp(self):
        super().setUp()
        self.host.ha_registry_reader = registry
        self.ok("PUT", "config/homeassistant", {"values": {"token": "tok-secret-123"}})

    def test_ha_cameras(self):
        out = self.ok("GET", "ha/cameras")
        self.assertEqual([c["entity_id"] for c in out["cameras"]],
                         ["camera.garage", "camera.front"])  # by area: Garage, Kitchen

    def test_set_list_remove_save(self):
        raw = self.ok("GET", "layouts/alpha")["raw"]
        out = self.ok("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "set_camera", "camera": {"entity": "camera.garage",
                                            "trigger": ["binary_sensor.garage_person"],
                                            "duration": 15, "sound": True, "window": 0.9,
                                            "key": True}}]})
        self.assertEqual(out["camera"], "garage")
        raw2 = out["raw"]
        self.assertEqual(raw2["buttons"]["garage"]["icon"], "videocam")  # key_types' look
        cams = self.ok("POST", "layouts/cameras", {"id": "alpha", "raw": raw2})
        [c] = cams["cameras"]
        self.assertEqual((c["name"], c["trigger_names"]), ("Garage Camera", ["Garage Person"]))
        self.assertIn(cams["libs"], ("ready", "missing", "unsupported"))
        self.ok("POST", "layouts/save", {"id": "alpha", "raw": raw2})
        text = (self.lay_dir / "alpha.toml").read_text(encoding="utf-8")
        self.assertIn("[camera.garage]", text)
        out = self.ok("POST", "layouts/edit", {"id": "alpha", "raw": raw2, "ops": [
            {"op": "remove_camera", "id": "garage"}]})
        self.assertNotIn("camera", out["raw"])
        self.assertNotIn("garage", out["raw"]["buttons"])
        s, err = self.req("POST", "layouts/edit", {"id": "alpha", "raw": raw, "ops": [
            {"op": "set_camera", "camera": {"entity": "light.x"}}]})
        self.assertEqual((s, err["error"]["code"]), (422, "bad_edit"))
        self.assertEqual(err["error"]["message"], "Choose a camera from Home Assistant.")

    def test_test_request(self):
        cam = {"entity": "camera.garage", "duration": 10, "window": 1.0, "sound": True}
        self.write_status(link=False)
        with mock.patch.object(camdeps, "state", return_value="ready"):
            s, err = self.req("POST", "camera/test", {"camera": cam})
            self.assertEqual((s, err["error"]["code"]), (409, "no_link"))
            self.write_status()
            out = self.ok("POST", "camera/test", {"camera": cam, "device": "bureau"})
        self.assertEqual(out["request"]["camera_test"],
                         {"entity": "camera.garage", "duration": 10, "window": 1.0})
        req = json.loads(self.paths.play_request.read_text(encoding="utf-8"))
        self.assertEqual(req["device"], "bureau")
        with mock.patch.object(camdeps, "state", return_value="missing"):
            s, err = self.req("POST", "camera/test", {"camera": cam})
        self.assertEqual((s, err["error"]["code"]), (409, "camera_libs"))

    def test_libs_download_needs_consent_and_reports_progress(self):
        with mock.patch.object(camdeps, "state", return_value="missing"):
            st = self.ok("GET", "camera/libs")
            self.assertEqual((st["state"], st["mb"]), ("missing", 34))
            s, err = self.req("POST", "camera/libs", {})
            self.assertEqual((s, err["error"]["code"]), (428, "confirm"))

            def fake_fetch(dest, progress):
                progress(10, 20)
                progress(20, 20)

            job = self.host.camera_libs_download({"confirm": True}, fetch=fake_fetch,
                                                 run=lambda fn: fn())
        out = self.ok("GET", f"jobs/{job['id']}")
        self.assertEqual((out["state"], out["progress"]), ("done", {"done": 20, "total": 20}))

        def failing(dest, progress):
            raise OSError("network down")
        with mock.patch.object(camdeps, "state", return_value="missing"):
            job = self.host.camera_libs_download({"confirm": True}, fetch=failing,
                                                 run=lambda fn: fn())
            self.assertEqual(job["state"], "failed")
            self.assertIn("network down", job["lines"][-1])
            self.assertEqual(self.ok("GET", "camera/libs")["error"], "network down")
            # retry works
            job = self.host.camera_libs_download({"confirm": True}, fetch=lambda d, progress: None,
                                                 run=lambda fn: fn())
            self.assertEqual(job["state"], "done")
            self.assertIsNone(self.ok("GET", "camera/libs")["error"])
        with mock.patch.object(camdeps, "state", return_value="unsupported"):
            s, err = self.req("POST", "camera/libs", {"confirm": True})
            self.assertEqual((s, err["error"]["code"]), (409, "unsupported"))

    # -- the download starts by itself ---------------------------------------------------------
    def camera_key(self, entity="camera.garage"):
        with open(self.lay_dir / "alpha.toml", "a", encoding="utf-8") as f:
            f.write(f'\n[buttons.cam_auto]\nrow = {self.free[0]}\ncol = {self.free[1]}\n'
                    f'label = "Cam"\ntype = "camera"\nentity = "{entity}"\n')

    def auto(self, state="missing", has=("camera.garage",), fetch=None):
        """One status poll tick, run inline. Returns the fetches it did."""
        calls = []

        def ok(dest, progress):
            calls.append(dest)
        self.host._ha_entity_ids = lambda: None if has is None else set(has)
        with mock.patch.object(camdeps, "state", return_value=state):
            self.host.camera_libs_tick(fetch=fetch or ok, run=lambda fn: fn())
        return calls

    def test_libs_download_by_themselves_for_a_camera_on_a_deck(self):
        self.free = self.ok("POST", "layouts/cameras", {
            "id": "alpha", "raw": self.ok("GET", "layouts/alpha")["raw"]})["free_cell"]
        self.assertEqual(self.auto(), [])  # no camera on the deck
        self.camera_key()
        self.assertEqual(self.auto(), [])  # throttled
        for kw in ({"has": ()}, {"has": None}, {"state": "ready"}, {"state": "unsupported"}):
            with self.subTest(kw):  # a sample camera, HA away, nothing to do, not possible
                self.mono += 60
                self.assertEqual(self.auto(**kw), [])
        self.host.mode = "attach"
        self.mono += 60
        self.assertEqual(self.auto(), [])
        self.host.mode = "own"
        self.mono += 60
        self.assertEqual(len(self.auto()), 1)
        self.assertIsNone(self.ok("GET", "camera/libs")["error"])

    def test_a_failed_download_is_tried_again_later(self):
        self.free = self.ok("POST", "layouts/cameras", {
            "id": "alpha", "raw": self.ok("GET", "layouts/alpha")["raw"]})["free_cell"]
        self.camera_key()

        def failing(dest, progress):
            raise OSError("network down")
        self.auto(fetch=failing)
        self.assertEqual(self.ok("GET", "camera/libs")["error"], "network down")
        self.mono += 59
        self.assertEqual(self.auto(), [])
        self.mono += 2
        self.auto(fetch=failing)
        self.mono += 61
        self.assertEqual(self.auto(), [])  # the second wait is longer
        self.mono += 240
        self.assertEqual(len(self.auto()), 1)


class BridgeCameraTestRequest(unittest.TestCase):
    """bridge.py's camera_test request: the page's Test reaches CameraControl.trigger."""

    def test_request_triggers_inline_spec(self):
        import threading
        import time
        from types import SimpleNamespace
        import bridge as B
        calls = []

        def trigger(cid, reason, manual, spec=None):
            calls.append((cid, reason, manual, spec))
            return "shown"
        ctl = SimpleNamespace(trigger=trigger)
        br = SimpleNamespace(cameras=ctl, cfg=SimpleNamespace(device="bureau"),
                             connected=threading.Event())
        other = SimpleNamespace(cameras=ctl, cfg=SimpleNamespace(device="desirez"),
                                connected=threading.Event())
        with tempfile.TemporaryDirectory() as d:
            req = Path(d) / "play.json"
            req.write_text(json.dumps({"camera_test": {"entity": "camera.garage",
                                                       "duration": 10, "sound": "none"},
                                       "device": "bureau", "ts": time.time()}))
            B.DeckSettingsWatcher([br, other], None, req).check()
        [(cid, reason, manual, spec)] = calls
        self.assertEqual((cid, reason, manual, spec.entity, spec.sound, spec.duration),
                         ("test", "test", True, "camera.garage", "none", 10.0))


if __name__ == "__main__":
    unittest.main()
