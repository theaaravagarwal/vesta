"""Background job pipeline: scene suggestion, analysis, event merging."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path


from . import analyzer as _az
from .analyzer import EVENT_POLICY, STRIDE_S, WINDOW_S, TemporalAnalyzer
from .common import FFMPEG_TIMEOUT_S, _json, utcnow
from .store import Store


# Spatial crops and the event prompt are independent variables.  Scoring one
# against the other requires selecting them separately, so a focus run records
# its own config version rather than implying a different event policy.
FOCUS_VIEW = os.getenv("BEHAVIOR_FOCUS_VIEW", "0").strip() == "1"
# Opt-in: skip the VLM for windows with no tracked person. Saves GPU time but makes
# detector misses unrecoverable; measure recall on a labeled set before enabling.
REQUIRE_PERSON = os.environ.get("BEHAVIOR_VLM_REQUIRE_PERSON", "0") == "1"
# Default on since 2026-12-09 (BEHAVIOR_CLIMB_STAIR_VETO=0 disables): a "climbing" candidate whose own text says
# the person is on stairs stays in the review timeline with a note but sends no notification.
# Every dev false alert on routine footage was a staircase.
STAIRS_NOTE = "Stairs mentioned: likely routine stair use; check before acting."
CLIMB_STAIR_VETO = os.environ.get("BEHAVIOR_CLIMB_STAIR_VETO", "1") == "1"
# Opt-in second pass: re-ask the VLM which of the listed actions the window shows (default off).
VERIFY_ACTIONS = os.getenv("BEHAVIOR_VERIFY_ACTIONS", "0") == "1"
# One continuous action is reported once per overlapping window, so the same
# action resuming within a short gap is one candidate rather than several.  Zero
# keeps the previous overlap-only behavior.
# Default 4 s since 2026-12-08: same-action candidates within 4 s merge (see decisions.md, gate and merge sweep).
MERGE_GAP_S = float(os.getenv("BEHAVIOR_MERGE_GAP_S", "4"))
if not 0 <= MERGE_GAP_S <= WINDOW_S:
    raise ValueError(f"BEHAVIOR_MERGE_GAP_S must be between 0 and {WINDOW_S}")


def config_version() -> str:
    """Provenance tag written onto every event produced by this process."""
    policy = {"observable-v3": "temporal-v3-actions", "baseline-r3": "temporal-v3-bounded-r3"}.get(EVENT_POLICY, "temporal-v3-bounded-r2")
    gap = f"-gap{MERGE_GAP_S:g}" if MERGE_GAP_S else ""
    return (policy + ("-focus" if FOCUS_VIEW else "") + gap + ("-persongate" if REQUIRE_PERSON else "")
            + (f"-track{_az.TRACK_SAMPLING}" if _az.TRACK_SAMPLING != "first" else "")
            + (f"-w{_az.FRAME_WIDTH}" if _az.FRAME_WIDTH else "")
            + (f"-fps{_az.SAMPLE_FPS:g}" if _az.SAMPLE_FPS != 2.0 else "")
            + ("-stairsdemote" if CLIMB_STAIR_VETO else "")
            + ("-verify" if VERIFY_ACTIONS else "") + "-evidence2")


CONFIG_VERSION = config_version()


_H264_ARGS = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-crf", "23", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart"]


class BehaviorWorker:
    def __init__(self, store: Store, analyzer=None):
        self.store, self.analyzer = store, analyzer or TemporalAnalyzer()
        self.stop_event = threading.Event()
        self.thread = None
        self.model_lock = threading.Lock()
        self.storage = None  # last cleanup() result; GET /api/system reports it without deleting

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(
            target=self.loop, daemon=True, name="behavior-worker"
        )
        self.thread.start()

    def loop(self):
        next_cleanup = 0.0
        while not self.stop_event.is_set():
            self.store.job_event.clear()
            if time.monotonic() >= next_cleanup:
                next_cleanup = time.monotonic() + 60
                try:
                    self.storage = self.store.cleanup()
                except Exception:
                    logging.getLogger(__name__).exception("storage cleanup failed")
            row = self.store.one(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1"
            )
            if not row:
                self.store.job_event.wait(2)  # fallback poll for jobs inserted by other processes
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
        if j["kind"] == "enrich":
            run_enrich(self, j)  # handles its own failures; never touches videos/analysis rows
            return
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
                subprocess.run(["ffmpeg", "-y", "-i", str(path), "-map", "0:v:0?", "-map", "0:a?", *_H264_ARGS, str(temporary)],
                               capture_output=True, check=True, timeout=FFMPEG_TIMEOUT_S)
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
            window_tracks = [
                o for o in track_observations if start <= o["time_s"] <= end
            ]
            if REQUIRE_PERSON and not window_tracks:
                self.store.run(
                    "UPDATE analysis_windows SET candidate_count=0,status='skipped_no_person' "
                    "WHERE job_id=? AND window_index=?",
                    (j["id"], n),
                )
                continue
            frames = self.analyzer.frames(path, folder, start, end)
            if not frames:
                raise RuntimeError(
                    f"could not sample video window {start:.2f}-{end:.2f}s"
                )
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
                    "UPDATE analysis_windows SET status='error',attempts=? WHERE job_id=? AND window_index=?",
                    (json.dumps(getattr(self.analyzer, "last_attempts", [])), j["id"], n),
                )
                raise
            if not isinstance(observations, list):
                raise RuntimeError("model returned malformed event output")
            self.store.run(
                "UPDATE analysis_windows SET candidate_count=?,attempts=? WHERE job_id=? AND window_index=?",
                (len(observations), json.dumps(getattr(self.analyzer, "last_attempts", [])), j["id"], n),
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
                if math.isfinite(a) and a == b:
                    # A point event (start == end) gets a 2 s span inside the window.
                    a, b = max(start, a - 1.0), min(end, b + 1.0)
                span_ok = math.isfinite(a) and math.isfinite(b) and b > a
                if not span_ok:
                    # One unusable span is dropped and traced; it no longer fails the whole clip.
                    a, b = start, end
                action = str(x.get("action", ""))
                if action not in {
                    "climbing",
                    "boundary_entry",
                    "access_interaction",
                    "object_tampering",
                    "other_observable_event",
                }:
                    raise RuntimeError("model returned an invalid action tag")
                verify = getattr(self.analyzer, "verify_action", None) if VERIFY_ACTIONS and span_ok else None
                if verify:
                    with self.model_lock:
                        verdict = verify(frames, a, b, action, x["description"])
                    new = verdict.get("action") if isinstance(verdict, dict) else None
                    if new == "none":
                        reason = "verifier_none"
                    elif new and new != action:
                        x = {**x, "action": new,
                             "uncertainty": f"{x['uncertainty']} Action re-labelled by second pass from {action}.".strip()}
                        action = new
                    reason = reason if new == "none" else None
                else:
                    reason = None
                if reason is None:
                    reason = _candidate_rejection_reason(x) if span_ok else "invalid_span"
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
                        "demoted": _demoted(action, x),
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
        subprocess.run(["ffmpeg", "-y", "-ss", str(start), "-to", str(end), "-i", v["path"], *_H264_ARGS, str(clip)],
                       capture_output=True, check=True, timeout=FFMPEG_TIMEOUT_S)
        self.store.insert("events", {
            "id": eid, "video_id": v["id"], "start_s": e["start_s"], "end_s": e["end_s"], "action": e["action"],
            "description": e["description"],
            "evidence": _json(e["evidence"] if isinstance(e["evidence"], list) else []),
            "uncertainty": (f"{e['uncertainty']} {STAIRS_NOTE}" if e.get("demoted") else e["uncertainty"]), "track_ids": _json(e["track_ids"]), "review_status": "unreviewed",
            "pinned": 0, "correction": "", "clip_path": str(clip),
            "model": getattr(self.analyzer, "model_name", "unknown"), "config_version": config_version(),
        }, or_ignore=True)
        self.store.insert("outbox", {
            "id": uuid.uuid4().hex, "event_id": eid, "created_at": utcnow(),
            "status": "suppressed" if e.get("demoted") else "pending_integration", "action": e["action"],
            **({"last_error": "stairs mentioned"} if e.get("demoted") else {}),
        }, or_ignore=True)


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


_STAIRS = re.compile(r"\b(?:stairs?|staircases?|stairwells?|escalators?)\b")


def is_stair_climb(event: dict) -> bool:
    """True when the model's own description or evidence puts the person on stairs."""
    return bool(_STAIRS.search(" ".join([event["description"], *event["evidence"]]).lower()))


def _demoted(action: str, x: dict) -> bool:
    return CLIMB_STAIR_VETO and action == "climbing" and is_stair_climb(x)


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
            prev["demoted"] = bool(prev.get("demoted") and e.get("demoted"))  # one non-stair window keeps the alert
            prev["evidence"] = (prev["evidence"] + e["evidence"])[:20]
        else:
            out.append(e)
    return sorted(out, key=lambda x: x["start_s"])


# --- crossing enrichment ---
ENRICH_FRAMES_PER_SIDE = 2


def run_enrich(worker: BehaviorWorker, job) -> None:
    """Single attempt to add an advisory description to a stored crossing event.

    The alert outbox row already exists; this only fills ai_description. Any
    failure marks the event 'failed' with the reason and the job 'error'.
    """
    event_id = job["video_id"]  # enrich jobs store the event id here (see create_boundary_event)
    store = worker.store
    try:
        row = store.one("SELECT * FROM boundary_event_provenance WHERE event_id=?", (event_id,))
        if not row:
            raise RuntimeError("crossing event not found")
        folder = store.boundary_evidence / event_id
        names = (json.loads(row["pre_frames"])[-ENRICH_FRAMES_PER_SIDE:]
                 + json.loads(row["post_frames"])[:ENRICH_FRAMES_PER_SIDE])
        frames = [(folder / name).read_bytes() for name in names if (folder / name).is_file()]
        if not frames:
            raise RuntimeError("no evidence frames")
        context = (f"{len(frames)} frames in time order; the tracker reported image direction "
                   f"{row['direction']} across the configured line.")
        worker.setjob(job["id"], stage="describing", progress=30)
        with worker.model_lock:
            result = worker.analyzer.describe_crossing(frames, context)
        store.run("UPDATE events SET ai_description=?,enrichment_status='done' WHERE id=?", (_json(result), event_id))
        worker.setjob(job["id"], status="done", stage="done", progress=100)
    except Exception as exc:
        reason = (str(exc) or type(exc).__name__)[:200]
        store.run("UPDATE events SET ai_description=?,enrichment_status='failed' WHERE id=?",
                  (_json({"error": reason}), event_id))
        worker.setjob(job["id"], status="error", stage="error", error=reason, progress=100)
