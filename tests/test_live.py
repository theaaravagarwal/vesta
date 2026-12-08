import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from behavior import create_app, live
import app_defaults  # noqa: F401  (dev auth bypass + same-origin test client)


class FakeCv2:
    IMWRITE_JPEG_QUALITY = 1
    INTER_AREA = 3

    def imencode(self, ext, frame, params=None):
        return True, np.frombuffer(b"JPEGDATA", dtype=np.uint8)

    def resize(self, frame, size, interpolation=None):
        return np.zeros((size[1], size[0], 3), np.uint8)


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.frame = np.zeros((10, 20, 3), np.uint8)

    def test_atomic_write_replaces_without_tmp(self):
        path = self.root / "a.jpg"
        live.write_atomic(path, b"one")
        live.write_atomic(path, b"two")
        self.assertEqual(path.read_bytes(), b"two")
        self.assertFalse((self.root / "a.jpg.tmp").exists())

    def test_publish_needs_recent_watch_and_is_rate_limited(self):
        pub = live.LivePublisher(self.root, FakeCv2, fps=4)
        self.assertFalse(pub.publish("cam_test000001", self.frame, now=100.0))  # nobody watching
        live.touch_watch(self.root, "cam_test000001")
        self.assertFalse(pub.publish("cam_test000001", self.frame, now=100.1))  # too soon after last attempt
        self.assertTrue(pub.publish("cam_test000001", self.frame, now=100.5))
        self.assertEqual(live.frame_path(self.root, "cam_test000001").read_bytes(), b"JPEGDATA")
        self.assertFalse(pub.publish("cam_test000001", self.frame, now=100.6))
        self.assertTrue(pub.publish("cam_test000001", self.frame, now=100.8))

    def test_stale_watch_skips(self):
        live.touch_watch(self.root, "cam_test000001")
        old = time.time() - 60
        os.utime(live.watch_path(self.root, "cam_test000001"), (old, old))
        self.assertFalse(live.LivePublisher(self.root, FakeCv2).publish("cam_test000001", self.frame, now=5.0))

    def test_errors_are_swallowed(self):
        live.touch_watch(self.root, "cam_test000001")

        class Broken(FakeCv2):
            def imencode(self, *a, **k):
                raise RuntimeError("boom")
        with self.assertLogs("behavior.live", "WARNING"):
            self.assertFalse(live.LivePublisher(self.root, Broken).publish("cam_test000001", self.frame, now=5.0))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.app = create_app({"BEHAVIOR_RUNTIME": str(self.root), "BEHAVIOR_START_WORKER": False})
        self.app.config.update(BEHAVIOR_LIVE_NO_FRAME_S=0.3, BEHAVIOR_LIVE_MAX_STREAMS=1)
        self.store = self.app.config["BEHAVIOR_STORE"]
        self.store.boundary_ensure_camera("cam_test000001")
        self.client = self.app.test_client()

    def test_unknown_camera_404(self):
        self.assertEqual(self.client.get("/api/cameras/cam_missing0001/live.jpg").status_code, 404)
        self.assertEqual(self.client.get("/api/cameras/cam_missing0001/live.mjpg").status_code, 404)

    def test_live_jpg_fresh_and_stale(self):
        self.assertEqual(self.client.get("/api/cameras/cam_test000001/live.jpg").status_code, 404)
        path = live.frame_path(self.store.root, "cam_test000001")
        live.write_atomic(path, b"abc")
        response = self.client.get("/api/cameras/cam_test000001/live.jpg")
        self.assertEqual((response.status_code, response.data), (200, b"abc"))
        self.assertTrue(live.is_watched(self.store.root, "cam_test000001"))
        old = time.time() - 60
        os.utime(path, (old, old))
        self.assertEqual(self.client.get("/api/cameras/cam_test000001/live.jpg").status_code, 404)

    def test_mjpeg_part_then_idle_end_and_cap(self):
        live.write_atomic(live.frame_path(self.store.root, "cam_test000001"), b"abc")
        response = self.client.get("/api/cameras/cam_test000001/live.mjpg", buffered=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn("multipart/x-mixed-replace", response.headers["Content-Type"])
        self.assertEqual(response.headers["X-Accel-Buffering"], "no")
        full = self.client.get("/api/cameras/cam_test000001/live.mjpg")  # slot taken by first stream
        self.assertEqual(full.status_code, 503)
        self.assertEqual(full.headers["Retry-After"], "10")
        it = iter(response.response)
        self.assertEqual(next(it), b"--frame\r\nContent-Type: image/jpeg\r\n\r\nabc\r\n")
        self.assertEqual(list(it), [])  # no new frame within 0.3 s: stream ends
        response.close()
        self.assertEqual(self.client.get("/api/cameras/cam_test000001/live.mjpg", buffered=False).status_code, 200)


    def test_mjpeg_never_streams_an_old_frame(self):
        path = live.frame_path(self.store.root, "cam_test000001")
        live.write_atomic(path, b"old")
        os.utime(path, (time.time() - 3600, time.time() - 3600))
        response = self.client.get("/api/cameras/cam_test000001/live.mjpg", buffered=False)
        self.assertEqual(list(response.response), [])
        response.close()

if __name__ == "__main__":
    unittest.main()
