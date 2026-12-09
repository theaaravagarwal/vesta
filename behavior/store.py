"""SQLite persistence: schema, migrations, cleanup and retention."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


from .common import insert_row, utcnow
from .store_boundary import BoundaryStore


# Columns added after first release.  CREATE TABLE above already has them for fresh
# databases; _init() adds them to older files.
ADDED_COLUMNS = {
    "outbox": (
        ("attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("next_attempt_at", "TEXT"),
        ("sent_at", "TEXT"),
        ("last_error", "TEXT"),
        ("kind", "TEXT NOT NULL DEFAULT 'candidate'"),
        ("camera_id", "TEXT"),
    ),
    "events": (("ai_description", "TEXT"), ("enrichment_status", "TEXT NOT NULL DEFAULT 'none'")),
    "jobs": (("kind", "TEXT NOT NULL DEFAULT 'analyze'"),),
}


class Store(BoundaryStore):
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
        self._local = threading.local()
        self.job_event = threading.Event()  # wakes the worker; other processes rely on its poll fallback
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
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY,video_id TEXT,type TEXT,status TEXT,progress INTEGER,stage TEXT,error TEXT,created_at TEXT,updated_at TEXT,cancelled INTEGER DEFAULT 0,kind TEXT NOT NULL DEFAULT 'analyze');
            CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY,video_id TEXT,start_s REAL,end_s REAL,action TEXT,description TEXT,evidence TEXT,uncertainty TEXT,track_ids TEXT,review_status TEXT DEFAULT 'unreviewed',pinned INTEGER DEFAULT 0,correction TEXT DEFAULT '',clip_path TEXT,model TEXT,config_version TEXT,ai_description TEXT,enrichment_status TEXT NOT NULL DEFAULT 'none');
            CREATE TABLE IF NOT EXISTS analysis_windows (job_id TEXT,video_id TEXT,window_index INTEGER,start_s REAL,end_s REAL,frame_count INTEGER,status TEXT,candidate_count INTEGER DEFAULT 0,model TEXT,config_version TEXT,PRIMARY KEY(job_id,window_index));
            CREATE TABLE IF NOT EXISTS candidate_traces (id TEXT PRIMARY KEY,job_id TEXT,video_id TEXT,window_index INTEGER,start_s REAL,end_s REAL,action TEXT,description TEXT,evidence TEXT,uncertainty TEXT,decision TEXT,reason TEXT,model TEXT,config_version TEXT,created_at TEXT);
            CREATE INDEX IF NOT EXISTS candidate_traces_video_job ON candidate_traces(video_id,job_id,window_index);
            CREATE TABLE IF NOT EXISTS outbox (id TEXT PRIMARY KEY,event_id TEXT UNIQUE,created_at TEXT,status TEXT,action TEXT,attempts INTEGER NOT NULL DEFAULT 0,next_attempt_at TEXT,sent_at TEXT,last_error TEXT,kind TEXT NOT NULL DEFAULT 'candidate',camera_id TEXT);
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
            CREATE TABLE IF NOT EXISTS staff_faces (id TEXT PRIMARY KEY,name TEXT NOT NULL,embedding BLOB NOT NULL,opt_in_recorded INTEGER NOT NULL,enrolled_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS boundary_session_ordinary_intervals (id TEXT PRIMARY KEY,session_id TEXT NOT NULL,start_s REAL NOT NULL,end_s REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS boundary_test_segments (id TEXT PRIMARY KEY,session_id TEXT NOT NULL,video_id TEXT NOT NULL,start_s REAL NOT NULL,end_s REAL NOT NULL);
            """)
            columns = {
                row[1] for row in c.execute("PRAGMA table_info(analysis_windows)")
            }
            for column in ("model", "config_version", "attempts"):
                if column not in columns:
                    c.execute(f"ALTER TABLE analysis_windows ADD COLUMN {column} TEXT")
            camera_columns = {row[1] for row in c.execute("PRAGMA table_info(boundary_cameras)")}
            if "desired_test_session_id" not in camera_columns:
                c.execute("ALTER TABLE boundary_cameras ADD COLUMN desired_test_session_id TEXT")
            for table, additions in ADDED_COLUMNS.items():
                present = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
                for column, definition in additions:
                    if column not in present:
                        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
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

    def _tc(self):
        # One cached connection per thread; freed with the thread or the Store.
        c = getattr(self._local, "c", None)
        if c is None:
            c = self._local.c = self.conn()
        return c

    def one(self, q, args=()):
        with self.lock:
            cur = self._tc().execute(q, args)
            try:
                return cur.fetchone()
            finally:
                cur.close()

    def all(self, q, args=()):
        with self.lock:
            return self._tc().execute(q, args).fetchall()

    def _write(self, fn):
        with self.lock:
            c = self._tc()
            try:
                fn(c)
                c.commit()
                self.job_event.set()
            except BaseException:
                c.rollback()
                raise

    def insert(self, table: str, values: dict[str, Any], *, or_ignore: bool = False) -> None:
        self._write(lambda c: insert_row(c, table, values, or_ignore=or_ignore))

    def run(self, q, args=()):
        self._write(lambda c: c.execute(q, args))


    # Staff face allowlist. Embeddings are biometric: only staff_face_embeddings() returns them.
    def add_staff_face(self, face_id: str, name: str, embedding: bytes, opt_in: bool) -> None:
        self.insert("staff_faces", {"id": face_id, "name": name, "embedding": embedding,
                                    "opt_in_recorded": int(opt_in), "enrolled_at": utcnow()})

    def list_staff_faces(self) -> list[dict[str, Any]]:
        rows = self.all("SELECT id,name,opt_in_recorded,enrolled_at FROM staff_faces ORDER BY enrolled_at,id")
        return [{**dict(r), "opt_in_recorded": bool(r["opt_in_recorded"])} for r in rows]

    def staff_face_embeddings(self) -> list[tuple[str, str, bytes]]:
        return [(r["id"], r["name"], r["embedding"]) for r in self.all("SELECT id,name,embedding FROM staff_faces")]

    def delete_staff_face(self, face_id: str) -> bool:
        before = self.one("SELECT COUNT(*) n FROM staff_faces WHERE id=?", (face_id,))["n"]
        self.run("DELETE FROM staff_faces WHERE id=?", (face_id,))
        return bool(before)

    def close(self):
        c, self._local.c = getattr(self._local, "c", None), None
        if c is not None:
            c.close()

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
                age_s = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(receipt)).total_seconds())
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
