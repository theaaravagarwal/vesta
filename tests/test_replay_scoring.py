import subprocess
import tempfile
import unittest
import copy
import hashlib
import json
from pathlib import Path

from evaluation.replay_scoring import (
    degradation_command,
    make_degraded_asset,
    qualification_plan_sha256,
    score_replay,
    verify_degraded_asset,
)
from evaluation.replay_benchmark import labels_sha256
from evaluation.replay_scoring import match_crossings


def plan_and_predictions(*, valid=True, latency=True):
    events = [{"action": "crossing", "line_id": "line_aaaaaaaa", "camera_id": "cam_a", "start_s": index * 2, "end_s": index * 2 + 1, "direction": "b_to_a"} for index in range(20)]
    clip = {"id": "clip_a", "asset_id":"replay_fixture01", "path":"fixture.mp4", "sha256":"0" * 64, "duration_s": 3710, "split": "held_out", "label_status": "reviewed", "source_id": "source_a", "view_id": "view_a", "camera_id": "cam_a", "session_id": "session_a", "line_id": "line_aaaaaaaa", "events": events, "ordinary_intervals": [{"start_s": 100, "end_s": 3710}], "uncertainty": [{"start_s": 120, "end_s": 130}]}
    predictions = []
    for index, event in enumerate(events):
        prediction = dict(event, id=f"p{index}", source_id="source_a", view_id="view_a", session_id="session_a", source_observed_at_s=index, dashboard_render_ack_received_at_s=index + 1)
        predictions.append(prediction)
    prediction = {"attempted": True, "status": "done", "processing_complete": valid, "evidence_complete": valid, "events": predictions, "gaps": []}
    if not latency:
        prediction["events"][0].pop("dashboard_render_ack_received_at_s")
    plan = {"schema_version": 2, "labels_frozen": True, "assets":[{"id":"replay_fixture01", "path":"fixture.mp4", "sha256":"0" * 64, "bytes":0, "source_url":"https://example.test", "license":"test"}], "clips": [clip]}
    plan["labels_sha256"] = labels_sha256(plan)
    return plan, {"clip_a": prediction}


def qualification_plan_and_predictions(*, latency=True):
    reservation = {"phase": "held_out", "manifest_sha256": "c" * 64, "reserved_s": 3600}
    assets, clips, predictions = [], [], {
        "execution": {
            "real_detector": True,
            "injected_tracker": False,
            "phase": "held_out",
            "actual": {"model_sha256": "a" * 64, "config_sha256": "b" * 64},
            "frozen": {"model_sha256": "a" * 64, "config_sha256": "b" * 64},
            "ledger_reservation_sha256": hashlib.sha256(
                (json.dumps(reservation, sort_keys=True, separators=(",", ":")) + "\n").encode()).hexdigest(),
        },
        "run": {"reservation": reservation},
    }
    for view_index, event_count in enumerate((34, 33, 33)):
        view = f"view_{view_index}"
        asset_id = f"replay_qualificationasset{view_index:02d}"
        assets.append({"id": asset_id, "path": f"{view}.mp4", "sha256": f"{view_index:x}" * 64,
                       "bytes": 0, "source_url": f"https://example.test/{view}", "license": "test"})
        events = []
        predicted = []
        epoch = 100_000 + view_index * 10_000
        for event_index in range(event_count):
            event = {"id": f"truth_{view}_{event_index}", "crossing_episode_id": f"episode_{view}_{event_index}",
                     "action": "crossing", "line_id": f"line_{view}_boundary", "camera_id": f"cam_{view}",
                     "source_id": f"source_{view}", "view_id": view, "session_id": f"session_{view}",
                     "direction": "b_to_a", "start_s": event_index * 2, "end_s": event_index * 2 + 1,
                     "source_pts_s": event_index * 2}
            events.append(event)
            alert = dict(event, id=f"alert_{view}_{event_index}",
                         dashboard_render_ack_received_at_s=epoch + event["source_pts_s"] + 1)
            predicted.append(alert)
        if not latency:
            predicted[0].pop("dashboard_render_ack_received_at_s")
        clip_id = f"clip_{view}"
        clips.append({"id": clip_id, "asset_id": asset_id, "path": f"{view}.mp4", "sha256": f"{view_index:x}" * 64,
                      "duration_s": 3710, "split": "held_out", "label_status": "reviewed",
                      "source_start_s": 0, "source_end_s": 3710,
                      "source_id": f"source_{view}", "view_id": view, "camera_id": f"cam_{view}",
                      "session_id": f"session_{view}", "line_id": f"line_{view}_boundary", "events": events,
                      "recording_session_group": f"recording_{view}", "camera_session_group": f"camera_{view}",
                      "overlap_group": f"overlap_{view}",
                      "ordinary_intervals": [{"start_s": 100, "end_s": 3710}], "gaps": [], "uncertainty": [],
                      "qualification_view": {"real_video": True, "daylight": True, "setting": "outdoor", "fixed": True}})
        predictions[clip_id] = {"attempted": True, "status": "done", "processing_complete": True,
                                "evidence_complete": True, "gaps": [], "events": predicted,
                                "qualification_view": {"run_epoch_s": epoch}}
    plan = {"schema_version": 2, "labels_frozen": True, "qualification_contract": "v1", "assets": assets, "clips": clips}
    plan["labels_sha256"] = labels_sha256(plan)
    plan["qualification_frozen_sha256"] = qualification_plan_sha256(plan)
    return plan, predictions


class ReplayScoringTests(unittest.TestCase):
    def test_qualification_requires_three_real_views_100_episodes_and_per_view_hours(self):
        plan, predictions = qualification_plan_and_predictions()
        result = score_replay(plan, predictions)
        self.assertTrue(result["passed"])
        qualification = result["qualification"]
        self.assertEqual(qualification["distinct_crossing_episode_ids"], 100)
        self.assertEqual(qualification["matched_crossings"], 100)
        self.assertEqual(set(qualification["views"]), {"view_0", "view_1", "view_2"})
        self.assertTrue(all(view["ordinary_valid_exposure_s"] >= 3600 for view in qualification["views"].values()))

    def test_legacy_manifest_remains_readable_but_is_not_qualified(self):
        plan, predictions = plan_and_predictions()
        result = score_replay(plan, predictions)
        self.assertFalse(result["passed"])
        self.assertEqual(result["qualification"]["unqualified_reasons"], ["qualification_contract_missing"])

    def test_missing_evidence_or_unknown_latency_cannot_pass(self):
        plan, predictions = plan_and_predictions(valid=False)
        result = score_replay(plan, predictions)
        self.assertFalse(result["passed"])
        self.assertFalse(result["operational_completed"])
        plan, predictions = qualification_plan_and_predictions(latency=False)
        self.assertFalse(score_replay(plan, predictions)["passed"])

    def test_point_events_require_matching_provenance_and_direction(self):
        truth = [{"source_id":"s", "view_id":"v", "camera_id":"c", "session_id":"x", "line_id":"l", "direction":"b_to_a", "start_s":1, "end_s":1}]
        prediction = [dict(truth[0], start_s=.5, end_s=1.5)]
        self.assertEqual(match_crossings(truth, prediction), [(0, 0)])
        prediction[0]["direction"] = "either"
        self.assertEqual(match_crossings(truth, prediction), [])

    def test_point_tolerance_widens_point_in_interval_match(self):
        truth = [{"source_id":"s", "view_id":"v", "camera_id":"c", "session_id":"x", "line_id":"l", "direction":"b_to_a", "start_s":2, "end_s":4}]
        point = [dict(truth[0], start_s=4.5, end_s=4.5)]
        self.assertEqual(match_crossings(truth, point), [])
        self.assertEqual(match_crossings(truth, point, point_tolerance_s=0.5), [(0, 0)])
        self.assertEqual(match_crossings(truth, point, point_tolerance_s=0.4), [])

    def test_per_view_recall_and_ordinary_false_alert_rate_are_independent_gates(self):
        plan, predictions = qualification_plan_and_predictions()
        predictions["clip_view_2"]["events"] = predictions["clip_view_2"]["events"][:-4]
        result = score_replay(plan, predictions)
        self.assertFalse(result["passed"])
        self.assertFalse(result["qualification"]["gates"]["recall_at_least_90_percent_each_view"])
        plan, predictions = qualification_plan_and_predictions()
        clip = predictions["clip_view_0"]
        for index in range(4):
            clip["events"].append({"id": f"ordinary-fp-{index}", "source_id": "source_view_0", "view_id": "view_0",
                                   "camera_id": "cam_view_0", "session_id": "session_view_0", "line_id": "line_view_0_boundary",
                                   "direction": "b_to_a", "start_s": 200 + index, "end_s": 201 + index})
        result = score_replay(plan, predictions)
        view = result["qualification"]["views"]["view_0"]
        self.assertEqual(view["ordinary_unmatched_false_alerts"], 4)
        self.assertFalse(result["qualification"]["gates"]["ordinary_unmatched_false_alerts_per_valid_hour_at_most_3_each_view"])

    def test_tampered_qualification_freeze_late_receipt_and_fake_tracker_fail_closed(self):
        plan, predictions = qualification_plan_and_predictions()
        plan["qualification_frozen_sha256"] = "0" * 64
        self.assertFalse(score_replay(plan, predictions)["passed"])
        plan, predictions = qualification_plan_and_predictions()
        predictions["clip_view_0"]["events"][0]["dashboard_render_ack_received_at_s"] = 100_011
        self.assertFalse(score_replay(plan, predictions)["passed"])
        plan, predictions = qualification_plan_and_predictions()
        predictions["execution"]["injected_tracker"] = True
        self.assertFalse(score_replay(plan, predictions)["passed"])
        plan, predictions = qualification_plan_and_predictions()
        predictions["execution"]["actual"]["model_sha256"] = "c" * 64
        self.assertFalse(score_replay(plan, predictions)["passed"])
        plan, predictions = qualification_plan_and_predictions()
        predictions["execution"]["phase"] = "development"
        self.assertFalse(score_replay(plan, predictions)["passed"])
        plan, predictions = qualification_plan_and_predictions()
        predictions["clip_view_0"]["qualification_view"].pop("run_epoch_s")
        result = score_replay(plan, predictions)
        self.assertIn("missing_run_epoch", result["qualification"]["invalid"]["clip_view_0"])

    def test_duplicate_prediction_is_a_false_positive_but_matched_alert_is_excluded(self):
        plan, predictions = qualification_plan_and_predictions()
        duplicate = dict(predictions["clip_view_0"]["events"][0], id="duplicate-alert")
        predictions["clip_view_0"]["events"].append(duplicate)
        result = score_replay(plan, predictions)
        view = result["qualification"]["views"]["view_0"]
        self.assertEqual(view["unmatched_false_positives"], 1)
        self.assertEqual(view["ordinary_unmatched_false_alerts"], 0)

    def test_source_time_bounds_and_episode_bindings_fail_closed_without_replay_hour_inflation(self):
        plan, predictions = qualification_plan_and_predictions()
        repeat = copy.deepcopy(plan["clips"][0])
        repeat["id"] = "clip_view_0_repeat"
        repeat["events"] = []
        plan["clips"].append(repeat)
        predictions[repeat["id"]] = {"attempted": True, "status": "done", "processing_complete": True,
                                      "evidence_complete": True, "gaps": [], "events": []}
        plan["labels_sha256"] = labels_sha256(plan)
        plan["qualification_frozen_sha256"] = qualification_plan_sha256(plan)
        result = score_replay(plan, predictions)
        self.assertEqual(result["qualification"]["views"]["view_0"]["ordinary_valid_exposure_s"], 3610)
        plan, predictions = qualification_plan_and_predictions()
        plan["clips"][0]["events"][0]["source_pts_s"] = 99
        plan["labels_sha256"] = labels_sha256(plan)
        plan["qualification_frozen_sha256"] = qualification_plan_sha256(plan)
        self.assertIn("source_pts_outside_frozen_crossing", score_replay(plan, predictions)["qualification"]["invalid"]["clip_view_0"])
        plan, predictions = qualification_plan_and_predictions()
        plan["clips"][0]["events"][1]["crossing_episode_id"] = plan["clips"][0]["events"][0]["crossing_episode_id"]
        plan["labels_sha256"] = labels_sha256(plan)
        plan["qualification_frozen_sha256"] = qualification_plan_sha256(plan)
        self.assertIn("duplicate_crossing_episode_in_view", score_replay(plan, predictions)["qualification"]["invalid"]["clip_view_0"])
        plan, predictions = qualification_plan_and_predictions()
        plan["clips"][1]["events"][0]["crossing_episode_id"] = plan["clips"][0]["events"][0]["crossing_episode_id"]
        plan["labels_sha256"] = labels_sha256(plan)
        plan["qualification_frozen_sha256"] = qualification_plan_sha256(plan)
        self.assertIn("cross_view_episode_binding_mismatch", score_replay(plan, predictions)["qualification"]["invalid"]["clip_view_1"])

    def test_frozen_uncertainty_is_excluded_but_gap_and_failed_clip_are_not_diluted(self):
        plan, predictions = qualification_plan_and_predictions()
        plan["clips"][0]["uncertainty"] = [{"start_s": 3650, "end_s": 3660}]
        plan["labels_sha256"] = labels_sha256(plan)
        plan["qualification_frozen_sha256"] = qualification_plan_sha256(plan)
        result = score_replay(plan, predictions)
        self.assertTrue(result["passed"])
        self.assertEqual(result["qualification"]["views"]["view_0"]["ordinary_valid_exposure_s"], 3600)
        plan, predictions = qualification_plan_and_predictions()
        predictions["clip_view_1"]["processing_complete"] = False
        result = score_replay(plan, predictions)
        self.assertEqual(result["qualification"]["views"]["view_1"]["matched_crossings"], 0)
        self.assertEqual(result["qualification"]["global_recall"], 0.67)

    def test_degradation_drops_frames_and_preserves_timestamp_gap(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); source = root / "source.mp4"; dropped = root / "dropped.mp4"; interrupted = root / "interrupted.mp4"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=32x24:rate=10:duration=10", "-c:v", "libx264", str(source)], check=True)
            make_degraded_asset(source, dropped, "drop20", seed=20)
            evidence = verify_degraded_asset(source, dropped, "drop20", seed=20)
            self.assertLess(evidence["output_decoded_frames"], evidence["source_decoded_frames"])
            self.assertGreater(evidence["output_decoded_frames"], evidence["source_decoded_frames"] * .7)
            make_degraded_asset(source, interrupted, "interrupt_midpoint_5s", duration_s=10)
            gap = verify_degraded_asset(source, interrupted, "interrupt_midpoint_5s", duration_s=10)
            self.assertTrue(any(right - left > .9 for left, right in zip(gap["output_timestamps"], gap["output_timestamps"][1:])))
            self.assertIn("20", " ".join(degradation_command(source, dropped, "drop20", seed=20)))


if __name__ == "__main__":
    unittest.main()
