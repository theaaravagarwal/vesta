"""Crossing events queue an alert row and an advisory VLM description job."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from behavior import Store, create_app
from behavior.analyzer import TemporalAnalyzer
from behavior.boundary import Crossing
from behavior.worker import BehaviorWorker
import app_defaults  # noqa: F401  (dev auth bypass + same-origin test client)

ROOT = Path(__file__).resolve().parents[1]


class DescribingAnalyzer:
    model_name = "fake-vlm"

    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def describe_crossing(self, frames, context):
        self.calls.append((frames, context))
        if self.error:
            raise self.error
        return self.result


class CrossingEnrichmentTests(unittest.TestCase):
    camera = "cam_enrich1234567890"

    def setUp(self):
        import cv2
        import numpy as np
        self.temp = Path(tempfile.mkdtemp())
        self.jpeg = bytes(cv2.imencode(".jpg", np.zeros((32, 32, 3), dtype=np.uint8))[1])
        self.store = Store(self.temp)
        self.client = create_app({
            "BEHAVIOR_STORE": self.store, "BEHAVIOR_START_WORKER": False,
            "BEHAVIOR_BOUNDARY_SECRETS_DIR": self.temp / "secrets",
        }).test_client()
        self.store.boundary_ensure_camera(self.camera)
        preview = self.store.save_boundary_preview(self.camera, b"jpeg")
        line = {"label": "Gate", "start": [0.2, 0.5], "end": [0.8, 0.5], "direction": "either", "enabled": True}
        self.revision = self.store.boundary_create_revision(self.camera, preview, [line])
        self.store.boundary_approve_revision(self.camera, self.revision["id"])
        self.line_id = self.store.boundary_camera(self.camera)["lines"][0]["id"]

    def tearDown(self):
        shutil.rmtree(self.temp, ignore_errors=True)

    def crossing(self, enrich: str) -> str:
        with mock.patch.dict(os.environ, {"BEHAVIOR_ENRICH_CROSSINGS": enrich}):
            return self.store.create_boundary_event(
                camera_id=self.camera, session_id="bsess_" + "e" * 32, epoch=1, sequence=3,
                revision_id=self.revision["id"],
                crossing=Crossing(self.line_id, "9", "a_to_b", 1759999999.8, 1760000000.0, (0.5, 0.6)),
                pre_frames=[self.jpeg, self.jpeg, self.jpeg], post_frames=[self.jpeg], tracker_model="local.pt")

    def api_event(self, event_id):
        events = self.client.get(f"/api/cameras/{self.camera}/events").json["events"]
        return next(e for e in events if e["id"] == event_id)

    def enrich_job(self, event_id):
        return self.store.one("SELECT * FROM jobs WHERE video_id=? AND kind='enrich'", (event_id,))

    def test_crossing_creates_outbox_row_and_enrich_job(self):
        event_id = self.crossing("1")
        outbox = self.store.one("SELECT * FROM outbox WHERE event_id=?", (event_id,))
        self.assertEqual((outbox["status"], outbox["kind"], outbox["camera_id"]),
                         ("pending_integration", "candidate", self.camera))
        self.assertTrue(outbox["action"].startswith("boundary_entry"))
        job = self.enrich_job(event_id)
        self.assertEqual((job["type"], job["status"]), ("enrich", "queued"))
        event = self.api_event(event_id)
        self.assertEqual((event["enrichment_status"], event["ai_description"]), ("queued", None))
        # Enrich jobs never surface as a video's analysis job.
        video_id = self.store.one("SELECT video_id FROM events WHERE id=?", (event_id,))["video_id"]
        self.assertIsNone(self.client.get(f"/api/videos/{video_id}").json["job"])

    def test_crossing_and_queue_roll_back_together(self):
        original = self.store.conn

        def failing_conn():
            conn = original()

            class Conn:
                def __getattr__(self, name):
                    return getattr(conn, name)

                def execute(self, sql, *args):
                    if sql.startswith("INSERT INTO jobs"):
                        raise RuntimeError("queue failed")
                    return conn.execute(sql, *args)
            return Conn()

        with mock.patch.object(self.store, "conn", failing_conn), self.assertRaises(RuntimeError):
            self.crossing("1")
        self.assertIsNone(self.store.one("SELECT 1 FROM outbox"))
        self.assertIsNone(self.store.one("SELECT 1 FROM events"))

    def test_disabled_enrichment_queues_alert_only(self):
        event_id = self.crossing("0")
        self.assertIsNotNone(self.store.one("SELECT 1 FROM outbox WHERE event_id=?", (event_id,)))
        self.assertIsNone(self.enrich_job(event_id))
        self.assertEqual(self.api_event(event_id)["enrichment_status"], "none")

    def test_default_follows_explicit_vlm_url(self):
        from behavior.store_boundary import enrich_crossings_enabled
        clean = {k: "" for k in ("BEHAVIOR_ENRICH_CROSSINGS", "BEHAVIOR_VLM_BASE_URL", "LLAMACPP_BASE_URL")}
        with mock.patch.dict(os.environ, clean):
            self.assertFalse(enrich_crossings_enabled())
        with mock.patch.dict(os.environ, {**clean, "LLAMACPP_BASE_URL": "http://127.0.0.1:1"}):
            self.assertTrue(enrich_crossings_enabled())

    def test_run_enrich_success_stores_advisory_description(self):
        event_id = self.crossing("1")
        result = {"description": "A person in a dark jacket walks left to right.",
                  "visible_details": ["dark jacket", "backpack"], "uncertainty": "Low light."}
        analyzer = DescribingAnalyzer(result=result)
        BehaviorWorker(self.store, analyzer).run_job(self.enrich_job(event_id)["id"])
        frames, context = analyzer.calls[0]
        self.assertEqual(len(frames), 3)  # last 2 pre + first 1 post
        self.assertIn("a_to_b", context)
        self.assertEqual(self.enrich_job(event_id)["status"], "done")
        event = self.api_event(event_id)
        self.assertEqual((event["enrichment_status"], event["ai_description"]), ("done", result))
        self.assertEqual(event["review_status"], "unreviewed")

    def test_run_enrich_failure_is_recorded_and_alert_kept(self):
        event_id = self.crossing("1")
        BehaviorWorker(self.store, DescribingAnalyzer(error=RuntimeError("model request failed: HTTP 500"))).run_job(
            self.enrich_job(event_id)["id"])
        job = self.enrich_job(event_id)
        self.assertEqual((job["status"], job["error"]), ("error", "model request failed: HTTP 500"))
        event = self.api_event(event_id)
        self.assertEqual((event["enrichment_status"], event["ai_description"]), ("failed", None))
        self.assertEqual(event["enrichment_error"], "model request failed: HTTP 500")
        self.assertEqual(self.store.one("SELECT status FROM outbox WHERE event_id=?", (event_id,))["status"],
                         "pending_integration")
        # The boundary video is untouched by an enrichment failure.
        self.assertEqual(self.store.one("SELECT v.status FROM videos v JOIN events e ON e.video_id=v.id WHERE e.id=?",
                                        (event_id,))["status"], "done")

    def test_run_enrich_without_frames_fails_without_model_call(self):
        event_id = self.crossing("1")
        shutil.rmtree(self.store.boundary_evidence / event_id)
        analyzer = DescribingAnalyzer(result={})
        BehaviorWorker(self.store, analyzer).run_job(self.enrich_job(event_id)["id"])
        self.assertEqual(analyzer.calls, [])
        self.assertEqual(self.api_event(event_id)["enrichment_error"], "no evidence frames")


class DescribeCrossingTests(unittest.TestCase):
    def respond(self, content, finish="stop"):
        body = json.dumps({"choices": [{"finish_reason": finish, "message": {"content": content}}]}).encode()
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = body
        return mock.patch("urllib.request.urlopen", return_value=response)

    def test_valid_output_is_returned_and_request_is_bounded(self):
        good = {"description": "A person walks through.", "visible_details": ["red hat"], "uncertainty": "Blurry."}
        with self.respond(json.dumps(good)) as urlopen:
            self.assertEqual(TemporalAnalyzer().describe_crossing([b"jpg"], "ctx"), good)
        payload = json.loads(urlopen.call_args.args[0].data)
        schema = payload["response_format"]["json_schema"]["schema"]
        self.assertEqual(set(schema["properties"]), {"description", "visible_details", "uncertainty"})
        self.assertEqual(schema["properties"]["description"]["maxLength"], 300)
        self.assertEqual(schema["properties"]["visible_details"]["maxItems"], 5)

    def test_invalid_output_raises(self):
        for content, finish in (("not json", "stop"), (json.dumps({"description": "x" * 301, "visible_details": [],
                                                                   "uncertainty": ""}), "stop"),
                                (json.dumps({"description": "ok", "visible_details": [], "uncertainty": ""}), "length")):
            with self.respond(content, finish), self.assertRaises(RuntimeError):
                TemporalAnalyzer().describe_crossing([b"jpg"], "ctx")

    def test_ask_requests_only_observable_details(self):
        ask = TemporalAnalyzer.CROSSING_ASK.lower()
        for forbidden in ("identity", "who ", "intent", "why", "threat", "risk", "authoriz", "allowed",
                          "suspicious", "score", "probability"):
            self.assertNotIn(forbidden, ask)
        self.assertIn("directly visible", ask)
        limits = TemporalAnalyzer.CROSSING_LIMITS.lower()
        for prohibition in ("who the person is", "why", "allowed", "risky"):
            self.assertIn(prohibition, limits)


class AiDescriptionUiTests(unittest.TestCase):
    def test_description_is_rendered_as_text(self):
        source = (ROOT / "static" / "review.js").read_text()
        block = source[source.index("// --- crossing enrichment ---"):source.index("Promise.all([loadSystem()")]
        self.assertIn("AI description (advisory, not reviewed)", block)
        self.assertIn("Description pending…", block)
        self.assertIn("Description unavailable (", block)
        self.assertNotRegex(block, re.compile(r"innerHTML|insertAdjacentHTML|outerHTML"))
        self.assertIn("textContent", block)


if __name__ == "__main__":
    unittest.main()
