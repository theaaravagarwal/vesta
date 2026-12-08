"""Boundary-pilot persistence, mixed into :class:`behavior.store.Store`."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .capture import validate_camera_id
from .boundary import PREVIEW_ID, VIEW_ID, validate_id, validate_lines
from .replay_source import validate_replay_asset_id
from .common import _json, insert_row, job_row, utcnow, video_row


def enrich_crossings_enabled() -> bool:
    """Read at call time: the collector process creates events and owns this decision."""
    raw = os.getenv("BEHAVIOR_ENRICH_CROSSINGS", "").strip()
    if raw:
        return raw == "1"
    # TemporalAnalyzer always has a fallback URL, so "configured" means explicitly set.
    return bool(os.getenv("BEHAVIOR_VLM_BASE_URL") or os.getenv("LLAMACPP_BASE_URL"))


def _homography(source, target, max_side: float, nfeatures: int):
    """ORB/RANSAC homography from source to target, computed at a bounded
    working size and rescaled to the full images.  Returns
    (matrix, inliers, good_matches) or (None, reason, None)."""
    import cv2
    import numpy as np

    def shrink(image):
        height, width = image.shape[:2]
        scale = min(1.0, max_side / max(height, width))
        return (cv2.resize(image, (round(width * scale), round(height * scale))) if scale < 1 else image), scale
    source_small, source_scale = shrink(source)
    target_small, target_scale = shrink(target)
    orb = cv2.ORB_create(nfeatures=nfeatures)
    key_a, desc_a = orb.detectAndCompute(source_small, None)
    key_b, desc_b = orb.detectAndCompute(target_small, None)
    if desc_a is None or desc_b is None or len(key_a) < 12 or len(key_b) < 12:
        return None, "features", None
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(desc_a, desc_b, k=2)
    good = [first for first, second in pairs if first.distance < 0.72 * second.distance]
    if len(good) < 12:
        return None, "matches", None
    source_points = np.float32([key_a[item.queryIdx].pt for item in good]).reshape(-1, 1, 2)
    target_points = np.float32([key_b[item.trainIdx].pt for item in good]).reshape(-1, 1, 2)
    matrix, mask = cv2.findHomography(source_points, target_points, cv2.RANSAC, 3.0)
    inliers = int(mask.sum()) if mask is not None else 0
    if matrix is None or inliers < 8 or inliers / len(good) < 0.45:
        return None, "alignment", None
    matrix = np.diag([1.0 / target_scale, 1.0 / target_scale, 1.0]) @ matrix @ np.diag([source_scale, source_scale, 1.0])
    return matrix, inliers, good


class BoundaryStore:
    def boundary_ensure_camera(self, camera_id: str) -> None:
        validate_camera_id(camera_id)
        now = utcnow()
        self.run(
            "INSERT OR IGNORE INTO boundary_cameras "
            "(camera_id,name,created_at,updated_at) VALUES (?,?,?,?)",
            (camera_id, camera_id, now, now),
        )

    def replay_asset_register(self, record: dict[str, Any], path: Path) -> None:
        """Persist a locally validated replay asset; never expose its path."""
        asset_id = validate_replay_asset_id(record.get("id"))
        existing = self.replay_asset_internal(asset_id)
        resolved_path = str(Path(path).resolve())
        if existing and (existing["sha256"] != record["sha256"] or existing["path"] != resolved_path):
            raise ValueError("replay asset id is immutable; register changed media with a new id")
        self.run(
            "INSERT INTO boundary_replay_assets "
            "(id,path,name,sha256,size_bytes,width,height,fps,frame_count,duration_s,timing_mode,registered_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "path=excluded.path,name=excluded.name,sha256=excluded.sha256,size_bytes=excluded.size_bytes,"
            "width=excluded.width,height=excluded.height,fps=excluded.fps,frame_count=excluded.frame_count,"
            "duration_s=excluded.duration_s,timing_mode=excluded.timing_mode,registered_at=excluded.registered_at",
            (asset_id, resolved_path, record["name"], record["sha256"], int(record["size_bytes"]),
             int(record["width"]), int(record["height"]), float(record["fps"]), int(record["frame_count"]),
             float(record["duration_s"]), record["timing_mode"], utcnow()),
        )

    @staticmethod
    def _replay_asset_public(row) -> dict[str, Any] | None:
        if not row:
            return None
        return {key: row[key] for key in ("id", "name", "sha256", "size_bytes", "width", "height", "fps",
                                           "frame_count", "duration_s", "timing_mode", "registered_at")}

    def replay_asset(self, asset_id: str) -> dict[str, Any] | None:
        return self._replay_asset_public(self.one("SELECT * FROM boundary_replay_assets WHERE id=?", (validate_replay_asset_id(asset_id),)))

    def replay_asset_internal(self, asset_id: str):
        return self.one("SELECT * FROM boundary_replay_assets WHERE id=?", (validate_replay_asset_id(asset_id),))

    def replay_assets(self) -> list[dict[str, Any]]:
        return [self._replay_asset_public(row) for row in self.all("SELECT * FROM boundary_replay_assets ORDER BY registered_at DESC,id")]

    def _boundary_source_attach(self, resource_kind: str, resource_id: str, source_kind: str, replay_asset_id: str | None) -> None:
        self.run("INSERT OR REPLACE INTO boundary_source_references (resource_kind,resource_id,source_kind,replay_asset_id) VALUES (?,?,?,?)",
                 (resource_kind, resource_id, source_kind, replay_asset_id))

    def _boundary_source_identity(self, resource_id: str) -> tuple[str, str | None]:
        row = self.one("SELECT source_kind,replay_asset_id FROM boundary_source_references WHERE resource_id=?", (resource_id,))
        return (row["source_kind"], row["replay_asset_id"]) if row else ("rtsp", None)

    @staticmethod
    def _boundary_lines(row) -> list[dict[str, Any]]:
        try:
            return json.loads(row["lines"] or "[]") if row else []
        except (TypeError, json.JSONDecodeError):
            return []

    def boundary_camera(self, camera_id: str) -> dict[str, Any] | None:
        validate_camera_id(camera_id)
        row = self.one("SELECT * FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        if not row:
            return None
        status = self.one("SELECT * FROM boundary_collector_status WHERE camera_id=?", (camera_id,))
        source_identity = (row["source_kind"], row["replay_asset_id"])
        active = self.one("SELECT * FROM boundary_view_revisions WHERE id=?", (row["active_revision_id"],)) if row["active_revision_id"] else None
        if active and self._boundary_source_identity(active["id"]) != source_identity:
            active = None
        revisions = [item for item in self.all("SELECT * FROM boundary_view_revisions WHERE camera_id=? ORDER BY revision DESC", (camera_id,))
                     if self._boundary_source_identity(item["id"]) == source_identity]
        preview = next((item for item in self.all("SELECT * FROM boundary_previews WHERE camera_id=? ORDER BY captured_at DESC", (camera_id,))
                        if self._boundary_source_identity(item["id"]) == source_identity), None)
        registration = self.one("SELECT preview_id,state,summary,revision_id,created_at,updated_at FROM boundary_registration_requests WHERE camera_id=?", (camera_id,))
        if status:
            try:
                heartbeat_stale = (datetime.now(timezone.utc) - datetime.fromisoformat(status["last_heartbeat_at"])).total_seconds() > 15
            except (AttributeError, ValueError):
                heartbeat_stale = True
            collector = {"state": status["state"], "session_id": status["session_id"], "epoch": status["epoch"],
                         "sequence": status["sequence"], "last_heartbeat_at": status["last_heartbeat_at"],
                         "last_frame_at": status["last_frame_at"], "last_error": status["last_error"],
                         "alerts_paused": bool(status["alerts_paused"]), "reason": status["reason"],
                         "heartbeat_stale": heartbeat_stale, "source_kind": status["source_kind"] or row["source_kind"],
                         "replay_asset_id": status["replay_asset_id"],
                         "source_provenance": json.loads(status["source_provenance"] or "{}"),
                         "metrics": json.loads(status["metrics"] or "{}")}
        else:
            collector = {"state": "unavailable", "session_id": None, "epoch": 0, "sequence": 0,
                         "last_heartbeat_at": None, "last_frame_at": None, "last_error": None,
                         "alerts_paused": True, "reason": "collector has not reported", "heartbeat_stale": True,
                         "source_kind": row["source_kind"], "replay_asset_id": row["replay_asset_id"],
                         "source_provenance": {}, "metrics": {}}
        return {
            "id": row["camera_id"], "name": row["name"], "active_revision_id": row["active_revision_id"],
            "calibration_state": row["calibration_state"], "desired_state": row["desired_state"],
            "desired_test_session_id": row["desired_test_session_id"],
            "desired_updated_at": row["desired_updated_at"], "created_at": row["created_at"],
            "updated_at": row["updated_at"], "lines": self._boundary_lines(active),
            "revisions": [{"id": item["id"], "revision": item["revision"], "status": item["status"],
                           "created_at": item["created_at"], "approved_at": item["approved_at"],
                           "lines": self._boundary_lines(item)} for item in revisions],
            "preview": ({"id": preview["id"], "captured_at": preview["captured_at"],
                         "frame_url": f"/api/cameras/{camera_id}/previews/{preview['id']}"} if preview else None),
            "registration": dict(registration) if registration else None,
            "source": {"kind": row["source_kind"], "replay_asset_id": row["replay_asset_id"],
                       "provenance": self.replay_asset(row["replay_asset_id"]) if row["source_kind"] == "replay" and row["replay_asset_id"] else None},
            "source_kind": row["source_kind"], "replay_asset_id": row["replay_asset_id"],
            "collector": collector,
        }

    def boundary_cameras(self) -> list[dict[str, Any]]:
        return [self.boundary_camera(row["camera_id"]) for row in self.all("SELECT camera_id FROM boundary_cameras ORDER BY name,camera_id")]

    def boundary_event_summary(self, camera_id: str) -> tuple[str | None, int]:
        row = self.one("SELECT MAX(p.published_at_s) AS last FROM boundary_event_provenance p WHERE p.camera_id=?", (camera_id,))
        last = (datetime.fromtimestamp(row["last"], timezone.utc).isoformat().replace("+00:00", "Z")
                if row and row["last"] is not None else None)
        count = self.one("SELECT COUNT(*) AS n FROM events e JOIN boundary_event_provenance p ON p.event_id=e.id "
                         "WHERE p.camera_id=? AND e.review_status='unreviewed'", (camera_id,))["n"]
        return last, count

    def boundary_set_desired(self, camera_id: str, state: str, test_session_id: str | None = None) -> None:
        if state not in {"stopped", "setup", "register", "running"}:
            raise ValueError("desired collector state is invalid")
        self.boundary_ensure_camera(camera_id)
        self.run("UPDATE boundary_cameras SET desired_state=?,desired_test_session_id=?,desired_updated_at=?,updated_at=? WHERE camera_id=?",
                 (state, test_session_id, utcnow(), utcnow(), camera_id))

    def boundary_desired_cameras(self):
        return self.all("SELECT camera_id AS id,desired_state,desired_test_session_id FROM boundary_cameras")

    def boundary_status(self, camera_id: str, *, state: str, session_id: str | None = None,
                        epoch: int | None = None, sequence: int | None = None,
                        last_frame_at: float | None = None, error: str | None = None,
                        alerts_paused: bool | None = None, reason: str | None = None,
                        source_kind: str | None = None, replay_asset_id: str | None = None,
                        source_provenance: dict[str, Any] | None = None, metrics: dict[str, Any] | None = None) -> None:
        self.boundary_ensure_camera(camera_id)
        old = self.one("SELECT * FROM boundary_collector_status WHERE camera_id=?", (camera_id,))
        values = {
            "session_id": session_id if session_id is not None else (old["session_id"] if old else None),
            "epoch": epoch if epoch is not None else (old["epoch"] if old else 0),
            "sequence": sequence if sequence is not None else (old["sequence"] if old else 0),
            "last_frame_at": last_frame_at if last_frame_at is not None else (old["last_frame_at"] if old else None),
            "alerts_paused": int(alerts_paused) if alerts_paused is not None else (old["alerts_paused"] if old else 1),
            "source_kind": source_kind if source_kind is not None else (old["source_kind"] if old else None),
            "replay_asset_id": replay_asset_id if replay_asset_id is not None else (None if source_kind not in (None, "replay") else (old["replay_asset_id"] if old else None)),
            "source_provenance": _json(source_provenance) if source_provenance is not None else (old["source_provenance"] if old else "{}"),
            "metrics": _json(metrics) if metrics is not None else (old["metrics"] if old else "{}"),
        }
        self.run(
            "INSERT INTO boundary_collector_status "
            "(camera_id,state,session_id,epoch,sequence,last_heartbeat_at,last_frame_at,last_error,alerts_paused,reason,source_kind,replay_asset_id,source_provenance,metrics) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(camera_id) DO UPDATE SET "
            "state=excluded.state,session_id=excluded.session_id,epoch=excluded.epoch,sequence=excluded.sequence,"
            "last_heartbeat_at=excluded.last_heartbeat_at,last_frame_at=excluded.last_frame_at,last_error=excluded.last_error,"
            "alerts_paused=excluded.alerts_paused,reason=excluded.reason,source_kind=excluded.source_kind,"
            "replay_asset_id=excluded.replay_asset_id,source_provenance=excluded.source_provenance,metrics=excluded.metrics",
            (camera_id, state, values["session_id"], values["epoch"], values["sequence"], utcnow(),
             values["last_frame_at"], error, values["alerts_paused"], reason, values["source_kind"],
             values["replay_asset_id"], values["source_provenance"], values["metrics"]),
        )

    def save_boundary_preview(self, camera_id: str, image: bytes) -> str:
        self.boundary_ensure_camera(camera_id)
        camera = self.one("SELECT source_kind,replay_asset_id FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        preview_id = f"preview_{uuid.uuid4().hex}"
        path = self.boundary_previews / f"{preview_id}.jpg"
        temporary = path.with_suffix(".part")
        temporary.write_bytes(image)
        temporary.replace(path)
        now = utcnow()
        self.run("INSERT INTO boundary_previews VALUES (?,?,?,?)", (preview_id, camera_id, str(path), now))
        self._boundary_source_attach("preview", preview_id, camera["source_kind"], camera["replay_asset_id"])
        # Preview rows are working material. Reference revisions copy their file,
        # so pruning old previews cannot remove an approved calibration image.
        stale = self.all("SELECT id,path FROM boundary_previews WHERE camera_id=? ORDER BY captured_at DESC LIMIT -1 OFFSET 5", (camera_id,))
        for item in stale:
            self.run("DELETE FROM boundary_previews WHERE id=?", (item["id"],))
            Path(item["path"]).unlink(missing_ok=True)
        return preview_id

    def boundary_create_revision(self, camera_id: str, preview_id: str, lines: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        self.boundary_ensure_camera(camera_id)
        preview_id = validate_id(preview_id, PREVIEW_ID, "preview id")
        camera_source = self.one("SELECT source_kind,replay_asset_id FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        preview = self.one("SELECT * FROM boundary_previews WHERE id=? AND camera_id=?", (preview_id, camera_id))
        if preview and self._boundary_source_identity(preview_id) != (camera_source["source_kind"], camera_source["replay_asset_id"]):
            preview = None
        if not preview or not Path(preview["path"]).is_file():
            raise ValueError("reference preview not found")
        camera = self.boundary_camera(camera_id)
        if lines is None:
            lines = camera["lines"] if camera else []
        lines = validate_lines(lines)
        revision_id = f"view_{uuid.uuid4().hex}"
        destination = self.boundary_views / f"{revision_id}.jpg"
        shutil.copyfile(preview["path"], destination)
        now = utcnow()
        with self.lock:
            conn = self.conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                number = conn.execute("SELECT coalesce(max(revision),0)+1 FROM boundary_view_revisions WHERE camera_id=?", (camera_id,)).fetchone()[0]
                conn.execute("INSERT INTO boundary_view_revisions VALUES (?,?,?,?,?,?,?,?)",
                             (revision_id, camera_id, number, str(destination), _json(lines), "proposed", now, None))
                conn.execute("INSERT INTO boundary_source_references (resource_kind,resource_id,source_kind,replay_asset_id) VALUES (?,?,?,?)",
                             ("revision", revision_id, camera_source["source_kind"], camera_source["replay_asset_id"]))
                # A fresh reference is a possible camera movement. Preserve prior
                # geometry, but pause instead of silently applying it to this view.
                conn.execute("UPDATE boundary_cameras SET calibration_state='needs_approval',desired_state='stopped',desired_updated_at=?,updated_at=? WHERE camera_id=?",
                             (now, now, camera_id))
                conn.commit()
            except Exception:
                conn.rollback()
                destination.unlink(missing_ok=True)
                raise
            finally:
                conn.close()
        return {"id": revision_id, "revision": number, "status": "proposed", "lines": lines, "created_at": now}

    def boundary_request_registration(self, camera_id: str, preview_id: str) -> None:
        """Queue a local geometric suggestion; it never changes the active view."""
        self.boundary_ensure_camera(camera_id)
        preview_id = validate_id(preview_id, PREVIEW_ID, "preview id")
        preview = self.one("SELECT 1 FROM boundary_previews WHERE id=? AND camera_id=?", (preview_id, camera_id))
        active = self.one("SELECT 1 FROM boundary_view_revisions WHERE id=(SELECT active_revision_id FROM boundary_cameras WHERE camera_id=?)", (camera_id,))
        if not preview:
            raise ValueError("reference preview not found")
        if not active:
            raise ValueError("an approved reference view is required before registration")
        now = utcnow()
        # Capturing a possible new view means existing image-plane geometry is
        # uncertain.  Preserve it for comparison, but never keep alerting.
        self.run("UPDATE boundary_cameras SET calibration_state='needs_approval',desired_state='register',desired_updated_at=?,updated_at=? WHERE camera_id=?",
                 (now, now, camera_id))
        self.run("INSERT INTO boundary_registration_requests VALUES (?,?,?,?,?,?,?) ON CONFLICT(camera_id) DO UPDATE SET preview_id=excluded.preview_id,state='queued',summary=NULL,revision_id=NULL,updated_at=excluded.updated_at",
                 (camera_id, preview_id, "queued", None, None, now, now))

    def boundary_registration_preview(self, camera_id: str) -> str | None:
        request = self.one("SELECT preview_id FROM boundary_registration_requests WHERE camera_id=? AND state='queued'", (camera_id,))
        return request["preview_id"] if request else None

    def boundary_complete_registration(self, camera_id: str, preview_id: str) -> dict[str, Any]:
        """Use ORB/RANSAC to map approved line endpoints to a fresh preview.

        This executes in the local collector sidecar, never in an HTTP request.
        A proposed immutable revision is still explicitly reviewed and approved.
        """
        import cv2
        import numpy as np

        camera = self.boundary_camera(camera_id)
        if not camera or not camera["active_revision_id"]:
            raise ValueError("an approved reference view is required before registration")
        preview = self.one("SELECT path FROM boundary_previews WHERE id=? AND camera_id=?", (preview_id, camera_id))
        active = self.one("SELECT image_path,lines FROM boundary_view_revisions WHERE id=? AND camera_id=?", (camera["active_revision_id"], camera_id))
        if not preview or not active:
            raise ValueError("registration images are unavailable")
        source = cv2.imread(active["image_path"], cv2.IMREAD_GRAYSCALE)
        target = cv2.imread(preview["path"], cv2.IMREAD_GRAYSCALE)
        if source is None or target is None:
            raise ValueError("registration images are unreadable")
        # Keep the one-off task bounded on high-resolution cameras.
        homography, inliers, good = _homography(source, target, 1600.0, 1200)
        if homography is None:
            raise ValueError({"features": "registration needs more stable visual features",
                              "matches": "registration has too few reliable feature matches",
                              "alignment": "registration could not establish a reliable geometric alignment"}[inliers])
        height, width = source.shape[:2]
        target_height, target_width = target.shape[:2]
        transformed = []
        for line in self._boundary_lines(active):
            points = np.float32([[[line["start"][0] * width, line["start"][1] * height]],
                                 [[line["end"][0] * width, line["end"][1] * height]]])
            output = cv2.perspectiveTransform(points, homography).reshape(2, 2)
            normalized = (output / np.array([target_width, target_height])).tolist()
            if any(not -0.02 <= value <= 1.02 for point in normalized for value in point):
                raise ValueError("registration moves a line outside the proposed view")
            transformed.append({**line, "start": [round(max(0, min(1, value)), 6) for value in normalized[0]],
                                "end": [round(max(0, min(1, value)), 6) for value in normalized[1]]})
        revision = self.boundary_create_revision(camera_id, preview_id, transformed)
        now = utcnow()
        summary = f"ORB/RANSAC suggested {inliers}/{len(good)} inlier matches"
        self.run("UPDATE boundary_registration_requests SET state='proposed',summary=?,revision_id=?,updated_at=? WHERE camera_id=?",
                 (summary, revision["id"], now, camera_id))
        return {"revision": revision, "summary": summary}

    def boundary_fail_registration(self, camera_id: str, message: str) -> None:
        now = utcnow()
        self.run("UPDATE boundary_registration_requests SET state='unavailable',summary=?,updated_at=? WHERE camera_id=?",
                 (message, now, camera_id))
        self.boundary_set_desired(camera_id, "stopped")

    def boundary_reference_alignment(self, camera_id: str, frame: bytes) -> tuple[bool | None, str]:
        """Compare one monitor frame with the approved fixed reference.

        ``None`` means the image pair is presently unverifiable.  Callers use
        repeated unverifiable samples as a conservative calibration failure.
        """
        import cv2
        import numpy as np

        camera = self.boundary_camera(camera_id)
        if not camera or not camera["active_revision_id"]:
            return False, "no approved reference view"
        active = self.one("SELECT image_path FROM boundary_view_revisions WHERE id=?", (camera["active_revision_id"],))
        source = cv2.imread(active["image_path"], cv2.IMREAD_GRAYSCALE) if active else None
        target = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if source is None or target is None:
            return None, "reference comparison image is unreadable"
        matrix, inliers, good = _homography(source, target, 1280.0, 900)
        if matrix is None:
            return None, {"features": "reference comparison needs more stable features",
                          "matches": "reference comparison has too few reliable matches",
                          "alignment": "reference comparison could not establish alignment"}[inliers]
        source_height, source_width = source.shape[:2]
        target_height, target_width = target.shape[:2]
        corners = np.float32([[[0, 0]], [[source_width, 0]], [[source_width, source_height]], [[0, source_height]]])
        mapped = cv2.perspectiveTransform(corners, matrix).reshape(4, 2)
        target_corners = np.array([[0, 0], [target_width, 0], [target_width, target_height], [0, target_height]], dtype=np.float32)
        displacement = np.linalg.norm((mapped - target_corners) / np.array([target_width, target_height]), axis=1)
        # A fixed camera needs a tight image-plane correspondence.  Four pixels
        # is deliberately stricter than one percent of a frame diagonal, so a
        # modest reframing cannot silently reuse image-plane line geometry.
        tolerance = min(0.01, 4.0 / math.hypot(target_width, target_height))
        if float(displacement.max()) > tolerance:
            return False, "reference alignment indicates camera movement"
        return True, f"reference alignment verified ({inliers}/{len(good)} inliers)"

    def boundary_mark_calibration_uncertain(self, camera_id: str, reason: str) -> None:
        now = utcnow()
        self.run("UPDATE boundary_cameras SET calibration_state='needs_approval',desired_state='stopped',desired_updated_at=?,updated_at=? WHERE camera_id=?",
                 (now, now, camera_id))
        self.boundary_status(camera_id, state="paused", error=None, alerts_paused=True, reason=reason)

    def boundary_update_config(self, camera_id: str, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict) or set(data) - {"name", "lines", "source_kind", "replay_asset_id"} or not data:
            raise ValueError("config accepts name, lines, source_kind, and/or replay_asset_id")
        self.boundary_ensure_camera(camera_id)
        name = data.get("name")
        if name is not None and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 120):
            raise ValueError("camera name must be 1 to 120 characters")
        lines = validate_lines(data["lines"]) if "lines" in data else None
        source_kind = data.get("source_kind")
        if source_kind is not None and source_kind not in {"rtsp", "replay"}:
            raise ValueError("source_kind must be rtsp or replay")
        current = self.one("SELECT source_kind,replay_asset_id FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        requested_kind = source_kind or current["source_kind"]
        requested_asset = data.get("replay_asset_id", current["replay_asset_id"])
        if requested_kind == "replay":
            requested_asset = validate_replay_asset_id(requested_asset)
            if not self.replay_asset(requested_asset):
                raise ValueError("replay asset is not registered")
        elif "replay_asset_id" in data and data["replay_asset_id"] not in {None, ""}:
            raise ValueError("replay_asset_id is only valid for replay source")
        elif requested_kind == "rtsp":
            requested_asset = None
        if lines is not None:
            latest = self.one("SELECT id FROM boundary_previews WHERE camera_id=? ORDER BY captured_at DESC LIMIT 1", (camera_id,))
            if not latest:
                raise ValueError("capture a reference frame before editing lines")
            self.boundary_create_revision(camera_id, latest["id"], lines)
        if name is not None:
            self.run("UPDATE boundary_cameras SET name=?,updated_at=? WHERE camera_id=?", (name.strip(), utcnow(), camera_id))
        if (requested_kind, requested_asset) != (current["source_kind"], current["replay_asset_id"]):
            now = utcnow()
            # A reference view belongs to pixels from one source. Never reuse it
            # after selecting a different replay file or stream type.
            self.run("UPDATE boundary_cameras SET source_kind=?,replay_asset_id=?,active_revision_id=NULL,"
                     "calibration_state='unconfigured',desired_state='stopped',desired_test_session_id=NULL,"
                     "desired_updated_at=?,updated_at=? WHERE camera_id=?",
                     (requested_kind, requested_asset, now, now, camera_id))
        return self.boundary_camera(camera_id) or {}

    def boundary_approve_revision(self, camera_id: str, revision_id: str) -> dict[str, Any]:
        revision_id = validate_id(revision_id, VIEW_ID, "view revision id")
        row = self.one("SELECT * FROM boundary_view_revisions WHERE id=? AND camera_id=?", (revision_id, camera_id))
        if not row:
            raise ValueError("reference revision not found")
        camera_source = self.one("SELECT source_kind,replay_asset_id FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        if self._boundary_source_identity(revision_id) != (camera_source["source_kind"], camera_source["replay_asset_id"]):
            raise ValueError("reference revision belongs to a different source")
        if not any(line["enabled"] for line in self._boundary_lines(row)):
            raise ValueError("reference revision needs at least one enabled line before approval")
        now = utcnow()
        self.run("UPDATE boundary_view_revisions SET status='approved',approved_at=? WHERE id=?", (now, revision_id))
        self.run("UPDATE boundary_cameras SET active_revision_id=?,calibration_state='calibrated',desired_state='stopped',desired_updated_at=?,updated_at=? WHERE camera_id=?",
                 (revision_id, now, now, camera_id))
        return self.boundary_camera(camera_id) or {}

    def boundary_session_start(self, session_id: str, camera_id: str, epoch: int, revision_id: str) -> None:
        existing = self.one("SELECT 1 FROM boundary_sessions WHERE id=?", (session_id,))
        if existing:
            self.run("UPDATE boundary_sessions SET epoch=?,view_revision_id=?,state='running',ended_at=NULL WHERE id=?",
                     (epoch, revision_id, session_id))
            return
        self.run("INSERT INTO boundary_sessions "
                 "(id,camera_id,epoch,view_revision_id,started_at,state,frozen_provenance) VALUES (?,?,?,?,?,?,?)",
                 (session_id, camera_id, epoch, revision_id, utcnow(), "running", _json({"view_revision_id": revision_id})))

    def boundary_session_end(self, session_id: str, state: str) -> None:
        self.run("UPDATE boundary_sessions SET ended_at=?,state=? WHERE id=?", (utcnow(), state, session_id))

    def boundary_add_gap(self, session_id: str, start_s: float, end_s: float, reason: str) -> None:
        """Record unavailable/uncertain capture time for test-session scoring."""
        if end_s <= start_s:
            return
        row = self.one("SELECT gaps FROM boundary_sessions WHERE id=?", (session_id,))
        if not row:
            return
        gaps = json.loads(row["gaps"] or "[]")
        gaps.append({"start_s": round(max(0.0, start_s), 3), "end_s": round(max(0.0, end_s), 3), "reason": reason})
        self.run("UPDATE boundary_sessions SET gaps=? WHERE id=?", (_json(gaps), session_id))

    def boundary_test_start(self, camera_id: str, name: str | None, split: str = "development") -> dict[str, Any]:
        self.boundary_ensure_camera(camera_id)
        if name is not None and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 120):
            raise ValueError("test session name must be 1 to 120 characters")
        if split not in {"development", "held_out"}:
            raise ValueError("test session split must be development or held_out")
        session_id = f"tsess_{uuid.uuid4().hex}"
        now = utcnow()
        prior = self.one("SELECT desired_state FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        self.run("INSERT INTO boundary_sessions (id,camera_id,epoch,started_at,state,is_test,test_name,split,frozen_provenance) VALUES (?,?,?,?,?,?,?,?,?)",
                 (session_id, camera_id, 0, now, "requested", 1, name.strip() if name else None, split,
                  _json({"prior_desired_state": prior["desired_state"] if prior else "stopped"})))
        self.boundary_set_desired(camera_id, "running", session_id)
        return self.boundary_session(camera_id, session_id) or {}

    def boundary_test_stop(self, camera_id: str, session_id: str) -> None:
        row = self.one("SELECT is_test,frozen_provenance FROM boundary_sessions WHERE id=? AND camera_id=?", (session_id, camera_id))
        if not row or not row["is_test"]:
            raise ValueError("test session not found")
        previous = json.loads(row["frozen_provenance"] or "{}").get("prior_desired_state", "stopped")
        self.boundary_set_desired(camera_id, previous if previous in {"running", "stopped"} else "stopped")

    def boundary_expected_crossing(self, session_id: str, data: dict[str, Any], crossing_id: str | None = None) -> str:
        session = self.one("SELECT frozen_at,is_test FROM boundary_sessions WHERE id=?", (session_id,))
        if not session or not session["is_test"]:
            raise ValueError("test session not found")
        if session["frozen_at"]:
            raise ValueError("test session annotations are frozen")
        if not isinstance(data, dict) or set(data) != {"line_id", "start_s", "end_s", "direction"}:
            raise ValueError("expected crossing requires line_id, start_s, end_s, and direction")
        if not isinstance(data["line_id"], str) or not re.fullmatch(r"line_[A-Za-z0-9_-]{8,64}", data["line_id"]):
            raise ValueError("line id is invalid")
        try:
            start, end = float(data["start_s"]), float(data["end_s"])
        except (TypeError, ValueError):
            raise ValueError("expected crossing times are invalid")
        if not all(math.isfinite(value) and value >= 0 for value in (start, end)) or end < start:
            raise ValueError("expected crossing times are invalid")
        if data["direction"] not in {"a_to_b", "b_to_a", "either"}:
            raise ValueError("expected crossing direction is invalid")
        crossing_id = crossing_id or f"expected_{uuid.uuid4().hex}"
        # Ground-truth positives and ordinary-negative intervals must stay
        # disjoint. Endpoint contact is allowed; positive-duration overlap is
        # ambiguous and must be corrected before a frozen score is possible.
        overlap = self.one(
            "SELECT 1 FROM boundary_session_ordinary_intervals WHERE session_id=? AND start_s < ? AND end_s > ?",
            (session_id, end, start),
        )
        if overlap:
            raise ValueError("expected crossing overlaps an ordinary interval")
        self.run("INSERT INTO boundary_session_expected_crossings VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET line_id=excluded.line_id,start_s=excluded.start_s,end_s=excluded.end_s,direction=excluded.direction,source_observed_at_s=excluded.source_observed_at_s",
                 (crossing_id, session_id, data["line_id"], start, end, data["direction"], end))
        return crossing_id

    def boundary_ordinary_interval(self, session_id: str, data: dict[str, Any]) -> str:
        session = self.one("SELECT frozen_at,is_test FROM boundary_sessions WHERE id=?", (session_id,))
        if not session or not session["is_test"]:
            raise ValueError("test session not found")
        if session["frozen_at"]:
            raise ValueError("test session annotations are frozen")
        if not isinstance(data, dict) or set(data) != {"start_s", "end_s"}:
            raise ValueError("ordinary interval requires start_s and end_s")
        try:
            start, end = float(data["start_s"]), float(data["end_s"])
        except (TypeError, ValueError):
            raise ValueError("ordinary interval times are invalid")
        if not all(math.isfinite(value) and value >= 0 for value in (start, end)) or end <= start:
            raise ValueError("ordinary interval times are invalid")
        overlap = self.one(
            "SELECT 1 FROM boundary_session_expected_crossings WHERE session_id=? AND start_s < ? AND end_s > ?",
            (session_id, end, start),
        )
        if overlap:
            raise ValueError("ordinary interval overlaps an expected crossing")
        interval_id = f"ordinary_{uuid.uuid4().hex}"
        self.run("INSERT INTO boundary_session_ordinary_intervals VALUES (?,?,?,?)", (interval_id, session_id, start, end))
        return interval_id

    def boundary_freeze_test(self, session_id: str) -> None:
        row = self.one("SELECT is_test,state FROM boundary_sessions WHERE id=?", (session_id,))
        if not row or not row["is_test"]:
            raise ValueError("test session not found")
        if row["state"] in {"requested", "running"}:
            raise ValueError("test session recording is active")
        self.run("UPDATE boundary_sessions SET frozen_at=? WHERE id=? AND frozen_at IS NULL", (utcnow(), session_id))

    def _write_boundary_media(self, video_id: str, frames: list[bytes], frame_timestamps: list[float | None] | None = None) -> tuple[Path, Path, float]:
        """Encode a finite evidence segment while the collector owns the frames."""
        import cv2
        import numpy as np

        decoded: list[tuple[Any, float | None]] = []
        for index, frame in enumerate(frames):
            image = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is not None:
                timestamp = frame_timestamps[index] if frame_timestamps and index < len(frame_timestamps) else None
                decoded.append((image, timestamp))
        if not decoded:
            raise RuntimeError("boundary evidence frames could not be encoded")
        path = self.media / f"{video_id}.mp4"
        temporary = self.media / f"{video_id}.writing.mp4"
        height, width = decoded[0][0].shape[:2]
        output_fps = 10.0
        writer = cv2.VideoWriter(str(temporary), cv2.VideoWriter_fourcc(*"mp4v"), output_fps, (width, height))
        if not writer.isOpened():
            raise RuntimeError("boundary evidence video encoder is unavailable")
        try:
            valid_timestamps = [timestamp for _, timestamp in decoded]
            natural = all(isinstance(timestamp, (int, float)) and math.isfinite(timestamp) for timestamp in valid_timestamps)
            first_timestamp = float(valid_timestamps[0]) if natural else 0.0
            for index, (image, timestamp) in enumerate(decoded):
                if image.shape[:2] != (height, width):
                    image = cv2.resize(image, (width, height))
                if natural and index + 1 < len(decoded):
                    next_timestamp = float(decoded[index + 1][1])
                    repeats = max(1, round((next_timestamp - float(timestamp)) * output_fps))
                else:
                    repeats = 1
                for _ in range(repeats):
                    writer.write(image)
        finally:
            writer.release()
        if not temporary.is_file() or not temporary.stat().st_size:
            temporary.unlink(missing_ok=True)
            raise RuntimeError("boundary evidence video encoder produced no media")
        try:
            subprocess.run(["ffmpeg", "-y", "-i", str(temporary), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-movflags", "+faststart", str(path)], capture_output=True, check=True, timeout=30)
        except Exception as exc:
            temporary.unlink(missing_ok=True)
            raise RuntimeError("boundary evidence video could not be normalized for browser playback") from exc
        temporary.unlink(missing_ok=True)
        frame_path = self.frames / f"{video_id}.jpg"
        if not cv2.imwrite(str(frame_path), decoded[min(len(decoded) - 1, len(decoded) // 2)][0]):
            path.unlink(missing_ok=True)
            raise RuntimeError("boundary evidence frame could not be written")
        duration = ((float(decoded[-1][1]) - first_timestamp) + 1 / output_fps) if natural else len(decoded) / output_fps
        return path, frame_path, duration

    def create_boundary_test_segment(self, session_id: str, camera_id: str, start_s: float, end_s: float, frames: list[bytes]) -> str:
        video_id = f"boundary_test_{uuid.uuid4().hex}"
        path, frame, duration = self._write_boundary_media(video_id, frames)
        now = utcnow()
        try:
            with self.lock:
                conn = self.conn()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    insert_row(conn, "videos", video_row(
                        video_id, f"Boundary test evidence {camera_id}", now, duration=duration, status="done",
                        path=str(path), frame_path=str(frame), captured_at=now, tz="UTC"))
                    conn.execute("INSERT INTO video_sources (video_id,source_kind,camera_id,capture_session_id) VALUES (?,?,?,?)",
                                 (video_id, "boundary_test_capture", camera_id, session_id))
                    conn.execute("INSERT INTO boundary_test_segments VALUES (?,?,?,?,?)",
                                 (f"segment_{uuid.uuid4().hex}", session_id, video_id, start_s, end_s))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()
        except Exception:
            path.unlink(missing_ok=True)
            frame.unlink(missing_ok=True)
            raise
        return video_id

    def create_boundary_event(self, *, camera_id: str, session_id: str, epoch: int, sequence: int,
                              revision_id: str, crossing, pre_frames: list[bytes], post_frames: list[bytes],
                              tracker_model: str, evidence_partial: bool = False, media_timestamp_s: float | None = None,
                              pre_media_timestamps: list[float | None] | None = None,
                              post_media_timestamps: list[float | None] | None = None) -> str:
        event_id = uuid.uuid5(uuid.NAMESPACE_URL, f"boundary:{camera_id}:{session_id}:{epoch}:{sequence}:{crossing.line_id}:{crossing.track_id}").hex
        existing = self.one("SELECT 1 FROM boundary_event_provenance WHERE event_id=?", (event_id,))
        if existing:
            return event_id
        folder = self.boundary_evidence / event_id
        folder.mkdir(parents=True, exist_ok=True)
        refs = {"pre": [], "post": []}
        for kind, frames in (("pre", pre_frames), ("post", post_frames)):
            for index, frame in enumerate(frames):
                filename = f"{kind}-{index:03d}.jpg"
                path = folder / filename
                path.write_bytes(frame)
                refs[kind].append(filename)
        video_id = f"boundary_{event_id}"
        try:
            timestamps = (pre_media_timestamps or []) + (post_media_timestamps or [])
            video_path, frame_path, duration = self._write_boundary_media(video_id, pre_frames + post_frames, timestamps or None)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        observed = float(crossing.crossed_at)
        started = float(crossing.started_at)
        published = time.time()
        line = next((item for item in self.boundary_camera(camera_id)["lines"] if item["id"] == crossing.line_id), None)
        description = f"A tracked person crossed the configured line{(': ' + line['label']) if line else ''}."
        evidence = [f"Track {crossing.track_id} crossed the configured line in {crossing.direction} image direction."]
        with self.lock:
            conn = self.conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                captured_at = datetime.fromtimestamp(observed, timezone.utc).isoformat().replace("+00:00", "Z")
                now = utcnow()
                insert_row(conn, "videos", video_row(
                    video_id, f"Boundary evidence {camera_id}", now, duration=duration, status="done",
                    path=str(video_path), frame_path=str(frame_path), captured_at=captured_at, tz="UTC"), or_ignore=True)
                conn.execute("INSERT OR IGNORE INTO video_sources (video_id,source_kind,camera_id,capture_session_id) VALUES (?,?,?,?)",
                             (video_id, "boundary_collector", camera_id, session_id))
                evidence_timestamps = [value for value in timestamps if isinstance(value, (int, float)) and math.isfinite(value)]
                if media_timestamp_s is not None and evidence_timestamps:
                    crossing_offset = min(duration, max(0.0, media_timestamp_s - evidence_timestamps[0]))
                else:
                    crossing_offset = min(duration, max(0.0, (len(pre_frames) - 1) / 10.0))
                transition_s = max(0.0, observed - started)
                transition_start = max(0.0, crossing_offset - transition_s)
                insert_row(conn, "events", {
                    "id": event_id, "video_id": video_id, "start_s": transition_start, "end_s": crossing_offset,
                    "action": "boundary_entry", "description": description, "evidence": _json(evidence),
                    "uncertainty": "Review the pre- and post-crossing frames; direction uses the approved image-plane line.",
                    "track_ids": _json([crossing.track_id]), "review_status": "unreviewed", "pinned": 0, "correction": "",
                    "clip_path": str(video_path), "model": tracker_model, "config_version": "boundary-pilot-v1"}, or_ignore=True)
                conn.execute("INSERT OR IGNORE INTO boundary_event_provenance VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (event_id, camera_id, session_id, epoch, sequence, revision_id, crossing.line_id, crossing.track_id,
                              crossing.direction, started, observed, published, None, _json(refs["pre"]), _json(refs["post"]), tracker_model,
                              int(evidence_partial), media_timestamp_s,
                              _json({"pre": pre_media_timestamps or [], "post": post_media_timestamps or []})))
                # The alert row is written with the event, before and independent of enrichment.
                insert_row(conn, "outbox", {
                    "id": uuid.uuid4().hex, "event_id": event_id, "created_at": now, "status": "pending_integration",
                    "action": f"boundary_entry ({crossing.direction})", "kind": "candidate", "camera_id": camera_id,
                }, or_ignore=True)
                if enrich_crossings_enabled():
                    conn.execute("UPDATE events SET enrichment_status='queued' WHERE id=?", (event_id,))
                    # jobs.video_id has no FK; enrich jobs store the bare event id there. It never
                    # matches a videos.id (boundary videos are `boundary_<event_id>`), and type='enrich'
                    # keeps them out of every type='analysis' video/job query.
                    insert_row(conn, "jobs", {**job_row(uuid.uuid4().hex, event_id, now, "enrich"), "kind": "enrich"})
                conn.commit()
            except Exception:
                conn.rollback()
                shutil.rmtree(folder, ignore_errors=True)
                video_path.unlink(missing_ok=True)
                frame_path.unlink(missing_ok=True)
                raise
            finally:
                conn.close()
        return event_id

    def boundary_event_provenance(self, event_id: str) -> dict[str, Any] | None:
        row = self.one("SELECT * FROM boundary_event_provenance WHERE event_id=?", (event_id,))
        if not row:
            return None
        value = dict(row)
        source_kind, replay_asset_id = self._boundary_source_identity(row["view_revision_id"])
        # This is tied to the immutable approved revision that produced the
        # event, never the camera's current selected source.
        value["source_kind"] = source_kind
        value["replay_asset_id"] = replay_asset_id
        value["pre_frames"] = [f"/api/cameras/{row['camera_id']}/events/{event_id}/evidence/{name}" for name in json.loads(row["pre_frames"])]
        value["post_frames"] = [f"/api/cameras/{row['camera_id']}/events/{event_id}/evidence/{name}" for name in json.loads(row["post_frames"])]
        return value

    def boundary_ack_rendered(self, camera_id: str, event_id: str) -> dict[str, Any] | None:
        now = time.time()
        self.run("UPDATE boundary_event_provenance SET dashboard_render_ack_received_at_s=coalesce(dashboard_render_ack_received_at_s,?) WHERE event_id=? AND camera_id=?",
                 (now, event_id, camera_id))
        row = self.one("SELECT 1 FROM boundary_event_provenance WHERE event_id=? AND camera_id=?", (event_id, camera_id))
        return self.boundary_event_provenance(event_id) if row else None

    def boundary_session(self, camera_id: str, session_id: str) -> dict[str, Any] | None:
        row = self.one("SELECT * FROM boundary_sessions WHERE id=? AND camera_id=?", (session_id, camera_id))
        if not row:
            return None
        expected = self.all("SELECT * FROM boundary_session_expected_crossings WHERE session_id=? ORDER BY start_s", (session_id,))
        ordinary = self.all("SELECT * FROM boundary_session_ordinary_intervals WHERE session_id=? ORDER BY start_s", (session_id,))
        segments = self.all("SELECT * FROM boundary_test_segments WHERE session_id=? ORDER BY start_s", (session_id,))
        provenance = self.all(
            "SELECT p.*,e.review_status FROM boundary_event_provenance p JOIN events e ON e.id=p.event_id "
            "WHERE p.session_id=? ORDER BY p.source_observed_at_s", (session_id,)
        )
        expected_crossings = [{"id": item["id"], "line_id": item["line_id"], "start_s": item["start_s"],
                               "end_s": item["end_s"], "direction": item["direction"],
                               "source_observed_at_s": item["source_observed_at_s"]} for item in expected]
        try:
            session_epoch_s = datetime.fromisoformat(row["started_at"]).timestamp()
        except (AttributeError, ValueError):
            session_epoch_s = 0.0
        alerts = []
        for item in provenance:
            start_s = max(0.0, item["source_started_at_s"] - session_epoch_s)
            end_s = max(0.0, item["source_observed_at_s"] - session_epoch_s)
            ordinary_overlap = any(start_s < interval["end_s"] and end_s > interval["start_s"] for interval in ordinary)
            alerts.append({"id": item["event_id"], "start_s": start_s, "end_s": end_s,
                           "direction": item["direction"], "status": item["review_status"],
                           "exposure": "ordinary" if ordinary_overlap else "boundary_line_crossing",
                           "source_observed_at_s": item["source_observed_at_s"], "published_at_s": item["published_at_s"],
                           "dashboard_render_ack_received_at_s": item["dashboard_render_ack_received_at_s"],
                           "evidence_partial": bool(item["evidence_partial"]),
                           "media_timestamp_s": item["media_timestamp_s"]})
        covered = sorted((item["start_s"], item["end_s"]) for item in segments)
        merged: list[tuple[float, float]] = []
        for start, end in covered:
            if end <= start:
                continue
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        exposure = 0.0
        for interval in ordinary:
            for start, end in merged:
                exposure += max(0.0, min(end, interval["end_s"]) - max(start, interval["start_s"]))
        return {"schema_version": 1, "id": row["id"], "session_id": row["id"], "camera_id": row["camera_id"], "name": row["test_name"], "split": row["split"], "is_test": bool(row["is_test"]),
                "frozen_at": row["frozen_at"], "started_at": row["started_at"],
                "ended_at": row["ended_at"], "state": row["state"], "epoch": row["epoch"],
                "view_revision_id": row["view_revision_id"], "expected_crossings": expected_crossings,
                "staged_crossings": expected_crossings, "ordinary_intervals": [dict(item) for item in ordinary],
                "segments": [{"id": item["id"], "start_s": item["start_s"], "end_s": item["end_s"],
                              "video_id": item["video_id"], "video_url": f"/api/videos/{item['video_id']}"} for item in segments], "alerts": alerts,
                "gaps": json.loads(row["gaps"] or "[]"), "ordinary_exposure_s": exposure if ordinary and merged else None,
                "frozen_provenance": json.loads(row["frozen_provenance"] or "{}")}

    def boundary_sessions(self, camera_id: str) -> list[dict[str, Any]]:
        validate_camera_id(camera_id)
        rows = self.all("SELECT id FROM boundary_sessions WHERE camera_id=? ORDER BY started_at DESC", (camera_id,))
        return [session for row in rows if (session := self.boundary_session(camera_id, row["id"]))]

    def cleanup_boundary_retention(self, *, now: datetime | None = None, retention_days: int | None = None) -> dict[str, int]:
        if retention_days is None:
            retention_days = boundary_retention_days()
        if retention_days < 1:
            raise ValueError("retention_days must be positive")
        current = now or datetime.now(timezone.utc)
        cutoff = (current - timedelta(days=retention_days)).isoformat().replace("+00:00", "Z")
        removed_events = removed_sessions = 0
        rows = self.all("SELECT id,camera_id,state FROM boundary_sessions WHERE ended_at IS NOT NULL AND ended_at < ?", (cutoff,))
        for row in rows:
            provenance = self.all("SELECT event_id FROM boundary_event_provenance WHERE session_id=?", (row["id"],))
            for item in provenance:
                event_id = item["event_id"]
                event = self.one("SELECT video_id,pinned FROM events WHERE id=?", (event_id,))
                # Pinning is the explicit exception. A confirmation/correction
                # remains auditable after expiry, but does not retain footage.
                if event and not event["pinned"]:
                    media = self.media / f"{event['video_id']}.mp4"
                    if media.exists():
                        removed_events += 1
                    self.run("UPDATE videos SET status='evicted',error='boundary retention expired' WHERE id=?", (event["video_id"],))
                    media.unlink(missing_ok=True)
                    (self.frames / f"{event['video_id']}.jpg").unlink(missing_ok=True)
                    evidence = self.boundary_evidence / event_id
                    if evidence.parent == self.boundary_evidence:
                        shutil.rmtree(evidence, ignore_errors=True)
            segments = self.all("SELECT video_id FROM boundary_test_segments WHERE session_id=?", (row["id"],))
            for segment in segments:
                video_id = segment["video_id"]
                self.run("UPDATE videos SET status='evicted',error='boundary retention expired' WHERE id=?", (video_id,))
                (self.media / f"{video_id}.mp4").unlink(missing_ok=True)
                (self.frames / f"{video_id}.jpg").unlink(missing_ok=True)
            # Keep the annotation/result provenance and video rows as audit
            # metadata. Their `evicted` state makes the expired media explicit.
            if row["state"] != "expired":
                self.run("UPDATE boundary_sessions SET state='expired' WHERE id=?", (row["id"],))
                removed_sessions += 1
        return {"events": removed_events, "sessions": removed_sessions}


def boundary_retention_days() -> int:
    """BEHAVIOR_BOUNDARY_RETENTION_DAYS, default 7, clamped to 1-365."""
    try:
        days = int(os.getenv("BEHAVIOR_BOUNDARY_RETENTION_DAYS", "7"))
    except ValueError:
        days = 7
    return max(1, min(365, days))


def retention_status() -> dict[str, Any]:
    return {"boundary_days": boundary_retention_days(),
            "upload_policy": "storage-pressure, protects confirmed and pinned"}


def _age_text(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds} s" if seconds < 120 else f"{seconds // 60} min" if seconds < 7200 else f"{seconds // 3600} h"


def camera_health(camera: dict[str, Any], *, source_configured: bool, last_event_at: str | None = None,
                  unreviewed: int = 0, now: datetime | None = None) -> dict[str, Any]:
    """Single health model for a boundary camera (API now, alerts later).

    health: active | stale | offline | not_configured.
    """
    collector = camera["collector"]
    view_valid = bool(camera.get("active_revision_id"))
    beat = collector.get("last_heartbeat_at")
    if not source_configured or not view_valid:
        health, reason = "not_configured", ("No camera source configured" if not source_configured else "No approved view yet")
    elif camera["desired_state"] == "stopped":
        health, reason = "offline", "Collector is stopped"
    elif not beat:
        health, reason = "offline", "Collector has not reported"
    elif collector.get("heartbeat_stale"):
        try:
            age = ((now or datetime.now(timezone.utc)) - datetime.fromisoformat(beat)).total_seconds()
            health, reason = "stale", f"No report for {_age_text(max(age, 0))}"
        except ValueError:
            health, reason = "stale", "Last report time is unreadable"
    else:
        health, reason = "active", "Collector is reporting"
    return {"id": camera["id"], "name": camera["name"], "health": health, "reason": reason,
            "desired_state": camera["desired_state"], "collector_state": collector.get("state"),
            "last_heartbeat_at": beat, "last_event_at": last_event_at, "unreviewed_count": unreviewed,
            "view_valid": view_valid, "source_configured": bool(source_configured)}
