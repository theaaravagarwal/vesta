import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app_defaults  # noqa: F401
import cv2
import numpy as np

from behavior import faces as faces_mod
from behavior.faces import Faces, NOT_VISIBLE, PERSON, STAFF, TOO_SMALL, ensure_models
from behavior.store import Store

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "datasets" / "lfw" / "sample"  # written by evaluation/face_threshold.py --sample 1
MODELS = ROOT / "runtime" / "models"
READY = SAMPLE.joinpath("p0_a.jpg").exists() and all((MODELS / n).exists() for n in faces_mod.MODELS)


def frame_with_head(path: Path, width: int = 250):
    """A frame whose top 25% of the person box is the face photo."""
    face = cv2.imread(str(path))
    face = cv2.resize(face, (width, width))
    frame = np.full((width * 4, width, 3), 128, np.uint8)
    frame[:width] = face
    return frame, (0, 0, width, width * 4)


@unittest.skipUnless(READY, "needs runtime/models weights and datasets/lfw/sample face images")
class FacesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))
        self.faces = Faces(self.store, MODELS)
        env = mock.patch.dict(os.environ, {"BEHAVIOR_FACE_MATCH_THRESHOLD": "0.4"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.store.close)

    def enroll(self, name="Ada", path="p0_a.jpg", opt_in=True):
        return self.faces.enroll((SAMPLE / path).read_bytes(), name, opt_in)

    def test_same_face_matches_and_different_face_does_not(self):
        self.enroll()
        same = self.faces.match(*frame_with_head(SAMPLE / "p0_b.jpg"))
        self.assertEqual(same, {"state": STAFF, "name": "Ada"})
        self.assertEqual(self.faces.match(*frame_with_head(SAMPLE / "other.jpg")), {"state": PERSON})

    def test_delete_removes_match(self):
        face_id = self.enroll()
        self.assertTrue(self.faces.delete(face_id))
        self.assertFalse(self.faces.delete(face_id))
        self.assertEqual(self.faces.match(*frame_with_head(SAMPLE / "p0_b.jpg"))["state"], PERSON)

    def test_enroll_rejects_missing_opt_in_name_and_bad_photo(self):
        with self.assertRaises(ValueError):
            self.enroll(opt_in=False)
        with self.assertRaises(ValueError):
            self.enroll(name="  ")
        with self.assertRaises(ValueError):
            self.faces.enroll(b"not an image", "Ada", True)
        blank = cv2.imencode(".png", np.full((200, 200, 3), 90, np.uint8))[1].tobytes()
        with self.assertRaises(ValueError):
            self.faces.enroll(blank, "Ada", True)
        self.assertEqual(self.faces.list(), [])

    def test_no_threshold_never_staff_match(self):
        self.enroll()
        with mock.patch.dict(os.environ):
            os.environ.pop("BEHAVIOR_FACE_MATCH_THRESHOLD")
            self.assertEqual(self.faces.match(*frame_with_head(SAMPLE / "p0_b.jpg")), {"state": PERSON})

    def test_tiny_and_hidden_faces(self):
        self.enroll()
        self.assertEqual(self.faces.match(*frame_with_head(SAMPLE / "p0_b.jpg", width=30))["state"], TOO_SMALL)
        frame, box = frame_with_head(SAMPLE / "p0_b.jpg")
        frame[:250] = 128  # head region with no face
        self.assertEqual(self.faces.match(frame, box)["state"], NOT_VISIBLE)

    def test_list_has_no_embeddings(self):
        self.enroll()
        (person,) = self.faces.list()
        self.assertEqual(set(person), {"id", "name", "opt_in_recorded", "enrolled_at"})
        self.assertTrue(person["opt_in_recorded"])

    def test_match_result_carries_no_priority_and_event_path_ignores_faces(self):
        self.enroll()
        result = self.faces.match(*frame_with_head(SAMPLE / "p0_b.jpg"))
        self.assertLessEqual(set(result), {"state", "name"})
        for module in ("analyzer", "worker", "routes_review", "views", "alerts"):
            self.assertNotIn("faces", (ROOT / "behavior" / f"{module}.py").read_text())

    def test_api(self):
        from behavior import create_app

        app = create_app({"BEHAVIOR_STORE": self.store, "BEHAVIOR_START_WORKER": False, "TESTING": True})
        client = app.test_client()
        photo = (SAMPLE / "p0_a.jpg").read_bytes()
        import io

        def post(data, name="Ada", opt_in="true"):
            return client.post("/api/staff-faces", data={"name": name, "opt_in": opt_in, "photo": (io.BytesIO(data), "p.jpg")},
                               content_type="multipart/form-data")

        self.assertEqual(post(photo, opt_in="").status_code, 422)
        self.assertEqual(post(b"GIF89a" + b"0" * 50).status_code, 415)
        self.assertEqual(post(b"\xff\xd8\xff" + b"0" * (faces_mod.MAX_PHOTO_BYTES + 1)).status_code, 413)
        made = post(photo)
        self.assertEqual(made.status_code, 201)
        listed = client.get("/api/staff-faces").get_json()
        self.assertEqual([p["name"] for p in listed["people"]], ["Ada"])
        self.assertTrue(listed["threshold_recorded"])
        self.assertNotIn("embedding", client.get("/api/staff-faces").get_data(as_text=True))
        self.assertEqual(client.delete(f"/api/staff-faces/{made.get_json()['id']}").status_code, 200)
        self.assertEqual(client.get("/staff-faces").status_code, 200)


class ModelPinTest(unittest.TestCase):
    def test_models_are_pinned_with_sha256(self):
        for url, digest in faces_mod.MODELS.values():
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertNotIn("/main/", url)


if __name__ == "__main__":
    unittest.main()
