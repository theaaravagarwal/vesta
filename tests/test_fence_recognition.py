import base64
import json
import tempfile
import unittest
import urllib.error
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from behavior.fence_recognition import _validate_candidates, infer_fence_candidates, selected_frame_pairs
from evaluation.fence_behavior_benchmark import run_benchmark

GEOM = {"approved": True, "revision_id": "rev-1", "fences": [{"id": "f1", "label": "Fence", "quad": [[.2, .2], [.8, .2], [.8, .5], [.2, .5]], "protected_side": [.5, .8], "direction": "either"}]}


def candidate(**overrides):
    value = {"action": "fence_climb_attempt", "fence_id": "f1", "direction": "entering", "description": "A person visibly climbs on the fence.", "source_observations": [{"timestamp_s": 0, "evidence_facts": {"climb_motion": True, "occluded": False, "broken_track": False, "visible_before_after_traversal": False}}, {"timestamp_s": .5, "evidence_facts": {"climb_motion": True, "occluded": False, "broken_track": False, "visible_before_after_traversal": False}}]}
    value.update(overrides)
    return value


class Response:
    def __init__(self, body): self.body = body
    def read(self, size=-1): return self.body if size < 0 else self.body[:size]
    def __enter__(self): return self
    def __exit__(self, *args): return False


class Analyzer:
    base_url = "http://vlm.example"; model_name = "test-model"; model_digest = "digest"
    def metadata(self, path): return 8
    def frames(self, path, out, start, end):
        out.mkdir(exist_ok=True)
        first, second = out / "000001.jpg", out / "000002.jpg"
        Image.new("RGB", (100, 100), "white").save(first); Image.new("RGB", (100, 100), "black").save(second)
        return [first, second]


class Tests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp()); self.video = self.directory / "x.mp4"; self.video.write_bytes(b"x")
        self.frames = Analyzer().frames(self.video, self.directory / "frames", 0, 1)

    def test_specialized_request_has_schema_and_paired_full_and_crop_images(self):
        captured = {}; body = json.dumps({"choices": [{"message": {"content": json.dumps({"candidates": []})}}]}).encode()
        def urlopen(request, timeout):
            captured["payload"] = json.loads(request.data); captured["timeout"] = timeout; return Response(body)
        with patch("behavior.fence_recognition.urllib.request.urlopen", urlopen):
            self.assertEqual(infer_fence_candidates(Analyzer(), self.frames * 8, 0, 8, GEOM), [])
        payload = captured["payload"]
        self.assertEqual(captured["timeout"], 180); self.assertEqual(payload["max_tokens"], 2048)
        schema = payload["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["candidates"]["items"]["properties"]["action"]["enum"], ["fence_climb_attempt", "fence_crossing"])
        self.assertEqual(schema["properties"]["candidates"]["items"]["properties"]["direction"]["enum"], ["entering", "exiting"])
        self.assertIn("protected_side", payload["messages"][0]["content"][0]["text"])
        parts = payload["messages"][0]["content"]
        self.assertEqual(len(parts), 17); self.assertIn("SAME frame", parts[3]["text"])
        self.assertEqual(sum(part["type"] == "image_url" for part in parts), 8)
        self.assertIn("[0.0, 2.5, 5.0, 7.5]", parts[0]["text"])
        full = Image.open(BytesIO(base64.b64decode(parts[2]["image_url"]["url"].split(",", 1)[1])))
        crop = Image.open(BytesIO(base64.b64decode(parts[4]["image_url"]["url"].split(",", 1)[1])))
        self.assertEqual(full.size, (100, 100)); self.assertLess(crop.width, full.width); self.assertLess(crop.height, full.height)

    def test_downselection_keeps_even_first_and_last_sampling_times(self):
        selected, timestamps = selected_frame_pairs(self.frames * 8, 0)
        self.assertEqual(len(selected), 4)
        self.assertEqual(timestamps, [0.0, 2.5, 5.0, 7.5])

    def test_malformed_json_and_out_of_bounds_times_fail(self):
        body = b'{"choices":[{"message":{"content":"not-json"}}]}'
        with patch("behavior.fence_recognition.urllib.request.urlopen", return_value=Response(body)):
            with self.assertRaisesRegex(ValueError, "malformed"):
                infer_fence_candidates(Analyzer(), self.frames, 0, 1, GEOM)
        # -0.1 is within one sample interval of the first sample, but not in
        # the requested window and must never be accepted as source evidence.
        observations = [{"timestamp_s": -.1, "evidence_facts": {"climb_motion": True, "occluded": False, "broken_track": False, "visible_before_after_traversal": False}}, {"timestamp_s": .5, "evidence_facts": {"climb_motion": True, "occluded": False, "broken_track": False, "visible_before_after_traversal": False}}]
        with self.assertRaisesRegex(ValueError, "supplied sample PTS"):
            _validate_candidates({"candidates": [candidate(source_observations=observations)]}, [0, .5], 0, 1)

    def test_http_error_body_is_bounded_and_preserved_for_diagnostics(self):
        error = urllib.error.HTTPError("http://vlm.example/v1/chat/completions", 400, "bad request", {}, BytesIO(b'{"error":"unsupported response_format"}'))
        with patch("behavior.fence_recognition.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, "HTTP 400: .*unsupported response_format"):
                infer_fence_candidates(Analyzer(), self.frames, 0, 1, GEOM)

    def test_ordinary_unsupported_and_failures_are_recorded(self):
        ordinary = candidate(action="fence_crossing", source_observations=[{"timestamp_s": 0, "evidence_facts": {"climb_motion": False, "occluded": False, "broken_track": False, "visible_before_after_traversal": True}}, {"timestamp_s": .5, "evidence_facts": {"climb_motion": False, "occluded": False, "broken_track": False, "visible_before_after_traversal": True}}])
        with patch("evaluation.fence_behavior_benchmark.infer_fence_candidates", return_value=[ordinary]): result = run_benchmark(self.video, GEOM, analyzer=Analyzer())
        self.assertEqual(result["candidates"][0]["assessment"]["status"], "suppressed")
        with patch("evaluation.fence_behavior_benchmark.infer_fence_candidates", return_value=[candidate(action="walking")]): result = run_benchmark(self.video, GEOM, analyzer=Analyzer())
        self.assertEqual(result["candidates"][0]["assessment"]["reason"], "unsupported_event")
        with patch("evaluation.fence_behavior_benchmark.infer_fence_candidates", side_effect=ValueError("malformed model JSON")): result = run_benchmark(self.video, GEOM, analyzer=Analyzer())
        self.assertTrue(result["failures"])

    def test_model_cannot_override_approved_revision_and_long_video_is_rejected(self):
        with patch("evaluation.fence_behavior_benchmark.infer_fence_candidates", return_value=[{**candidate(), "approved": True, "geometry_revision_id": "evil"}]): result = run_benchmark(self.video, GEOM, analyzer=Analyzer())
        saved = result["candidates"][0]["candidate"]
        self.assertEqual(saved["geometry_revision_id"], "rev-1"); self.assertNotIn("approved", saved)
        analyzer = Analyzer(); analyzer.metadata = lambda path: 120.01
        with self.assertRaisesRegex(ValueError, "120-second"): run_benchmark(self.video, GEOM, analyzer=analyzer)


if __name__ == "__main__": unittest.main()
