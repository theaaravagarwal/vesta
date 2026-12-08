"""Small helpers shared by the behavior modules."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from flask import jsonify


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def json_error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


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


def insert_row(conn: sqlite3.Connection, table: str, values: dict[str, Any], *, or_ignore: bool = False) -> None:
    """Named-column INSERT so added columns never break callers."""
    names = ",".join(values)
    marks = ",".join("?" * len(values))
    verb = "INSERT OR IGNORE" if or_ignore else "INSERT"
    conn.execute(f"{verb} INTO {table} ({names}) VALUES ({marks})", tuple(values.values()))


def video_row(video_id: str, name: str, now: str, *, duration: float, status: str, path: str, frame_path: str,
              captured_at: str | None = None, tz: str | None = None) -> dict[str, Any]:
    return {"id": video_id, "name": name, "created_at": now, "captured_at": captured_at, "timezone": tz,
            "duration_s": duration, "status": status, "error": None, "path": path, "frame_path": frame_path}


def job_row(job_id: str, video_id: str, now: str, job_type: str = "analysis") -> dict[str, Any]:
    return {"id": job_id, "video_id": video_id, "type": job_type, "status": "queued", "progress": 0,
            "stage": "queued", "error": None, "created_at": now, "updated_at": now, "cancelled": 0}


def _enrichment(e) -> dict[str, Any]:
    """Advisory crossing description; a failed run stores {"error": reason} instead."""
    status = e["enrichment_status"] or "none"
    try:
        stored = json.loads(e["ai_description"]) if e["ai_description"] else None
    except ValueError:
        stored = None
    failed = status == "failed" and isinstance(stored, dict)
    return {"enrichment_status": status,
            "ai_description": stored if status == "done" else None,
            "enrichment_error": stored.get("error") if failed else None}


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
        **_enrichment(e),
    }
    if provenance:
        value["boundary_provenance"] = provenance
    return value


# --- request hardening ---
# Subprocess bounds: a stuck decoder must fail its job instead of pinning a thread.
FFPROBE_TIMEOUT_S = 30
FFMPEG_TIMEOUT_S = 600
MAX_FREE_TEXT_CHARS = 2000
MAX_LABEL_CHARS = 120
