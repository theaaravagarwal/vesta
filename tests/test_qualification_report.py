import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from behavior import Store, create_app
from behavior.qualification import (
    REPORT_NAME,
    REQUIRED_GATES,
    current_code_binding,
    current_detector_binding,
    qualification_report,
)
from evaluation.replay_benchmark import ReplayRunner, freeze_labels, freeze_provenance


def report(*, passed=True, model_sha="a" * 64, config_sha="b" * 64):
    reservation = {"phase": "held_out", "manifest_sha256": "c" * 64, "reserved_s": 3600}
    return {
        "qualification": {
            "contract": "v1", "passed": passed, "expected_crossings": 100, "matched_crossings": 91,
            "global_recall": .91, "unknown_latency": [], "late_latency": [],
            "gates": {name: passed for name in REQUIRED_GATES}, "invalid": {},
            "views": {"north": {"expected_crossings": 34, "matched_crossings": 31, "recall": 31 / 34,
                                "ordinary_valid_hours": 1.0, "ordinary_unmatched_false_alerts_per_valid_hour": 1.0}},
        },
        "execution": {"real_detector": True, "injected_tracker": False, "phase": "held_out",
                      "actual": {"model_sha256": model_sha, "config_sha256": config_sha},
                      "frozen": {"model_sha256": model_sha, "config_sha256": config_sha},
                      "ledger_reservation_sha256": hashlib.sha256((json.dumps(reservation, sort_keys=True, separators=(",", ":")) + "\n").encode()).hexdigest()},
        "run": {"reservation": reservation, "provenance": {"code_sha256": current_code_binding()}},
    }


class QualificationReportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.model = self.root / "detector.pt"
        self.model.write_bytes(b"measured detector")
        self.detector_config = {"max_cameras": 1, "replay_loop": False}
        self.model_sha = hashlib.sha256(self.model.read_bytes()).hexdigest()
        self.config_sha = hashlib.sha256((json.dumps(self.detector_config, sort_keys=True, separators=(",", ":")) + "\n").encode()).hexdigest()
        self.store = Store(self.root)
        self.app = create_app({"BEHAVIOR_STORE": self.store, "BEHAVIOR_START_WORKER": False,
                               "BEHAVIOR_BOUNDARY_YOLO_MODEL": str(self.model),
                               "BEHAVIOR_BOUNDARY_DETECTOR_CONFIG": self.detector_config})
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_missing_report_is_not_evaluated(self):
        result = self.client.get("/api/qualification")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["status"], "not_evaluated")
        self.assertFalse(result.json["can_recommend_hands_on"])

    def test_local_current_public_report_exposes_sample_metrics_without_claiming_population(self):
        (self.root / REPORT_NAME).write_text(json.dumps(report(model_sha=self.model_sha, config_sha=self.config_sha)))
        result = self.client.get("/api/qualification").json
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["can_recommend_hands_on"])
        self.assertEqual(result["views"][0]["expected_crossings"], 34)
        self.assertIn("recall_wilson_95", result["views"][0])
        self.assertIn("correlated scenes", result["caveat"])

    def test_stale_or_unbound_report_cannot_recommend_hands_on(self):
        value = report(model_sha=self.model_sha, config_sha=self.config_sha)
        value["run"]["provenance"]["code_sha256"]["evaluation/replay_scoring.py"] = "0" * 64
        (self.root / REPORT_NAME).write_text(json.dumps(value))
        self.assertEqual(self.client.get("/api/qualification").json["status"], "stale")
        value = report(model_sha=self.model_sha, config_sha=self.config_sha)
        value["execution"]["phase"] = "development"
        (self.root / REPORT_NAME).write_text(json.dumps(value))
        result = self.client.get("/api/qualification").json
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["can_recommend_hands_on"])

    def test_runner_execution_binding_round_trips_to_the_local_report(self):
        """The report accepts a shape produced by ReplayRunner, not a parallel digest."""
        raw_plan = {
            "schema_version": 2,
            "benchmark": "runner-binding",
            "assets": [{"id": "replay_binding0001", "path": "clip.mp4", "sha256": "a" * 64,
                        "source_url": "https://example.test/clip", "license": "CC-BY-4.0"}],
            "clips": [{"id": "clip-binding", "asset_id": "replay_binding0001", "path": "clip.mp4",
                       "sha256": "a" * 64, "source_id": "source-binding", "view_id": "view-binding",
                       "camera_id": "cam_binding", "session_id": "session-binding", "line_id": "line_binding00",
                       "split": "held_out", "label_status": "reviewed", "duration_s": 30,
                       "events": [], "ordinary_intervals": [{"start_s": 0, "end_s": 30}], "gaps": [],
                       "recording_session_group": "recording-binding",
                       "camera_session_group": "camera-binding", "overlap_group": "overlap-binding"}],
        }
        plan = freeze_labels(raw_plan)
        runner = ReplayRunner(plan, runtime=self.root / "replay-runtime", timeout_s=1)
        model = self.root / "runner-detector.pt"
        model.write_bytes(b"runner detector")
        detector_config = {"max_cameras": 1, "replay_loop": False,
                           "code_sha256": freeze_provenance(plan)["code_sha256"]}
        runner.ledger.freeze_held_out_config({"model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
                                              "config": detector_config})
        runner.start_collector = lambda **_: None
        runner.run_clip = lambda *_args, **_kwargs: {"status": "done", "attempted": True,
                                                       "processing_complete": True, "evidence_complete": True,
                                                       "events": [], "gaps": []}
        artifact = runner.run(model=str(model), phase="held_out")
        self.assertEqual(artifact["run"]["detector_config"], detector_config)
        self.assertEqual(artifact["execution"]["actual"]["config_sha256"],
                         current_detector_binding(model, detector_config)["config_sha256"])
        artifact["qualification"] = report()["qualification"]
        (runner.runtime / REPORT_NAME).write_text(json.dumps(artifact))
        result = qualification_report(runner.runtime, current_detector=current_detector_binding(model, detector_config))
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["can_recommend_hands_on"])


if __name__ == "__main__":
    unittest.main()
