"""Durable, upload-only temporal review service.

The module deliberately has no import-time model loading or camera access.  A
single :class:`BehaviorWorker` owns queued work and (when enabled) model use.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from flask import Blueprint, Flask, current_app, jsonify, redirect, request, send_file
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.utils import secure_filename

from .access import TailscaleAccess
from .capture import CameraAdmissionFull, CameraQueue, CameraQueueLimits, validate_camera_id, validate_chunk_id, validate_session_id
from .boundary import CameraSecrets, PREVIEW_ID, VIEW_ID, validate_id, validate_lines
from .replay_source import validate_replay_asset_id
from .qualification import current_detector_binding, qualification_report

ALLOWED_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
MAX_CAMERA_CHUNK_BYTES = 128 * 1024 * 1024
MAX_CAMERA_MULTIPART_OVERHEAD_BYTES = 128 * 1024
WINDOW_S, STRIDE_S, SAMPLE_FPS = 8.0, 4.0, 2.0
EVENT_POLICY = os.getenv("BEHAVIOR_EVENT_POLICY", "baseline")
if EVENT_POLICY not in {"baseline", "observable-v3"}:
    raise ValueError("BEHAVIOR_EVENT_POLICY must be baseline or observable-v3")
# Spatial crops and the event prompt are independent variables.  Scoring one
# against the other requires selecting them separately, so a focus run records
# its own config version rather than implying a different event policy.
FOCUS_VIEW = os.getenv("BEHAVIOR_FOCUS_VIEW", "0").strip() == "1"
# One continuous action is reported once per overlapping window, so the same
# action resuming within a short gap is one candidate rather than several.  Zero
# keeps the previous overlap-only behavior.
MERGE_GAP_S = float(os.getenv("BEHAVIOR_MERGE_GAP_S", "0"))
if not 0 <= MERGE_GAP_S <= WINDOW_S:
    raise ValueError(f"BEHAVIOR_MERGE_GAP_S must be between 0 and {WINDOW_S}")


def config_version() -> str:
    """Provenance tag written onto every event produced by this process."""
    policy = "temporal-v3-actions" if EVENT_POLICY == "observable-v3" else "temporal-v3-bounded"
    gap = f"-gap{MERGE_GAP_S:g}" if MERGE_GAP_S else ""
    return policy + ("-focus" if FOCUS_VIEW else "") + gap + "-evidence2"


CONFIG_VERSION = config_version()


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def json_error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class Store:
    def __init__(self, root: Path, *, recover_jobs: bool = True):
        self.root = Path(root).resolve()
        root = self.root
        self.media = root / "media"
        self.frames = root / "frames"
        self.clips = root / "clips"
        self.boundary = root / "boundary"
        self.boundary_previews = self.boundary / "previews"
        self.boundary_views = self.boundary / "views"
        self.boundary_evidence = self.boundary / "evidence"
        for p in (self.root, self.media, self.frames, self.clips, self.boundary,
                  self.boundary_previews, self.boundary_views, self.boundary_evidence):
            p.mkdir(parents=True, exist_ok=True)
        self.db_path = root / "behavior.sqlite3"
        self.lock = threading.RLock()
        self._init(recover_jobs=recover_jobs)

    @staticmethod
    def _absolute_path(value: str | None) -> str | None:
        """Migrate paths saved before runtime paths were made absolute."""
        if not value:
            return value
        path = Path(value)
        return str(path if path.is_absolute() else (Path.cwd() / path).resolve())

    def conn(self):
        c = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        return c

    def _init(self, *, recover_jobs: bool):
        c = self.conn()
        try:
            c.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS videos (id TEXT PRIMARY KEY,name TEXT,created_at TEXT,captured_at TEXT,timezone TEXT,duration_s REAL,status TEXT,error TEXT,path TEXT,frame_path TEXT,scene_status TEXT DEFAULT 'empty',scene_approved INTEGER DEFAULT 0,regions TEXT DEFAULT '[]',schedule TEXT,scene_error TEXT,scene_version INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY,video_id TEXT,type TEXT,status TEXT,progress INTEGER,stage TEXT,error TEXT,created_at TEXT,updated_at TEXT,cancelled INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY,video_id TEXT,start_s REAL,end_s REAL,action TEXT,description TEXT,evidence TEXT,uncertainty TEXT,track_ids TEXT,review_status TEXT DEFAULT 'unreviewed',pinned INTEGER DEFAULT 0,correction TEXT DEFAULT '',clip_path TEXT,model TEXT,config_version TEXT);
            CREATE TABLE IF NOT EXISTS analysis_windows (job_id TEXT,video_id TEXT,window_index INTEGER,start_s REAL,end_s REAL,frame_count INTEGER,status TEXT,candidate_count INTEGER DEFAULT 0,model TEXT,config_version TEXT,PRIMARY KEY(job_id,window_index));
            CREATE TABLE IF NOT EXISTS candidate_traces (id TEXT PRIMARY KEY,job_id TEXT,video_id TEXT,window_index INTEGER,start_s REAL,end_s REAL,action TEXT,description TEXT,evidence TEXT,uncertainty TEXT,decision TEXT,reason TEXT,model TEXT,config_version TEXT,created_at TEXT);
            CREATE INDEX IF NOT EXISTS candidate_traces_video_job ON candidate_traces(video_id,job_id,window_index);
            CREATE TABLE IF NOT EXISTS outbox (id TEXT PRIMARY KEY,event_id TEXT UNIQUE,created_at TEXT,status TEXT,action TEXT);
            CREATE TABLE IF NOT EXISTS video_sources (video_id TEXT PRIMARY KEY,source_kind TEXT NOT NULL,camera_id TEXT,capture_session_id TEXT);
            CREATE INDEX IF NOT EXISTS video_sources_camera ON video_sources(camera_id,capture_session_id);
            CREATE TABLE IF NOT EXISTS camera_sources (camera_id TEXT PRIMARY KEY,created_at TEXT NOT NULL,last_received_at TEXT,last_error TEXT,last_session_id TEXT);
            CREATE TABLE IF NOT EXISTS camera_chunk_receipts (camera_id TEXT NOT NULL,capture_session_id TEXT NOT NULL,chunk_id TEXT NOT NULL,video_id TEXT NOT NULL,job_id TEXT NOT NULL,received_at TEXT NOT NULL,PRIMARY KEY(camera_id,capture_session_id,chunk_id));
            CREATE TABLE IF NOT EXISTS boundary_cameras (camera_id TEXT PRIMARY KEY,name TEXT NOT NULL,active_revision_id TEXT,calibration_state TEXT NOT NULL DEFAULT 'unconfigured',desired_state TEXT NOT NULL DEFAULT 'stopped',desired_test_session_id TEXT,desired_updated_at TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,source_kind TEXT NOT NULL DEFAULT 'rtsp',replay_asset_id TEXT);
            CREATE TABLE IF NOT EXISTS boundary_replay_assets (id TEXT PRIMARY KEY,path TEXT NOT NULL,name TEXT NOT NULL,sha256 TEXT NOT NULL,size_bytes INTEGER NOT NULL,width INTEGER NOT NULL,height INTEGER NOT NULL,fps REAL NOT NULL,frame_count INTEGER NOT NULL,duration_s REAL NOT NULL,timing_mode TEXT NOT NULL,registered_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS boundary_previews (id TEXT PRIMARY KEY,camera_id TEXT NOT NULL,path TEXT NOT NULL,captured_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS boundary_previews_camera ON boundary_previews(camera_id,captured_at DESC);
            CREATE TABLE IF NOT EXISTS boundary_view_revisions (id TEXT PRIMARY KEY,camera_id TEXT NOT NULL,revision INTEGER NOT NULL,image_path TEXT NOT NULL,lines TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,approved_at TEXT,UNIQUE(camera_id,revision));
            CREATE TABLE IF NOT EXISTS boundary_source_references (resource_kind TEXT NOT NULL,resource_id TEXT NOT NULL PRIMARY KEY,source_kind TEXT NOT NULL,replay_asset_id TEXT);
            CREATE TABLE IF NOT EXISTS boundary_registration_requests (camera_id TEXT PRIMARY KEY,preview_id TEXT NOT NULL,state TEXT NOT NULL,summary TEXT,revision_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS boundary_collector_status (camera_id TEXT PRIMARY KEY,state TEXT NOT NULL,session_id TEXT,epoch INTEGER NOT NULL DEFAULT 0,sequence INTEGER NOT NULL DEFAULT 0,last_heartbeat_at TEXT,last_frame_at REAL,last_error TEXT,alerts_paused INTEGER NOT NULL DEFAULT 1,reason TEXT,source_kind TEXT,replay_asset_id TEXT,source_provenance TEXT NOT NULL DEFAULT '{}',metrics TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS boundary_sessions (id TEXT PRIMARY KEY,camera_id TEXT NOT NULL,epoch INTEGER NOT NULL,view_revision_id TEXT,started_at TEXT NOT NULL,ended_at TEXT,state TEXT NOT NULL,is_test INTEGER NOT NULL DEFAULT 0,test_name TEXT,frozen_at TEXT,tracker_model TEXT,ordinary_exposure_s REAL,gaps TEXT NOT NULL DEFAULT '[]',split TEXT,frozen_provenance TEXT NOT NULL DEFAULT '{}');
            CREATE INDEX IF NOT EXISTS boundary_sessions_camera ON boundary_sessions(camera_id,started_at DESC);
            CREATE TABLE IF NOT EXISTS boundary_event_provenance (event_id TEXT PRIMARY KEY,camera_id TEXT NOT NULL,session_id TEXT NOT NULL,epoch INTEGER NOT NULL,sequence INTEGER NOT NULL,view_revision_id TEXT NOT NULL,line_id TEXT NOT NULL,track_id TEXT NOT NULL,direction TEXT NOT NULL,source_started_at_s REAL NOT NULL,source_observed_at_s REAL NOT NULL,published_at_s REAL NOT NULL,dashboard_render_ack_received_at_s REAL,pre_frames TEXT NOT NULL,post_frames TEXT NOT NULL,tracker_model TEXT NOT NULL,evidence_partial INTEGER NOT NULL DEFAULT 0,media_timestamp_s REAL,evidence_media_timestamps TEXT NOT NULL DEFAULT '[]');
            CREATE TABLE IF NOT EXISTS boundary_session_expected_crossings (id TEXT PRIMARY KEY,session_id TEXT NOT NULL,line_id TEXT NOT NULL,start_s REAL NOT NULL,end_s REAL NOT NULL,direction TEXT NOT NULL,source_observed_at_s REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS boundary_session_ordinary_intervals (id TEXT PRIMARY KEY,session_id TEXT NOT NULL,start_s REAL NOT NULL,end_s REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS boundary_test_segments (id TEXT PRIMARY KEY,session_id TEXT NOT NULL,video_id TEXT NOT NULL,start_s REAL NOT NULL,end_s REAL NOT NULL);
            """)
            columns = {
                row[1] for row in c.execute("PRAGMA table_info(analysis_windows)")
            }
            for column in ("model", "config_version"):
                if column not in columns:
                    c.execute(f"ALTER TABLE analysis_windows ADD COLUMN {column} TEXT")
            camera_columns = {row[1] for row in c.execute("PRAGMA table_info(boundary_cameras)")}
            if "desired_test_session_id" not in camera_columns:
                c.execute("ALTER TABLE boundary_cameras ADD COLUMN desired_test_session_id TEXT")
            if "source_kind" not in camera_columns:
                c.execute("ALTER TABLE boundary_cameras ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'rtsp'")
            if "replay_asset_id" not in camera_columns:
                c.execute("ALTER TABLE boundary_cameras ADD COLUMN replay_asset_id TEXT")
            status_columns = {row[1] for row in c.execute("PRAGMA table_info(boundary_collector_status)")}
            for column, definition in (("source_kind", "TEXT"), ("replay_asset_id", "TEXT"),
                                       ("source_provenance", "TEXT NOT NULL DEFAULT '{}'"),
                                       ("metrics", "TEXT NOT NULL DEFAULT '{}'")):
                if column not in status_columns:
                    c.execute(f"ALTER TABLE boundary_collector_status ADD COLUMN {column} {definition}")
            provenance_columns = {row[1] for row in c.execute("PRAGMA table_info(boundary_event_provenance)")}
            if "evidence_partial" not in provenance_columns:
                c.execute("ALTER TABLE boundary_event_provenance ADD COLUMN evidence_partial INTEGER NOT NULL DEFAULT 0")
            if "media_timestamp_s" not in provenance_columns:
                c.execute("ALTER TABLE boundary_event_provenance ADD COLUMN media_timestamp_s REAL")
            if "evidence_media_timestamps" not in provenance_columns:
                c.execute("ALTER TABLE boundary_event_provenance ADD COLUMN evidence_media_timestamps TEXT NOT NULL DEFAULT '[]'")
            session_columns = {row[1] for row in c.execute("PRAGMA table_info(boundary_sessions)")}
            for column, definition in (("is_test", "INTEGER NOT NULL DEFAULT 0"), ("test_name", "TEXT"), ("frozen_at", "TEXT")):
                if column not in session_columns:
                    c.execute(f"ALTER TABLE boundary_sessions ADD COLUMN {column} {definition}")
            # The sidecar collector opens this Store with recovery disabled: it
            # shares SQLite for boundary state but must never alter web jobs.
            if recover_jobs:
                c.execute(
                    "UPDATE jobs SET status='queued', stage='recovered', updated_at=? WHERE status='processing' AND cancelled=0",
                    (utcnow(),),
                )
                c.execute(
                    "UPDATE jobs SET status='cancelled', stage='cancelled', updated_at=? WHERE cancelled=1 AND status IN ('queued','processing')",
                    (utcnow(),),
                )
            for table, column in (("videos", "path"), ("videos", "frame_path"), ("events", "clip_path")):
                rows = c.execute(f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL").fetchall()
                for row in rows:
                    absolute = self._absolute_path(row[column])
                    if absolute != row[column]:
                        c.execute(f"UPDATE {table} SET {column}=? WHERE rowid=?", (absolute, row["rowid"]))
        finally:
            c.commit()
            c.close()

    def one(self, q, args=()):
        with self.lock:
            c = self.conn()
            try:
                return c.execute(q, args).fetchone()
            finally:
                c.close()

    def all(self, q, args=()):
        with self.lock:
            c = self.conn()
            try:
                return c.execute(q, args).fetchall()
            finally:
                c.close()

    def run(self, q, args=()):
        with self.lock:
            c = self.conn()
            try:
                c.execute(q, args)
                c.commit()
            finally:
                c.close()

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
                heartbeat_stale = (datetime.now(timezone.utc) - datetime.fromisoformat(
                    status["last_heartbeat_at"].replace("Z", "+00:00")
                )).total_seconds() > 15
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
            "replay_asset_id": replay_asset_id if replay_asset_id is not None else (old["replay_asset_id"] if old else None),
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
        def shrink(image):
            height, width = image.shape[:2]
            scale = min(1.0, 1600.0 / max(height, width))
            return cv2.resize(image, (round(width * scale), round(height * scale))) if scale < 1 else image, scale
        source_small, source_scale = shrink(source)
        target_small, target_scale = shrink(target)
        orb = cv2.ORB_create(nfeatures=1200)
        key_a, desc_a = orb.detectAndCompute(source_small, None)
        key_b, desc_b = orb.detectAndCompute(target_small, None)
        if desc_a is None or desc_b is None or len(key_a) < 12 or len(key_b) < 12:
            raise ValueError("registration needs more stable visual features")
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(desc_a, desc_b, k=2)
        good = [first for first, second in pairs if first.distance < 0.72 * second.distance]
        if len(good) < 12:
            raise ValueError("registration has too few reliable feature matches")
        source_points = np.float32([key_a[item.queryIdx].pt for item in good]).reshape(-1, 1, 2)
        target_points = np.float32([key_b[item.trainIdx].pt for item in good]).reshape(-1, 1, 2)
        homography_small, mask = cv2.findHomography(source_points, target_points, cv2.RANSAC, 3.0)
        inliers = int(mask.sum()) if mask is not None else 0
        if homography_small is None or inliers < 8 or inliers / len(good) < 0.45:
            raise ValueError("registration could not establish a reliable geometric alignment")
        source_to_small = np.diag([source_scale, source_scale, 1.0])
        small_to_target = np.diag([1.0 / target_scale, 1.0 / target_scale, 1.0])
        homography = small_to_target @ homography_small @ source_to_small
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
        def shrink(image):
            height, width = image.shape[:2]
            scale = min(1.0, 1280.0 / max(height, width))
            return (cv2.resize(image, (round(width * scale), round(height * scale))) if scale < 1 else image), scale
        source_small, source_scale = shrink(source)
        target_small, target_scale = shrink(target)
        orb = cv2.ORB_create(nfeatures=900)
        key_a, desc_a = orb.detectAndCompute(source_small, None)
        key_b, desc_b = orb.detectAndCompute(target_small, None)
        if desc_a is None or desc_b is None or len(key_a) < 12 or len(key_b) < 12:
            return None, "reference comparison needs more stable features"
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(desc_a, desc_b, k=2)
        good = [first for first, second in pairs if first.distance < 0.72 * second.distance]
        if len(good) < 12:
            return None, "reference comparison has too few reliable matches"
        source_points = np.float32([key_a[item.queryIdx].pt for item in good]).reshape(-1, 1, 2)
        target_points = np.float32([key_b[item.trainIdx].pt for item in good]).reshape(-1, 1, 2)
        matrix, mask = cv2.findHomography(source_points, target_points, cv2.RANSAC, 3.0)
        inliers = int(mask.sum()) if mask is not None else 0
        if matrix is None or inliers < 8 or inliers / len(good) < 0.45:
            return None, "reference comparison could not establish alignment"
        source_height, source_width = source.shape[:2]
        target_height, target_width = target.shape[:2]
        matrix = np.diag([1.0 / target_scale, 1.0 / target_scale, 1.0]) @ matrix @ np.diag([source_scale, source_scale, 1.0])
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
                    conn.execute("INSERT INTO videos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (video_id, f"Boundary test evidence {camera_id}", now, now, "UTC", duration, "done", None,
                                  str(path), str(frame), "empty", 0, "[]", None, None, 0))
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
                conn.execute("INSERT OR IGNORE INTO videos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (video_id, f"Boundary evidence {camera_id}", now, captured_at, "UTC", duration, "done", None,
                              str(video_path), str(frame_path), "empty", 0, "[]", None, None, 0))
                conn.execute("INSERT OR IGNORE INTO video_sources (video_id,source_kind,camera_id,capture_session_id) VALUES (?,?,?,?)",
                             (video_id, "boundary_collector", camera_id, session_id))
                evidence_timestamps = [value for value in timestamps if isinstance(value, (int, float)) and math.isfinite(value)]
                if media_timestamp_s is not None and evidence_timestamps:
                    crossing_offset = min(duration, max(0.0, media_timestamp_s - evidence_timestamps[0]))
                else:
                    crossing_offset = min(duration, max(0.0, (len(pre_frames) - 1) / 10.0))
                transition_s = max(0.0, observed - started)
                transition_start = max(0.0, crossing_offset - transition_s)
                conn.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (event_id, video_id, transition_start, crossing_offset, "boundary_entry", description,
                              _json(evidence), "Review the pre- and post-crossing frames; direction uses the approved image-plane line.",
                              _json([crossing.track_id]), "unreviewed", 0, "", str(video_path), tracker_model, "boundary-pilot-v1"))
                conn.execute("INSERT OR IGNORE INTO boundary_event_provenance VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (event_id, camera_id, session_id, epoch, sequence, revision_id, crossing.line_id, crossing.track_id,
                              crossing.direction, started, observed, published, None, _json(refs["pre"]), _json(refs["post"]), tracker_model,
                              int(evidence_partial), media_timestamp_s,
                              _json({"pre": pre_media_timestamps or [], "post": post_media_timestamps or []})))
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
        staged = [{"id": item["id"], "line_id": item["line_id"], "start_s": item["start_s"],
                   "end_s": item["end_s"], "direction": item["direction"],
                   "source_observed_at_s": item["source_observed_at_s"]} for item in expected]
        expected_crossings = [{"id": item["id"], "line_id": item["line_id"], "start_s": item["start_s"],
                               "end_s": item["end_s"], "direction": item["direction"],
                               "source_observed_at_s": item["source_observed_at_s"]} for item in expected]
        try:
            session_epoch_s = datetime.fromisoformat(row["started_at"].replace("Z", "+00:00")).timestamp()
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
                "staged_crossings": staged, "ordinary_intervals": [dict(item) for item in ordinary],
                "segments": [{"id": item["id"], "start_s": item["start_s"], "end_s": item["end_s"],
                              "video_id": item["video_id"], "video_url": f"/api/videos/{item['video_id']}"} for item in segments], "alerts": alerts,
                "gaps": json.loads(row["gaps"] or "[]"), "ordinary_exposure_s": exposure if ordinary and merged else None,
                "split": row["split"], "frozen_provenance": json.loads(row["frozen_provenance"] or "{}")}

    def boundary_sessions(self, camera_id: str) -> list[dict[str, Any]]:
        validate_camera_id(camera_id)
        rows = self.all("SELECT id FROM boundary_sessions WHERE camera_id=? ORDER BY started_at DESC", (camera_id,))
        return [session for row in rows if (session := self.boundary_session(camera_id, row["id"]))]

    def cleanup_boundary_retention(self, *, now: datetime | None = None, retention_days: int = 7) -> dict[str, int]:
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

    def job(self, row):
        return {k: row[k] for k in ("id", "status", "progress", "stage", "error")}

    def video(self, r):
        media_path = Path(r["path"])
        source = self.one(
            "SELECT source_kind,camera_id,capture_session_id FROM video_sources WHERE video_id=?",
            (r["id"],),
        )
        replay_source = None
        provenance = self.one(
            "SELECT p.view_revision_id FROM boundary_event_provenance p JOIN events e ON e.id=p.event_id WHERE e.video_id=?",
            (r["id"],),
        )
        if provenance:
            source_kind, replay_asset_id = self._boundary_source_identity(provenance["view_revision_id"])
            if source_kind == "replay":
                replay_source = {"source_kind": source_kind, "replay_asset_id": replay_asset_id}
        return {
            "id": r["id"],
            "name": r["name"],
            "created_at": r["created_at"],
            "captured_at": r["captured_at"],
            "timezone": r["timezone"],
            "duration_s": r["duration_s"],
            "status": r["status"],
            "media_url": f"/api/videos/{r['id']}/media",
            "frame_url": f"/api/videos/{r['id']}/frame",
            "media_ready": r["status"] != "evicted"
            and media_path.name == f"{r['id']}.mp4"
            and media_path.is_file(),
            "error": r["error"],
            "source_kind": source["source_kind"] if source else "upload",
            "camera_id": source["camera_id"] if source else None,
            "capture_session_id": source["capture_session_id"] if source else None,
            "replay_source": replay_source,
        }

    def camera(self, camera_id: str, stale_after_s: int = 45):
        row = self.one("SELECT * FROM camera_sources WHERE camera_id=?", (camera_id,))
        if not row:
            return None
        receipt = row["last_received_at"]
        age_s = None
        if receipt:
            try:
                age_s = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(receipt.replace("Z", "+00:00"))).total_seconds())
            except ValueError:
                receipt = None
        health = "active" if receipt and age_s is not None and age_s <= stale_after_s else "stale"
        inference_error = self.one(
            "SELECT j.error FROM jobs j JOIN video_sources s ON s.video_id=j.video_id "
            "WHERE s.camera_id=? AND j.type='analysis' AND j.status='error' "
            "ORDER BY j.updated_at DESC LIMIT 1",
            (camera_id,),
        )
        return {
            "camera_id": row["camera_id"],
            "created_at": row["created_at"],
            "last_received_at": receipt,
            "last_error": row["last_error"] or (inference_error[0] if inference_error else None),
            "last_session_id": row["last_session_id"],
            "health": health,
            "stale_after_s": stale_after_s,
        }

    def scene(self, r):
        return {
            "status": r["scene_status"],
            "approved": bool(r["scene_approved"]),
            "regions": json.loads(r["regions"] or "[]"),
            "schedule": json.loads(r["schedule"]) if r["schedule"] else None,
            "error": r["scene_error"],
        }

    def system(self):
        usage = shutil.disk_usage(self.root)
        return {
            "used_percent": round((usage.total - usage.free) * 100 / usage.total, 1),
            "free_gb": round(usage.free / 1024**3, 2),
        }

    def cleanup(self):
        self.cleanup_boundary_retention()
        with self.lock:
            s = self.system()
            if s["used_percent"] < 85 and s["free_gb"] >= 50:
                return {**s, "paused": False, "message": ""}
            active_ids = {
                r[0]
                for r in self.all(
                    "SELECT DISTINCT video_id FROM jobs WHERE status IN ('queued','processing')"
                )
            }
            # Evict derived cache first, then oldest videos which have no protected evidence.
            for directory in (self.frames,):
                for p in sorted(directory.glob("*"), key=lambda x: x.stat().st_mtime):
                    # ``<video-id>.jpg`` is the only scene-annotation source.  Window
                    # folders and evidence clips are regenerable caches; this is not.
                    if (
                        directory == self.frames
                        and p.is_file()
                        and p.suffix.lower() == ".jpg"
                    ):
                        continue
                    if any(p.name.startswith(f"{vid}-") for vid in active_ids):
                        continue
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        p.unlink(missing_ok=True)
                    s = self.system()
                    if s["used_percent"] <= 75 and s["free_gb"] >= 75:
                        return {**s, "paused": False, "message": ""}
            for r in self.all(
                "SELECT v.id,v.path,v.frame_path FROM videos v WHERE v.status NOT IN ('evicted','queued','processing') AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.video_id=v.id AND j.status IN ('queued','processing')) AND NOT EXISTS (SELECT 1 FROM events e WHERE e.video_id=v.id AND (e.pinned=1 OR e.review_status='confirmed' OR e.correction<>'')) ORDER BY v.created_at"
            ):
                Path(r["path"]).unlink(missing_ok=True)
                if r["frame_path"]:
                    Path(r["frame_path"]).unlink(missing_ok=True)
                for clip in self.all(
                    "SELECT clip_path FROM events WHERE video_id=?", (r["id"],)
                ):
                    if clip[0]:
                        Path(clip[0]).unlink(missing_ok=True)
                shutil.rmtree(self.frames / f"{r['id']}-tracks", ignore_errors=True)
                self.run(
                    "DELETE FROM outbox WHERE event_id IN (SELECT id FROM events WHERE video_id=?)",
                    (r["id"],),
                )
                self.run("DELETE FROM events WHERE video_id=?", (r["id"],))
                self.run("DELETE FROM candidate_traces WHERE video_id=?", (r["id"],))
                self.run("DELETE FROM analysis_windows WHERE video_id=?", (r["id"],))
                self.run(
                    "UPDATE videos SET status='evicted',error='Storage cleanup' WHERE id=?",
                    (r["id"],),
                )
                s = self.system()
                if s["used_percent"] <= 75 and s["free_gb"] >= 75:
                    return {**s, "paused": False, "message": ""}
            s = self.system()
            return {
                **s,
                "paused": True,
                "message": "Storage is full; protected evidence could not be reclaimed.",
            }


class TemporalAnalyzer:
    """Production analyzer. It samples every window before optional tracking."""

    model_name = os.getenv("BEHAVIOR_VLM_MODEL", "qwen2.5vl:3b")
    base_url = os.getenv(
        "BEHAVIOR_VLM_BASE_URL", os.getenv("LLAMACPP_BASE_URL", "http://127.0.0.1:8078")
    ).rstrip("/")

    @staticmethod
    def _request_timeout_s() -> float:
        """Read the finite event-request deadline without changing service state."""
        raw = os.getenv("BEHAVIOR_EVENT_REQUEST_TIMEOUT_S", "180")
        try:
            timeout = float(raw)
        except ValueError as exc:
            raise RuntimeError("BEHAVIOR_EVENT_REQUEST_TIMEOUT_S must be a number") from exc
        if not 1 <= timeout <= 240:
            raise RuntimeError("BEHAVIOR_EVENT_REQUEST_TIMEOUT_S must be between 1 and 240")
        return timeout

    def _request_events(self, payload: dict, token_budget: int, attempt: int) -> tuple[dict, str, str]:
        """Issue one structured request and retain only safe diagnostic metadata."""
        import urllib.error
        import urllib.request

        request_payload = {**payload, "max_tokens": token_budget}
        req = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=_json(request_payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        timeout = self._request_timeout_s()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"event model request failed (attempt={attempt}, model={self.model_name}, "
                f"http_status={exc.code}, finish_reason=unavailable): HTTP {exc.code}"
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"event model request failed (attempt={attempt}, model={self.model_name}, "
                f"request_timeout_s={timeout:g}, finish_reason=unavailable): {exc}"
            ) from exc
        model = str(data.get("model") or self.model_name) if isinstance(data, dict) else self.model_name
        try:
            choice = data["choices"][0]
            finish_reason = str(choice.get("finish_reason") or "unknown")
            content = choice["message"]["content"]
        except Exception as exc:
            raise RuntimeError(
                f"event model response failed (attempt={attempt}, model={model}, finish_reason=unknown): malformed response"
            ) from exc
        if finish_reason == "length":
            return {}, finish_reason, model
        try:
            parsed = json.loads(content) if isinstance(content, str) else content
        except Exception as exc:
            raise RuntimeError(
                f"event model response failed (attempt={attempt}, model={model}, finish_reason={finish_reason}): malformed JSON"
            ) from exc
        return parsed, finish_reason, model

    @staticmethod
    def _validate_event_output(parsed: object) -> list[dict]:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("events"), list):
            raise ValueError("events must be an array")
        events = parsed["events"]
        if len(events) > 4:
            raise ValueError("too many events")
        allowed_actions = {"climbing", "boundary_entry", "access_interaction", "object_tampering", "other_observable_event"}
        for event in events:
            if not isinstance(event, dict) or set(event) != {"start_s", "end_s", "action", "description", "evidence", "uncertainty"}:
                raise ValueError("invalid event fields")
            if event["action"] not in allowed_actions or not isinstance(event["description"], str) or not 1 <= len(event["description"]) <= 240:
                raise ValueError("invalid event action or description")
            if not isinstance(event["uncertainty"], str) or len(event["uncertainty"]) > 240:
                raise ValueError("invalid uncertainty")
            evidence = event["evidence"]
            if not isinstance(evidence, list) or not 1 <= len(evidence) <= 3 or any(not isinstance(item, str) or not 1 <= len(item) <= 160 for item in evidence):
                raise ValueError("invalid evidence")
        return events

    def metadata(self, path: Path) -> float:
        p = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return float(p.stdout.strip())

    def frames(self, path: Path, out: Path, start: float, end: float) -> list[Path]:
        out.mkdir(parents=True, exist_ok=True)
        # timestamps are encoded in filenames and generated chronologically.
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                str(start),
                "-to",
                str(end),
                "-i",
                str(path),
                "-vf",
                f"fps={SAMPLE_FPS},scale='min(768,iw)':-2",
                str(out / "%06d.jpg"),
            ],
            capture_output=True,
            check=True,
        )
        return sorted(out.glob("*.jpg"))

    def track_video(self, path: Path, out: Path, duration: float) -> list[dict]:
        """Decode at 5 fps on CPU, then retain ByteTrack state for this video."""
        import cv2
        from ultralytics import YOLO

        model_path = Path(
            os.getenv(
                "BEHAVIOR_YOLO_MODEL",
                str(
                    Path(__file__).resolve().parent.parent
                    / "person-detect"
                    / "yolo26s.pt"
                ),
            )
        )
        if not model_path.is_file():
            raise RuntimeError(f"configured person model is unavailable: {model_path}")
        require_gpu = os.getenv("REQUIRE_GPU", "1").strip().lower() not in {
            "0",
            "false",
            "no",
        }
        if require_gpu:
            import torch

            if not torch.cuda.is_available():
                raise RuntimeError(
                    "GPU is required for person tracking but CUDA is unavailable"
                )
        device = os.getenv("BEHAVIOR_YOLO_DEVICE", "cuda:0" if require_gpu else "cpu")
        model = YOLO(model_path)  # one worker owns both model and a per-video tracker.
        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        step = max(1, round(fps / 5))
        index = 0
        out.mkdir(parents=True, exist_ok=True)
        samples = []
        try:
            while True:
                ok, image = cap.read()
                if not ok:
                    break
                if index % step == 0:
                    frame = out / f"track-{index:08d}.jpg"
                    if not cv2.imwrite(str(frame), image):
                        raise RuntimeError("could not prepare tracking frame")
                    samples.append((index / fps, frame))
                index += 1
        finally:
            cap.release()
        if not samples:
            raise RuntimeError("video decode produced no tracking frames")
        observations = []
        for stamp, frame in samples:
            rs = model.track(
                str(frame),
                persist=True,
                tracker="bytetrack.yaml",
                classes=[0],
                verbose=False,
                device=device,
            )
            if not rs or rs[0].boxes.id is None:
                continue
            ids = rs[0].boxes.id.tolist()
            boxes = rs[0].boxes.xyxy.tolist()
            observations.extend(
                {
                    "time_s": stamp,
                    "track_id": str(int(i)),
                    "box": [round(float(v), 1) for v in b],
                    "normalized_box": [round(float(v) / (rs[0].orig_shape[1] if k % 2 == 0 else rs[0].orig_shape[0]), 6) for k, v in enumerate(b)],
                }
                for i, b in zip(ids, boxes)
            )
        return observations

    def infer(
        self,
        frames: list[Path],
        start: float,
        end: float,
        scene: dict,
        tracks: list[dict] | None = None,
        capture_context: dict | None = None,
    ) -> list[dict]:
        import urllib.request

        timestamps = [round(start + i / SAMPLE_FPS, 3) for i in range(len(frames))]
        images = []
        for stamp, f in zip(timestamps, frames):
            images.append({"type": "text", "text": f"Frame timestamp: {stamp:.3f}s"})
            images.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/jpeg;base64,"
                        + base64.b64encode(f.read_bytes()).decode()
                    },
                }
            )
        focus_note = (
            "Each image has two panels of the SAME moment: full scene LEFT, enlarged detail RIGHT. These are not two people or two cameras. "
            if frames and frames[0].stem.endswith("-focus") else ""
        )
        if EVENT_POLICY == "observable-v3":
            prompt = (
                "Review the chronological frames for observable physical actions, using the supplied timestamps. "
                + focus_note
                + "Compare changes across frames. Return at most four concise events, one per continuous action. "
                "Action definitions: climbing = lifting the body onto or over a wall/fence/obstacle or climbing through a window; ordinary stairs are not climbing. "
                "boundary_entry = visibly passing through a window or over/through an unusual barrier; routine door entry is not a candidate. "
                "access_interaction = repeated forceful pulls, pushes or attempts at a closed access point; simply opening/closing a door is not enough. "
                "object_tampering = visible striking, prying, cutting or damaging an object; merely touching or standing beside it is not enough. "
                "other_observable_event = another concrete non-routine physical action such as a fall or physical conflict, described specifically. "
                "Standing, walking, talking, gathering, ordinary cart pushing, carrying items and routine vehicle interaction must not create events by themselves. "
                "For each event give first and last supporting timestamps, the specific physical action, and one to three distinct observations with timestamps. "
                "Do not infer identity, intent, guilt, authorization or traits from appearance. Uncertainty about intent does not erase a visible action: describe the action and state what cannot be determined. "
                "If no qualifying physical action is visible, return exactly {\"events\":[]}. Never emit a placeholder, generic person-presence alert or speculation without visible evidence. "
                f"Frame timestamps: {timestamps}. Window: {start:.2f}-{end:.2f}s. "
                f"Approved scene context (advisory, not proof): {_json(scene)}. "
                f"Capture context: {_json(capture_context or {})}. Mention a schedule only when explicitly supplied."
            )
        else:
            prompt = (
                "Review this chronological 8-second video window. "
                + focus_note
                + "Frames are ordered and correspond to these exact video timestamps: "
                f"{timestamps}. Create events only for concrete non-routine candidate behaviors worth human review: climbing, unusual boundary entry, repeated access interaction, possible object tampering, or another specifically observable non-routine action. "
                    "Routine walking, gathering, or carrying tools alone must produce an empty events list. Use action only from climbing, boundary_entry, access_interaction, object_tampering, other_observable_event. "
                    "Do not label criminality. Keep an observable candidate event when its interpretation is uncertain and explain that uncertainty. Mention after-hours only when capture context supplies an approved schedule. "
                    "For no qualifying observation, return exactly {\"events\":[]}; never create a placeholder event. "
                "Do not infer identity, intent, guilt, danger, or clothing-based traits. Geometry is advisory, not proof. "
                "Return JSON {events:[{start_s,end_s,action,description,evidence,uncertainty}]}; use an empty array when uncertain. "
                f"Window is {start:.2f}-{end:.2f}s; scene context: {_json(scene)}; "
                f"optional person-track observations (not evidence of involvement): {_json((tracks or [])[:80])}; capture context: {_json(capture_context or {})}"
            )
        event_schema = {
            "type": "object", "required": ["events"], "additionalProperties": False,
            "properties": {"events": {"type": "array", "items": {
                "type": "object", "required": ["start_s", "end_s", "action", "description", "evidence", "uncertainty"], "additionalProperties": False,
                "properties": {"start_s": {"type": "number"}, "end_s": {"type": "number"}, "action": {"type": "string", "enum": ["climbing", "boundary_entry", "access_interaction", "object_tampering", "other_observable_event"]}, "description": {"type": "string", "minLength": 1}, "evidence": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}, "uncertainty": {"type": "string"}}
            }}}
        }
        event_item = event_schema["properties"]["events"]["items"]
        event_schema["properties"]["events"]["maxItems"] = 4
        event_item["properties"]["description"]["maxLength"] = 240
        event_item["properties"]["evidence"]["maxItems"] = 3
        event_item["properties"]["evidence"]["items"]["maxLength"] = 160
        event_item["properties"]["uncertainty"]["maxLength"] = 240
        payload = (
            {
                "model": self.model_name,
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": prompt}, *images],
                    }
                ],
                "temperature": 0.0 if EVENT_POLICY == "observable-v3" else 0.1,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "behavior_events",
                        "strict": True,
                        "schema": event_schema,
                    },
                },
            }
        )
        initial = min(4096, max(1, int(os.getenv("BEHAVIOR_EVENT_MAX_TOKENS", "1536"))))
        retry = min(4096, max(initial, int(os.getenv("BEHAVIOR_EVENT_RETRY_MAX_TOKENS", "3072"))))
        for attempt, budget in enumerate((initial, retry), 1):
            parsed, finish_reason, model = self._request_events(payload, budget, attempt)
            if finish_reason == "length":
                if attempt == 2:
                    raise RuntimeError(f"event model response failed (attempt=2, model={model}, finish_reason=length): output truncated after retry")
                import logging
                logging.getLogger(__name__).warning("Retrying truncated event response: model=%s attempt=%s budget=%s", model, attempt, budget)
                continue
            try:
                return self._validate_event_output(parsed)
            except ValueError as exc:
                raise RuntimeError(f"event model response failed (attempt={attempt}, model={model}, finish_reason={finish_reason}): {exc}") from exc
        raise RuntimeError(f"event model response failed (attempt=2, model={self.model_name}, finish_reason=length): output truncated after retry")

    def suggest_scene(self, frame: Path) -> list[dict]:
        """Ask the same local VLM for editable, explicitly uncertain proposals."""
        import urllib.request

        if not frame.is_file():
            raise RuntimeError("Representative frame is unavailable")
        image = (
            "data:image/jpeg;base64," + base64.b64encode(frame.read_bytes()).decode()
        )
        text = (
            "Suggest visible scene regions from this frame only. Do not claim boundaries are exact. "
            "Return JSON {regions:[{id,label,kind,points:[[x,y],...]}]}; x/y must be normalized 0..1, "
            "kind must be fence, entrance, restricted, or other, each polygon has at least 3 points. "
            "For no reliable region return exactly {\"regions\":[]}. An illustrative valid region is "
            "{\"id\":\"entrance-1\",\"label\":\"visible entrance\",\"kind\":\"entrance\",\"points\":[[0.1,0.2],[0.3,0.2],[0.3,0.5]]}. "
            "These are unapproved editable proposals."
        )
        scene_schema = {
            "type": "object",
            "required": ["regions"],
            "additionalProperties": False,
            "properties": {
                "regions": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "required": ["id", "label", "kind", "points"],
                        "additionalProperties": False,
                        "properties": {
                            "id": {"type": "string", "minLength": 1, "maxLength": 80},
                            "label": {"type": "string", "minLength": 1, "maxLength": 120},
                            "kind": {"type": "string", "enum": ["fence", "entrance", "restricted", "other"]},
                            "points": {"type": "array", "minItems": 3, "maxItems": 32, "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number", "minimum": 0, "maximum": 1}}},
                        },
                    },
                }
            },
        }
        body = _json(
            {
                "model": self.model_name,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": text},
                            {"type": "image_url", "image_url": {"url": image}},
                        ],
                    }
                ],
                "temperature": 0.1,
                "max_tokens": int(os.getenv("BEHAVIOR_SCENE_MAX_TOKENS", "512")),
                "response_format": {"type": "json_schema", "json_schema": {"name": "scene_regions", "strict": True, "schema": scene_schema}},
            }
        ).encode()
        req = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=180) as response:
            data = json.loads(response.read())
        raw = data["choices"][0]["message"]["content"]
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(parsed, dict) or not isinstance(parsed.get("regions"), list):
            raise RuntimeError("model returned malformed scene output")
        regions = parsed["regions"]
        _valid_scene({"approved": False, "regions": regions, "schedule": None})
        return regions


class BehaviorWorker:
    def __init__(self, store: Store, analyzer=None):
        self.store, self.analyzer = store, analyzer or TemporalAnalyzer()
        self.stop_event = threading.Event()
        self.thread = None
        self.model_lock = threading.Lock()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(
            target=self.loop, daemon=True, name="behavior-worker"
        )
        self.thread.start()

    def loop(self):
        while not self.stop_event.is_set():
            row = self.store.one(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1"
            )
            if not row:
                self.stop_event.wait(0.2)
                continue
            self.run_job(row["id"])

    def cancelled(self, jid):
        r = self.store.one("SELECT cancelled FROM jobs WHERE id=?", (jid,))
        return not r or bool(r[0])

    def setjob(self, jid, **kw):
        values = {**kw, "updated_at": utcnow()}
        cols = ", ".join(f"{k}=?" for k in values)
        self.store.run(f"UPDATE jobs SET {cols} WHERE id=?", (*values.values(), jid))

    def run_job(self, jid):
        j = self.store.one("SELECT * FROM jobs WHERE id=?", (jid,))
        if not j or self.cancelled(jid):
            self.setjob(jid, status="cancelled", stage="cancelled")
            return
        self.setjob(jid, status="processing", stage="preparing", progress=2)
        try:
            if j["type"] == "annotations":
                from .saved_annotations import run_annotation_job
                run_annotation_job(self, j)
                return
            if j["type"] == "scene":
                self._scene(j)
                return
            self._analysis(j)
        except Exception as e:
            if j["type"] == "annotations":
                cancelled = self.cancelled(jid) or isinstance(e, InterruptedError)
                self.setjob(jid, status="cancelled" if cancelled else "error",
                            stage="cancelled" if cancelled else "error", error=str(e), progress=100)
                return
            self.setjob(jid, status="error", stage="error", error=str(e), progress=100)
            if j["type"] == "scene":
                self.store.run(
                    "UPDATE videos SET scene_status='error',scene_error=? WHERE id=?",
                    (str(e), j["video_id"]),
                )
            else:
                self.store.run(
                    "UPDATE analysis_windows SET status='error' "
                    "WHERE job_id=? AND status NOT IN ('done','error')",
                    (jid,),
                )
                self.store.run(
                    "UPDATE videos SET status='error',error=? WHERE id=?",
                    (str(e), j["video_id"]),
                )

    def _scene(self, j):
        # Suggestions are generated from representative video evidence; without a dedicated
        # scene model this remains an explicit error rather than fabricated geometry.
        v = self.store.one("SELECT * FROM videos WHERE id=?", (j["video_id"],))
        version = v["scene_version"]
        self.store.run(
            "UPDATE videos SET scene_status='processing',scene_error=NULL WHERE id=?",
            (v["id"],),
        )
        self.setjob(j["id"], stage="scene_suggest", progress=30)
        if self.cancelled(j["id"]):
            self.setjob(j["id"], status="cancelled", stage="cancelled", progress=100)
            return
        try:
            if not hasattr(self.analyzer, "suggest_scene"):
                raise RuntimeError("Scene suggestion model is unavailable")
            regions = self.analyzer.suggest_scene(Path(v["frame_path"]))
            if self.cancelled(j["id"]):
                self.setjob(
                    j["id"], status="cancelled", stage="cancelled", progress=100
                )
                return
            cur = self.store.one(
                "SELECT scene_version,scene_approved FROM videos WHERE id=?", (v["id"],)
            )
            if cur["scene_version"] == version and not cur["scene_approved"]:
                self.store.run(
                    "UPDATE videos SET scene_status='suggested',regions=? WHERE id=?",
                    (_json(regions), v["id"]),
                )
            self.setjob(j["id"], status="done", stage="done", progress=100)
        except Exception as exc:
            cur = self.store.one(
                "SELECT scene_version,scene_approved FROM videos WHERE id=?", (v["id"],)
            )
            if cur and cur["scene_version"] == version and not cur["scene_approved"]:
                self.store.run(
                    "UPDATE videos SET scene_status='error',scene_error=? WHERE id=?",
                    (str(exc), v["id"]),
                )
            self.setjob(
                j["id"], status="error", stage="error", error=str(exc), progress=100
            )

    def _analysis(self, j):
        v = self.store.one("SELECT * FROM videos WHERE id=?", (j["video_id"],))
        # Restart recovery reruns a job from the beginning; do not duplicate its
        # previous partial trace. A new reanalysis job retains earlier traces.
        self.store.run("DELETE FROM candidate_traces WHERE job_id=?", (j["id"],))
        self.store.run("DELETE FROM analysis_windows WHERE job_id=?", (j["id"],))
        path = Path(v["path"])
        self.store.run(
            "UPDATE videos SET status='processing',error=NULL WHERE id=?", (v["id"],)
        )
        self.setjob(j["id"], stage="normalizing", progress=1)
        normalized = self.store.media / f"{v['id']}.mp4"
        if path != normalized:
            try:
                temporary = self.store.media / f"{v['id']}.normalizing.mp4"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(path),
                        "-map",
                        "0:v:0?",
                        "-map",
                        "0:a?",
                        "-vf",
                        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                        "-c:v",
                        "libx264",
                        "-crf",
                        "23",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "aac",
                        "-movflags",
                        "+faststart",
                        str(temporary),
                    ],
                    capture_output=True,
                    check=True,
                )
                if not temporary.is_file() or not temporary.stat().st_size:
                    raise RuntimeError("normalization produced no media")
                temporary.replace(normalized)
                original = path
                path = normalized
                self.store.run(
                    "UPDATE videos SET path=? WHERE id=?", (str(path), v["id"])
                )
                original.unlink(missing_ok=True)
                v = self.store.one("SELECT * FROM videos WHERE id=?", (v["id"],))
            except Exception as exc:
                raise RuntimeError(f"video normalization failed: {exc}") from exc
        duration = float(v["duration_s"] or self.analyzer.metadata(path))
        self.store.run("UPDATE videos SET duration_s=? WHERE id=?", (duration, v["id"]))
        windows = [
            (round(s, 3), round(min(s + WINDOW_S, duration), 3))
            for s in _starts(duration)
        ]
        self.setjob(j["id"], stage="tracking", progress=5)
        try:
            with self.model_lock:
                track_observations = self.analyzer.track_video(
                    path, self.store.frames / f"{v['id']}-tracks", duration
                )
        except Exception as exc:
            raise RuntimeError(f"person tracking failed: {exc}") from exc
        proposed = []
        scene = self.store.scene(v)
        capture_context = {"captured_at": v["captured_at"], "timezone": v["timezone"]}
        if not v["captured_at"] or not scene["approved"]:
            scene = {**scene, "schedule": None}
        for n, (start, end) in enumerate(windows):
            if self.cancelled(j["id"]):
                self.setjob(
                    j["id"], status="cancelled", stage="cancelled", progress=100
                )
                self.store.run(
                    "UPDATE videos SET status='cancelled' WHERE id=?", (v["id"],)
                )
                return
            self.setjob(
                j["id"],
                stage="sampling",
                progress=5 + int(80 * n / max(1, len(windows))),
            )
            folder = self.store.frames / f"{v['id']}-{n}"
            model_name = getattr(self.analyzer, "model_name", "unknown")
            self.store.run(
                "INSERT OR REPLACE INTO analysis_windows "
                "(job_id,video_id,window_index,start_s,end_s,frame_count,status,candidate_count,model,config_version) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (j["id"], v["id"], n, start, end, 0, "sampling", 0, model_name, CONFIG_VERSION),
            )
            frames = self.analyzer.frames(path, folder, start, end)
            if not frames:
                raise RuntimeError(
                    f"could not sample video window {start:.2f}-{end:.2f}s"
                )
            window_tracks = [
                o for o in track_observations if start <= o["time_s"] <= end
            ]
            if FOCUS_VIEW:
                from .views import context_detail_frames
                frames = context_detail_frames(frames, window_tracks)
            self.store.run(
                "UPDATE analysis_windows SET frame_count=?,status='inference' "
                "WHERE job_id=? AND window_index=?",
                (len(frames), j["id"], n),
            )
            try:
                with self.model_lock:
                    observations = self.analyzer.infer(
                        frames, start, end, scene, window_tracks, capture_context
                    )
            except Exception:
                self.store.run(
                    "UPDATE analysis_windows SET status='error' WHERE job_id=? AND window_index=?",
                    (j["id"], n),
                )
                raise
            if not isinstance(observations, list):
                raise RuntimeError("model returned malformed event output")
            self.store.run(
                "UPDATE analysis_windows SET candidate_count=? WHERE job_id=? AND window_index=?",
                (len(observations), j["id"], n),
            )
            for x in observations:
                if not isinstance(x, dict):
                    raise RuntimeError("model returned malformed event")
                required = ("start_s", "end_s", "action", "description", "evidence", "uncertainty")
                if any(key not in x for key in required):
                    raise RuntimeError("model returned an incomplete event")
                if not isinstance(x["description"], str) or not x["description"].strip():
                    raise RuntimeError("model returned an event without a description")
                if (not isinstance(x["evidence"], list) or not x["evidence"] or any(not isinstance(item, str) or not item.strip() for item in x["evidence"])):
                    raise RuntimeError("model returned invalid event evidence")
                if not isinstance(x["uncertainty"], str):
                    raise RuntimeError("model returned invalid event uncertainty")
                try:
                    a = max(start, float(x.get("start_s", start)))
                    b = min(end, float(x.get("end_s", end)))
                except (TypeError, ValueError) as exc:
                    raise RuntimeError(
                        "model returned invalid event timestamps"
                    ) from exc
                if not math.isfinite(a) or not math.isfinite(b) or b <= a:
                    raise RuntimeError("model returned invalid event span")
                action = str(x.get("action", ""))
                if action not in {
                    "climbing",
                    "boundary_entry",
                    "access_interaction",
                    "object_tampering",
                    "other_observable_event",
                }:
                    raise RuntimeError("model returned an invalid action tag")
                reason = _candidate_rejection_reason(x)
                self.store.run(
                    "INSERT INTO candidate_traces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, j["id"], v["id"], n, a, b, action,
                     x["description"], _json(x["evidence"]), x["uncertainty"],
                     "rejected" if reason else "accepted", reason or "", getattr(self.analyzer, "model_name", "unknown"),
                     CONFIG_VERSION, utcnow()),
                )
                if reason:
                    continue
                # Tracks provide optional temporal context.  They do not establish
                # involvement, so only overlapping IDs are listed and descriptions
                # must remain grounded in the VLM's observable evidence.
                tracks = sorted(
                    {o["track_id"] for o in track_observations if a <= o["time_s"] <= b}
                )
                proposed.append(
                    {
                        "start_s": a,
                        "end_s": b,
                        "action": action,
                        "description": str(x.get("description", ""))[:2000],
                        "evidence": x.get("evidence", []),
                        "uncertainty": str(
                            x.get(
                                "uncertainty", "Model interpretation may be incomplete."
                            )
                        )[:1000],
                        "track_ids": tracks,
                    }
                )
            self.store.run(
                "UPDATE analysis_windows SET status='done' WHERE job_id=? AND window_index=?",
                (j["id"], n),
            )
        for event in _merge(proposed):
            self._save_event(v, event)
        self.store.run("UPDATE videos SET status='done' WHERE id=?", (v["id"],))
        self.setjob(j["id"], status="done", stage="done", progress=100)

    def _save_event(self, v, e):
        eid = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"behavior:{v['id']}:{e['action'].strip().lower()}:{e['start_s']:.3f}:{e['end_s']:.3f}",
        ).hex
        clip = self.store.clips / f"{eid}.mp4"
        # H.264 compressed 5 sec context, bounded at source limits.
        start = max(0, e["start_s"] - 2.5)
        end = min(float(v["duration_s"]), e["end_s"] + 2.5)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                str(start),
                "-to",
                str(end),
                "-i",
                v["path"],
                "-vf",
                "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-c:v",
                "libx264",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(clip),
            ],
            capture_output=True,
            check=True,
        )
        self.store.run(
            "INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                eid,
                v["id"],
                e["start_s"],
                e["end_s"],
                e["action"],
                e["description"],
                _json(e["evidence"] if isinstance(e["evidence"], list) else []),
                e["uncertainty"],
                _json(e["track_ids"]),
                "unreviewed",
                0,
                "",
                str(clip),
                getattr(self.analyzer, "model_name", "unknown"),
                config_version(),
            ),
        )
        self.store.run(
            "INSERT OR IGNORE INTO outbox VALUES (?,?,?,?,?)",
            (uuid.uuid4().hex, eid, utcnow(), "pending_integration", e["action"]),
        )


def _starts(duration):
    if duration <= WINDOW_S:
        return [0.0]
    x = 0.0
    out = []
    while x < duration:
        out.append(x)
        if x + WINDOW_S >= duration:
            break
        x += STRIDE_S
    return out


def _has_non_routine_evidence(event: dict) -> bool:
    return _candidate_rejection_reason(event) is None


def _candidate_rejection_reason(event: dict) -> str | None:
    """Require an observable action, not a model label for ordinary presence.

    This is a conservative alert gate, not a classifier. It cannot establish
    intent or recover a missed action; novel actions need human review and an
    explicit evidence rule before they are allowed to create notifications.
    """
    action = event["action"]
    words = " ".join([event["description"], *event["evidence"]]).lower()
    force = r"\b(?:pry|pries|pried|prying|break|breaking|broke|smash\w*|damag\w*|strik\w*|struck|forc\w*|cut\w*|shatter\w*)\b"
    if action == "climbing":
        return None
    if action == "boundary_entry":
        barrier = re.search(r"\b(?:fence|wall|barrier|window|gate)\b", words)
        crossing = re.search(r"\b(?:cross\w*|climb\w*|vault\w*|crawl\w*|squeez\w*|(?:pass\w*|enter\w*) (?:over|through))\b", words)
        return None if barrier and crossing else "no_visible_barrier_crossing"
    if action == "access_interaction":
        access = re.search(r"\b(?:door|window|gate|lock|fence|vehicle|car|van|truck)\b", words)
        repeated = re.search(r"\b(?:repeated\w*|multiple|several)\b.{0,35}\b(?:pull\w*|push\w*|attempt\w*|try|tries|tried|trying)\b", words)
        return None if access and (re.search(force, words) or repeated) else "no_forceful_access_attempt"
    if action == "object_tampering":
        return None if re.search(force, words) else "no_visible_object_damage"
    if action == "other_observable_event":
        return None if re.search(r"\b(?:fell|fall\w*|collaps\w*|punch\w*|kick\w*|fight\w*|struck|drag\w*)\b", words) else "no_specific_physical_incident"
    return "unsupported_action"


def _merge(events, gap=None):
    gap = MERGE_GAP_S if gap is None else gap
    out = []
    for e in sorted(events, key=lambda x: (x["action"].lower(), x["start_s"])):
        prev = next(
            (
                x
                for x in reversed(out)
                if x["action"].lower() == e["action"].lower()
                and e["start_s"] <= x["end_s"] + gap
            ),
            None,
        )
        if prev:
            prev["end_s"] = max(prev["end_s"], e["end_s"])
            prev["track_ids"] = sorted(set(prev["track_ids"] + e["track_ids"]))
            prev["evidence"] = (prev["evidence"] + e["evidence"])[:20]
        else:
            out.append(e)
    return sorted(out, key=lambda x: x["start_s"])


def _valid_scene(data):
    if not isinstance(data, dict) or not isinstance(data.get("approved"), bool):
        raise ValueError("approved must be boolean")
    regions = data.get("regions", [])
    if not isinstance(regions, list):
        raise ValueError("regions must be a list")
    for r in regions:
        if (
            not isinstance(r, dict)
            or r.get("kind") not in {"fence", "entrance", "restricted", "other"}
            or not isinstance(r.get("id"), str)
            or not isinstance(r.get("label"), str)
        ):
            raise ValueError("invalid region")
        pts = r.get("points")
        if (
            not isinstance(pts, list)
            or len(pts) < 3
            or any(
                not isinstance(p, list)
                or len(p) != 2
                or any(not isinstance(x, (int, float)) or x < 0 or x > 1 for x in p)
                for p in pts
            )
        ):
            raise ValueError("region points must be normalized polygons")
    schedule = data.get("schedule")
    if schedule is not None:
        if not isinstance(schedule, dict) or not all(
            isinstance(schedule.get(k), str) for k in ("start", "end", "timezone")
        ):
            raise ValueError("invalid schedule")
        try:
            ZoneInfo(schedule["timezone"])
        except Exception:
            raise ValueError("invalid schedule timezone")
        try:
            datetime.strptime(schedule["start"], "%H:%M")
            datetime.strptime(schedule["end"], "%H:%M")
        except ValueError:
            raise ValueError("schedule times must be HH:MM")
    return regions, schedule


def create_app(config: dict | None = None) -> Flask:
    config = config or {}
    access = TailscaleAccess.from_config(config)
    root = Path(config.get("BEHAVIOR_RUNTIME", Path("runtime") / "behavior"))
    store = config.get("BEHAVIOR_STORE") or Store(root)
    worker = BehaviorWorker(store, config.get("BEHAVIOR_ANALYZER"))
    camera_limits = CameraQueueLimits(
        global_pending=int(config.get("BEHAVIOR_CAMERA_GLOBAL_PENDING", 8)),
        per_camera_pending=int(config.get("BEHAVIOR_CAMERA_PER_CAMERA_PENDING", 2)),
        retry_after_s=int(config.get("BEHAVIOR_CAMERA_RETRY_AFTER_S", 10)),
    )
    camera_queue = CameraQueue(store, camera_limits)
    secret_root = Path(config.get("BEHAVIOR_BOUNDARY_SECRETS_DIR", os.getenv(
        "BEHAVIOR_BOUNDARY_SECRETS_DIR", str(store.root / "camera-secrets")
    )))
    boundary_secrets = CameraSecrets(secret_root)
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
        BEHAVIOR_STORE=store,
        BEHAVIOR_WORKER=worker,
        BEHAVIOR_CAMERA_QUEUE=camera_queue,
        BEHAVIOR_BOUNDARY_SECRETS=boundary_secrets,
        BEHAVIOR_TAILSCALE_ACCESS=access,
        BEHAVIOR_BOUNDARY_YOLO_MODEL=config.get("BEHAVIOR_BOUNDARY_YOLO_MODEL", os.getenv("BEHAVIOR_BOUNDARY_YOLO_MODEL", "")),
        BEHAVIOR_BOUNDARY_DETECTOR_CONFIG=config.get("BEHAVIOR_BOUNDARY_DETECTOR_CONFIG"),
    )

    @app.before_request
    def require_tailscale_identity():
        if access.denial_reason(request):
            # Do not reveal whether a login header was absent, malformed, or
            # simply belongs to a different tailnet user.
            return json_error("not authorized", 403)

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_):
        return json_error("video too large", 413)

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return json_error(exc.description, exc.code or 500)

    bp = behavior_blueprint(store, worker, camera_queue, boundary_secrets)
    app.register_blueprint(bp)

    from .saved_annotations import register_saved_annotations
    register_saved_annotations(app, store)
    from .fence_setup import register_fence_setup
    register_fence_setup(app, store, worker)

    from .benchmark_showcase import register_benchmark_showcase

    register_benchmark_showcase(app, Path(config.get(
        "BEHAVIOR_BENCHMARK_ROOT", os.getenv(
            "BEHAVIOR_BENCHMARK_ROOT", str(store.root / "benchmark-showcase")
        )
    )))

    @app.get("/")
    def home():
        return redirect("/review")

    @app.get("/review")
    def review():
        from flask import render_template

        return render_template("review.html")

    if config.get("BEHAVIOR_START_WORKER", True):
        worker.start()
    return app


def behavior_blueprint(store: Store, worker: BehaviorWorker, camera_queue: CameraQueue | None = None,
                       boundary_secrets: CameraSecrets | None = None):
    bp = Blueprint("behavior", __name__)
    camera_queue = camera_queue or CameraQueue(store, CameraQueueLimits())
    boundary_secrets = boundary_secrets or CameraSecrets(store.root / "camera-secrets")

    def boundary_payload(camera_id: str):
        camera = store.boundary_camera(camera_id)
        if not camera:
            return None
        camera["rtsp_configured"] = boundary_secrets.configured(camera_id)
        camera["source_configured"] = (bool(camera["replay_asset_id"] and store.replay_asset(camera["replay_asset_id"]))
                                       if camera["source_kind"] == "replay" else camera["rtsp_configured"])
        return {"camera": camera, "collector": camera["collector"],
                "desired_state": camera["desired_state"], "desired_updated_at": camera["desired_updated_at"]}

    @bp.get("/api/cameras")
    def boundary_camera_list():
        cameras = []
        for camera in store.boundary_cameras():
            camera["rtsp_configured"] = boundary_secrets.configured(camera["id"])
            camera["source_configured"] = (bool(camera["replay_asset_id"] and store.replay_asset(camera["replay_asset_id"]))
                                           if camera["source_kind"] == "replay" else camera["rtsp_configured"])
            cameras.append(camera)
        return jsonify({"cameras": cameras})

    @bp.get("/api/replay-assets")
    def boundary_replay_assets():
        return jsonify({"assets": store.replay_assets()})

    @bp.put("/api/cameras/<camera_id>")
    def boundary_camera_put(camera_id):
        try:
            validate_camera_id(camera_id)
            store.boundary_update_config(camera_id, request.get_json(force=True))
        except Exception as exc:
            return json_error(str(exc))
        return jsonify(boundary_payload(camera_id))

    @bp.post("/api/cameras/<camera_id>/setup")
    def boundary_setup(camera_id):
        try:
            validate_camera_id(camera_id)
            store.boundary_ensure_camera(camera_id)
            camera = store.boundary_camera(camera_id)
            if not camera or (camera["source_kind"] == "rtsp" and not boundary_secrets.configured(camera_id)) or (camera["source_kind"] == "replay" and not camera["replay_asset_id"]):
                return json_error("selected source is not configured locally", 409)
            store.boundary_set_desired(camera_id, "setup")
        except Exception as exc:
            return json_error(str(exc))
        return jsonify(boundary_payload(camera_id)), 202

    @bp.get("/api/cameras/<camera_id>/previews/<preview_id>")
    def boundary_preview(camera_id, preview_id):
        try:
            validate_camera_id(camera_id)
            preview_id = validate_id(preview_id, PREVIEW_ID, "preview id")
        except ValueError as exc:
            return json_error(str(exc))
        row = store.one("SELECT path FROM boundary_previews WHERE id=? AND camera_id=?", (preview_id, camera_id))
        if not row or not Path(row["path"]).is_file():
            return json_error("reference preview not found", 404)
        return send_file(Path(row["path"]).resolve(), mimetype="image/jpeg")

    @bp.post("/api/cameras/<camera_id>/reference-views")
    def boundary_reference_view(camera_id):
        try:
            validate_camera_id(camera_id)
            data = request.get_json(force=True)
            if not isinstance(data, dict) or set(data) - {"preview_id", "lines"} or "preview_id" not in data:
                raise ValueError("reference view requires preview_id and optional lines")
            revision = store.boundary_create_revision(camera_id, data["preview_id"], data.get("lines"))
        except Exception as exc:
            return json_error(str(exc))
        return jsonify({"revision": revision, **(boundary_payload(camera_id) or {})}), 201

    @bp.post("/api/cameras/<camera_id>/reference-views/register")
    def boundary_reference_register(camera_id):
        try:
            validate_camera_id(camera_id)
            data = request.get_json(force=True)
            if not isinstance(data, dict) or set(data) != {"preview_id"}:
                raise ValueError("registration requires preview_id")
            # The sidecar owns OpenCV work; this only persists a bounded request.
            store.boundary_request_registration(camera_id, data["preview_id"])
        except Exception as exc:
            return json_error(str(exc))
        return jsonify(boundary_payload(camera_id)), 202

    @bp.get("/api/cameras/<camera_id>/reference-views/<revision_id>")
    def boundary_reference_image(camera_id, revision_id):
        try:
            revision_id = validate_id(revision_id, VIEW_ID, "view revision id")
        except ValueError as exc:
            return json_error(str(exc))
        row = store.one("SELECT image_path FROM boundary_view_revisions WHERE id=? AND camera_id=?", (revision_id, camera_id))
        if not row or not Path(row["image_path"]).is_file():
            return json_error("reference view not found", 404)
        return send_file(Path(row["image_path"]).resolve(), mimetype="image/jpeg")

    @bp.post("/api/cameras/<camera_id>/reference-views/<revision_id>/approve")
    def boundary_reference_approve(camera_id, revision_id):
        try:
            validate_camera_id(camera_id)
            store.boundary_approve_revision(camera_id, revision_id)
        except Exception as exc:
            return json_error(str(exc))
        return jsonify(boundary_payload(camera_id))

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
        except Exception as exc:
            return json_error(str(exc))
        # This response reports the last sidecar heartbeat. `desired_state` is
        # separate because the HTTP request cannot claim capture has started.
        return jsonify(boundary_payload(camera_id)), 202

    @bp.get("/api/cameras/<camera_id>/sessions")
    def boundary_session_list(camera_id):
        try:
            validate_camera_id(camera_id)
        except ValueError as exc:
            return json_error(str(exc))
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
        except Exception as exc:
            return json_error(str(exc))
        return jsonify({"session": session, **(boundary_payload(camera_id) or {})}), 202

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
        return jsonify(boundary_payload(camera_id)), 202

    @bp.post("/api/cameras/<camera_id>/test-sessions/<session_id>/expected-crossings")
    def boundary_expected_create(camera_id, session_id):
        try:
            session = store.boundary_session(camera_id, session_id)
            if not session or not session["is_test"]:
                return json_error("test session not found", 404)
            crossing_id = store.boundary_expected_crossing(session_id, request.get_json(force=True))
        except Exception as exc:
            return json_error(str(exc), 409 if "frozen" in str(exc) else 400)
        return jsonify({"id": crossing_id, "session": store.boundary_session(camera_id, session_id)}), 201

    @bp.patch("/api/cameras/<camera_id>/test-sessions/<session_id>/expected-crossings/<crossing_id>")
    def boundary_expected_update(camera_id, session_id, crossing_id):
        try:
            existing = store.one("SELECT 1 FROM boundary_session_expected_crossings WHERE id=? AND session_id=?", (crossing_id, session_id))
            if not existing:
                return json_error("expected crossing not found", 404)
            store.boundary_expected_crossing(session_id, request.get_json(force=True), crossing_id)
        except Exception as exc:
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
            interval_id = store.boundary_ordinary_interval(session_id, request.get_json(force=True))
        except Exception as exc:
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
        try:
            validate_camera_id(camera_id)
        except ValueError as exc:
            return json_error(str(exc))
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
                d = datetime.fromisoformat(captured.replace("Z", "+00:00"))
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
        except Exception as e:
            path.unlink(missing_ok=True)
            return json_error(f"invalid video: {e}")
        # representative frame with no user controlled command string
        frame = store.frames / f"{vid}.jpg"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                str(min(duration / 2, 2)),
                "-i",
                str(path),
                "-frames:v",
                "1",
                str(frame),
            ],
            capture_output=True,
        )
        now = utcnow()
        jid = uuid.uuid4().hex
        store.run(
            "INSERT INTO videos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                vid,
                name,
                now,
                captured,
                tz,
                duration,
                "queued",
                None,
                str(path),
                str(frame),
                "empty",
                0,
                "[]",
                None,
                None,
                0,
            ),
        )
        store.run(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (jid, vid, "analysis", "queued", 0, "queued", None, now, now, 0),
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
        try:
            camera_id = validate_camera_id(camera_id)
        except ValueError as exc:
            return json_error(str(exc))
        content_length = request.content_length
        if content_length is not None and content_length > MAX_CAMERA_CHUNK_BYTES + MAX_CAMERA_MULTIPART_OVERHEAD_BYTES:
            return json_error("camera chunk too large", 413)
        try:
            session_id = validate_session_id(request.form.get("capture_session_id"))
            chunk_id = validate_chunk_id(request.form.get("chunk_id"))
        except ValueError as exc:
            return json_error(str(exc))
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
            subprocess.run(
                ["ffmpeg", "-y", "-ss", str(min(duration / 2, 2)), "-i", str(path), "-frames:v", "1", str(frame)],
                capture_output=True,
            )
            now = utcnow()
            jid = uuid.uuid4().hex
            video = (
                vid, f"Camera {camera_id} chunk", now, None, None, duration, "queued", None,
                str(path), str(frame), "empty", 0, "[]", None, None, 0,
            )
            job = (jid, vid, "analysis", "queued", 0, "queued", None, now, now, 0)
            try:
                persisted_video_id, persisted_job_id, duplicate = camera_queue.admit(
                    video=video, job=job, camera_id=camera_id, session_id=session_id, chunk_id=chunk_id, received_at=now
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
        except Exception as exc:
            return json_error(f"invalid camera video: {exc}")
        finally:
            # Only a successfully admitted record owns its source and frame.
            if not store.one("SELECT 1 FROM videos WHERE id=?", (vid,)):
                path.unlink(missing_ok=True)
                frame.unlink(missing_ok=True)

    @bp.get("/api/cameras/<camera_id>")
    def camera_status(camera_id):
        try:
            camera_id = validate_camera_id(camera_id)
        except ValueError as exc:
            return json_error(str(exc))
        pilot = boundary_payload(camera_id)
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
        jid = uuid.uuid4().hex
        now = utcnow()
        store.run(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (jid, vid, "analysis", "queued", 0, "queued", None, now, now, 0),
        )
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
        jid = uuid.uuid4().hex
        now = utcnow()
        store.run(
            "UPDATE videos SET scene_status='queued',scene_error=NULL WHERE id=?",
            (vid,),
        )
        store.run(
            "INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)",
            (jid, vid, "scene", "queued", 0, "queued", None, now, now, 0),
        )
        return jsonify(
            {"job": store.job(store.one("SELECT * FROM jobs WHERE id=?", (jid,)))}
        ), 202

    @bp.put("/api/videos/<vid>/scene")
    def scene_put(vid):
        v = store.one("SELECT * FROM videos WHERE id=?", (vid,))
        if not v:
            return json_error("video not found", 404)
        try:
            regions, schedule = _valid_scene(request.get_json(force=True))
        except Exception as e:
            return json_error(str(e))
        store.run(
            "UPDATE videos SET scene_status=?,scene_approved=?,regions=?,schedule=?,scene_error=NULL,scene_version=scene_version+1 WHERE id=?",
            (
                "approved" if request.json["approved"] else "suggested",
                int(request.json["approved"]),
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
        data = request.get_json(force=True)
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
                    for r in store.all("SELECT * FROM outbox ORDER BY created_at DESC")
                ]
            }
        )

    @bp.get("/api/system")
    def system():
        s = store.cleanup()
        return jsonify(
            {
                "storage": s,
                "worker": {"alive": bool(worker.thread and worker.thread.is_alive())},
                "model": getattr(worker.analyzer, "model_name", "unknown"),
                # Zero-event runs still need to record which variant produced them.
                "config_version": config_version(),
            }
        )

    @bp.get("/api/qualification")
    def qualification():
        model_path = current_app.config.get("BEHAVIOR_BOUNDARY_YOLO_MODEL")
        detector_config = current_app.config.get("BEHAVIOR_BOUNDARY_DETECTOR_CONFIG")
        return jsonify(qualification_report(
            store.root,
            current_detector=current_detector_binding(model_path, detector_config),
        ))

    return bp


def event_obj(e, provenance: dict[str, Any] | None = None):
    value = {
        "id": e["id"],
        "video_id": e["video_id"],
        "start_s": e["start_s"],
        "end_s": e["end_s"],
        "action": e["action"],
        "description": e["description"],
        "evidence": json.loads(e["evidence"] or "[]"),
        "uncertainty": e["uncertainty"],
        "track_ids": json.loads(e["track_ids"] or "[]"),
        "review_status": e["review_status"],
        "pinned": bool(e["pinned"]),
        "correction": e["correction"],
        "clip_url": f"/api/events/{e['id']}/clip",
        "model": e["model"],
        "config_version": e["config_version"],
    }
    if provenance:
        value["boundary_provenance"] = provenance
    return value
