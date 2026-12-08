"""Upload, review, camera chunk, outbox and system routes."""

from __future__ import annotations

import logging
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request, send_file
from werkzeug.utils import secure_filename

from .analyzer import inference_health
from .alerts import alerts_status
from .boundary import CameraSecrets
from .capture import CameraAdmissionFull, CameraQueue, validate_camera_id, validate_chunk_id, validate_session_id
from .common import (FFMPEG_TIMEOUT_S, MAX_FREE_TEXT_CHARS, MAX_LABEL_CHARS, _json, _valid_scene, event_obj,
                     insert_row, job_row, json_error, utcnow, video_row)
from .routes_boundary import boundary_payload
from .store import Store
from .store_boundary import retention_status
from .worker import BehaviorWorker, config_version


ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
MAX_CAMERA_CHUNK_BYTES = 128 * 1024 * 1024
MAX_CAMERA_MULTIPART_OVERHEAD_BYTES = 128 * 1024
log = logging.getLogger(__name__)


def grab_frame(path: Path, frame: Path, duration: float) -> None:
    """Write a representative still; the command takes no user-controlled strings."""
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-ss", str(min(duration / 2, 2)), "-i", str(path), "-frames:v", "1", str(frame)],
            capture_output=True, timeout=FFMPEG_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        # The still is best effort, like a non-zero ffmpeg exit above.
        log.warning("frame grab timed out for %s", path.name)


def queue_job(store: Store, video_id: str, job_type: str) -> str:
    job_id = uuid.uuid4().hex
    store.insert("jobs", job_row(job_id, video_id, utcnow(), job_type))
    return job_id


def create_video_job(store: Store, *, vid: str, name: str, path: Path, frame: Path, duration: float,
                     captured_at: str | None = None, tz: str | None = None, camera_queue: CameraQueue | None = None,
                     camera_id: str | None = None, session_id: str | None = None,
                     chunk_id: str | None = None) -> tuple[str, str, bool]:
    """Insert a queued video and its analysis job; camera chunks go through the capacity-checked queue."""
    now = utcnow()
    video = video_row(vid, name, now, duration=duration, status="queued", path=str(path), frame_path=str(frame),
                      captured_at=captured_at, tz=tz)
    job = job_row(uuid.uuid4().hex, vid, now)
    if camera_queue is not None:
        return camera_queue.admit(video=video, job=job, camera_id=camera_id, session_id=session_id,
                                  chunk_id=chunk_id, received_at=now)
    with store.lock:
        conn = store.conn()
        try:
            insert_row(conn, "videos", video)
            insert_row(conn, "jobs", job)
            conn.commit()
            store.notify_job()
        finally:
            conn.close()
    return vid, job["id"], False


def register_review_routes(bp: Blueprint, store: Store, worker: BehaviorWorker, camera_queue: CameraQueue,
                           boundary_secrets: CameraSecrets) -> None:

    def detail(vid):
        v = store.one("SELECT * FROM videos WHERE id=?", (vid,))
        if not v:
            return None
        j = store.one(
            "SELECT * FROM jobs WHERE video_id=? AND type='analysis' ORDER BY created_at DESC LIMIT 1",
            (vid,),
        )
        es = store.all("SELECT * FROM events WHERE video_id=? ORDER BY start_s", (vid,))
        return {
            "video": store.video(v),
            "job": store.job(j) if j else None,
            "events": [event_obj(x) for x in es],
            "scene": store.scene(v),
        }

    @bp.post("/api/videos")
    def upload():
        state = store.cleanup()
        if state["paused"]:
            return json_error(state["message"], 507)
        f = request.files.get("video")
        if not f or not f.filename:
            return json_error("video is required")
        name = secure_filename(f.filename)
        ext = Path(name).suffix.lower()
        if not name or ext not in ALLOWED_EXTENSIONS:
            return json_error("unsupported video type")
        captured = request.form.get("captured_at") or None
        tz = request.form.get("timezone") or None
        if captured:
            try:
                d = datetime.fromisoformat(captured)
                if d.tzinfo is None:
                    raise ValueError()
                captured = d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            except ValueError:
                return json_error("captured_at must be ISO8601 with offset")
        if tz:
            try:
                ZoneInfo(tz)
            except Exception:
                return json_error("invalid timezone")
        vid = uuid.uuid4().hex
        path = store.media / f"{vid}.source{ext}"
        f.save(path)
        if path.stat().st_size > MAX_UPLOAD_BYTES:
            path.unlink(missing_ok=True)
            return json_error("video too large", 413)
        try:
            duration = worker.analyzer.metadata(path)
        except Exception:
            path.unlink(missing_ok=True)
            log.warning("upload metadata probe failed", exc_info=True)
            return json_error("invalid video")
        frame = store.frames / f"{vid}.jpg"
        grab_frame(path, frame, duration)
        _, jid, _ = create_video_job(
            store, vid=vid, name=name, path=path, frame=frame, duration=duration, captured_at=captured, tz=tz
        )
        return jsonify(
            {
                "video": store.video(
                    store.one("SELECT * FROM videos WHERE id=?", (vid,))
                ),
                "job": store.job(store.one("SELECT * FROM jobs WHERE id=?", (jid,))),
            }
        ), 202

    @bp.post("/api/cameras/<camera_id>/chunks")
    def camera_chunk(camera_id):
        """Receive one finite, video-only browser chunk and reserve its job atomically."""
        camera_id = validate_camera_id(camera_id)
        content_length = request.content_length
        if content_length is not None and content_length > MAX_CAMERA_CHUNK_BYTES + MAX_CAMERA_MULTIPART_OVERHEAD_BYTES:
            return json_error("camera chunk too large", 413)
        session_id = validate_session_id(request.form.get("capture_session_id"))
        chunk_id = validate_chunk_id(request.form.get("chunk_id"))
        existing = camera_queue.receipt(camera_id, session_id, chunk_id)
        if existing:
            return jsonify({
                "video": store.video(store.one("SELECT * FROM videos WHERE id=?", (existing["video_id"],))),
                "job": store.job(store.one("SELECT * FROM jobs WHERE id=?", (existing["job_id"],))),
                "camera": store.camera(camera_id),
                "duplicate": True,
            }), 202
        state = store.cleanup()
        if state["paused"]:
            return json_error(state["message"], 507)
        f = request.files.get("video")
        if not f or not f.filename:
            return json_error("video is required")
        ext = Path(secure_filename(f.filename)).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            return json_error("unsupported video type")
        vid = uuid.uuid4().hex
        path = store.media / f"{vid}.source{ext}"
        frame = store.frames / f"{vid}.jpg"
        try:
            copied = 0
            with path.open("wb") as output:
                while block := f.stream.read(64 * 1024):
                    copied += len(block)
                    if copied > MAX_CAMERA_CHUNK_BYTES:
                        return json_error("camera chunk too large", 413)
                    output.write(block)
            duration = worker.analyzer.metadata(path)
            grab_frame(path, frame, duration)
            try:
                persisted_video_id, persisted_job_id, duplicate = create_video_job(
                    store, vid=vid, name=f"Camera {camera_id} chunk", path=path, frame=frame, duration=duration,
                    camera_queue=camera_queue, camera_id=camera_id, session_id=session_id, chunk_id=chunk_id,
                )
            except CameraAdmissionFull as exc:
                response = jsonify({
                    "error": "Camera analysis queue is full; capture is paused until a slot is available.",
                    "retry_after_s": exc.retry_after,
                    "scope": exc.scope,
                })
                response.status_code = 429
                response.headers["Retry-After"] = str(exc.retry_after)
                return response
            return jsonify({
                "video": store.video(store.one("SELECT * FROM videos WHERE id=?", (persisted_video_id,))),
                "job": store.job(store.one("SELECT * FROM jobs WHERE id=?", (persisted_job_id,))),
                "camera": store.camera(camera_id),
                "duplicate": duplicate,
            }), 202
        except Exception:
            log.warning("camera chunk ingest failed", exc_info=True)
            return json_error("invalid camera video")
        finally:
            # Only a successfully admitted record owns its source and frame.
            if not store.one("SELECT 1 FROM videos WHERE id=?", (vid,)):
                path.unlink(missing_ok=True)
                frame.unlink(missing_ok=True)

    @bp.get("/api/cameras/<camera_id>")
    def camera_status(camera_id):
        camera_id = validate_camera_id(camera_id)
        pilot = boundary_payload(store, boundary_secrets, camera_id)
        if pilot:
            return jsonify(pilot)
        camera = store.camera(camera_id)
        return jsonify({"camera": camera}) if camera else json_error("camera not found", 404)

    @bp.get("/api/videos")
    def videos():
        return jsonify(
            {
                "videos": [
                    store.video(r)
                    for r in store.all("SELECT * FROM videos ORDER BY created_at DESC")
                ]
            }
        )

    @bp.get("/api/videos/<vid>")
    def get_video(vid):
        d = detail(vid)
        return jsonify(d) if d else json_error("video not found", 404)

    @bp.get("/api/videos/<vid>/media")
    def media(vid):
        # Hold the same lock as cleanup through send_file's path open.  Its response
        # retains the descriptor, so a later eviction cannot invalidate playback.
        with store.lock:
            v = store.one("SELECT * FROM videos WHERE id=?", (vid,))
            if not v or v["status"] == "evicted" or not Path(v["path"]).is_file():
                return json_error("media not found", 404)
            if Path(v["path"]).name != f"{vid}.mp4":
                return json_error("media is preparing", 409)
            return send_file(Path(v["path"]).resolve(), conditional=True, mimetype="video/mp4")

    @bp.get("/api/videos/<vid>/frame")
    def frame(vid):
        v = store.one("SELECT * FROM videos WHERE id=?", (vid,))
        if not v or not v["frame_path"] or not Path(v["frame_path"]).is_file():
            return json_error("frame not found", 404)
        return send_file(Path(v["frame_path"]).resolve(), mimetype="image/jpeg")

    @bp.post("/api/videos/<vid>/cancel")
    def cancel(vid):
        if not store.one("SELECT 1 FROM videos WHERE id=?", (vid,)):
            return json_error("video not found", 404)
        store.run(
            "UPDATE jobs SET cancelled=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,stage=CASE WHEN status='queued' THEN 'cancelled' ELSE stage END,updated_at=? WHERE video_id=? AND status IN ('queued','processing')",
            (utcnow(), vid),
        )
        store.run(
            "UPDATE videos SET status='cancelled' WHERE id=? AND status='queued' AND EXISTS (SELECT 1 FROM jobs WHERE video_id=? AND type='analysis' AND status='cancelled')",
            (vid, vid),
        )
        return jsonify(detail(vid))

    @bp.post("/api/videos/<vid>/analyze")
    def analyze(vid):
        v = store.one("SELECT * FROM videos WHERE id=?", (vid,))
        if not v:
            return json_error("video not found", 404)
        source = store.one("SELECT source_kind FROM video_sources WHERE video_id=?", (vid,))
        if source and source["source_kind"] in {"boundary_collector", "boundary_test_capture"}:
            return json_error("boundary collector evidence is reviewed as recorded and is not sent to VLM reanalysis", 409)
        if store.one(
            "SELECT 1 FROM events WHERE video_id=? AND (pinned=1 OR review_status='confirmed' OR correction<>'')",
            (vid,),
        ):
            return json_error("protected events prevent reanalysis", 409)
        if store.one(
            "SELECT 1 FROM jobs WHERE video_id=? AND type='analysis' AND status IN ('queued','processing')",
            (vid,),
        ):
            return json_error("analysis already active", 409)
        store.run(
            "DELETE FROM outbox WHERE event_id IN (SELECT id FROM events WHERE video_id=?)",
            (vid,),
        )
        store.run("DELETE FROM events WHERE video_id=?", (vid,))
        jid = queue_job(store, vid, "analysis")
        return jsonify(
            {"job": store.job(store.one("SELECT * FROM jobs WHERE id=?", (jid,)))}
        ), 202

    @bp.post("/api/videos/<vid>/scene/suggest")
    def scene_suggest(vid):
        v = store.one("SELECT * FROM videos WHERE id=?", (vid,))
        if not v:
            return json_error("video not found", 404)
        if v["scene_status"] in ("queued", "processing"):
            return json_error("scene suggestion already active", 409)
        store.run(
            "UPDATE videos SET scene_status='queued',scene_error=NULL WHERE id=?",
            (vid,),
        )
        jid = queue_job(store, vid, "scene")
        return jsonify(
            {"job": store.job(store.one("SELECT * FROM jobs WHERE id=?", (jid,)))}
        ), 202

    @bp.put("/api/videos/<vid>/scene")
    def scene_put(vid):
        v = store.one("SELECT * FROM videos WHERE id=?", (vid,))
        if not v:
            return json_error("video not found", 404)
        data = request.get_json(silent=True)
        try:
            regions, schedule = _valid_scene(data)
        except ValueError as e:
            return json_error(str(e))
        if any(len(r["id"]) > MAX_LABEL_CHARS or len(r["label"]) > MAX_LABEL_CHARS for r in regions):
            return json_error(f"region id and label must be at most {MAX_LABEL_CHARS} characters")
        store.run(
            "UPDATE videos SET scene_status=?,scene_approved=?,regions=?,schedule=?,scene_error=NULL,scene_version=scene_version+1 WHERE id=?",
            (
                "approved" if data["approved"] else "suggested",
                int(data["approved"]),
                _json(regions),
                _json(schedule) if schedule else None,
                vid,
            ),
        )
        return jsonify(
            store.scene(store.one("SELECT * FROM videos WHERE id=?", (vid,)))
        )

    @bp.patch("/api/events/<eid>")
    def event_patch(eid):
        e = store.one("SELECT * FROM events WHERE id=?", (eid,))
        if not e:
            return json_error("event not found", 404)
        data = request.get_json(silent=True)
        allowed = {"review_status", "pinned", "correction"}
        if not isinstance(data, dict) or any(k not in allowed for k in data):
            return json_error("invalid event update")
        if "review_status" in data and data["review_status"] not in {
            "unreviewed",
            "confirmed",
            "dismissed",
        }:
            return json_error("invalid review_status")
        if "pinned" in data and not isinstance(data["pinned"], bool):
            return json_error("pinned must be boolean")
        if "correction" in data and not isinstance(data["correction"], str):
            return json_error("correction must be string")
        if len(data.get("correction", "")) > MAX_FREE_TEXT_CHARS:
            return json_error(f"correction must be at most {MAX_FREE_TEXT_CHARS} characters")
        if data:
            store.run(
                "UPDATE events SET "
                + ", ".join(f"{k}=?" for k in data)
                + " WHERE id=?",
                (*data.values(), eid),
            )
        return jsonify(event_obj(store.one("SELECT * FROM events WHERE id=?", (eid,))))

    @bp.get("/api/events/<eid>/clip")
    def clip(eid):
        e = store.one("SELECT * FROM events WHERE id=?", (eid,))
        if not e or not e["clip_path"] or not Path(e["clip_path"]).is_file():
            return json_error("clip not found", 404)
        return send_file(Path(e["clip_path"]).resolve(), conditional=True)

    @bp.get("/api/outbox")
    def outbox():
        return jsonify(
            {
                "items": [
                    dict(r)
                    for r in store.all("SELECT id,event_id,created_at,status,action,attempts,sent_at,last_error,kind,camera_id "
                                       "FROM outbox ORDER BY created_at DESC")
                ]
            }
        )

    @bp.post("/api/outbox/test")
    def outbox_test():
        sender = current_app.config.get("BEHAVIOR_ALERTS")
        if not sender or not sender.configured:
            return json_error("no alert channel configured", 400)
        result = sender.send_test()
        return jsonify(result), (200 if result["ok"] else 502)

    @bp.get("/api/system")
    def system():
        # Read-only: eviction runs on upload/chunk admission and periodically in the worker.
        last = getattr(worker, "storage", None) or {"paused": False, "message": ""}
        return jsonify(
            {
                "storage": {**store.system(), "paused": last["paused"], "message": last["message"]},
                "worker": {"alive": bool(worker.thread and worker.thread.is_alive())},
                "model": getattr(worker.analyzer, "model_name", "unknown"),
                # Zero-event runs still need to record which variant produced them.
                "config_version": config_version(),
                "retention": retention_status(),
                "inference": inference_health(),
                "alerts": alerts_status(current_app.config),
            }
        )

