import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import app_defaults  # noqa: F401
import numpy as np

from behavior.saved_annotations import face_matcher, face_state_for, track_saved_video
from behavior.video_annotations import validate_annotations

S = {"state": "staff match (advisory)", "name": "Ada"}
P, T, N = {"state": "person"}, {"state": "face too small"}, {"state": "face not visible"}


class AggregationTest(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(face_state_for([S]), ("staff match (advisory)", "Ada"))
        self.assertEqual(face_state_for([S, P, S, P, P]), ("staff match (advisory)", "Ada"))
        self.assertEqual(face_state_for([S, P, P, P, P]), ("person", None))
        self.assertEqual(face_state_for([S, {**S, "name": "Bo"}, P]), ("person", None))
        self.assertEqual(face_state_for([N, T]), ("face too small", None))
        self.assertEqual(face_state_for([N, N]), ("face not visible", None))


class _Result:
    class boxes:
        id = types.SimpleNamespace(tolist=lambda: [1])
        xyxyn = types.SimpleNamespace(tolist=lambda: [[.1, .1, .5, .9]])
        conf = types.SimpleNamespace(tolist=lambda: [.9])


class _Model:
    def __init__(self, p): pass
    def track(self, *a, **k): return [_Result]


class _Cap:
    def __init__(self, p): self.i = -1
    def read(self):
        self.i += 1
        return self.i < 3, np.zeros((100, 100, 3), np.uint8)
    def get(self, prop): return self.i * 200.
    def grab(self): return False
    def release(self): pass


class TrackPayloadTest(unittest.TestCase):
    def run_track(self, matcher):
        import cv2
        pt = Path(tempfile.mkdtemp()) / "m.pt"
        pt.write_bytes(b"x")
        with patch.dict(sys.modules, {"ultralytics": types.SimpleNamespace(YOLO=_Model)}), \
             patch.dict("os.environ", {"BEHAVIOR_YOLO_MODEL": str(pt)}), \
             patch.object(cv2, "VideoCapture", _Cap):
            return track_saved_video("x.avi", 10, lambda: False, lambda p: None, matcher=matcher)

    def test_staff_track_carries_name_and_validates(self):
        frames = self.run_track(lambda frame, box: S)
        self.assertTrue(all(t["staff_match"] and t["staff_name"] == "Ada" for f in frames for t in f["tracks"]))
        art = validate_annotations({"schema_version": 1, "run_id": "r", "video_sha256": "a" * 64, "duration_s": 10, "frames": frames,
                                    "events": [], "geometry": {"lines": [], "fences": []}})
        self.assertEqual(art["frames"][0]["tracks"][0]["face_state"], "staff match (advisory)")

    def test_no_matcher_is_person_without_name(self):
        for f in self.run_track(None):
            for t in f["tracks"]:
                self.assertEqual((t["face_state"], t["staff_match"], "staff_name" in t), ("person", False, False))

    def test_non_match_has_no_name(self):
        t = self.run_track(lambda frame, box: N)[0]["tracks"][0]
        self.assertEqual((t["face_state"], t["staff_match"], "staff_name" in t), ("face not visible", False, False))

    def test_validator_rejects_forged_staff_without_name(self):
        art = {"schema_version": 1, "run_id": "r", "video_sha256": "a" * 64, "duration_s": 10, "events": [], "geometry": {"lines": [], "fences": []},
               "frames": [{"t": 1, "decisions": [], "tracks": [{"id": "1", "box": [0, 0, 1, 1], "confidence": .5, "decision": None,
                                                              "face_state": "staff match (advisory)", "staff_match": True}]}]}
        t = validate_annotations(art)["frames"][0]["tracks"][0]
        self.assertEqual((t["staff_match"], t["face_state"]), (False, "person"))


class MatcherGateTest(unittest.TestCase):
    def test_threshold_unset_disables_matching(self):
        store = types.SimpleNamespace(staff_face_embeddings=lambda: [("1", "Ada", b"")])
        with patch.dict(os.environ):
            os.environ.pop("BEHAVIOR_FACE_MATCH_THRESHOLD", None)
            self.assertIsNone(face_matcher(store))

    def test_empty_gallery_or_missing_weights_disable_matching(self):
        with patch.dict(os.environ, {"BEHAVIOR_FACE_MATCH_THRESHOLD": "0.4"}):
            self.assertIsNone(face_matcher(types.SimpleNamespace(staff_face_embeddings=lambda: [])))
            full = types.SimpleNamespace(staff_face_embeddings=lambda: [("1", "Ada", b"")])
            self.assertIsNone(face_matcher(full, tempfile.mkdtemp()))  # no weights, nothing downloaded

    def test_corrupt_weights_disable_matching_without_network(self):
        d = Path(tempfile.mkdtemp())
        from behavior.faces import MODELS
        for name in MODELS:
            (d / name).write_bytes(b"corrupt")
        full = types.SimpleNamespace(staff_face_embeddings=lambda: [("1", "Ada", b"")])
        with patch.dict(os.environ, {"BEHAVIOR_FACE_MATCH_THRESHOLD": "0.4"}), \
                patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            self.assertIsNone(face_matcher(full, d))


if __name__ == "__main__":
    unittest.main()
