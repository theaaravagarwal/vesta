"""Focused guards for the boundary dashboard's browser/API contract."""

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REVIEW_JS = (ROOT / "static" / "review.js").read_text()
REVIEW_HTML = (ROOT / "templates" / "review.html").read_text()


class ReviewDashboardUiTests(unittest.TestCase):
    def test_camera_contract_uses_nested_preview_and_explicit_proposal_status(self):
        self.assertIn("camera&&camera.preview", REVIEW_JS)
        self.assertIn("revision.status==='proposed'", REVIEW_JS)
        self.assertNotIn("detail&&detail.preview", REVIEW_JS)

    def test_monitor_acknowledgement_requires_visible_provenance_candidate(self):
        self.assertIn("provenance.camera_id", REVIEW_JS)
        self.assertIn("monitorVisible()", REVIEW_JS)
        self.assertIn("IntersectionObserver", REVIEW_JS)
        self.assertIn("row.intersectionRatio>=.25", REVIEW_JS)
        self.assertIn("document.visibilityState==='visible'", REVIEW_JS)
        self.assertIn("navigator.onLine!==false", REVIEW_JS)
        self.assertIn("evidence.addEventListener('canplay'", REVIEW_JS)
        self.assertIn("evidence.preload='auto'", REVIEW_JS)
        self.assertIn("viewportVisible(card)", REVIEW_JS)
        self.assertIn("currentCard()===card", REVIEW_JS)
        self.assertIn("evidence.load();", REVIEW_JS)
        self.assertNotIn("acknowledgeRenderedEvent", REVIEW_JS)

    def test_public_qualification_report_distinguishes_it_from_manual_pilot_checks(self):
        self.assertIn('id="qualification-status"', REVIEW_HTML)
        self.assertIn('id="qualification-views"', REVIEW_HTML)
        self.assertIn("Public qualification", REVIEW_HTML)
        self.assertIn("Manual pilot reference", REVIEW_HTML)
        self.assertIn("Advanced manual checks", REVIEW_HTML)
        self.assertIn("/api/qualification", REVIEW_JS)
        self.assertIn("Passed public benchmark", REVIEW_JS)
        self.assertIn("Review public-footage benchmark results before starting a supervised camera test.", REVIEW_HTML)
        self.assertIn("This version has not been matched to a completed benchmark.", REVIEW_HTML)
        self.assertIn("Accuracy and delivery have not been established.", REVIEW_HTML)
        self.assertLess(REVIEW_HTML.index("Advanced manual checks"), REVIEW_HTML.index("Upload a test clip"))

    def test_test_controls_keep_scoring_and_export_after_freeze(self):
        self.assertIn('id="test-session-actions"', REVIEW_HTML)
        self.assertIn('id="test-score"', REVIEW_HTML)
        self.assertIn('id="test-export"', REVIEW_HTML)
        self.assertIn("result.passed===true?'passed':result.passed===false?'not passed':'unknown'", REVIEW_JS)

    def test_remote_frame_errors_hide_images_and_valid_loads_restore_them(self):
        self.assertNotIn('id="monitor-frame"', REVIEW_HTML)
        self.assertNotIn('id="setup-reference-frame"', REVIEW_HTML)
        self.assertIn("monitorFrame.addEventListener('error'", REVIEW_JS)
        self.assertIn("setupReferenceFrame.addEventListener('error'", REVIEW_JS)
        self.assertIn("Latest preview frame could not be loaded.", REVIEW_JS)
        self.assertIn("Reference frame could not be loaded.", REVIEW_JS)
        self.assertIn("setupReferenceFrame.addEventListener('load'", REVIEW_JS)
        self.assertIn("renderLineDrawing();", REVIEW_JS)

    def test_replay_uses_only_registered_asset_ids_and_marks_eof_completed(self):
        self.assertIn("/api/replay-assets", REVIEW_JS)
        self.assertIn("replay_asset_id", REVIEW_JS)
        self.assertIn("REPLAY — registered clip", REVIEW_HTML)
        self.assertIn("this browser never sends a file path or URL", REVIEW_HTML)
        self.assertIn("Replay completed", REVIEW_JS)
        self.assertIn("replay reached end of file", REVIEW_JS)
        self.assertNotIn('id="replay-url"', REVIEW_HTML)
        self.assertNotIn('id="replay-path"', REVIEW_HTML)

    def test_replay_monitor_renders_reported_metrics_without_latency_claims(self):
        self.assertIn("frames_read", REVIEW_JS)
        self.assertIn("frames_dropped", REVIEW_JS)
        self.assertIn("evidence_dropped", REVIEW_JS)
        self.assertIn("partial_evidence", REVIEW_JS)
        self.assertIn('id="replay-metrics"', REVIEW_HTML)
        self.assertNotIn("Replay latency", REVIEW_HTML)

    def test_visible_monitor_polls_for_new_events_without_overlapping_requests(self):
        self.assertIn("MONITOR_POLL_MS = 1000", REVIEW_JS)
        self.assertIn("scheduleMonitorPolling", REVIEW_JS)
        self.assertIn("dashboard.polling", REVIEW_JS)
        self.assertIn("visibilitychange", REVIEW_JS)
        self.assertIn("stopMonitorPolling", REVIEW_JS)
        self.assertIn("await loadMonitorEvents()", REVIEW_JS)
        self.assertIn("eventsFingerprint", REVIEW_JS)
        self.assertIn("cameraId!==dashboard.selectedId", REVIEW_JS)
        self.assertIn("delete target.dataset.eventsFingerprint", REVIEW_JS)
        self.assertIn("CSS.escape(event.id)", REVIEW_JS)

    def test_replay_evidence_uses_immutable_origin_not_current_camera_source(self):
        self.assertIn("video.replay_source&&video.replay_source.source_kind==='replay'", REVIEW_JS)
        self.assertIn("REPLAY — recorded clip", REVIEW_JS)
        self.assertIn("Played back", REVIEW_JS)
        self.assertIn("provenance.source_kind==='replay'", REVIEW_JS)

    def test_null_replay_metrics_remain_unknown(self):
        self.assertIn("value!==null&&value!==undefined", REVIEW_JS)
        self.assertIn("media_timestamp_s)?formatSeconds", REVIEW_JS)


if __name__ == "__main__":
    unittest.main()
