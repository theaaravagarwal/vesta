"""Replay benchmark planning, collection, and fail-closed scoring.

The replay lane exercises the fixed-camera collector with a registered local
file.  It intentionally does not call ``POST /api/videos``: that endpoint is
the upload/VLM path and would make a collector benchmark ambiguous.  A plan is
validated and frozen before a collector is started, then the collector's
durable session export is scored after EOF.

The module is usable without OpenCV, ffmpeg, a model, or a running service for
plan validation, matching, scoring, budgeting, and deterministic command
construction.  Collection requires the local collector CLI and the backend
contract documented in ``docs/context/replay-benchmark.md``.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import platform
import importlib.metadata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .replay_scoring import (
    canonical_json, degradation_command, freeze_input_sha256, make_degraded_asset, match_crossings,
    score_replay,
)
from .qualification_ledger import PHASE_BUDGET_S, QualificationLedger, QualificationLedgerError


REPLAY_SCHEMA_VERSION = 2
MAX_DATASET_BYTES = 25 * 1024 * 1024 * 1024
DEV_BUDGET_S = PHASE_BUDGET_S["development"]
HELD_OUT_BUDGET_S = PHASE_BUDGET_S["held_out"]
CAPACITY_BUDGET_S = PHASE_BUDGET_S["reliability"]
CAPACITY_CAMERA_MINUTES = 10
MAX_DEV_TUNING_VARIANTS = 4
BROWSER_ACK_DRAIN_GRACE_S = 15
CAPACITY_CAMERA_COUNTS = (1, 2, 4)
MAX_DIAGNOSTIC_TRACE_BYTES = 16 * 1024 * 1024
CONTEXT_FIELDS = ("source_id", "view_id", "camera_id", "session_id", "line_id")


class ReplayPlanError(ValueError):
    """A replay plan cannot be safely scored or collected."""


def _context_binding(clip: dict[str, Any], *, runtime_session_id: str) -> dict[str, Any]:
    """Bind a newly-created collector session to immutable benchmark context."""
    frozen = {field: clip[field] for field in CONTEXT_FIELDS}
    payload = {"frozen_context": frozen, "runtime_session_id": runtime_session_id}
    return {**payload, "sha256": hashlib.sha256(canonical_json(payload)).hexdigest()}


def _finite(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _validate_imgsz(value: int | None) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < 320 or value > 1920 or value % 32:
        raise ReplayPlanError("imgsz must be an integer from 320 to 1920 divisible by 32")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _label_payload(plan: dict[str, Any]) -> dict[str, Any]:
    """Return only labels and grouping metadata used to calculate the freeze hash."""
    def clip_payload(clip: dict[str, Any]) -> dict[str, Any]:
        fields = ("id", "asset_id", "source_id", "view_id", "camera_id", "session_id", "line_id",
                  "source_start_s", "source_end_s", "duration_s", "split", "label_status", "events", "gaps",
                  "ordinary_intervals", "line_label", "line_start", "line_end", "line_direction", "label_notes",
                  "uncertainty", "recording_session_group", "camera_session_group", "overlap_group")
        result = {key: clip.get(key) for key in fields}
        if "recording_session_group" in clip:
            result["recording_session_group"] = clip.get("recording_session_group")
        return result
    return {
        "clips": [clip_payload(clip) for clip in plan.get("clips", [])]
    }


def labels_sha256(plan: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(_label_payload(plan))).hexdigest()


def freeze_labels(plan: dict[str, Any]) -> dict[str, Any]:
    """Return a plan with a deterministic label freeze marker.

    The marker is computed from labels before predictions.  It is not a claim
    that the labels are correct; ``label_status`` and uncertainty remain part
    of every clip and event.
    """
    result = copy.deepcopy(plan)
    result["labels_sha256"] = labels_sha256(result)
    result["labels_frozen"] = True
    if result.get("qualification_contract") == "v1":
        # The qualification contract freezes source PTS, source identity, and
        # view metadata in addition to the legacy label payload.
        from .replay_scoring import qualification_plan_sha256
        result["qualification_frozen_sha256"] = qualification_plan_sha256(result)
    result.setdefault("frozen_at", datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
    return result


def _require_string(row: dict[str, Any], field: str, where: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ReplayPlanError(f"{where} requires {field}")
    return value.strip()


def _validate_span(event: dict[str, Any], duration: float, where: str, *, allow_point: bool = False) -> None:
    if not _finite(event.get("start_s")) or not _finite(event.get("end_s")):
        raise ReplayPlanError(f"{where} requires finite start_s/end_s")
    if event["start_s"] < 0 or event["end_s"] > duration:
        raise ReplayPlanError(f"{where} is outside the clip")
    if event["end_s"] < event["start_s"] or (event["end_s"] == event["start_s"] and not allow_point):
        raise ReplayPlanError(f"{where} has invalid span")


def validate_replay_plan(plan: dict[str, Any], *, require_frozen: bool = True) -> None:
    """Validate the replay schema and reject ambiguous grouping/labels.

    Every identity used for matching is mandatory.  An older manifest with no
    source/view/camera/session identity can still be scored by ``metrics.score``
    for historical compatibility, but it cannot pass this lane's readiness
    checks by omission.
    """
    if not isinstance(plan, dict) or plan.get("schema_version") != REPLAY_SCHEMA_VERSION:
        raise ReplayPlanError(f"schema_version must be {REPLAY_SCHEMA_VERSION}")
    if require_frozen and (plan.get("labels_frozen") is not True or plan.get("labels_sha256") != labels_sha256(plan)):
        raise ReplayPlanError("labels must be frozen before predictions")
    assets = plan.get("assets")
    clips = plan.get("clips")
    if not isinstance(assets, list) or not isinstance(clips, list) or not clips:
        raise ReplayPlanError("plan requires non-empty assets and clips arrays")
    asset_ids: set[str] = set()
    total_bytes = 0
    for asset in assets:
        if not isinstance(asset, dict):
            raise ReplayPlanError("asset must be an object")
        asset_id = _require_string(asset, "id", "asset")
        if not asset_id.startswith("replay_") or len(asset_id) < 16:
            raise ReplayPlanError(f"asset {asset_id} id must use the replay_ registry namespace")
        if asset_id in asset_ids:
            raise ReplayPlanError(f"duplicate asset id: {asset_id}")
        asset_ids.add(asset_id)
        _require_string(asset, "path", f"asset {asset_id}")
        _require_string(asset, "sha256", f"asset {asset_id}")
        if len(asset["sha256"]) != 64 or any(char not in "0123456789abcdefABCDEF" for char in asset["sha256"]):
            raise ReplayPlanError(f"asset {asset_id} sha256 is invalid")
        if asset.get("bytes") is not None:
            if not isinstance(asset["bytes"], int) or asset["bytes"] < 0:
                raise ReplayPlanError(f"asset {asset_id} bytes is invalid")
            total_bytes += asset["bytes"]
        _require_string(asset, "source_url", f"asset {asset_id}")
        _require_string(asset, "license", f"asset {asset_id}")
    if total_bytes > MAX_DATASET_BYTES:
        raise ReplayPlanError("dataset exceeds the 5 GiB bound")

    seen: set[str] = set()
    groups: dict[tuple[str, str, str], str] = {}
    source_splits: dict[str, str] = {}
    asset_hash_splits: dict[str, str] = {}
    recording_session_splits: dict[str, str] = {}
    camera_session_splits: dict[str, str] = {}
    overlap_splits: dict[str, str] = {}
    view_splits: dict[str, str] = {}
    for clip in clips:
        if not isinstance(clip, dict):
            raise ReplayPlanError("clip must be an object")
        cid = _require_string(clip, "id", "clip")
        if cid in seen:
            raise ReplayPlanError(f"duplicate clip id: {cid}")
        seen.add(cid)
        asset_id = _require_string(clip, "asset_id", f"clip {cid}")
        if asset_id not in asset_ids:
            raise ReplayPlanError(f"clip {cid} references unknown asset {asset_id}")
        for field in ("path", "sha256", *CONTEXT_FIELDS, "split", "label_status"):
            _require_string(clip, field, f"clip {cid}")
        if not re.fullmatch(r"line_[A-Za-z0-9_-]{8,64}", clip["line_id"]):
            raise ReplayPlanError(f"clip {cid} line_id is incompatible with the boundary API")
        asset = next(item for item in assets if item["id"] == asset_id)
        if clip["sha256"].lower() != asset["sha256"].lower():
            raise ReplayPlanError(f"clip {cid} sha256 does not match asset")
        if clip["split"] not in {"development", "held_out"}:
            raise ReplayPlanError(f"clip {cid} split must be development or held_out")
        if clip["label_status"] not in {"reviewed", "uncertain", "unreviewed"}:
            raise ReplayPlanError(f"clip {cid} label_status is invalid")
        duration = clip.get("duration_s")
        if not _finite(duration) or duration <= 0:
            raise ReplayPlanError(f"clip {cid} requires positive duration_s")
        for name in ("source_start_s", "source_end_s"):
            if clip.get(name) is not None and (not _finite(clip[name]) or clip[name] < 0):
                raise ReplayPlanError(f"clip {cid} {name} is invalid")
        if clip.get("source_end_s") is not None and clip.get("source_start_s") is not None and clip["source_end_s"] < clip["source_start_s"]:
            raise ReplayPlanError(f"clip {cid} source span is invalid")
        group = tuple(clip[field] for field in ("source_id", "view_id", "session_id"))
        prior = groups.get(group)
        if prior is not None and prior != clip["split"]:
            raise ReplayPlanError(f"source/view/session group crosses splits: {group}")
        groups[group] = clip["split"]
        for label, value, split_map in (("source", clip["source_id"], source_splits),
                                        ("asset hash", clip["sha256"].lower(), asset_hash_splits)):
            previous = split_map.get(value)
            if previous is not None and previous != clip["split"]:
                raise ReplayPlanError(f"{label} crosses splits: {value}")
            split_map[value] = clip["split"]
        v1_split_boundaries = (("recording_session_group", recording_session_splits, "recording session group"),
                               ("camera_session_group", camera_session_splits, "camera session group"),
                               ("overlap_group", overlap_splits, "overlapping episode group"))
        if plan.get("qualification_contract") == "v1":
            v1_split_boundaries += (("view_id", view_splits, "view"),)
        for field, split_map, label in v1_split_boundaries:
            # Qualification v1 makes all three independent split boundaries
            # mandatory.  Older exploratory manifests remain scoreable but
            # cannot become a v1 acceptance artifact by omission.
            value = clip.get(field)
            if value is None and plan.get("qualification_contract") != "v1":
                continue
            value = _require_string(clip, field, f"clip {cid}")
            previous = split_map.get(value)
            if previous is not None and previous != clip["split"]:
                raise ReplayPlanError(f"{label} crosses splits: {value}")
            split_map[value] = clip["split"]
        events = clip.get("events", [])
        if not isinstance(events, list):
            raise ReplayPlanError(f"clip {cid} events must be an array")
        for index, event in enumerate(events):
            if not isinstance(event, dict):
                raise ReplayPlanError(f"clip {cid} event {index} must be an object")
            _require_string(event, "action", f"clip {cid} event {index}")
            _require_string(event, "line_id", f"clip {cid} event {index}")
            _require_string(event, "camera_id", f"clip {cid} event {index}")
            if event["camera_id"] != clip["camera_id"] or event["line_id"] != clip["line_id"]:
                raise ReplayPlanError(f"clip {cid} event {index} identity does not match clip")
            if event.get("source_id", clip["source_id"]) != clip["source_id"]:
                raise ReplayPlanError(f"clip {cid} event {index} source identity does not match clip")
            if event.get("view_id", clip["view_id"]) != clip["view_id"]:
                raise ReplayPlanError(f"clip {cid} event {index} view identity does not match clip")
            if event.get("session_id", clip["session_id"]) != clip["session_id"]:
                raise ReplayPlanError(f"clip {cid} event {index} session identity does not match clip")
            _validate_span(event, duration, f"clip {cid} event {index}")
            if event.get("source_pts_s") is not None and (not _finite(event["source_pts_s"]) or event["source_pts_s"] < 0):
                raise ReplayPlanError(f"clip {cid} event {index} source_pts_s is invalid")
            if event.get("uncertainty") is not None and not isinstance(event["uncertainty"], str):
                raise ReplayPlanError(f"clip {cid} event {index} uncertainty must be text")
        gaps = clip.get("gaps", [])
        if not isinstance(gaps, list):
            raise ReplayPlanError(f"clip {cid} gaps must be an array")
        for index, gap in enumerate(gaps):
            if not isinstance(gap, dict):
                raise ReplayPlanError(f"clip {cid} gap {index} must be an object")
            _validate_span(gap, duration, f"clip {cid} gap {index}")
    if require_frozen and plan.get("labels_sha256") != labels_sha256(plan):
        raise ReplayPlanError("labels_sha256 does not match labels")



def budget(phase: str, *, tuning_variants: int = 1, cameras: int = 1) -> dict[str, Any]:
    if phase not in {"development", "held_out", "capacity"}:
        raise ValueError("phase must be development, held_out, or capacity")
    if phase == "development":
        if not 1 <= tuning_variants <= MAX_DEV_TUNING_VARIANTS:
            raise ValueError("development allows at most two tuning variants")
        return {"phase": phase, "wall_clock_s": DEV_BUDGET_S, "tuning_variants": tuning_variants}
    if phase == "held_out":
        if tuning_variants != 1:
            raise ValueError("held_out does not permit tuning variants")
        return {"phase": phase, "wall_clock_s": HELD_OUT_BUDGET_S, "tuning_variants": 1}
    if cameras not in CAPACITY_CAMERA_COUNTS:
        raise ValueError("capacity camera count must be 1, 2, or 4")
    return {"phase": phase, "wall_clock_s": CAPACITY_BUDGET_S, "cameras": cameras, "minutes_per_camera": CAPACITY_CAMERA_MINUTES, "tuning_variants": 1}


def freeze_provenance(plan: dict[str, Any], *, model: dict[str, Any] | None = None, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Capture hashes without inventing unavailable model or host facts."""
    result: dict[str, Any] = {
        "code_sha256": {},
        "model": model,
        "config": config,
        "labels_sha256": plan.get("labels_sha256"),
        "data_sha256": {asset["id"]: asset.get("sha256") for asset in plan.get("assets", [])},
    }
    root = Path(__file__).resolve().parents[1]
    for relative in ("behavior/__init__.py", "behavior/boundary.py", "behavior/replay_source.py", "behavior/qualification.py", "scripts/boundary_collector.py", "evaluation/replay_benchmark.py", "evaluation/replay_scoring.py", "static/review.js", "static/review.css", "templates/review.html"):
        path = root / relative
        result["code_sha256"][relative] = _sha256(path) if path.is_file() else None
    try:
        result["git_head"] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        result["git_head"] = None
    result["runtime"] = {"python": sys.version, "platform": platform.platform(),
                         "dependencies": {name: _dependency_version(name) for name in ("ultralytics", "opencv-python", "flask", "werkzeug")}}
    return result


def _dependency_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _qualification_scope(plan: dict[str, Any], phase: str) -> list[str]:
    """Source and capture identities that cannot cross development/held-out use."""
    selected = [clip for clip in plan.get("clips", [])
                if isinstance(clip, dict) and clip.get("split") == phase]
    asset_ids = {clip.get("asset_id") for clip in selected}
    scope = []
    for asset in plan.get("assets", []):
        if (isinstance(asset, dict) and asset.get("id") in asset_ids
                and isinstance(asset.get("sha256"), str)):
            scope.append("source_sha256:" + asset["sha256"].lower())
    for clip in selected:
        for field in ("view_id", "recording_session_group", "camera_session_group", "overlap_group"):
            if isinstance(clip.get(field), str) and clip[field].strip():
                scope.append(f"{field}:{clip[field].strip()}")
    return sorted(set(scope))


@dataclass
class ReplayRunner:
    plan: dict[str, Any]
    runtime: Path | None = None
    collector_script: Path | None = None
    poll_s: float = 1.0
    timeout_s: float | None = None
    collector_factory: Callable[[Any, Path], Any] | None = None
    serve_browser: bool = False
    browser_port: int = 0
    browser_ready_path: Path | None = None
    browser_ready_timeout_s: float | None = None
    cycle_ledger_path: Path | None = None
    diagnostic_trace: Path | None = None
    diagnostic_trace_max_bytes: int | None = None
    imgsz: int | None = None

    def __post_init__(self) -> None:
        validate_replay_plan(self.plan)
        requested_runtime = self.runtime
        self.runtime = Path(self.runtime or tempfile.mkdtemp(prefix="vesta-replay-runtime-"))
        marker = self.runtime / ".vesta-replay-isolated"
        if requested_runtime is not None and self.runtime.exists() and not marker.exists():
            raise ReplayPlanError("runtime must be a new directory or an existing isolated replay runtime")
        self.runtime.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)
        if self.diagnostic_trace is not None:
            requested_trace = Path(self.diagnostic_trace)
            runtime_root = self.runtime.resolve()
            trace_path = (runtime_root / requested_trace if not requested_trace.is_absolute() else requested_trace).resolve()
            try:
                trace_path.relative_to(runtime_root)
            except ValueError as exc:
                raise ReplayPlanError("diagnostic trace must be inside the isolated runtime") from exc
            if trace_path == runtime_root:
                raise ReplayPlanError("diagnostic trace must name a file inside the isolated runtime")
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            self.diagnostic_trace = trace_path
        if self.diagnostic_trace_max_bytes is not None:
            if self.diagnostic_trace is None:
                raise ReplayPlanError("diagnostic trace byte cap requires --diagnostic-trace")
            if not 1 <= self.diagnostic_trace_max_bytes <= MAX_DIAGNOSTIC_TRACE_BYTES:
                raise ReplayPlanError(
                    f"diagnostic trace byte cap must be between 1 and {MAX_DIAGNOSTIC_TRACE_BYTES}"
                )
        _validate_imgsz(self.imgsz)
        self.collector_script = Path(self.collector_script or Path(__file__).resolve().parents[1] / "scripts" / "boundary_collector.py")
        self._collector: subprocess.Popen[str] | None = None
        self._inprocess_collector: Any | None = None
        self._inprocess_thread = None
        self._app = None
        self._client = None
        self._http_server = None
        self._http_thread = None
        self.isolated_url: str | None = None
        self._browser_ready_waited = False
        # Set immediately before startup by ``run``.  Keeping this object
        # verbatim makes the isolated dashboard compare the same code-aware
        # detector configuration that the ledger admitted.
        self._runtime_model_path = ""
        self._runtime_detector_config: dict[str, Any] | None = None
        self.ledger = QualificationLedger(self.cycle_ledger_path or self.runtime / "qualification-cycle.json")

    def start_isolated_service(self) -> None:
        """Start a private Flask/SQLite service when no URL was supplied."""
        from behavior import create_app
        app = create_app({"BEHAVIOR_RUNTIME": self.runtime, "BEHAVIOR_START_WORKER": False,
                          "BEHAVIOR_ANALYZER": None,
                          "BEHAVIOR_BOUNDARY_YOLO_MODEL": self._runtime_model_path,
                          "BEHAVIOR_BOUNDARY_DETECTOR_CONFIG": self._runtime_detector_config})
        self._app = app
        # Flask's test client dispatches the real blueprint and shares the
        # isolated SQLite store with the collector process.  No port is bound,
        # so a benchmark cannot accidentally reach the production service.
        self._client = app.test_client()
        if self.serve_browser:
            # Loopback only: this endpoint is for a locally launched browser
            # exercising the same isolated SQLite store, never a public bind.
            from werkzeug.serving import make_server
            import threading
            self._http_server = make_server("127.0.0.1", self.browser_port, app, threaded=True)
            self.isolated_url = f"http://127.0.0.1:{self._http_server.server_port}"
            self._http_thread = threading.Thread(target=self._http_server.serve_forever, daemon=True,
                                                 name="replay-isolated-http")
            self._http_thread.start()

    def stop_isolated_service(self) -> None:
        if self._http_server is not None:
            self._http_server.shutdown()
        if self._http_thread is not None:
            self._http_thread.join(timeout=5)
        self._http_server = self._http_thread = None
        self.isolated_url = None
        self._client = None
        self._app = None

    def wait_for_browser_ready(self) -> None:
        """Provide a deliberate handoff point for a real local browser harness."""
        if not self.serve_browser or self.browser_ready_path is None:
            return
        ready = Path(self.browser_ready_path)
        announcement = ready.with_name(ready.name + ".url")
        announcement.write_text((self.isolated_url or "") + "\n")
        # Browser startup is part of the phase-level timeout.  A separate
        # short handshake limit can make a real headed browser miss the
        # handoff while the authorized run budget remains available.
        deadline = self._deadline if self.browser_ready_timeout_s is None else min(
            self._deadline, time.monotonic() + self.browser_ready_timeout_s
        )
        while time.monotonic() < deadline:
            if ready.is_file() and ready.read_text().strip() == "ready":
                return
            time.sleep(min(self.poll_s, .25))
        raise ReplayPlanError("browser harness did not acknowledge isolated loopback service")

    def _api_json(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._client is not None:
            response = self._client.open(path, method=method, json=body)
            try:
                value = response.get_json()
            except Exception as exc:
                raise RuntimeError(f"backend returned invalid JSON for {method} {path}") from exc
            if response.status_code >= 400:
                raise RuntimeError(f"backend request failed: {method} {path}: {value}")
            if not isinstance(value, dict):
                raise RuntimeError(f"backend returned non-object for {path}")
            return value
        raise ReplayPlanError("isolated replay service is not running")

    def register(self, asset: dict[str, Any]) -> dict[str, Any]:
        replay_root = self.runtime / "replay-assets"
        replay_root.mkdir(parents=True, exist_ok=True)
        source = Path(asset["path"]).resolve()
        if not source.is_file():
            raise ReplayPlanError(f"replay asset is not available: {source}")
        source_size = source.stat().st_size
        if source_size > MAX_DATASET_BYTES:
            raise ReplayPlanError("replay asset exceeds the 5 GiB staging bound")
        # The backend registry deliberately accepts only files below its
        # allowlisted root.  Copying into the isolated runtime also prevents a
        # later source edit from silently changing a run.
        destination = replay_root / f"{asset['id']}{source.suffix.lower()}"
        staged_bytes = sum(item.stat().st_size for item in replay_root.iterdir()
                           if item.is_file() and item != destination)
        if staged_bytes + source_size > MAX_DATASET_BYTES:
            raise ReplayPlanError("registered replay assets exceed the 5 GiB staging bound")
        if not destination.exists() or _sha256(destination) != asset["sha256"]:
            shutil.copyfile(source, destination)
        if _sha256(destination) != asset["sha256"]:
            raise ReplayPlanError(f"replay asset checksum mismatch: {asset['id']}")
        command = [sys.executable, str(self.collector_script), "replay-register", "--runtime", str(self.runtime), "--replay-root", str(replay_root), "--asset-id", asset["id"], "--file", str(destination)]
        completed = subprocess.run(command, capture_output=True, text=True, check=True)
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("replay-register did not return JSON") from exc
        if not isinstance(result, dict):
            raise RuntimeError("replay-register returned an invalid registry record")
        return result

    def start_collector(self, *, model: str = "", max_cameras: int = 1, replay_loop: bool = False,
                        diagnostic_trace: Path | None = None,
                        diagnostic_trace_max_bytes: int | None = None,
                        imgsz: int | None = None) -> None:
        if self._collector is not None or self._inprocess_collector is not None:
            raise RuntimeError("collector already started")
        effective_imgsz = self.imgsz if imgsz is None else imgsz
        _validate_imgsz(effective_imgsz)
        if imgsz is not None:
            self.imgsz = imgsz
        if self.collector_factory is not None:
            import threading
            store = self._app.config["BEHAVIOR_STORE"]
            self._inprocess_collector = self.collector_factory(store, self.runtime / "replay-assets")
            self._inprocess_thread = threading.Thread(target=self._inprocess_collector.run_forever, daemon=True,
                                                      name="replay-test-collector")
            self._inprocess_thread.start()
            return
        command = [sys.executable, str(self.collector_script), "--runtime", str(self.runtime), "--secrets-dir", str(self.runtime / "camera-secrets"), "--replay-root", str(self.runtime / "replay-assets"), "--max-cameras", str(max_cameras)]
        if model:
            command += ["--model", model]
        if effective_imgsz is not None:
            command += ["--imgsz", str(effective_imgsz)]
        if replay_loop:
            command.append("--replay-loop")
        trace_path = diagnostic_trace if diagnostic_trace is not None else self.diagnostic_trace
        if trace_path is None and diagnostic_trace_max_bytes is not None:
            raise ReplayPlanError("diagnostic trace byte cap requires --diagnostic-trace")
        if trace_path is not None:
            requested_trace = Path(trace_path)
            trace_path = (self.runtime.resolve() / requested_trace if not requested_trace.is_absolute()
                          else requested_trace).resolve()
            try:
                trace_path.relative_to(self.runtime.resolve())
            except ValueError as exc:
                raise ReplayPlanError("diagnostic trace must be inside the isolated runtime") from exc
            if trace_path == self.runtime.resolve():
                raise ReplayPlanError("diagnostic trace must name a file inside the isolated runtime")
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            self.diagnostic_trace = trace_path
            command += ["--diagnostic-trace", str(trace_path)]
            trace_max_bytes = (diagnostic_trace_max_bytes
                               if diagnostic_trace_max_bytes is not None
                               else self.diagnostic_trace_max_bytes)
            if trace_max_bytes is not None:
                if not 1 <= trace_max_bytes <= MAX_DIAGNOSTIC_TRACE_BYTES:
                    raise ReplayPlanError(
                        f"diagnostic trace byte cap must be between 1 and {MAX_DIAGNOSTIC_TRACE_BYTES}"
                    )
                self.diagnostic_trace_max_bytes = trace_max_bytes
                command += ["--diagnostic-trace-max-bytes", str(trace_max_bytes)]
        # The sidecar has no command protocol on stdout. Pipes would eventually
        # block it if a native dependency writes diagnostics.
        with (self.runtime / "collector.log").open("a", encoding="utf-8") as log:
            self._collector = subprocess.Popen(command, text=True, stdout=subprocess.DEVNULL, stderr=log)

    def _diagnostic_trace_record(self) -> dict[str, Any]:
        """Describe the optional collector trace without claiming writer completion."""
        trace_path = self.diagnostic_trace
        if trace_path is None:
            return {"requested": False, "status": "not_requested", "path": None,
                    "bytes": 0, "sha256": None, "collector_status": "not_requested"}
        relative_path = str(Path(trace_path).resolve().relative_to(self.runtime.resolve()))
        max_bytes = self.diagnostic_trace_max_bytes
        if self.collector_factory is not None:
            return {"requested": True, "status": "unsupported_inprocess", "path": relative_path,
                    "bytes": 0, "sha256": None, "max_bytes": max_bytes,
                    "collector_status": "unsupported_inprocess"}
        collector_status = "not_started" if self._collector is None else (
            "running" if self._collector.poll() is None else "exited"
        )
        if not trace_path.exists():
            return {"requested": True, "status": "missing", "path": relative_path,
                    "bytes": 0, "sha256": None, "max_bytes": max_bytes,
                    "collector_status": collector_status}
        if not trace_path.is_file():
            return {"requested": True, "status": "invalid", "path": relative_path,
                    "bytes": 0, "sha256": None, "max_bytes": max_bytes,
                    "collector_status": collector_status}
        size = trace_path.stat().st_size
        return {"requested": True, "status": "present" if size else "empty", "path": relative_path,
                "bytes": size, "sha256": _sha256(trace_path) if size else None,
                "max_bytes": max_bytes, "collector_status": collector_status}

    def _wait_for_browser_acknowledgements(self, camera_id: str, session_id: str,
                                           session: dict[str, Any],
                                           event_catalog: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """Keep the isolated service alive for visible-browser evidence ACKs.

        The wait applies only to complete candidate evidence from this session
        and has a 15-second grace period capped by the already-admitted phase
        deadline. Missing ACKs remain missing evidence for scoring; this does
        not relax latency or consume the remainder of a multi-clip phase.
        """
        if not self.serve_browser or self.browser_ready_path is None:
            return session, event_catalog
        session_ids = {item.get("id") for item in session.get("alerts", []) if isinstance(item, dict)}
        pending = {
            event_id for event_id in session_ids
            if isinstance(event_catalog.get(event_id), dict)
            and not (event_catalog[event_id].get("boundary_provenance") or {}).get("evidence_partial")
        }
        ack_deadline = min(self._deadline, time.monotonic() + BROWSER_ACK_DRAIN_GRACE_S)
        while pending and time.monotonic() < ack_deadline:
            event_catalog = {item.get("id"): item for item in self._api_json("GET", f"/api/cameras/{camera_id}/events").get("events", [])
                             if isinstance(item, dict) and item.get("id")}
            pending = {
                event_id for event_id in pending
                if not _finite((event_catalog.get(event_id, {}).get("boundary_provenance") or {}).get("dashboard_render_ack_received_at_s"))
            }
            if pending:
                time.sleep(min(self.poll_s, .25))
        # Session alerts carry the persisted receipt into the run artifact.
        session = self._api_json("GET", f"/api/cameras/{camera_id}/sessions/{session_id}")
        return session, event_catalog

    def run_clip(self, clip: dict[str, Any], *, model: str = "") -> dict[str, Any]:
        asset = next(item for item in self.plan["assets"] if item["id"] == clip["asset_id"])
        registered = self.register(asset)
        camera_id = clip["camera_id"]
        requested = self._start_camera(camera_id, registered.get("id", asset["id"]), clip)
        runtime_session_id = (requested.get("session") or {}).get("id")
        if not runtime_session_id:
            raise RuntimeError("replay test session was not created")
        binding = _context_binding(clip, runtime_session_id=runtime_session_id)
        started = time.monotonic()
        status: dict[str, Any] = {}
        while time.monotonic() - started <= min(self.timeout_s, self._deadline - started):
            status = self._api_json("GET", f"/api/cameras/{camera_id}")
            collector = status.get("camera", status).get("collector", {})
            state = collector.get("state")
            current_session = collector.get("session_id")
            terminal = current_session == runtime_session_id and state in {"eof", "stopped", "error", "paused"}
            if terminal or (current_session == runtime_session_id and collector.get("metrics", {}).get("eof")) or (current_session == runtime_session_id and collector.get("reason") == "replay reached end of file"):
                break
            time.sleep(self.poll_s)
        else:
            self._stop_camera(camera_id)
            return {"status": "error", "attempted": True, "processing_complete": False, "evidence_complete": False, "error": "collector timeout", "events": [], "gaps": []}
        session_id = (status.get("camera", status).get("collector", {}) or {}).get("session_id")
        if session_id != runtime_session_id:
            self._stop_camera(camera_id)
            return {"status": "error", "attempted": True, "processing_complete": False, "evidence_complete": False,
                    "error": "collector session binding changed", "events": [], "gaps": [], "context_binding": binding}
        # EOF is reported before the bounded evidence writer drains. Wait for
        # the durable session end marker and zero in-flight evidence before
        # exporting predictions.
        session = {}
        while session_id and time.monotonic() < self._deadline:
            status = self._api_json("GET", f"/api/cameras/{camera_id}")
            session = self._api_json("GET", f"/api/cameras/{camera_id}/sessions/{session_id}")
            current_metrics = (status.get("camera", status).get("collector", {}) or {}).get("metrics", {}) or {}
            if session.get("ended_at") and not current_metrics.get("evidence_pending") and not current_metrics.get("evidence_encoding"):
                break
            time.sleep(self.poll_s)
        collector = status.get("camera", status).get("collector", {})
        metrics = collector.get("metrics", {}) or {}
        evidence_dropped = int(metrics.get("evidence_dropped", 0) or 0)
        session_alerts = session.get("alerts", []) if isinstance(session, dict) else []
        event_catalog = {item.get("id"): item for item in self._api_json("GET", f"/api/cameras/{camera_id}/events").get("events", [])}
        session, event_catalog = self._wait_for_browser_acknowledgements(camera_id, session_id, session, event_catalog)
        session_alerts = session.get("alerts", []) if isinstance(session, dict) else []
        events = []
        context_error = None
        for item in session_alerts:
            merged = dict(event_catalog.get(item.get("id"), {}))
            merged.update(item)
            if item.get("media_timestamp_s") is not None:
                merged["start_s"] = item["media_timestamp_s"]
                merged["end_s"] = item["media_timestamp_s"]
            raw = {field: merged.get(field) for field in ("camera_id", "session_id", "line_id")}
            if raw["camera_id"] not in {None, camera_id} or raw["session_id"] not in {None, runtime_session_id} or raw["line_id"] not in {None, clip["line_id"]}:
                context_error = "collector event provenance does not match runtime binding"
                break
            # Canonical scoring context is frozen plan context.  The actual
            # collector identity remains alongside it and the binding digest
            # makes the conversion independently auditable.
            merged.update({**{field: clip[field] for field in CONTEXT_FIELDS},
                           "runtime_camera_id": camera_id, "runtime_session_id": runtime_session_id,
                           "runtime_line_id": raw["line_id"], "context_binding": binding})
            events.append(merged)
        eof = bool(metrics.get("eof") or collector.get("state") == "eof" or collector.get("reason") == "replay reached end of file")
        processing_complete = eof and context_error is None
        evidence_complete = evidence_dropped == 0 and all(_event_has_evidence(event) for event in events)
        self._stop_camera(camera_id)
        # Mapping source PTS to an epoch uses the replay frame timestamp that
        # arrived with the frame, never the later detection/evidence time.
        epochs = [float(event["source_observed_at_s"]) - float(event["media_timestamp_s"])
                  for event in events if _finite(event.get("source_observed_at_s")) and _finite(event.get("media_timestamp_s"))]
        run_epoch_s = metrics.get("replay_source_epoch_s") if _finite(metrics.get("replay_source_epoch_s")) else (min(epochs) if epochs else None)
        return {"status": "done" if processing_complete else "error", "attempted": True, "processing_complete": processing_complete, "evidence_complete": evidence_complete, "events": events, "gaps": session.get("gaps", []), "session_id": session_id, "collector": collector, "elapsed_s": round(time.monotonic() - started, 3), "context_binding": binding, "qualification_view": {"run_epoch_s": run_epoch_s}, **({"error": context_error} if context_error else {})}

    def _start_camera(self, camera_id: str, asset_id: str, clip: dict[str, Any]) -> dict[str, Any]:
        payload = {"name": f"replay-{clip['id']}", "source_kind": "replay", "replay_asset_id": asset_id}
        self._api_json("PUT", f"/api/cameras/{camera_id}", payload)
        # Calibration is source-specific.  Setup asks the sidecar to capture a
        # reference frame; line geometry is submitted only after that preview
        # exists, then explicitly approved.  This keeps replay pixels and line
        # provenance coupled in the backend's revision contract.
        self._api_json("POST", f"/api/cameras/{camera_id}/setup", {})
        deadline = time.monotonic() + min(self.timeout_s, 120)
        preview_id = None
        while time.monotonic() < deadline:
            camera = self._api_json("GET", f"/api/cameras/{camera_id}").get("camera", {})
            preview = camera.get("preview") or {}
            preview_id = preview.get("id")
            if preview_id:
                break
            if (camera.get("collector") or {}).get("state") in {"error", "paused"}:
                break
            time.sleep(self.poll_s)
        if not preview_id:
            raise RuntimeError("replay setup did not produce a reference preview")
        line = {"id": clip["line_id"], "label": clip.get("line_label", clip["line_id"]), "start": clip.get("line_start", [0.5, 0.2]), "end": clip.get("line_end", [0.5, 0.8]), "direction": clip.get("line_direction", "either"), "enabled": True}
        revision = self._api_json("POST", f"/api/cameras/{camera_id}/reference-views", {"preview_id": preview_id, "lines": [line]}).get("revision", {})
        revision_id = revision.get("id")
        if not revision_id:
            raise RuntimeError("replay reference revision was not created")
        self._api_json("POST", f"/api/cameras/{camera_id}/reference-views/{revision_id}/approve", {})
        if not self._browser_ready_waited:
            self.wait_for_browser_ready()
            self._browser_ready_waited = True
        return self._api_json("POST", f"/api/cameras/{camera_id}/test-sessions/start",
                              {"name": f"replay-{clip['id']}", "split": clip.get("split", "development")})

    def _stop_camera(self, camera_id: str) -> None:
        try:
            self._api_json("POST", f"/api/cameras/{camera_id}/collector/stop", {})
        except RuntimeError:
            pass

    def run(self, *, model: str = "", max_cameras: int = 1, phase: str = "development",
            config: dict[str, Any] | None = None, imgsz: int | None = None) -> dict[str, Any]:
        if phase not in {"development", "held_out"}:
            raise ReplayPlanError("runner phase must be development or held_out")
        if any(clip.get("split") != phase for clip in self.plan.get("clips", [])):
            raise ReplayPlanError("runner phase must match every frozen manifest clip split")
        phase_budget_s = budget(phase)["wall_clock_s"]
        self.timeout_s = phase_budget_s if self.timeout_s is None else min(self.timeout_s, phase_budget_s)
        effective_imgsz = self.imgsz if imgsz is None else imgsz
        _validate_imgsz(effective_imgsz)
        if imgsz is not None:
            self.imgsz = imgsz
        model_record = ({"basename": Path(model).name, "sha256": _sha256(Path(model))} if model and Path(model).is_file() else None)
        detector_config = dict(config) if config is not None else {
            "max_cameras": max_cameras, "replay_loop": False,
            "code_sha256": freeze_provenance(self.plan)["code_sha256"]}
        if effective_imgsz is not None:
            detector_config["imgsz"] = effective_imgsz
        execution_config = {"model_sha256": model_record.get("sha256") if model_record else None,
                            "config": detector_config}
        config_sha256 = hashlib.sha256(canonical_json(execution_config["config"])).hexdigest()
        self._runtime_model_path = model
        self._runtime_detector_config = execution_config["config"]
        started = time.monotonic()
        try:
            reservation = self.ledger.admit(phase, requested_s=self.timeout_s, config=execution_config,
                                            manifest_sha256=hashlib.sha256(canonical_json(self.plan)).hexdigest(),
                                            heldout_scope=_qualification_scope(self.plan, phase))
        except QualificationLedgerError as exc:
            raise ReplayPlanError(str(exc)) from exc
        self._deadline = started + self.timeout_s
        try:
            self.start_isolated_service()
            self.start_collector(model=model, max_cameras=max_cameras,
                                 diagnostic_trace=self.diagnostic_trace,
                                 diagnostic_trace_max_bytes=self.diagnostic_trace_max_bytes,
                                 imgsz=effective_imgsz)
        except BaseException:
            if self._collector is not None:
                self._collector.terminate()
            if self._inprocess_collector is not None:
                self._inprocess_collector.stop()
            self.stop_isolated_service()
            self.ledger.settle(reservation, elapsed_s=time.monotonic() - started)
            self.ledger.close()
            raise
        real_detector = self.collector_factory is None and model_record is not None
        hashes = {"model_sha256": model_record.get("sha256") if model_record else None, "config_sha256": config_sha256}
        results: dict[str, Any] = {"execution": {"real_detector": real_detector,
                                                   "injected_tracker": self.collector_factory is not None,
                                                   "phase": phase,
                                                   # Held-out admission verifies this exact config against
                                                   # the shared ledger before any source is opened.
                                                   "actual": hashes, "frozen": hashes,
                                                   "ledger_reservation_sha256": hashlib.sha256(canonical_json(reservation)).hexdigest()},
                                    "run": {"started_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                                            "phase": phase, "budget_s": self.timeout_s,
                                            "reservation": reservation, "isolated_url": self.isolated_url,
                                            "qualification_eligible": real_detector,
                                            "detector_config": execution_config["config"],
                                            "diagnostic_trace": self._diagnostic_trace_record(),
                                            "provenance": freeze_provenance(self.plan, model=model_record,
                                                                             config=execution_config["config"])}}
        try:
            for clip in self.plan["clips"]:
                if time.monotonic() >= self._deadline:
                    results[clip["id"]] = {"status": "error", "attempted": False, "processing_complete": False,
                                           "evidence_complete": False, "error": "run time budget exhausted", "events": [], "gaps": []}
                    continue
                results[clip["id"]] = self.run_clip(clip, model=model)
            trace_metrics = {
                clip_id: ((clip_result.get("collector") or {}).get("metrics") or {}).get("diagnostic_trace")
                for clip_id, clip_result in results.items()
                if isinstance(clip_result, dict)
                and isinstance((clip_result.get("collector") or {}).get("metrics"), dict)
                and isinstance(((clip_result.get("collector") or {}).get("metrics") or {}).get("diagnostic_trace"), dict)
            }
            if trace_metrics:
                results["run"]["diagnostic_trace"]["collector_metrics"] = trace_metrics
            results["run"]["input_sha256"] = freeze_input_sha256(self.plan, results)
        finally:
            if self._collector is not None:
                self._collector.terminate()
                try:
                    self._collector.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._collector.kill()
            if self._inprocess_collector is not None:
                self._inprocess_collector.stop()
            if self._inprocess_thread is not None:
                self._inprocess_thread.join(timeout=5)
            # Compute this after collector shutdown so the digest represents
            # the complete sidecar output.  It remains an observation artifact
            # and is intentionally absent from detector_config/input_sha256.
            trace_record = self._diagnostic_trace_record()
            prior_trace_record = results["run"].get("diagnostic_trace", {})
            if isinstance(prior_trace_record, dict) and "collector_metrics" in prior_trace_record:
                trace_record["collector_metrics"] = prior_trace_record["collector_metrics"]
            results["run"]["diagnostic_trace"] = trace_record
            self.stop_isolated_service()
            # A process crash leaves its full admission charged. Normal
            # completion returns only unused time, including setup/browser.
            self.ledger.settle(reservation, elapsed_s=time.monotonic() - started)
            self.ledger.close()
        return results


def _event_has_evidence(event: dict[str, Any]) -> bool:
    if event.get("evidence_complete") is True:
        return True
    provenance = event.get("boundary_provenance") or event.get("provenance") or {}
    if provenance.get("evidence_partial"):
        return False
    pre = event.get("pre_frames") or provenance.get("pre_frames")
    post = event.get("post_frames") or provenance.get("post_frames")
    return isinstance(pre, list) and bool(pre) and isinstance(post, list) and bool(post)


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ReplayPlanError("JSON root must be an object")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan, collect, or score a Vesta replay benchmark")
    sub = parser.add_subparsers(dest="command", required=True)
    plan_parser = sub.add_parser("plan", help="validate and freeze labels; does not run inference")
    plan_parser.add_argument("manifest", type=Path)
    plan_parser.add_argument("--output", type=Path, required=True)
    budget_parser = sub.add_parser("budget", help="print the predeclared wall-clock budget")
    budget_parser.add_argument("phase", choices=("development", "held_out", "capacity"))
    budget_parser.add_argument("--tuning-variants", type=int, default=1)
    budget_parser.add_argument("--cameras", type=int, default=1)
    validate_parser = sub.add_parser("validate", help="validate a frozen plan")
    validate_parser.add_argument("manifest", type=Path)
    score_parser = sub.add_parser("score", help="score a collector artifact")
    score_parser.add_argument("manifest", type=Path)
    score_parser.add_argument("predictions", type=Path)
    score_parser.add_argument("--output", type=Path)
    run_parser = sub.add_parser("run", help="run the isolated collector path; never uploads media")
    run_parser.add_argument("manifest", type=Path)
    run_parser.add_argument("--runtime", type=Path, required=True)
    run_parser.add_argument("--output", type=Path, required=True)
    run_parser.add_argument("--max-cameras", type=int, default=1)
    run_parser.add_argument("--model", required=True, help="local tracker model path; no model is selected implicitly")
    run_parser.add_argument("--imgsz", type=int,
                            help="optional YOLO inference image size (320-1920, divisible by 32)")
    run_parser.add_argument("--phase", choices=("development", "held_out"), default="development")
    run_parser.add_argument("--timeout-seconds", type=float, help="whole phase cap including isolated service, browser handoff, setup, and collection")
    run_parser.add_argument("--serve-browser", action="store_true", help="serve isolated API on loopback for a real local browser harness")
    run_parser.add_argument("--browser-port", type=int, default=0, help="loopback port for the browser harness (0 selects one)")
    run_parser.add_argument("--browser-ready", type=Path, help="wait for this file to contain 'ready'; URL is written beside it as .url")
    run_parser.add_argument("--diagnostic-trace", type=Path,
                            help="optional collector trace path, resolved inside --runtime")
    run_parser.add_argument("--diagnostic-trace-max-bytes", type=int,
                            help=f"collector trace cap (1..{MAX_DIAGNOSTIC_TRACE_BYTES} bytes)")
    run_parser.add_argument("--cycle-ledger", type=Path, help="shared qualification-cycle ledger for all variants and phases")
    freeze_parser = sub.add_parser("freeze-held-out", help="freeze the model/config digest in a shared qualification ledger")
    freeze_parser.add_argument("manifest", type=Path)
    freeze_parser.add_argument("--model", required=True)
    freeze_parser.add_argument("--max-cameras", type=int, default=1)
    freeze_parser.add_argument("--imgsz", type=int,
                               help="optional YOLO inference image size (320-1920, divisible by 32)")
    freeze_parser.add_argument("--cycle-ledger", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "budget":
        print(json.dumps(budget(args.phase, tuning_variants=args.tuning_variants, cameras=args.cameras), indent=2))
        return 0
    if args.command == "plan":
        plan = freeze_labels(_load(args.manifest))
        validate_replay_plan(plan)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(plan, indent=2) + "\n")
        print(args.output)
        return 0
    if args.command == "validate":
        validate_replay_plan(_load(args.manifest))
        print("valid")
        return 0
    if args.command == "score":
        result = score_replay(_load(args.manifest), _load(args.predictions))
        encoded = json.dumps(result, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded)
        else:
            print(encoded, end="")
        return 0
    if args.command == "freeze-held-out":
        plan = _load(args.manifest)
        validate_replay_plan(plan)
        model_path = Path(args.model)
        if not model_path.is_file():
            parser.error("--model must name a local file to freeze held-out configuration")
        ledger = QualificationLedger(args.cycle_ledger)
        try:
            _validate_imgsz(args.imgsz)
            frozen_detector_config = {"max_cameras": args.max_cameras, "replay_loop": False,
                                      "code_sha256": freeze_provenance(plan)["code_sha256"]}
            if args.imgsz is not None:
                frozen_detector_config["imgsz"] = args.imgsz
            config = {"model_sha256": _sha256(model_path), "config": frozen_detector_config}
            print(json.dumps({"held_out_config_sha256": ledger.freeze_held_out_config(config)}, indent=2))
        finally:
            ledger.close()
        return 0
    plan = _load(args.manifest)
    if args.cycle_ledger is None:
        parser.error("--cycle-ledger is required so all qualification work is charged to one 12-hour cycle")
    if args.browser_ready and not args.serve_browser:
        parser.error("--browser-ready requires --serve-browser")
    if not 0 <= args.browser_port <= 65535:
        parser.error("--browser-port must be in 0..65535")
    if args.timeout_seconds is not None and args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    if args.imgsz is not None:
        try:
            _validate_imgsz(args.imgsz)
        except ReplayPlanError as exc:
            parser.error(str(exc))
    if args.diagnostic_trace_max_bytes is not None:
        if args.diagnostic_trace is None:
            parser.error("--diagnostic-trace-max-bytes requires --diagnostic-trace")
        if not 1 <= args.diagnostic_trace_max_bytes <= MAX_DIAGNOSTIC_TRACE_BYTES:
            parser.error(f"--diagnostic-trace-max-bytes must be between 1 and {MAX_DIAGNOSTIC_TRACE_BYTES}")
    result = ReplayRunner(plan, runtime=args.runtime, serve_browser=args.serve_browser,
                          browser_port=args.browser_port, browser_ready_path=args.browser_ready,
                          cycle_ledger_path=args.cycle_ledger, timeout_s=args.timeout_seconds,
                          diagnostic_trace=args.diagnostic_trace,
                          diagnostic_trace_max_bytes=args.diagnostic_trace_max_bytes,
                          imgsz=args.imgsz).run(
                              model=args.model, max_cameras=args.max_cameras, phase=args.phase)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
