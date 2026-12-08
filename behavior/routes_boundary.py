"""Boundary camera, collector, session and evidence routes."""

from __future__ import annotations

import re
import time
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_file

from .boundary import CameraSecrets, PREVIEW_ID, VIEW_ID, validate_id
from .capture import validate_camera_id
from .qualification import current_detector_binding, qualification_report
from .common import event_obj, json_error
from .store import Store
from .store_boundary import camera_health
from . import live


def boundary_payload(store: Store, boundary_secrets: CameraSecrets, camera_id: str):
    camera = store.boundary_camera(camera_id)
    if not camera:
        return None
    camera["rtsp_configured"] = boundary_secrets.configured(camera_id)
    camera["source_configured"] = (bool(camera["replay_asset_id"] and store.replay_asset(camera["replay_asset_id"]))
                                   if camera["source_kind"] == "replay" else camera["rtsp_configured"])
    return {"camera": camera, "collector": camera["collector"],
            "desired_state": camera["desired_state"], "desired_updated_at": camera["desired_updated_at"]}


def register_boundary_routes(bp: Blueprint, store: Store, boundary_secrets: CameraSecrets) -> None:
    def payload(camera_id: str):
        return boundary_payload(store, boundary_secrets, camera_id)

    @bp.get("/api/cameras")
    def boundary_camera_list():
        cameras = []
        for camera in store.boundary_cameras():
            camera["rtsp_configured"] = boundary_secrets.configured(camera["id"])
            camera["source_configured"] = (bool(camera["replay_asset_id"] and store.replay_asset(camera["replay_asset_id"]))
                                           if camera["source_kind"] == "replay" else camera["rtsp_configured"])
            cameras.append(camera)
        return jsonify({"cameras": cameras})

    @bp.get("/api/cameras/overview")
    def boundary_camera_overview():
        items = []
        for camera in store.boundary_cameras():
            configured = (bool(camera["replay_asset_id"] and store.replay_asset(camera["replay_asset_id"]))
                          if camera["source_kind"] == "replay" else boundary_secrets.configured(camera["id"]))
            last, unreviewed = store.boundary_event_summary(camera["id"])
            items.append(camera_health(camera, source_configured=configured, last_event_at=last, unreviewed=unreviewed))
        counts: dict[str, int] = {}
        for item in items:
            counts[item["health"]] = counts.get(item["health"], 0) + 1
        return jsonify({"cameras": items, "counts": counts})

    @bp.get("/api/replay-assets")
    def boundary_replay_assets():
        return jsonify({"assets": store.replay_assets()})

    @bp.put("/api/cameras/<camera_id>")
    def boundary_camera_put(camera_id):
        try:
            validate_camera_id(camera_id)
            store.boundary_update_config(camera_id, request.get_json(silent=True))
        except ValueError as exc:
            return json_error(str(exc))
        return jsonify(payload(camera_id))

    @bp.post("/api/cameras/<camera_id>/setup")
    def boundary_setup(camera_id):
        try:
            validate_camera_id(camera_id)
            store.boundary_ensure_camera(camera_id)
            camera = store.boundary_camera(camera_id)
            if not camera or (camera["source_kind"] == "rtsp" and not boundary_secrets.configured(camera_id)) or (camera["source_kind"] == "replay" and not camera["replay_asset_id"]):
                return json_error("selected source is not configured locally", 409)
            store.boundary_set_desired(camera_id, "setup")
        except ValueError as exc:
            return json_error(str(exc))
        return jsonify(payload(camera_id)), 202

    @bp.get("/api/cameras/<camera_id>/previews/<preview_id>")
    def boundary_preview(camera_id, preview_id):
        validate_camera_id(camera_id)
        preview_id = validate_id(preview_id, PREVIEW_ID, "preview id")
        row = store.one("SELECT path FROM boundary_previews WHERE id=? AND camera_id=?", (preview_id, camera_id))
        if not row or not Path(row["path"]).is_file():
            return json_error("reference preview not found", 404)
        return send_file(Path(row["path"]).resolve(), mimetype="image/jpeg")

    @bp.post("/api/cameras/<camera_id>/reference-views")
    def boundary_reference_view(camera_id):
        try:
            validate_camera_id(camera_id)
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or set(data) - {"preview_id", "lines"} or "preview_id" not in data:
                raise ValueError("reference view requires preview_id and optional lines")
            revision = store.boundary_create_revision(camera_id, data["preview_id"], data.get("lines"))
        except ValueError as exc:
            return json_error(str(exc))
        return jsonify({"revision": revision, **(payload(camera_id) or {})}), 201

    @bp.post("/api/cameras/<camera_id>/reference-views/register")
    def boundary_reference_register(camera_id):
        try:
            validate_camera_id(camera_id)
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or set(data) != {"preview_id"}:
                raise ValueError("registration requires preview_id")
            # The sidecar owns OpenCV work; this only persists a bounded request.
            store.boundary_request_registration(camera_id, data["preview_id"])
        except ValueError as exc:
            return json_error(str(exc))
        return jsonify(payload(camera_id)), 202

    @bp.get("/api/cameras/<camera_id>/reference-views/<revision_id>")
    def boundary_reference_image(camera_id, revision_id):
        revision_id = validate_id(revision_id, VIEW_ID, "view revision id")
        row = store.one("SELECT image_path FROM boundary_view_revisions WHERE id=? AND camera_id=?", (revision_id, camera_id))
        if not row or not Path(row["image_path"]).is_file():
            return json_error("reference view not found", 404)
        return send_file(Path(row["image_path"]).resolve(), mimetype="image/jpeg")

    @bp.post("/api/cameras/<camera_id>/reference-views/<revision_id>/approve")
    def boundary_reference_approve(camera_id, revision_id):
        try:
            validate_camera_id(camera_id)
            store.boundary_approve_revision(camera_id, revision_id)
        except ValueError as exc:
            return json_error(str(exc))
        return jsonify(payload(camera_id))

    @bp.post("/api/cameras/<camera_id>/collector/<action>")
    def boundary_collector_action(camera_id, action):
        try:
            validate_camera_id(camera_id)
            camera = store.boundary_camera(camera_id)
            if not camera:
                return json_error("camera not found", 404)
            if action == "start":
                if camera["source_kind"] == "rtsp" and not boundary_secrets.configured(camera_id):
                    return json_error("camera credentials are not configured locally", 409)
                if camera["source_kind"] == "replay" and not camera["replay_asset_id"]:
                    return json_error("selected source is not configured locally", 409)
                if camera["calibration_state"] != "calibrated" or not any(line["enabled"] for line in camera["lines"]):
                    return json_error("an approved reference view with enabled lines is required", 409)
                store.boundary_set_desired(camera_id, "running")
            elif action == "stop":
                store.boundary_set_desired(camera_id, "stopped")
            else:
                return json_error("collector action is invalid", 404)
        except ValueError as exc:
            return json_error(str(exc))
        # This response reports the last sidecar heartbeat. `desired_state` is
        # separate because the HTTP request cannot claim capture has started.
        return jsonify(payload(camera_id)), 202

    @bp.get("/api/cameras/<camera_id>/sessions")
    def boundary_session_list(camera_id):
        validate_camera_id(camera_id)
        return jsonify({"sessions": store.boundary_sessions(camera_id)})

    @bp.post("/api/cameras/<camera_id>/test-sessions/start")
    def boundary_test_start(camera_id):
        try:
            validate_camera_id(camera_id)
            camera = store.boundary_camera(camera_id)
            if not camera or (camera["source_kind"] == "rtsp" and not boundary_secrets.configured(camera_id)) or (camera["source_kind"] == "replay" and not camera["replay_asset_id"]):
                return json_error("selected source is not configured locally", 409)
            if not camera or camera["calibration_state"] != "calibrated" or not any(line["enabled"] for line in camera["lines"]):
                return json_error("an approved reference view with enabled lines is required", 409)
            data = request.get_json(silent=True) or {}
            if not isinstance(data, dict) or set(data) - {"name", "split"}:
                raise ValueError("test session accepts optional name and split")
            session = store.boundary_test_start(camera_id, data.get("name"), data.get("split", "development"))
        except ValueError as exc:
            return json_error(str(exc))
        return jsonify({"session": session, **(payload(camera_id) or {})}), 202

    @bp.get("/api/cameras/<camera_id>/test-sessions")
    def boundary_test_list(camera_id):
        return jsonify({"sessions": [item for item in store.boundary_sessions(camera_id) if item["is_test"]]})

    @bp.get("/api/cameras/<camera_id>/test-sessions/<session_id>")
    def boundary_test_detail(camera_id, session_id):
        session = store.boundary_session(camera_id, session_id)
        if not session or not session["is_test"]:
            return json_error("test session not found", 404)
        return jsonify(session)

    @bp.post("/api/cameras/<camera_id>/test-sessions/<session_id>/stop")
    def boundary_test_stop(camera_id, session_id):
        try:
            store.boundary_test_stop(camera_id, session_id)
        except ValueError as exc:
            return json_error(str(exc), 404)
        return jsonify(payload(camera_id)), 202

    @bp.post("/api/cameras/<camera_id>/test-sessions/<session_id>/expected-crossings")
    def boundary_expected_create(camera_id, session_id):
        try:
            session = store.boundary_session(camera_id, session_id)
            if not session or not session["is_test"]:
                return json_error("test session not found", 404)
            crossing_id = store.boundary_expected_crossing(session_id, request.get_json(silent=True))
        except ValueError as exc:
            return json_error(str(exc), 409 if "frozen" in str(exc) else 400)
        return jsonify({"id": crossing_id, "session": store.boundary_session(camera_id, session_id)}), 201

    @bp.patch("/api/cameras/<camera_id>/test-sessions/<session_id>/expected-crossings/<crossing_id>")
    def boundary_expected_update(camera_id, session_id, crossing_id):
        try:
            existing = store.one("SELECT 1 FROM boundary_session_expected_crossings WHERE id=? AND session_id=?", (crossing_id, session_id))
            if not existing:
                return json_error("expected crossing not found", 404)
            store.boundary_expected_crossing(session_id, request.get_json(silent=True), crossing_id)
        except ValueError as exc:
            return json_error(str(exc), 409 if "frozen" in str(exc) else 400)
        return jsonify(store.boundary_session(camera_id, session_id))

    @bp.delete("/api/cameras/<camera_id>/test-sessions/<session_id>/expected-crossings/<crossing_id>")
    def boundary_expected_delete(camera_id, session_id, crossing_id):
        session = store.boundary_session(camera_id, session_id)
        if not session or not session["is_test"]:
            return json_error("test session not found", 404)
        if session["frozen_at"]:
            return json_error("test session annotations are frozen", 409)
        store.run("DELETE FROM boundary_session_expected_crossings WHERE id=? AND session_id=?", (crossing_id, session_id))
        return jsonify(store.boundary_session(camera_id, session_id))

    @bp.post("/api/cameras/<camera_id>/test-sessions/<session_id>/ordinary-intervals")
    def boundary_ordinary_create(camera_id, session_id):
        try:
            interval_id = store.boundary_ordinary_interval(session_id, request.get_json(silent=True))
        except ValueError as exc:
            return json_error(str(exc), 409 if "frozen" in str(exc) else 400)
        return jsonify({"id": interval_id, "session": store.boundary_session(camera_id, session_id)}), 201

    @bp.post("/api/cameras/<camera_id>/test-sessions/<session_id>/freeze")
    def boundary_test_freeze(camera_id, session_id):
        try:
            store.boundary_freeze_test(session_id)
        except ValueError as exc:
            return json_error(str(exc), 409 if "active" in str(exc) else 404)
        return jsonify(store.boundary_session(camera_id, session_id))

    @bp.get("/api/cameras/<camera_id>/test-sessions/<session_id>/export")
    def boundary_test_export(camera_id, session_id):
        session = store.boundary_session(camera_id, session_id)
        if not session or not session["is_test"]:
            return json_error("test session not found", 404)
        if not session["frozen_at"]:
            return json_error("freeze test annotations before export", 409)
        try:
            from evaluation.pilot import validate_pilot_session
            validate_pilot_session(session)
        except ValueError as exc:
            return json_error(str(exc), 409)
        return jsonify(session)

    @bp.post("/api/cameras/<camera_id>/test-sessions/<session_id>/score")
    def boundary_test_score(camera_id, session_id):
        session = store.boundary_session(camera_id, session_id)
        if not session or not session["is_test"]:
            return json_error("test session not found", 404)
        if not session["frozen_at"]:
            return json_error("freeze test annotations before scoring", 409)
        try:
            from evaluation.pilot import score_pilot_session
            return jsonify(score_pilot_session(session))
        except ValueError as exc:
            return json_error(str(exc), 409)

    @bp.get("/api/cameras/<camera_id>/sessions/<session_id>")
    def boundary_session_detail(camera_id, session_id):
        validate_camera_id(camera_id)
        session = store.boundary_session(camera_id, session_id)
        return jsonify(session) if session else json_error("session not found", 404)

    @bp.get("/api/cameras/<camera_id>/events")
    def boundary_events(camera_id):
        rows = store.all("SELECT e.* FROM events e JOIN boundary_event_provenance p ON p.event_id=e.id WHERE p.camera_id=? ORDER BY p.source_observed_at_s DESC", (camera_id,))
        return jsonify({"events": [event_obj(row, store.boundary_event_provenance(row["id"])) for row in rows]})

    @bp.post("/api/cameras/<camera_id>/events/<event_id>/rendered")
    def boundary_event_rendered(camera_id, event_id):
        provenance = store.boundary_ack_rendered(camera_id, event_id)
        if not provenance:
            return json_error("boundary event not found", 404)
        return jsonify({"event_id": event_id, "dashboard_render_ack_received_at_s": provenance["dashboard_render_ack_received_at_s"]})

    @bp.get("/api/cameras/<camera_id>/events/<event_id>/evidence/<name>")
    def boundary_evidence(camera_id, event_id, name):
        if not re.fullmatch(r"(?:pre|post)-[0-9]{3}\.jpg", name):
            return json_error("evidence frame not found", 404)
        provenance = store.one("SELECT 1 FROM boundary_event_provenance WHERE event_id=? AND camera_id=?", (event_id, camera_id))
        path = store.boundary_evidence / event_id / name
        if not provenance or not path.is_file():
            return json_error("evidence frame not found", 404)
        return send_file(path.resolve(), mimetype="image/jpeg")

    @bp.get("/api/qualification")
    def qualification():
        model_path = current_app.config.get("BEHAVIOR_BOUNDARY_YOLO_MODEL")
        detector_config = current_app.config.get("BEHAVIOR_BOUNDARY_DETECTOR_CONFIG")
        return jsonify(qualification_report(
            store.root,
            current_detector=current_detector_binding(model_path, detector_config),
        ))


def register_live_routes(bp: Blueprint, store: Store) -> None:
    """Monitoring-aid live view; see docs/context/live-view.md."""

    def known(camera_id: str):
        try:
            validate_camera_id(camera_id)
        except Exception:
            return False
        return store.boundary_camera(camera_id) is not None

    @bp.get("/api/cameras/<camera_id>/live.jpg")
    def boundary_live_jpg(camera_id):
        if not known(camera_id):
            return json_error("camera not found", 404)
        live.touch_watch(store.root, camera_id)
        path = live.frame_path(store.root, camera_id)
        try:
            fresh = time.time() - path.stat().st_mtime <= 15
            data = path.read_bytes() if fresh else b""
        except OSError:
            fresh = False
        if not fresh:
            return json_error("no recent live frame", 404)
        return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    @bp.get("/api/cameras/<camera_id>/live.mjpg")
    def boundary_live_mjpg(camera_id):
        if not known(camera_id):
            return json_error("camera not found", 404)
        cfg = current_app.config
        if not live.acquire_stream(int(cfg.get("BEHAVIOR_LIVE_MAX_STREAMS", 4))):
            body, status = json_error("live view is at capacity", 503)
            return body, status, {"Retry-After": "10"}
        released = []

        def release():
            if not released:
                released.append(1)
                live.release_stream()

        def body():
            try:
                yield from live.mjpeg_parts(
                    store.root, camera_id, fps=live.live_fps(),
                    max_s=float(cfg.get("BEHAVIOR_LIVE_MAX_S", 600)),
                    no_frame_s=float(cfg.get("BEHAVIOR_LIVE_NO_FRAME_S", 15)))
            finally:
                release()

        response = Response(body(), mimetype="multipart/x-mixed-replace; boundary=frame",
                            headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"})
        response.call_on_close(release)  # also covers a generator that never started
        return response
