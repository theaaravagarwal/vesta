"""Adult-staff face allowlist: enrollment, advisory matching and routes.

OpenCV only: YuNet (MIT) detects, SFace (Apache-2.0) embeds.  Embeddings are
biometric data: they stay in the local SQLite file, are never logged and never
leave this module through a list response or notice.  A staff match is an
advisory note; callers must never use it to lower an event's priority or hide
an event.
"""

from __future__ import annotations

import hashlib
import io
import os
import threading
import urllib.request
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from flask import Blueprint, jsonify, render_template, request

from .common import json_error

ZOO = "https://github.com/opencv/opencv_zoo/raw"  # redirects to LFS media
MODELS = {  # filename -> (pinned URL, sha256)
    "face_detection_yunet_2023mar.onnx": (
        f"{ZOO}/f12e12798e8314f7c074a6656816c048dcc95b7a/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        f"{ZOO}/ba91a3b91d00d76e86540d4013f944bd6b514e39/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
STAFF, PERSON, TOO_SMALL, NOT_VISIBLE = "staff match (advisory)", "person", "face too small", "face not visible"
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_NAME = 80
MAX_PIXELS = 25_000_000


def _knob(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def default_model_dir() -> Path:
    """BEHAVIOR_FACE_MODEL_DIR, else runtime/models under the app root (not the CWD)."""
    return Path(os.environ.get("BEHAVIOR_FACE_MODEL_DIR") or Path(__file__).resolve().parent.parent / "runtime" / "models")


def _verified(path: Path, digest: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def verified_models(directory: str | Path) -> bool:
    """True when both weight files exist and match their pinned SHA-256. Never downloads."""
    return all(_verified(Path(directory) / name, digest) for name, (_, digest) in MODELS.items())


def ensure_models(directory: str | Path | None = None) -> tuple[Path, Path]:
    """Return (detector, recognizer) paths, downloading and SHA-256 checking when absent."""
    directory = Path(directory or default_model_dir())
    paths = []
    for name, (url, digest) in MODELS.items():
        path = directory / name
        if not _verified(path, digest):
            directory.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            with urllib.request.urlopen(url, timeout=120) as r:  # nosec: pinned https URL
                tmp.write_bytes(r.read())
            if hashlib.sha256(tmp.read_bytes()).hexdigest() != digest:
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"checksum mismatch for {name}")
            tmp.replace(path)
        paths.append(path)
    return paths[0], paths[1]


class Faces:
    def __init__(self, store, model_dir: str | Path | None = None):
        self.store, self.model_dir, self._lock, self._models = store, model_dir or default_model_dir(), threading.Lock(), None

    def _load(self):
        if self._models is None:
            det, rec = ensure_models(self.model_dir)
            self._models = (cv2.FaceDetectorYN.create(str(det), "", (320, 320), 0.8, 0.3, 50),
                            cv2.FaceRecognizerSF.create(str(rec), ""))
        return self._models

    def _faces(self, img):
        """Detected face rows, largest first."""
        det, _ = self._load()
        det.setInputSize((img.shape[1], img.shape[0]))
        _, rows = det.detect(img)
        return [] if rows is None else sorted(rows, key=lambda r: -r[2] * r[3])

    def embed(self, img, row) -> np.ndarray:
        _, rec = self._load()
        f = rec.feature(rec.alignCrop(img, row)).reshape(-1).astype(np.float32)
        return f / np.linalg.norm(f)

    def enroll(self, image_bytes: bytes, name: str, opt_in: bool) -> str:
        """Store one embedding; the photo is decoded in memory and never written."""
        name = (name or "").strip()
        if not opt_in:
            raise ValueError("staff opt-in must be recorded")
        if not name or len(name) > MAX_NAME:
            raise ValueError(f"name is required (1-{MAX_NAME} characters)")
        try:  # header only: a small PNG can claim gigapixels
            with Image.open(io.BytesIO(image_bytes)) as im:
                if im.width * im.height > MAX_PIXELS:
                    raise ValueError("photo dimensions too large (25 megapixels maximum)")
        except Image.DecompressionBombError:
            raise ValueError("photo dimensions too large (25 megapixels maximum)")
        except OSError:
            raise ValueError("photo could not be decoded")
        img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("photo could not be decoded")
        if max(img.shape[:2]) > 1600:
            s = 1600 / max(img.shape[:2])
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        with self._lock:
            rows = self._faces(img)
            if not rows:
                raise ValueError("no face found in photo")
            if len(rows) > 1 and rows[1][2] * rows[1][3] > 0.5 * rows[0][2] * rows[0][3]:
                raise ValueError("more than one face in photo; use a single-person photo")
            if rows[0][2] < _knob("BEHAVIOR_FACE_MIN_PX", 40):
                raise ValueError("face in photo is too small")
            emb = self.embed(img, rows[0])
        face_id = uuid.uuid4().hex
        self.store.add_staff_face(face_id, name, emb.tobytes(), True)
        return face_id

    def list(self) -> list[dict]:
        return self.store.list_staff_faces()

    def delete(self, face_id: str) -> bool:
        return self.store.delete_staff_face(face_id)

    def threshold(self) -> float | None:
        raw = os.environ.get("BEHAVIOR_FACE_MATCH_THRESHOLD", "").strip()
        try:
            value = float(raw)
        except ValueError:
            return None
        return value if 0 < value <= 1 else None  # NaN fails this too

    def match(self, frame_bgr, person_box) -> dict:
        """Classify one person box. Only a recorded threshold can yield a staff match.

        Returns {"state": ..., "name": ...}; name appears only for a staff match.
        There is deliberately no priority field.
        """
        x1, y1, x2, y2 = (int(round(v)) for v in person_box)
        h, w = frame_bgr.shape[:2]
        x1, x2, y1 = max(0, x1), min(w, x2), max(0, y1)
        y2 = min(h, y1 + max(1, int((person_box[3] - person_box[1]) * _knob("BEHAVIOR_FACE_HEAD_FRAC", 0.25))))
        head = frame_bgr[y1:y2, x1:x2]
        min_px = _knob("BEHAVIOR_FACE_MIN_PX", 40)
        if head.size == 0 or head.shape[1] < min_px:
            return {"state": TOO_SMALL}
        with self._lock:
            lo, hi = _knob("BEHAVIOR_FACE_CENTER_FRAC", 0.5), _knob("BEHAVIOR_FACE_MAX_WIDTH_FRAC", 0.7)
            bw, mid = x2 - x1, (x2 - x1) / 2
            # Only faces that sit on this person: centred in the box and plausibly sized.
            rows = [r for r in self._faces(head)
                    if abs(r[0] + r[2] / 2 - mid) <= lo * bw / 2
                    and _knob("BEHAVIOR_FACE_MIN_WIDTH_FRAC", 0.15) * bw <= r[2] <= hi * bw]
            if not rows:
                return {"state": NOT_VISIBLE}
            if len(rows) > 1:  # ambiguous: never guess whose face it is
                return {"state": PERSON}
            if rows[0][2] < min_px:
                return {"state": TOO_SMALL}
            threshold, gallery = self.threshold(), self.store.staff_face_embeddings()
            if threshold is None or not gallery:
                return {"state": PERSON}
            probe = self.embed(head, rows[0])
        best_score, best_name = max((float(probe @ np.frombuffer(e, np.float32)), n) for _, n, e in gallery)
        return {"state": STAFF, "name": best_name} if best_score >= threshold else {"state": PERSON}


def register_staff_faces(app, store, model_dir: str | Path | None = None) -> Faces:
    faces = Faces(store, model_dir)
    bp = Blueprint("staff_faces", __name__)

    @bp.get("/staff-faces")
    def page():
        return render_template("staff_faces.html")

    @bp.get("/api/staff-faces")
    def list_faces():
        return jsonify({"people": faces.list(), "threshold_recorded": faces.threshold() is not None})

    @bp.post("/api/staff-faces")
    def enroll():
        photo = request.files.get("photo")
        if not photo:
            return json_error("photo is required")
        data = photo.stream.read(MAX_PHOTO_BYTES + 1)
        if len(data) > MAX_PHOTO_BYTES:
            return json_error("photo too large (5 MB maximum)", 413)
        if not (data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n")):
            return json_error("photo must be a JPEG or PNG image", 415)
        opt_in = request.form.get("opt_in", "").lower() in ("1", "true", "on", "yes")
        try:
            face_id = faces.enroll(data, request.form.get("name", ""), opt_in)
        except ValueError as exc:
            return json_error(str(exc), 422)
        return jsonify({"id": face_id}), 201

    @bp.delete("/api/staff-faces/<face_id>")
    def delete(face_id):
        return (jsonify({"deleted": face_id}), 200) if faces.delete(face_id) else json_error("not found", 404)

    app.register_blueprint(bp)
    return faces
