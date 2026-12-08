"""Fail-closed startup, CSRF, request parsing and error hygiene."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_defaults  # noqa: F401  (dev auth bypass + same-origin test client)
from behavior import Store, create_app
from behavior.common import utcnow, video_row
from behavior.routes_review import grab_frame


class StubAnalyzer:
    model_name = "stub"

    def metadata(self, path):
        raise subprocess.TimeoutExpired(["ffprobe", str(path)], 30)


def _no_auth_env():
    env = {k: v for k, v in os.environ.items() if k not in {"VESTA_DEV_NO_AUTH", "BEHAVIOR_TAILSCALE_AUTH"}}
    return patch.dict(os.environ, env, clear=True)


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.app = create_app({"BEHAVIOR_RUNTIME": self.temp, "BEHAVIOR_START_WORKER": False,
                               "BEHAVIOR_ANALYZER": StubAnalyzer()})
        self.store = self.app.config["BEHAVIOR_STORE"]
        self.client = self.app.test_client()
        now = utcnow()
        self.store.insert("videos", video_row("v", "a.mp4", now, duration=4.0, status="done",
                                              path=str(self.temp / "a.mp4"), frame_path=str(self.temp / "v.jpg")))
        self.store.run(
            "INSERT INTO events (id,video_id,start_s,end_s,action,description,evidence,uncertainty,track_ids,"
            "review_status,pinned,correction,clip_path,model,config_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("e", "v", 0.0, 1.0, "other_observable_event", "", "[]", "unknown", "[]", "unreviewed", 0, "", "", "stub", "v1"),
        )

    def tearDown(self):
        shutil.rmtree(self.temp, ignore_errors=True)

    def test_startup_fails_closed_without_auth_or_explicit_bypass(self):
        with _no_auth_env(), self.assertRaisesRegex(RuntimeError, "BEHAVIOR_TAILSCALE_AUTH.*VESTA_DEV_NO_AUTH"):
            create_app({"BEHAVIOR_RUNTIME": self.temp / "closed", "BEHAVIOR_START_WORKER": False})

    def test_explicit_dev_bypass_or_testing_starts_and_bypass_warns(self):
        with _no_auth_env():
            with self.assertLogs("behavior.access", "WARNING") as logs:
                app = create_app({"BEHAVIOR_RUNTIME": self.temp / "dev", "BEHAVIOR_START_WORKER": False,
                                  "VESTA_DEV_NO_AUTH": True})
            self.assertIn("AUTHENTICATION IS DISABLED", logs.output[0])
            self.assertEqual(app.test_client().get("/review").status_code, 200)
            create_app({"BEHAVIOR_RUNTIME": self.temp / "testing", "BEHAVIOR_START_WORKER": False, "TESTING": True})

    def test_mutations_require_same_origin_proof(self):
        client = self.app.test_client()
        client.environ_base.pop("HTTP_SEC_FETCH_SITE")
        cancel = "/api/videos/missing/cancel"
        self.assertEqual(client.post(cancel).status_code, 403)
        self.assertEqual(client.post(cancel, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(client.post(cancel, headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(client.post(cancel, headers={"Sec-Fetch-Site": "same-origin",
                                                      "Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(client.post(cancel, headers={"Origin": "http://localhost"}).status_code, 404)
        self.assertEqual(client.post(cancel, headers={"Sec-Fetch-Site": "same-origin"}).status_code, 404)
        self.assertEqual(client.get("/api/videos").status_code, 200)

    def test_non_json_bodies_are_400_not_500(self):
        text = {"data": "approved=true", "content_type": "text/plain"}
        self.assertEqual(self.client.patch("/api/events/e", **text).status_code, 400)
        self.assertEqual(self.client.put("/api/videos/v/scene", **text).status_code, 400)
        self.assertEqual(self.client.put("/api/videos/v/scene", json={"regions": []}).status_code, 400)
        self.assertEqual(self.client.put("/api/cameras/cam_0123456789ab", **text).status_code, 400)
        self.assertEqual(self.client.put("/api/videos/v/scene", json={"approved": True}).status_code, 200)

    def test_unexpected_exception_returns_generic_json_500(self):
        with patch.object(self.store, "all", side_effect=RuntimeError("secret /srv/path")), \
                self.assertLogs("behavior", "ERROR") as logs:
            response = self.client.get("/api/videos")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json(), {"error": "internal error"})
        self.assertIn("secret /srv/path", "\n".join(logs.output))  # traceback is logged, not sent

    def test_free_text_is_capped(self):
        too_long = self.client.patch("/api/events/e", json={"correction": "x" * 2001})
        self.assertEqual(too_long.status_code, 400)
        self.assertEqual(self.client.patch("/api/events/e", json={"correction": "x" * 2000}).status_code, 200)
        region = {"id": "r", "label": "y" * 121, "kind": "other", "points": [[0, 0], [1, 0], [1, 1]]}
        self.assertEqual(self.client.put("/api/videos/v/scene", json={"approved": True, "regions": [region]}).status_code, 400)

    def test_system_status_does_not_delete_media(self):
        worker = self.app.config["BEHAVIOR_WORKER"]
        worker.storage = {"paused": True, "message": "Storage is full; protected evidence could not be reclaimed."}
        with patch.object(self.store, "cleanup") as cleanup:
            storage = self.client.get("/api/system").get_json()["storage"]
        cleanup.assert_not_called()
        self.assertTrue(storage["paused"])
        self.assertIn("used_percent", storage)

    def test_probe_timeout_is_a_clean_upload_failure(self):
        from io import BytesIO
        with patch.object(self.store, "cleanup", return_value={"paused": False, "message": ""}):
            response = self.client.post("/api/videos", data={"video": (BytesIO(b"x"), "a.mp4")},
                                        content_type="multipart/form-data")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json(), {"error": "invalid video"})
        with patch("behavior.routes_review.subprocess.run", side_effect=subprocess.TimeoutExpired("ffmpeg", 1)):
            grab_frame(self.temp / "a.mp4", self.temp / "f.jpg", 4.0)  # best effort: no exception


if __name__ == "__main__":
    unittest.main()
