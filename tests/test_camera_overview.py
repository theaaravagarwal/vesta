import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from behavior import Store, create_app
from behavior.store_boundary import boundary_retention_days, camera_health
import app_defaults  # noqa: F401  (dev auth bypass + same-origin test client)


class CameraOverviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp, True)
        (self.temp / "camera-secrets").mkdir()
        self.store = Store(self.temp)
        self.app = create_app({"BEHAVIOR_STORE": self.store, "BEHAVIOR_START_WORKER": False,
                               "BEHAVIOR_BOUNDARY_SECRETS_DIR": self.temp / "camera-secrets"})
        self.client = self.app.test_client()

    def secret(self, camera_id):
        path = self.temp / "camera-secrets" / f"{camera_id}.json"
        path.write_text(json.dumps({"rtsp_url": "rtsp://127.0.0.1/example"}))
        path.chmod(0o600)

    def approve(self, camera_id):
        preview_id = "preview_" + "a" * 16
        image = self.temp / f"{camera_id}.jpg"
        image.write_bytes(b"jpeg")
        self.store.run("INSERT INTO boundary_previews VALUES (?,?,?,?)", (preview_id, camera_id, str(image), "2026-01-01T00:00:00Z"))
        line = {"id": "line_pipeline", "label": "gate", "start": [0.5, 0.2], "end": [0.5, 0.8], "direction": "either", "enabled": True}
        revision = self.store.boundary_create_revision(camera_id, preview_id, [line])
        self.store.boundary_approve_revision(camera_id, revision["id"])

    def health(self, camera_id, configured=True):
        return camera_health(self.store.boundary_camera(camera_id), source_configured=configured)

    def test_health_states(self):
        self.store.boundary_ensure_camera("cam_unconf01")
        self.assertEqual(self.health("cam_unconf01", False)["health"], "not_configured")
        self.assertEqual(self.health("cam_unconf01")["health"], "not_configured")  # no approved view
        self.store.boundary_ensure_camera("cam_health01")
        self.approve("cam_health01")
        self.assertEqual(self.health("cam_health01")["health"], "offline")  # desired stopped
        self.store.boundary_set_desired("cam_health01", "running")
        item = self.health("cam_health01")
        self.assertEqual((item["health"], item["reason"]), ("offline", "Collector has not reported"))
        self.store.boundary_status("cam_health01", state="running")
        item = self.health("cam_health01")
        self.assertEqual((item["health"], item["view_valid"]), ("active", True))
        later = datetime.now(timezone.utc) + timedelta(minutes=2)
        camera = self.store.boundary_camera("cam_health01")
        camera["collector"]["heartbeat_stale"] = True
        later = datetime.now(timezone.utc) + timedelta(minutes=2)
        stale = camera_health(camera, source_configured=True, now=later)
        self.assertEqual(stale["health"], "stale")
        self.assertIn("2 min", stale["reason"])

    def test_overview_endpoint_and_existing_fields(self):
        self.secret("cam_over0001")
        self.store.boundary_ensure_camera("cam_over0001")
        self.approve("cam_over0001")
        self.store.boundary_set_desired("cam_over0001", "running")
        self.store.boundary_status("cam_over0001", state="running")
        data = self.client.get("/api/cameras/overview").json
        item = data["cameras"][0]
        self.assertEqual(item["health"], "active")
        self.assertEqual(data["counts"], {"active": 1})
        for key in ("id", "name", "reason", "desired_state", "collector_state", "last_heartbeat_at",
                    "last_event_at", "unreviewed_count", "view_valid"):
            self.assertIn(key, item)
        listed = self.client.get("/api/cameras").json["cameras"][0]
        for key in ("id", "name", "collector", "desired_state", "rtsp_configured", "source_configured", "lines"):
            self.assertIn(key, listed)
        self.assertNotIn("overview", listed)

    def test_retention_env_clamped_and_system_key(self):
        for raw, want in (("", 7), ("abc", 7), ("0", 1), ("9999", 365), ("30", 30)):
            with patch.dict(os.environ, {"BEHAVIOR_BOUNDARY_RETENTION_DAYS": raw}):
                self.assertEqual(boundary_retention_days(), want)
        with patch.dict(os.environ, {"BEHAVIOR_BOUNDARY_RETENTION_DAYS": "30"}):
            self.assertEqual(self.client.get("/api/system").json["retention"],
                             {"boundary_days": 30, "upload_policy": "storage-pressure, protects confirmed and pinned"})

    def test_retention_days_applied_and_pinned_protected(self):
        self.store.boundary_ensure_camera("cam_ret00001")
        old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat().replace("+00:00", "Z")
        ids = {}
        for name, pinned in (("plain", 0), ("pinned", 1)):
            vid, ev = f"vid_{name}", f"ev_{name}"
            ids[name] = vid
            self.store.run("INSERT INTO videos (id,status) VALUES (?,'done')", (vid,))
            self.store.run("INSERT INTO events (id,video_id,pinned) VALUES (?,?,?)", (ev, vid, pinned))
            self.store.run("INSERT INTO boundary_sessions (id,camera_id,epoch,started_at,ended_at,state) VALUES (?,?,1,?,?,'stopped')",
                           (f"sess_{name}", "cam_ret00001", old, old))
            self.store.run("INSERT INTO boundary_event_provenance VALUES (?,?,?,1,1,'r','l','t','in',0,0,0,NULL,'[]','[]','m',0,NULL,'[]')",
                           (ev, "cam_ret00001", f"sess_{name}"))
            (self.store.media / f"{vid}.mp4").write_bytes(b"x")
        with patch.dict(os.environ, {"BEHAVIOR_BOUNDARY_RETENTION_DAYS": "30"}):
            self.assertEqual(self.store.cleanup_boundary_retention()["events"], 0)
        with patch.dict(os.environ, {"BEHAVIOR_BOUNDARY_RETENTION_DAYS": "7"}):
            self.assertEqual(self.store.cleanup_boundary_retention()["events"], 1)
        self.assertFalse((self.store.media / "vid_plain.mp4").exists())
        self.assertTrue((self.store.media / "vid_pinned.mp4").exists())


if __name__ == "__main__":
    unittest.main()
