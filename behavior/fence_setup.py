"""Experimental, human-approved fence setup API.

Fence proposals remain configuration drafts until a reviewer supplies protected
side and direction and explicitly approves them. This module never starts a
collector or enables production detection.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, jsonify, request, render_template

from .common import MAX_LABEL_CHARS
from .fence_geometry import validate_fences


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def _quad(points):
    if not isinstance(points, list) or len(points) != 4:
        raise ValueError("fence proposal quad must contain four points")
    out = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError("fence proposal points must be pairs")
        x, y = float(point[0]), float(point[1])
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("fence proposal coordinates must be normalized")
        out.append([x, y])
    crosses = [(out[(i + 1) % 4][0] - out[i][0]) * (out[(i + 2) % 4][1] - out[(i + 1) % 4][1]) -
               (out[(i + 1) % 4][1] - out[i][1]) * (out[(i + 2) % 4][0] - out[(i + 1) % 4][0]) for i in range(4)]
    if any(abs(c) < 1e-9 for c in crosses) or not (all(c > 0 for c in crosses) or all(c < 0 for c in crosses)):
        raise ValueError("fence proposal quad must be non-degenerate and convex")
    return out


def _row(row):
    geometry = json.loads(row["geometry_json"])
    return {"id": row["id"], "camera_id": row["camera_id"],
            "reference_revision_id": row["reference_revision_id"],
            "geometry": geometry, "status": row["status"],
            "created_at": row["created_at"], "approved_at": row["approved_at"]}


def register_fence_setup(app, store, worker=None):
    """Register experimental fence setup routes and create only its own table."""
    store.run("""CREATE TABLE IF NOT EXISTS boundary_fence_revisions (
        id TEXT PRIMARY KEY, camera_id TEXT NOT NULL, reference_revision_id TEXT NOT NULL,
        geometry_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('proposed','approved')),
        created_at TEXT NOT NULL, approved_at TEXT)""")
    bp = Blueprint("fence_setup", __name__)

    @bp.get("/cameras/<camera_id>/fences/setup")
    def setup_page(camera_id):
        if not store.one("SELECT 1 FROM boundary_cameras WHERE camera_id=?", (camera_id,)):
            return _error("camera not found", 404)
        return render_template("fence_setup.html", camera_id=camera_id)

    def camera_revision(camera_id, revision_id):
        return store.one("SELECT * FROM boundary_view_revisions WHERE id=? AND camera_id=?", (revision_id, camera_id))

    @bp.get("/api/cameras/<camera_id>/fences")
    def fences(camera_id):
        camera = store.one("SELECT * FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        if not camera:
            return _error("camera not found", 404)
        rows = [_row(r) for r in store.all("SELECT * FROM boundary_fence_revisions WHERE camera_id=? ORDER BY created_at DESC", (camera_id,))]
        current_ref = camera["active_revision_id"]
        calibrated = camera["calibration_state"] == "calibrated"
        for item in rows:
            item["current"] = item["reference_revision_id"] == current_ref
            item["needs_approval"] = not (item["status"] == "approved" and item["current"] and calibrated)
        approved = next((x for x in rows if x["status"] == "approved" and x["current"] and calibrated), None)
        return jsonify({"experimental": True, "current": approved, "proposals": rows,
                        "reference_revision_id": current_ref})

    @bp.post("/api/cameras/<camera_id>/fences/propose")
    def propose(camera_id):
        data = request.get_json(silent=True)
        try:
            if not isinstance(data, dict) or set(data) != {"reference_revision_id", "fences"}:
                raise ValueError("proposal requires reference_revision_id and fences")
            ref = data["reference_revision_id"]
            if not isinstance(ref, str) or not ref:
                raise ValueError("reference_revision_id must be a string")
            if not camera_revision(camera_id, ref):
                return _error("reference revision not found for camera", 404)
            geometry = validate_fences(data["fences"])
            if any(len(f["id"]) > MAX_LABEL_CHARS or len(f["label"]) > MAX_LABEL_CHARS for f in geometry):
                raise ValueError(f"fence id and label must be at most {MAX_LABEL_CHARS} characters")
        except (TypeError, ValueError) as exc:
            return _error(str(exc))
        ident = "fence_" + uuid.uuid4().hex
        store.run("INSERT INTO boundary_fence_revisions VALUES (?,?,?,?,?,?,?)",
                  (ident, camera_id, ref, json.dumps(geometry, separators=(",", ":")), "proposed", _now(), None))
        return jsonify(_row(store.one("SELECT * FROM boundary_fence_revisions WHERE id=?", (ident,)))), 201

    @bp.post("/api/cameras/<camera_id>/fences/<fence_id>/approve")
    def approve(camera_id, fence_id):
        with store.lock:
            conn = store.conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT * FROM boundary_fence_revisions WHERE id=? AND camera_id=?", (fence_id, camera_id)).fetchone()
                camera = conn.execute("SELECT * FROM boundary_cameras WHERE camera_id=?", (camera_id,)).fetchone()
                if not row or not camera:
                    conn.rollback(); return _error("fence proposal not found", 404)
                if row["status"] != "proposed":
                    conn.rollback(); return _error("fence proposal is not pending", 409)
                parent = conn.execute("SELECT * FROM boundary_view_revisions WHERE id=? AND camera_id=?", (row["reference_revision_id"], camera_id)).fetchone()
                latest = conn.execute("SELECT id FROM boundary_view_revisions WHERE camera_id=? ORDER BY revision DESC LIMIT 1", (camera_id,)).fetchone()
                source = conn.execute("SELECT source_kind,replay_asset_id FROM boundary_source_references WHERE resource_kind='revision' AND resource_id=?", (row["reference_revision_id"],)).fetchone()
                source_ok = source is not None and (source["source_kind"], source["replay_asset_id"]) == (camera["source_kind"], camera["replay_asset_id"])
                if not parent or not latest or latest["id"] != row["reference_revision_id"] or not source_ok:
                    conn.rollback(); return _error("fence reference is not the latest current camera revision", 409)
                now = _now()
                conn.execute("UPDATE boundary_view_revisions SET status='approved',approved_at=? WHERE id=?", (now, row["reference_revision_id"]))
                conn.execute("UPDATE boundary_cameras SET active_revision_id=?,calibration_state='calibrated',desired_state='stopped',desired_updated_at=?,updated_at=? WHERE camera_id=?",
                             (row["reference_revision_id"], now, now, camera_id))
                conn.execute("UPDATE boundary_fence_revisions SET status='approved',approved_at=? WHERE id=?", (now, fence_id))
                conn.commit()
            finally:
                conn.close()
        return jsonify(_row(store.one("SELECT * FROM boundary_fence_revisions WHERE id=?", (fence_id,))))

    @bp.post("/api/cameras/<camera_id>/fences/suggest")
    def suggest(camera_id):
        camera = store.one("SELECT * FROM boundary_cameras WHERE camera_id=?", (camera_id,))
        if not camera:
            return _error("camera has no reference revision", 409)
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            return _error("suggestion body must be an object", 400)
        requested_ref = data.get("reference_revision_id")
        if requested_ref is not None and (not isinstance(requested_ref, str) or not requested_ref):
            return _error("reference_revision_id must be a string", 400)
        ref = requested_ref or camera["active_revision_id"]
        if not ref:
            latest = store.one("SELECT id FROM boundary_view_revisions WHERE camera_id=? ORDER BY revision DESC LIMIT 1", (camera_id,))
            ref = latest["id"] if latest else None
        if not ref:
            return _error("camera has no reference revision", 409)
        if requested_ref and not camera_revision(camera_id, requested_ref):
            return _error("reference revision not found for camera", 404)
        revision = camera_revision(camera_id, ref)
        if not revision or not Path(revision["image_path"]).is_file():
            return _error("reference image unavailable", 404)
        if worker is None or not getattr(worker, "analyzer", None) or not hasattr(worker.analyzer, "suggest_scene"):
            return _error("scene suggestion is unavailable", 503)
        lock = getattr(worker, "model_lock", None)
        acquired = lock.acquire(blocking=False) if lock else True
        if not acquired:
            return _error("scene suggestion is busy", 409)
        try:
            regions = worker.analyzer.suggest_scene(Path(revision["image_path"]))
        except Exception:
            logging.getLogger(__name__).exception("fence scene suggestion failed")
            return _error("scene suggestion failed", 502)
        finally:
            if lock: lock.release()
        drafts = []
        try:
            for region in regions if isinstance(regions, list) else []:
                if not isinstance(region, dict) or region.get("kind") != "fence":
                    continue
                quad = _quad(region.get("points"))
                drafts.append({"id": region.get("id") or "draft-" + uuid.uuid4().hex[:8],
                               "label": str(region.get("label") or "suggested fence"), "quad": quad,
                               "status": "unresolved", "requires": ["protected_side", "direction"]})
        except (TypeError, ValueError):
            # Invalid model regions are discarded; no geometry semantics are invented.
            pass
        proposal = {"reference_revision_id": ref, "fences": drafts, "status": "proposed", "experimental": True}
        return jsonify(proposal), 200

    app.register_blueprint(bp)
    return bp
