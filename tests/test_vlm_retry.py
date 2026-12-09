import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from behavior import analyzer as az
from behavior.analyzer import TemporalAnalyzer, inference_health

VALID = {"events": [{"start_s": 1, "end_s": 2, "action": "climbing", "description": "person climbs visible fence",
                     "evidence": ["frames at 1.0 and 2.0 show ascent"], "uncertainty": "partial view"}]}


class Resp:
    def __init__(self, content, status="stop"):
        self.body = json.dumps({"model": "m", "choices": [{"finish_reason": status, "message": {"content": content}}]}).encode()
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self.body


def http(code, body=b""):
    return HTTPError("http://x", code, "err", {}, BytesIO(body))


class RetryTests(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, {"BEHAVIOR_VLM_RETRY_BACKOFF_S": "0"})
        p.start(); self.addCleanup(p.stop)

    def run_infer(self, effects):
        with patch("urllib.request.urlopen", side_effect=effects) as m:
            a = TemporalAnalyzer()
            try:
                return a, m, a.infer([], 0, 8, {})
            except RuntimeError as exc:
                return a, m, exc

    def test_retryable_failures_retry_once_then_succeed(self):
        for first in (Resp(""), Resp(None), Resp("not json"), Resp(json.dumps({"events": "x"})),
                      Resp("Unexpected empty grammar stack"), http(500), http(400 + 100, b"empty grammar stack"), TimeoutError("t")):
            a, m, out = self.run_infer([first, Resp(json.dumps(VALID))])
            self.assertEqual(m.call_count, 2, first)
            self.assertEqual(out[0]["action"], "climbing")
            self.assertEqual([x["outcome"] for x in a.last_attempts][1], "ok")

    def test_usage_and_finish_reason_are_recorded_on_attempts(self):
        r = Resp(json.dumps(VALID))
        r.body = json.dumps({"model": "m", "usage": {"prompt_tokens": 7, "completion_tokens": 3, "x": 1},
                             "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(VALID)}}]}).encode()
        a, _, _ = self.run_infer([r])
        rec = a.last_attempts[0]
        self.assertEqual((rec["prompt_tokens"], rec["completion_tokens"], rec["finish_reason"]), (7, 3, "stop"))
        self.assertNotIn("x", rec)

    def test_reasoning_effort_is_sent_only_when_configured(self):
        bodies = []
        def capture(req, timeout=None):
            bodies.append(json.loads(req.data))
            return Resp(json.dumps(VALID))
        for value in ("", "none"):
            with patch.object(az, "REASONING_EFFORT", value), patch("urllib.request.urlopen", side_effect=capture):
                TemporalAnalyzer().infer([], 0, 8, {})
        self.assertNotIn("reasoning_effort", bodies[0])
        self.assertEqual(bodies[1]["reasoning_effort"], "none")

    def test_4xx_is_not_retried(self):
        a, m, out = self.run_infer([http(400), Resp(json.dumps(VALID))])
        self.assertEqual(m.call_count, 1)
        self.assertIsInstance(out, RuntimeError)
        a, m, out = self.run_infer([http(400, b"empty grammar stack"), Resp(json.dumps(VALID))])
        self.assertEqual(m.call_count, 1)

    def test_unparsable_200_body_is_malformed_not_connection(self):
        class Raw(Resp):
            def __init__(self): self.body = b"<html>not json"
        a, m, out = self.run_infer([Raw(), Raw()])
        self.assertEqual(m.call_count, 2)
        self.assertEqual(a.last_attempts[0]["outcome"], "malformed_response")

    def test_two_failures_give_explicit_failure_with_attempts(self):
        a, m, out = self.run_infer([Resp(""), Resp("")])
        self.assertEqual(m.call_count, 2)
        self.assertRegex(str(out), r"empty content.*\[attempts: 1:json_schema:empty_content, 2:json_schema:empty_content\]")

    def test_fallback_flag(self):
        for flag, second in (("0", "json_schema"), ("1", "json_object")):
            seen = []
            def fake(req, timeout):
                seen.append(json.loads(req.data))
                return Resp("") if len(seen) == 1 else Resp(json.dumps(VALID))
            with patch.dict(os.environ, {"BEHAVIOR_VLM_JSON_FALLBACK": flag}), patch("urllib.request.urlopen", fake):
                self.assertEqual(TemporalAnalyzer().infer([], 0, 8, {})[0]["action"], "climbing")
            self.assertEqual(seen[0]["response_format"]["type"], "json_schema")
            self.assertEqual(seen[1]["response_format"]["type"], second)
            if flag == "1":
                self.assertIn("JSON schema", seen[1]["messages"][0]["content"][0]["text"])

    def test_fallback_output_is_still_validated(self):
        with patch.dict(os.environ, {"BEHAVIOR_VLM_JSON_FALLBACK": "1"}):
            a, m, out = self.run_infer([Resp(""), Resp(json.dumps({"events": [{"action": "x"}]}))])
        self.assertIsInstance(out, RuntimeError)
        self.assertIn("2:json_object:schema_invalid", str(out))

    def test_health_counters(self):
        self.run_infer([http(500), Resp(json.dumps(VALID))])
        h = inference_health()
        self.assertEqual(h["consecutive_failures"], 0)
        self.assertIsNotNone(h["last_ok_at"])
        self.assertEqual(h["last_error_kind"], "http_5xx")
        self.assertTrue(h["reachable"])
        before = h["retries_total"]
        self.run_infer([http(500), http(500)])
        h = inference_health()
        self.assertEqual((h["consecutive_failures"], h["reachable"], h["retries_total"]), (2, False, before + 1))
        self.assertNotIn("@", h["base_url_host"])


if __name__ == "__main__":
    unittest.main()


class SamplingFlagTests(unittest.TestCase):
    def prompt_for(self, tracks):
        sent = []
        def capture(req, timeout=None):
            sent.append(req.data.decode())
            return Resp(json.dumps({"events": []}))
        with patch("urllib.request.urlopen", side_effect=capture):
            TemporalAnalyzer().infer([], 0, 8, {}, tracks)
        return sent[0]

    def test_even_sampling_reaches_late_window_tracks_and_drops_pixel_boxes(self):
        tracks = [{"time_s": i, "track_id": "1", "box": [1, 2, 3, 4], "normalized_box": [0.1, 0.1, 0.2, 0.2]} for i in range(400)]
        default = self.prompt_for(tracks)
        self.assertNotIn('time_s\\":399', default)
        self.assertIn('\\"box\\"', default)
        with patch.object(az, "TRACK_SAMPLING", "even"):
            even = self.prompt_for(tracks)
        self.assertIn('time_s\\":395', even)
        self.assertNotIn('\\"box\\"', even)
        self.assertIn("normalized_box", even)

    def test_baseline_r3_adds_action_definitions_only_when_selected(self):
        from behavior.worker import config_version
        default = self.prompt_for([])
        self.assertNotIn("NOT climbing", default)
        self.assertNotIn("stairs", default)
        self.assertNotIn("bounded-r3", config_version())
        with patch.object(az, "EVENT_POLICY", "baseline-r3"), patch("behavior.worker.EVENT_POLICY", "baseline-r3"):
            r3 = self.prompt_for([])
            self.assertIn("bounded-r3", config_version())
        self.assertIn("stairs", r3)
        for name in ("climbing", "boundary_entry", "access_interaction", "object_tampering", "other_observable_event"):
            self.assertIn(name, r3)
        self.assertLess(r3.index("Action definitions"), r3.index("Return JSON"))

    def test_frame_width_sets_the_scale_filter(self):
        filters = []
        def run(cmd, **kw):
            filters.append(cmd[cmd.index("-vf") + 1])
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as d, patch("subprocess.run", side_effect=run):
            TemporalAnalyzer().frames(Path("v.mp4"), Path(d), 0, 8)
            with patch.object(az, "FRAME_WIDTH", 640):
                TemporalAnalyzer().frames(Path("v.mp4"), Path(d), 0, 8)
        self.assertIn("min(768,iw)", filters[0])
        self.assertTrue(filters[1].endswith("scale=640:-2"))

    def test_flags_are_recorded_in_config_version(self):
        import behavior.worker as w
        with patch.object(az, "SAMPLE_FPS", 2.0):
            base = w.config_version()
        with patch.object(az, "SAMPLE_FPS", 2.0), patch.object(az, "TRACK_SAMPLING", "even"):
            self.assertEqual(w.config_version(), base.replace("-stairsdemote-evidence2", "-trackeven-stairsdemote-evidence2"))
        with patch.object(az, "SAMPLE_FPS", 2.0), patch.object(az, "FRAME_WIDTH", 640):
            self.assertEqual(w.config_version(), base.replace("-stairsdemote-evidence2", "-w640-stairsdemote-evidence2"))
        with patch.object(az, "SAMPLE_FPS", 1.0):
            self.assertEqual(w.config_version(), base.replace("-stairsdemote-evidence2", "-fps1-stairsdemote-evidence2"))
