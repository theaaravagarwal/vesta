import copy
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from evaluation.replay_benchmark import (
    ReplayRunner,
    ReplayPlanError,
    budget,
    degradation_command,
    freeze_labels,
    match_crossings,
    score_replay,
    validate_replay_plan,
)
from evaluation.qualification_ledger import QualificationLedger, QualificationLedgerError
from evaluation.replay_scoring import qualification_plan_sha256


def plan():
    return freeze_labels({
        "schema_version": 2,
        "benchmark": "test",
        "assets": [{"id": "replay_asset0001", "path": "clip.mp4", "sha256": "a" * 64,
                     "source_url": "https://example.test/clip", "license": "CC-BY-4.0"}],
        "clips": [{"id": "clip-1", "asset_id": "replay_asset0001", "path": "clip.mp4", "sha256": "a" * 64,
                    "source_id": "source-1", "view_id": "view-1", "camera_id": "cam_test0001",
                    "session_id": "session-1", "line_id": "line_test0001", "split": "development",
                    "label_status": "reviewed", "duration_s": 30, "events": [{
                        "id": "truth-1", "action": "boundary_crossing", "line_id": "line_test0001",
                        "camera_id": "cam_test0001", "source_id": "source-1", "view_id": "view-1",
                        "session_id": "session-1", "direction": "b_to_a", "start_s": 5, "end_s": 8,
                    }], "ordinary_intervals": [{"start_s": 10, "end_s": 30}], "gaps": []}],
    })


class ReplayBenchmarkTests(unittest.TestCase):
    def test_isolated_app_serves_review_and_dashboard_script(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        runner = ReplayRunner(plan(), runtime=root / "runtime")
        runner.start_isolated_service()
        try:
            review = runner._client.get("/review")
            self.assertEqual(review.status_code, 200)
            review.close()
            script = runner._client.get("/static/review.js")
            self.assertEqual(script.status_code, 200)
            self.assertIn(b"acknowledgeMonitorEvent", script.data)
            script.close()
        finally:
            runner.stop_isolated_service()
            runner.ledger.close()
    def test_browser_handoff_uses_the_phase_deadline_by_default(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        ready = root / "browser.ready"
        runner = ReplayRunner(plan(), runtime=root / "runtime", serve_browser=True, browser_ready_path=ready)
        runner.isolated_url = "http://127.0.0.1:45678"
        runner._deadline = 300.0
        try:
            with patch("evaluation.replay_benchmark.time.monotonic", side_effect=[0.0, 121.0, 300.0]), \
                 patch("evaluation.replay_benchmark.time.sleep") as sleep:
                with self.assertRaisesRegex(ReplayPlanError, "browser harness"):
                    runner.wait_for_browser_ready()
            self.assertTrue(sleep.called)
        finally:
            runner.ledger.close()

    def test_browser_ack_drain_stops_after_grace_not_phase_deadline(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        runner = ReplayRunner(plan(), runtime=root / "runtime", serve_browser=True,
                              browser_ready_path=root / "browser.ready")
        runner._deadline = 1000.0
        session = {"alerts": [{"id": "event-1"}]}
        catalog = {"event-1": {"id": "event-1", "boundary_provenance": {"evidence_partial": False}}}
        calls = []
        def api(_method, path, _body=None):
            calls.append(path)
            return {"events": list(catalog.values())} if path.endswith("/events") else session
        runner._api_json = api
        try:
            with patch("evaluation.replay_benchmark.time.monotonic", side_effect=[0.0, 0.0, 15.0]), \
                 patch("evaluation.replay_benchmark.time.sleep") as sleep:
                returned_session, returned_catalog = runner._wait_for_browser_acknowledgements(
                    "cam_test0001", "session-1", session, catalog)
            self.assertEqual(returned_session, session)
            self.assertEqual(returned_catalog, catalog)
            self.assertTrue(sleep.called)
            self.assertIn("/api/cameras/cam_test0001/events", calls)
        finally:
            runner.ledger.close()

    def test_plan_requires_frozen_labels_and_group_identity(self):
        frozen = plan()
        validate_replay_plan(frozen)
        mutable = copy.deepcopy(frozen)
        mutable["clips"][0]["view_id"] = "different"
        with self.assertRaisesRegex(ReplayPlanError, "labels must be frozen"):
            validate_replay_plan(mutable)

    def test_missing_prediction_identity_cannot_match(self):
        truth = plan()["clips"][0]["events"]
        predicted = [{"action": "boundary_crossing", "start_s": 5, "end_s": 8,
                      "direction": "b_to_a", "line_id": "line_test0001"}]
        self.assertEqual(match_crossings(truth, predicted), [])

    def test_plan_rejects_line_ids_the_boundary_api_cannot_accept(self):
        invalid = plan()
        invalid["clips"][0]["line_id"] = "line_short"
        invalid = freeze_labels(invalid)
        with self.assertRaisesRegex(ReplayPlanError, "line_id is incompatible"):
            validate_replay_plan(invalid)

    def test_same_source_cannot_cross_splits_by_changing_view(self):
        split = plan()
        duplicate = copy.deepcopy(split["clips"][0])
        duplicate.update({"id": "clip-held", "view_id": "other-view", "session_id": "other-session", "split": "held_out"})
        split["clips"].append(duplicate)
        split = freeze_labels(split)
        with self.assertRaisesRegex(ReplayPlanError, "source crosses splits"):
            validate_replay_plan(split)

    def test_qualification_requires_all_capture_and_overlap_split_groups(self):
        qualified = plan()
        qualified["qualification_contract"] = "v1"
        qualified = freeze_labels(qualified)
        with self.assertRaisesRegex(ReplayPlanError, "recording_session_group"):
            validate_replay_plan(qualified)
        qualified["clips"][0].update(recording_session_group="recording-day-a", camera_session_group="camera-a-day-a", overlap_group="episode-a")
        qualified = freeze_labels(qualified)
        validate_replay_plan(qualified)

    def test_qualification_v1_view_cannot_cross_splits_even_across_dates(self):
        qualified = plan()
        qualified["qualification_contract"] = "v1"
        qualified["clips"][0].update(recording_session_group="recording-day-a", camera_session_group="camera-a-day-a", overlap_group="episode-a")
        qualified["assets"].append({"id": "replay_asset0002", "path": "later.mp4", "sha256": "b" * 64,
                                    "source_url": "https://example.test/later", "license": "CC-BY-4.0"})
        later = copy.deepcopy(qualified["clips"][0])
        later.update({"id": "clip-held", "asset_id": "replay_asset0002", "path": "later.mp4", "sha256": "b" * 64,
                      "source_id": "source-later", "session_id": "session-later", "split": "held_out",
                      "recording_session_group": "recording-day-b", "camera_session_group": "camera-a-day-b",
                      "overlap_group": "episode-b"})
        qualified["clips"].append(later)
        with self.assertRaisesRegex(ReplayPlanError, "view crosses splits"):
            validate_replay_plan(freeze_labels(qualified))

    def test_freeze_writes_canonical_qualification_hash(self):
        qualified = plan()
        qualified["qualification_contract"] = "v1"
        qualified["clips"][0].update(recording_session_group="recording-a", camera_session_group="camera-a", overlap_group="episode-a")
        frozen = freeze_labels(qualified)
        self.assertEqual(frozen["qualification_frozen_sha256"], qualification_plan_sha256(frozen))

    def test_runner_rejects_heldout_clip_under_development_phase_before_startup(self):
        heldout = plan()
        heldout["clips"][0]["split"] = "held_out"
        heldout = freeze_labels(heldout)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        runner = ReplayRunner(heldout, runtime=root / "runtime")
        with self.assertRaisesRegex(ReplayPlanError, "phase must match"):
            runner.run(phase="development")
        runner.ledger.close()

    def test_ledger_retires_a_heldout_manifest_and_allows_repeated_development_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            ledger = QualificationLedger(Path(temporary) / "cycle.json")
            config = {"model_sha256": "a" * 64, "config": {"threshold": .5}}
            ledger.admit("development", requested_s=1, config=config)
            ledger.admit("development", requested_s=1, config=config)
            ledger.freeze_held_out_config(config)
            ledger.admit("held_out", requested_s=1, config=config, manifest_sha256="b" * 64,
                         heldout_scope=["asset:c" * 32])
            with self.assertRaisesRegex(QualificationLedgerError, "retired"):
                ledger.admit("held_out", requested_s=1, config=config, manifest_sha256="b" * 64,
                             heldout_scope=["asset:c" * 32])
            ledger.close()

    def test_ledger_prevents_development_heldout_scope_leakage(self):
        config = {"model_sha256": "a" * 64, "config": {"threshold": .5}}
        scope = ["source_sha256:" + "c" * 64, "view_id:door-a", "recording_session_group:day-a", "overlap_group:episode-a"]
        with tempfile.TemporaryDirectory() as temporary:
            ledger = QualificationLedger(Path(temporary) / "cycle.json")
            ledger.admit("development", requested_s=1, config=config, heldout_scope=scope)
            ledger.freeze_held_out_config(config)
            with self.assertRaisesRegex(QualificationLedgerError, "already touched"):
                ledger.admit("held_out", requested_s=1, config=config, manifest_sha256="b" * 64,
                             heldout_scope=scope)
            ledger.close()
        with tempfile.TemporaryDirectory() as temporary:
            ledger = QualificationLedger(Path(temporary) / "cycle.json")
            ledger.freeze_held_out_config(config)
            ledger.admit("held_out", requested_s=1, config=config, manifest_sha256="b" * 64,
                         heldout_scope=scope)
            with self.assertRaisesRegex(QualificationLedgerError, "reserved by held-out"):
                ledger.admit("development", requested_s=1, config=config, heldout_scope=scope)
            ledger.close()

    def test_score_fail_closed_and_separates_exposure(self):
        artifact = {"clip-1": {"status": "done", "processing_complete": False,
                                "evidence_complete": True, "gaps": [], "events": []}}
        result = score_replay(plan(), artifact)
        self.assertFalse(result["ready"])
        self.assertEqual(result["attempted_exposure_s"], 30)
        self.assertEqual(result["valid_exposure_s"], 0)
        self.assertIn("clip-1", result["invalid"])

    def test_budget_limits_are_predeclared(self):
        self.assertEqual(budget("development", tuning_variants=4)["wall_clock_s"], 4 * 3600)
        self.assertEqual(budget("held_out")["wall_clock_s"], 5 * 3600)
        self.assertEqual(budget("capacity", cameras=4)["minutes_per_camera"], 10)
        with self.assertRaises(ValueError):
            budget("development", tuning_variants=5)
        with self.assertRaises(ValueError):
            budget("capacity", cameras=3)

    def test_drop_degradation_is_seeded_and_retains_eighty_percent(self):
        first = degradation_command(Path("a.mp4"), Path("b.mp4"), "drop20", seed=20)
        second = degradation_command(Path("a.mp4"), Path("b.mp4"), "drop20", seed=20)
        self.assertEqual(first, second)
        self.assertIn("gte(mod(n*37+20", first[first.index("-vf") + 1])

    def test_isolated_runner_reaches_replay_eof_with_injected_tracker(self):
        import hashlib
        import shutil
        import cv2
        import numpy as np
        from behavior.boundary import BoundaryCollectorService, CameraSecrets

        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        source = root / "public-clip-proxy.mp4"
        frame = np.random.default_rng(5).integers(0, 255, (72, 96, 3), dtype=np.uint8)
        writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*"mp4v"), 4, (96, 72))
        for _ in range(6): writer.write(frame)
        writer.release()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        replay_plan = freeze_labels({"schema_version": 2, "benchmark": "isolated", "assets": [{
            "id": "replay_runnerasset01", "path": str(source), "sha256": digest,
            "source_url": "https://example.test/public-clip", "license": "CC-BY-4.0"}], "clips": [{
            "id": "runner-clip", "asset_id": "replay_runnerasset01", "path": str(source), "sha256": digest,
            "source_id": "public-proxy", "view_id": "view-runner", "camera_id": "cam_runner001",
            "session_id": "session-runner", "line_id": "line_runner0001", "split": "development",
            "label_status": "unreviewed", "duration_s": 1.5, "events": [], "ordinary_intervals": [], "gaps": []}]})
        class Tensor:
            def __init__(self, value): self.value = value
            def cpu(self): return self
            def tolist(self): return self.value
            def int(self): return self
        class Tracker:
            def __init__(self): self.n = 0
            def track(self, *_args, **_kwargs):
                self.n += 1; x = 20 if self.n < 3 else 70
                boxes = type("Boxes", (), {"xyxy": Tensor([[x, 20, x + 12, 60]]), "id": Tensor([7]), "cls": Tensor([0])})()
                return [type("Result", (), {"boxes": boxes})()]
        def collector(store, replay_root):
            model = root / "injected.pt"; model.write_bytes(b"local")
            return BoundaryCollectorService(store, CameraSecrets(root / "secrets"), model_path=str(model),
                                            tracker_factory=lambda _path: Tracker(), replay_root=replay_root,
                                            pre_frames=1, post_frames=1)
        result = ReplayRunner(replay_plan, runtime=root / "runtime", poll_s=.02, timeout_s=10,
                              imgsz=1280, collector_factory=collector).run()
        clip = result["runner-clip"]
        self.assertEqual(clip["status"], "done")
        self.assertTrue(clip["collector"]["metrics"]["eof"])
        self.assertEqual(clip["collector"]["reason"], "replay reached end of file")
        self.assertGreaterEqual(len(clip["events"]), 1)
        self.assertFalse(result["run"]["qualification_eligible"])
        self.assertEqual(result["run"]["detector_config"]["imgsz"], 1280)
        self.assertEqual(clip["events"][0]["context_binding"]["runtime_session_id"], clip["session_id"])

    def test_register_enforces_actual_staged_bytes_not_manifest_claim(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        source = root / "clip.mp4"; source.write_bytes(b"actual bytes")
        digest = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
        small = freeze_labels({"schema_version": 2, "benchmark": "bound", "assets": [{
            "id": "replay_boundasset01", "path": str(source), "sha256": digest, "bytes": 0,
            "source_url": "https://example.test/clip", "license": "CC-BY-4.0"}], "clips": [{
            "id": "bound-clip", "asset_id": "replay_boundasset01", "path": str(source), "sha256": digest,
            "source_id": "s", "view_id": "v", "camera_id": "cam_bound001", "session_id": "x",
            "line_id": "line_bound0001", "split": "development", "label_status": "unreviewed",
            "duration_s": 1, "events": [], "ordinary_intervals": [], "gaps": []}]})
        runner = ReplayRunner(small, runtime=root / "runtime")
        with patch("evaluation.replay_benchmark.MAX_DATASET_BYTES", 1):
            with self.assertRaisesRegex(ReplayPlanError, "staging bound"):
                runner.register(small["assets"][0])

    def test_diagnostic_trace_is_bounded_and_hashed_after_collection(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        runner = ReplayRunner(plan(), runtime=root / "runtime", diagnostic_trace="trace/collector.jsonl")
        try:
            initial = runner._diagnostic_trace_record()
            self.assertEqual(initial["status"], "missing")
            trace = runner.diagnostic_trace
            assert trace is not None
            trace.write_bytes(b"frame=1\n")
            record = runner._diagnostic_trace_record()
            self.assertEqual(record["status"], "present")
            self.assertEqual(record["path"], "trace/collector.jsonl")
            self.assertEqual(record["bytes"], 8)
            self.assertEqual(record["sha256"], __import__("hashlib").sha256(b"frame=1\n").hexdigest())
        finally:
            runner.ledger.close()

    def test_diagnostic_trace_rejects_path_outside_runtime(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        with self.assertRaisesRegex(ReplayPlanError, "inside the isolated runtime"):
            ReplayRunner(plan(), runtime=root / "runtime", diagnostic_trace=root / "outside" / "trace.jsonl")

    def test_real_collector_command_receives_optional_diagnostic_trace(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        runner = ReplayRunner(plan(), runtime=root / "runtime", collector_script=root / "collector.py",
                              diagnostic_trace="trace.jsonl", imgsz=1280)
        try:
            with patch("evaluation.replay_benchmark.subprocess.Popen") as popen:
                runner.start_collector(model="model.pt", max_cameras=2, replay_loop=True,
                                       diagnostic_trace_max_bytes=1024)
                command = popen.call_args.args[0]
            self.assertIn("--diagnostic-trace", command)
            self.assertEqual(command[command.index("--diagnostic-trace") + 1],
                             str((root / "runtime" / "trace.jsonl").resolve()))
            self.assertEqual(command[command.index("--diagnostic-trace-max-bytes") + 1], "1024")
            self.assertEqual(command[command.index("--imgsz") + 1], "1280")
            self.assertIn("--replay-loop", command)
            self.assertEqual(runner._diagnostic_trace_record()["status"], "missing")
        finally:
            runner.ledger.close()

    def test_inprocess_collector_does_not_claim_real_trace(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        runner = ReplayRunner(plan(), runtime=root / "runtime", collector_factory=lambda *_args: None,
                              diagnostic_trace="trace.jsonl")
        try:
            self.assertEqual(runner._diagnostic_trace_record()["status"], "unsupported_inprocess")
        finally:
            runner.ledger.close()

    def test_imgsz_rejects_unsupported_values(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, root, True)
        with self.assertRaisesRegex(ReplayPlanError, "imgsz"):
            ReplayRunner(plan(), runtime=root / "runtime", imgsz=1279)


if __name__ == "__main__":
    unittest.main()
