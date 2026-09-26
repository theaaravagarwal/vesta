"""Focused fixed-camera pilot behavior tests; no camera or model is opened."""

from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

from behavior import Store, create_app
from behavior.boundary import (BoundaryCollectorService, CameraSecrets, Crossing, CrossingEngine,
                               ReplayDiagnosticTrace, _LatestCaptureReader)
from behavior.replay_source import ReplayCapture, ReplayRegistry


class FakeAnalyzer:
    model_name = "fake-vlm"


class BoundaryTests(unittest.TestCase):
    camera = "cam_boundary12345678"

    def setUp(self):
        import cv2
        import numpy as np
        self.temp = Path(tempfile.mkdtemp())
        self.jpeg = bytes(cv2.imencode(".jpg", np.zeros((32, 32, 3), dtype=np.uint8))[1])
        self.store = Store(self.temp)
        self.app = create_app({
            "BEHAVIOR_STORE": self.store,
            "BEHAVIOR_ANALYZER": FakeAnalyzer(),
            "BEHAVIOR_START_WORKER": False,
            "BEHAVIOR_BOUNDARY_SECRETS_DIR": self.temp / "secrets",
        })
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.temp, ignore_errors=True)

    @staticmethod
    def line():
        return {"label": "Gate", "start": [0.2, 0.5], "end": [0.8, 0.5],
                "direction": "either", "enabled": True}

    def calibrated(self):
        self.store.boundary_ensure_camera(self.camera)
        preview = self.store.save_boundary_preview(self.camera, b"jpeg")
        revision = self.store.boundary_create_revision(self.camera, preview, [self.line()])
        self.store.boundary_approve_revision(self.camera, revision["id"])
        return revision

    def test_finite_line_hysteresis_and_directional_dedupe(self):
        line = self.line() | {"id": "line_boundary12345678"}
        engine = CrossingEngine([line], hysteresis=0.02, dedupe_s=3)
        self.assertEqual(engine.update([{"track_id": "7", "ground_point": [0.5, 0.47]}], 0), [])
        # In the hysteresis band: retains the last stable side.
        self.assertEqual(engine.update([{"track_id": "7", "ground_point": [0.5, 0.51]}], 0.2), [])
        first = engine.update([{"track_id": "7", "ground_point": [0.5, 0.56]}], 0.4)
        self.assertEqual([item.direction for item in first], ["a_to_b"])
        # A real opposite-direction return is distinct, even inside cooldown.
        reverse = engine.update([{"track_id": "7", "ground_point": [0.5, 0.44]}], 0.6)
        self.assertEqual([item.direction for item in reverse], ["b_to_a"])
        # A same-direction oscillation is deduplicated.
        self.assertEqual(engine.update([{"track_id": "7", "ground_point": [0.5, 0.56]}], 0.8), [])
        # Crossing an extension beyond the finite segment is ignored.
        self.assertEqual(engine.update([{"track_id": "8", "ground_point": [0.98, 0.44]}], 1), [])
        self.assertEqual(engine.update([{"track_id": "8", "ground_point": [0.98, 0.56]}], 2), [])

    def test_normalized_box_ground_point_crosses_without_changing_engine_semantics(self):
        line = self.line() | {"id": "line_boundary12345678"}
        engine = CrossingEngine([line])
        self.assertEqual(engine.update([{"track_id": "7", "normalized_box": [.45, .2, .55, .45]}], 0), [])
        crossings = engine.update([{"track_id": "7", "normalized_box": [.45, .3, .55, .6]}], 1)
        self.assertEqual([crossing.direction for crossing in crossings], ["a_to_b"])
        self.assertEqual(engine.last_decisions[-1]["decision"], "emitted")
        self.assertEqual(engine.last_decisions[-1]["ground_point"], [.5, .6])

    def test_replay_diagnostic_trace_is_bounded_and_reports_cap(self):
        trace = ReplayDiagnosticTrace(self.temp / "trace.jsonl", max_bytes=4096)
        trace.emit({"kind": "replay_frame", "source_pts_s": 1, "tracker_output": []})
        trace.close()
        rows = [__import__("json").loads(line) for line in (self.temp / "trace.jsonl").read_text().splitlines()]
        self.assertEqual(rows[0]["source_pts_s"], 1)
        self.assertEqual(trace.status()["status"], "closed")
        capped = ReplayDiagnosticTrace(self.temp / "capped.jsonl", max_bytes=1)
        capped.emit({"kind": "replay_frame", "source_pts_s": 1})
        capped.close()
        self.assertEqual(capped.status()["status"], "file_cap")
        self.assertGreaterEqual(capped.status()["dropped_records"], 1)

    def test_tracker_output_trace_keeps_untracked_person_boxes(self):
        class Tensor:
            def __init__(self, value): self.value = value
            def cpu(self): return self
            def tolist(self): return self.value
            def int(self): return self
        boxes = type("Boxes", (), {"xyxy": Tensor([[1, 2, 11, 22]]), "id": None,
                                     "cls": Tensor([0]), "conf": Tensor([.9])})()
        result = type("Result", (), {"boxes": boxes})()
        raw = BoundaryCollectorService._tracker_output(result, 100, 100)
        self.assertEqual(raw, [{"bbox_xyxy": [1.0, 2.0, 11.0, 22.0], "track_id": None,
                                "class_id": 0, "confidence": .9}])
        self.assertEqual(BoundaryCollectorService._observations_from_raw(raw, 100, 100), [])

    def test_replay_callback_snapshots_postprocess_boxes_before_tracker(self):
        class Tracker:
            def add_callback(self, event, callback):
                self.event, self.callback = event, callback

        class Tensor:
            def __init__(self, value): self.value = value
            def cpu(self): return self
            def tolist(self): return self.value
            def int(self): return self

        trace_path = self.temp / "callback-trace.jsonl"
        service = BoundaryCollectorService(self.store, CameraSecrets(self.temp / "secrets"),
                                           diagnostic_trace_path=trace_path)
        tracker = Tracker()
        holder = service._install_replay_diagnostic_callback(tracker)
        self.assertEqual(tracker.event, "on_predict_postprocess_end")
        result = type("Result", (), {
            "orig_shape": (100, 200),
            "boxes": type("Boxes", (), {
                "xyxy": Tensor([[10, 20, 90, 80]]), "id": None,
                "cls": Tensor([0]), "conf": Tensor([0.8]),
            })(),
        })()
        tracker.callback(type("Predictor", (), {"results": [result]})())
        self.assertTrue(holder["available"])
        self.assertEqual(holder["detections"][0]["track_id"], None)
        self.assertEqual(holder["detections"][0]["bbox_xyxy"], [10.0, 20.0, 90.0, 80.0])
        service.diagnostic_trace.close()

    def test_inference_imgsz_is_optional_and_forwarded_only_when_explicit(self):
        class Tracker:
            def __init__(self): self.calls = []
            def track(self, frame, **kwargs):
                self.calls.append((frame, kwargs))
                return ["result"]

        default_tracker = Tracker()
        default_service = BoundaryCollectorService(self.store, CameraSecrets(self.temp / "secrets"))
        self.assertEqual(default_service._track_fairly(default_tracker, "frame"), "result")
        self.assertEqual(default_tracker.calls[0][1], {"persist": True, "classes": [0], "verbose": False})

        sized_tracker = Tracker()
        sized_service = BoundaryCollectorService(self.store, CameraSecrets(self.temp / "secrets"),
                                                 inference_imgsz=1280)
        self.assertEqual(sized_service._track_fairly(sized_tracker, "frame"), "result")
        self.assertEqual(sized_tracker.calls[0][1]["imgsz"], 1280)

        for invalid in (319, 321, 1952, True):
            with self.assertRaises(ValueError):
                BoundaryCollectorService(self.store, CameraSecrets(self.temp / "secrets"),
                                         inference_imgsz=invalid)

    def test_setup_and_start_do_not_claim_capture_before_sidecar_heartbeat(self):
        self.client.put(f"/api/cameras/{self.camera}", json={"name": "North gate"})
        response = self.client.post(f"/api/cameras/{self.camera}/setup")
        self.assertEqual(response.status_code, 409)
        revision = self.calibrated()
        response = self.client.post(f"/api/cameras/{self.camera}/collector/start")
        self.assertEqual(response.status_code, 409)  # no local credential file
        self.assertEqual(self.client.post(
            f"/api/cameras/{self.camera}/reference-views/{revision['id']}/approve"
        ).status_code, 200)

    def test_config_is_immutable_revision_backed_and_pauses_on_new_view(self):
        self.store.boundary_ensure_camera(self.camera)
        preview = self.store.save_boundary_preview(self.camera, b"first")
        first = self.store.boundary_create_revision(self.camera, preview, [self.line()])
        self.store.boundary_approve_revision(self.camera, first["id"])
        second_preview = self.store.save_boundary_preview(self.camera, b"second")
        response = self.client.post(f"/api/cameras/{self.camera}/reference-views", json={"preview_id": second_preview})
        self.assertEqual(response.status_code, 201)
        data = response.json["camera"]
        self.assertEqual(data["calibration_state"], "needs_approval")
        self.assertEqual(data["desired_state"], "stopped")
        self.assertEqual(data["active_revision_id"], first["id"])
        self.assertEqual(len(data["revisions"]), 2)

    def test_candidate_is_independent_of_vlm_ack_is_explicit_and_sessions_are_durable(self):
        revision = self.calibrated()
        line_id = self.store.boundary_camera(self.camera)["lines"][0]["id"]
        session = "bsess_" + "a" * 32
        self.store.boundary_session_start(session, self.camera, 1, revision["id"])
        event_id = self.store.create_boundary_event(
            camera_id=self.camera, session_id=session, epoch=1, sequence=12, revision_id=revision["id"],
            crossing=Crossing(line_id, "42", "a_to_b", 1759999999.8, 1760000000.0, (0.5, 0.6)),
            pre_frames=[self.jpeg], post_frames=[self.jpeg], tracker_model="local.pt",
        )
        self.store.boundary_session_end(session, "stopped")
        event = self.store.one("SELECT review_status,model FROM events WHERE id=?", (event_id,))
        self.assertEqual(tuple(event), ("unreviewed", "local.pt"))
        provenance = self.store.boundary_event_provenance(event_id)
        self.assertIsNone(provenance["dashboard_render_ack_received_at_s"])
        ack = self.client.post(f"/api/cameras/{self.camera}/events/{event_id}/rendered")
        self.assertEqual(ack.status_code, 200)
        self.assertIsNotNone(ack.json["dashboard_render_ack_received_at_s"])
        again = self.client.post(f"/api/cameras/{self.camera}/events/{event_id}/rendered")
        self.assertEqual(again.json["dashboard_render_ack_received_at_s"], ack.json["dashboard_render_ack_received_at_s"])
        session_data = self.client.get(f"/api/cameras/{self.camera}/sessions/{session}").json
        self.assertEqual(session_data["alerts"][0]["id"], event_id)
        self.assertEqual(session_data["alerts"][0]["exposure"], "boundary_line_crossing")

    def test_seven_day_retention_preserves_pinned_session_evidence(self):
        revision = self.calibrated()
        line_id = self.store.boundary_camera(self.camera)["lines"][0]["id"]
        session = "bsess_" + "b" * 32
        self.store.boundary_session_start(session, self.camera, 0, revision["id"])
        event_id = self.store.create_boundary_event(
            camera_id=self.camera, session_id=session, epoch=0, sequence=1, revision_id=revision["id"],
            crossing=Crossing(line_id, "1", "a_to_b", 1759999999.8, 1760000000.0, (0.5, 0.6)),
            pre_frames=[self.jpeg], post_frames=[self.jpeg], tracker_model="local.pt",
        )
        self.store.boundary_session_end(session, "stopped")
        self.store.run("UPDATE boundary_sessions SET ended_at='2026-01-01T00:00:00Z' WHERE id=?", (session,))
        self.store.run("UPDATE events SET pinned=1 WHERE id=?", (event_id,))
        now = datetime(2026, 1, 10, tzinfo=timezone.utc)
        self.assertEqual(self.store.cleanup_boundary_retention(now=now), {"events": 0, "sessions": 1})
        video_id = self.store.one("SELECT video_id FROM events WHERE id=?", (event_id,))["video_id"]
        self.assertEqual(self.store.one("SELECT status FROM videos WHERE id=?", (video_id,))["status"], "done")
        self.store.run("UPDATE events SET pinned=0 WHERE id=?", (event_id,))
        self.assertEqual(self.store.cleanup_boundary_retention(now=now), {"events": 1, "sessions": 0})
        self.assertIsNotNone(self.store.one("SELECT 1 FROM events WHERE id=?", (event_id,)))
        self.assertEqual(self.store.one("SELECT status FROM videos WHERE id=?", (video_id,))["status"], "evicted")
        self.assertEqual(self.store.one("SELECT state FROM boundary_sessions WHERE id=?", (session,))["state"], "expired")

    def test_physical_view_drift_pauses_before_any_later_crossing(self):
        """A shifted frame stops tracking without requiring a new API revision."""
        import cv2
        import numpy as np

        rng = np.random.default_rng(44)
        reference = rng.integers(0, 255, (320, 480, 3), dtype=np.uint8)
        for index in range(24):
            cv2.circle(reference, (20 + (index * 37) % 440, 20 + (index * 53) % 280), 6,
                       (255, 255, 255), -1)
        ok, original = cv2.imencode(".jpg", reference)
        self.assertTrue(ok)
        self.store.boundary_ensure_camera(self.camera)
        preview = self.store.save_boundary_preview(self.camera, bytes(original))
        revision = self.store.boundary_create_revision(self.camera, preview, [self.line()])
        self.store.boundary_approve_revision(self.camera, revision["id"])
        shifted = cv2.warpAffine(reference, np.float32([[1, 0, 80], [0, 1, 0]]), (480, 320))
        aligned, reason = self.store.boundary_reference_alignment(self.camera, bytes(cv2.imencode(".jpg", shifted)[1]))
        self.assertFalse(aligned, reason)

        class Capture:
            def read(self): return True, shifted
            def release(self): pass
        class Tracker:
            called = 0
            def track(self, *_args, **_kwargs):
                self.called += 1
                return []
        tracker = Tracker()
        model = self.temp / "local.pt"
        model.write_bytes(b"local only")
        service = BoundaryCollectorService(self.store, CameraSecrets(self.temp / "secrets"), model_path=str(model),
                                           tracker_factory=lambda _path: tracker)
        service._open = lambda _camera: Capture()  # type: ignore[method-assign]
        self.store.boundary_set_desired(self.camera, "running")
        service._capture_loop(self.camera, threading.Event())
        camera = self.store.boundary_camera(self.camera)
        self.assertEqual(tracker.called, 0)
        self.assertEqual(camera["calibration_state"], "needs_approval")
        self.assertEqual(camera["desired_state"], "stopped")
        self.assertTrue(camera["collector"]["alerts_paused"])
        self.assertEqual(camera["collector"]["state"], "paused")

    def test_registration_creates_only_a_manual_proposal(self):
        import cv2
        import numpy as np

        rng = np.random.default_rng(88)
        reference = rng.integers(0, 255, (300, 440, 3), dtype=np.uint8)
        ok, encoded = cv2.imencode(".jpg", reference)
        self.assertTrue(ok)
        self.store.boundary_ensure_camera(self.camera)
        initial_preview = self.store.save_boundary_preview(self.camera, bytes(encoded))
        initial = self.store.boundary_create_revision(self.camera, initial_preview, [self.line()])
        self.store.boundary_approve_revision(self.camera, initial["id"])
        shifted = cv2.warpAffine(reference, np.float32([[1, 0, 8], [0, 1, 0]]), (440, 300))
        moved_preview = self.store.save_boundary_preview(self.camera, bytes(cv2.imencode(".jpg", shifted)[1]))
        self.store.boundary_request_registration(self.camera, moved_preview)
        result = self.store.boundary_complete_registration(self.camera, moved_preview)
        camera = self.store.boundary_camera(self.camera)
        self.assertEqual(result["revision"]["status"], "proposed")
        self.assertEqual(camera["active_revision_id"], initial["id"])
        self.assertEqual(camera["calibration_state"], "needs_approval")
        self.assertEqual(camera["desired_state"], "stopped")
        self.assertEqual(camera["registration"]["state"], "proposed")

    def test_replay_registry_allowlists_files_and_source_change_requires_new_reference(self):
        import cv2
        import numpy as np

        root = self.temp / "datasets"
        root.mkdir()
        video = root / "ordinary.mp4"
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), 5, (24, 24))
        writer.write(np.zeros((24, 24, 3), dtype=np.uint8))
        writer.write(np.ones((24, 24, 3), dtype=np.uint8))
        writer.release()
        registry = ReplayRegistry(self.store, root)
        asset_id = "replay_ordinary123"
        asset = registry.register(asset_id, video)
        self.assertEqual(registry.assets()[0]["id"], asset_id)
        self.assertNotIn("path", asset)
        with self.assertRaises(ValueError):
            registry.register("replay_escape123", self.temp / "ordinary.mp4")
        previous = self.calibrated()
        self.store.boundary_update_config(self.camera, {"source_kind": "replay", "replay_asset_id": asset_id})
        camera = self.store.boundary_camera(self.camera)
        self.assertEqual(camera["source"]["kind"], "replay")
        self.assertEqual(camera["source"]["replay_asset_id"], asset_id)
        self.assertEqual(camera["calibration_state"], "unconfigured")
        with self.assertRaisesRegex(ValueError, "different source"):
            self.store.boundary_approve_revision(self.camera, previous["id"])
        video.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            registry.resolve(asset_id)

    def test_replay_capture_uses_strict_pts_then_validated_cfr_fallback_and_eof(self):
        class Capture:
            def __init__(self, pts):
                self.pts, self.index = pts, 0
            def isOpened(self): return True
            def read(self):
                if self.index >= len(self.pts): return False, None
                self.index += 1
                return True, object()
            def get(self, _property): return self.pts[self.index - 1]
            def release(self): pass
        class CV2:
            CAP_PROP_POS_MSEC = 1
            def __init__(self, pts): self.pts = pts
            def VideoCapture(self, _path): return Capture(self.pts)

        capture = ReplayCapture(self.temp / "unused", {"fps": 2, "frame_count": 2, "timing_mode": "pts"},
                                cv2_module=CV2([0, 500]), clock=lambda: 0, wall_clock=lambda: 100, wait=lambda _s: False)
        self.assertEqual(capture.read().source_observed_at_s, 100)
        self.assertEqual(capture.read().source_observed_at_s, 100.5)
        self.assertIsNone(capture.read())
        stale = ReplayCapture(self.temp / "unused", {"fps": 2, "frame_count": 2, "timing_mode": "pts"},
                              cv2_module=CV2([0, 0]), clock=lambda: 0, wall_clock=lambda: 100, wait=lambda _s: False)
        stale.read()
        with self.assertRaisesRegex(RuntimeError, "timestamps"):
            stale.read()
        cfr = ReplayCapture(self.temp / "unused", {"fps": 2, "frame_count": 2, "timing_mode": "cfr_fallback"},
                            cv2_module=CV2([0, 0]), clock=lambda: 0, wall_clock=lambda: 100, wait=lambda _s: False)
        self.assertEqual(cfr.read().media_timestamp_s, 0)
        self.assertEqual(cfr.read().media_timestamp_s, 0.5)
        corrupt = ReplayCapture(self.temp / "unused", {"fps": 2, "frame_count": 3, "timing_mode": "pts"},
                                cv2_module=CV2([0, 500]), clock=lambda: 0, wall_clock=lambda: 100, wait=lambda _s: False)
        corrupt.read(); corrupt.read()
        with self.assertRaisesRegex(RuntimeError, "registered media duration"):
            corrupt.read()

    def test_partial_replay_evidence_keeps_media_timestamp_provenance(self):
        revision = self.calibrated()
        line_id = self.store.boundary_camera(self.camera)["lines"][0]["id"]
        self.store._boundary_source_attach("revision", revision["id"], "replay", "replay_provenance01")
        session = "bsess_" + "b" * 32
        self.store.boundary_session_start(session, self.camera, 1, revision["id"])
        event_id = self.store.create_boundary_event(
            camera_id=self.camera, session_id=session, epoch=1, sequence=7, revision_id=revision["id"],
            crossing=Crossing(line_id, "8", "a_to_b", 1760000000.0, 1760000000.1, (0.5, 0.6)),
            pre_frames=[self.jpeg], post_frames=[], tracker_model="local.pt", evidence_partial=True,
            media_timestamp_s=4.2, pre_media_timestamps=[4.0], post_media_timestamps=[],
        )
        provenance = self.store.boundary_event_provenance(event_id)
        self.assertEqual(provenance["evidence_partial"], 1)
        self.assertEqual(provenance["media_timestamp_s"], 4.2)
        self.assertEqual(provenance["evidence_media_timestamps"], "{\"pre\":[4.0],\"post\":[]}")
        self.assertEqual(provenance["source_kind"], "replay")
        self.assertEqual(provenance["replay_asset_id"], "replay_provenance01")

    def test_native_capture_latest_slot_drops_stale_frames_without_blocking_acquisition(self):
        class Capture:
            __module__ = "cv2.videoio"
            def __init__(self): self.frames = ["first", "second", "latest"]
            def read(self):
                return (True, self.frames.pop(0)) if self.frames else (False, None)
            def release(self): pass

        reader = _LatestCaptureReader(Capture())
        reader.thread.join(timeout=1)
        frame = reader.read()
        reader.close()
        self.assertEqual(frame[0], "latest")
        self.assertEqual(reader.dropped, 2)
        self.assertTrue(reader.eof)


if __name__ == "__main__":
    unittest.main()
