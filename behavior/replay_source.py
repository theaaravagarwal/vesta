"""Allowlisted, timestamp-paced file replay for the boundary sidecar.

The web application only ever sees an opaque asset id.  Paths stay in the
local sidecar registry and are re-validated before every use.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


REPLAY_ASSET_ID = re.compile(r"^replay_[A-Za-z0-9_-]{8,64}$")
_VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm"}


def validate_replay_asset_id(value: object) -> str:
    if not isinstance(value, str) or not REPLAY_ASSET_ID.fullmatch(value):
        raise ValueError("replay asset id is invalid")
    return value


def sha256_file(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def ffprobe_json(path: Path, entries: str, *, timeout: float | None = 30, executable: str = "ffprobe") -> dict[str, Any]:
    """Parsed ``ffprobe -show_entries`` output for the first video stream; raises on failure."""
    completed = subprocess.run(
        [executable, "-v", "error", "-select_streams", "v:0", "-show_entries", entries, "-of", "json", str(path)],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout,
    )
    return json.loads(completed.stdout)


def probe_frame_timestamps(path: Path, *, timeout: float | None = None) -> list[float]:
    """Decoded best-effort PTS of every frame in the first video stream; raises on failure."""
    completed = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=best_effort_timestamp_time",
         "-of", "csv=p=0", str(path)],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout,
    )
    return [float(line.strip().split(",")[0]) for line in completed.stdout.splitlines() if line.strip()]


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _rate(value: str | None) -> float | None:
    if not value or value == "0/0":
        return None
    try:
        numerator, denominator = value.split("/", 1)
        result = float(numerator) / float(denominator)
        return result if math.isfinite(result) and result > 0 else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def probe_replay_file(path: Path) -> dict[str, Any]:
    """Return safe stream metadata, using OpenCV when ffprobe is unavailable."""
    path = Path(path)
    data: dict[str, Any] = {}
    try:
        streams = ffprobe_json(path, "stream=width,height,avg_frame_rate,r_frame_rate,nb_frames,duration",
                               timeout=10).get("streams", [])
        stream = streams[0] if streams else {}
        average, nominal = _rate(stream.get("avg_frame_rate")), _rate(stream.get("r_frame_rate"))
        if average:
            # A frame-level audit is required before allowing index/fps as a
            # fallback. Stream header rates alone do not prove CFR.
            timing_mode = "pts"
            if nominal and abs(average - nominal) <= 0.001:
                timestamps = probe_frame_timestamps(path, timeout=30)
                expected_step = 1.0 / average
                # A bounded tolerance covers timebase rounding but still
                # rejects variable cadence, repeated PTS, and gaps.
                if len(timestamps) >= 2 and all(
                    abs((right - left) - expected_step) <= max(0.001, expected_step * 0.05)
                    for left, right in zip(timestamps, timestamps[1:])
                ):
                    timing_mode = "cfr_fallback"
            data.update({"width": int(stream.get("width") or 0), "height": int(stream.get("height") or 0),
                         "fps": average, "duration_s": float(stream.get("duration") or 0),
                         "frame_count": int(stream.get("nb_frames") or 0),
                         "timing_mode": timing_mode})
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError):
        pass
    if not data or not data.get("fps"):
        import cv2
        capture = cv2.VideoCapture(str(path))
        try:
            if not capture.isOpened():
                raise ValueError("replay asset cannot be opened as video")
            fps = float(capture.get(cv2.CAP_PROP_FPS))
            frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
            if not math.isfinite(fps) or fps <= 0:
                raise ValueError("replay asset has no usable frame rate")
            data = {"width": int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), "height": int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                    "fps": fps, "frame_count": frames, "duration_s": frames / fps if frames else 0.0,
                    # OpenCV's nominal FPS does not validate constant cadence.
                    # PTS remains mandatory when ffprobe cannot audit it.
                    "timing_mode": "pts"}
        finally:
            capture.release()
    if data["width"] < 1 or data["height"] < 1 or data["fps"] <= 0:
        raise ValueError("replay asset has no usable video stream")
    return data


class ReplayRegistry:
    """SQLite-backed registry whose paths are constrained to one dataset root."""

    def __init__(self, store: Any, root: Path):
        self.store = store
        self.root = Path(root).resolve()

    def _validated_path(self, path: Path) -> Path:
        if not self.root.is_dir():
            raise ValueError("replay dataset root is not available locally")
        try:
            resolved = Path(path).resolve(strict=True)
        except OSError as exc:
            raise ValueError("replay file must be a regular file inside the dataset root") from exc
        if not _inside(self.root, resolved) or not resolved.is_file():
            raise ValueError("replay file must be a regular file inside the dataset root")
        if resolved.suffix.lower() not in _VIDEO_SUFFIXES:
            raise ValueError("replay file has an unsupported video extension")
        return resolved

    def register(self, asset_id: str, path: Path) -> dict[str, Any]:
        asset_id = validate_replay_asset_id(asset_id)
        resolved = self._validated_path(path)
        metadata = probe_replay_file(resolved)
        stat = resolved.stat()
        record = {"id": asset_id, "name": resolved.name, "sha256": sha256_file(resolved),
                  "size_bytes": stat.st_size, **metadata}
        self.store.replay_asset_register(record, resolved)
        return self.asset(asset_id) or record

    def asset(self, asset_id: str) -> dict[str, Any] | None:
        return self.store.replay_asset(asset_id)

    def assets(self) -> list[dict[str, Any]]:
        return self.store.replay_assets()

    def resolve(self, asset_id: str) -> tuple[Path, dict[str, Any]]:
        asset_id = validate_replay_asset_id(asset_id)
        row = self.store.replay_asset_internal(asset_id)
        if not row:
            raise ValueError("replay asset is not registered")
        path = self._validated_path(Path(row["path"]))
        if path.stat().st_size != row["size_bytes"] or sha256_file(path) != row["sha256"]:
            raise ValueError("replay asset changed after registration")
        return path, self.store.replay_asset(asset_id) or {}


@dataclass
class ReplayFrame:
    image: Any
    media_timestamp_s: float
    source_observed_at_s: float
    timing_mode: str


class ReplayCapture:
    """A one-pass reader paced from media PTS, with validated CFR fallback."""

    def __init__(self, path: Path, metadata: dict[str, Any], *, cv2_module: Any | None = None,
                 clock: Callable[[], float] = time.monotonic, wall_clock: Callable[[], float] = time.time,
                 wait: Callable[[float], bool] | None = None):
        self.cv2 = cv2_module
        if self.cv2 is None:
            import cv2
            self.cv2 = cv2
        self.capture = self.cv2.VideoCapture(str(path))
        if not self.capture.isOpened():
            self.capture.release()
            raise RuntimeError("replay asset could not be opened")
        self.fps = float(metadata["fps"])
        self.timing_mode = str(metadata.get("timing_mode") or "cfr_fallback")
        self.clock, self.wall_clock = clock, wall_clock
        self.wait = wait
        self._frame_index = 0
        self._last_pts: float | None = None
        self._started_monotonic: float | None = None
        self._source_epoch_s: float | None = None
        self._expected_frames = int(metadata.get("frame_count") or 0)

    def read(self, cancelled: Callable[[], bool] | None = None) -> ReplayFrame | None:
        ok, image = self.capture.read()
        if not ok:
            if self._expected_frames and self._frame_index < self._expected_frames:
                raise RuntimeError("replay ended before the registered media duration")
            return None
        raw_ms = float(self.capture.get(self.cv2.CAP_PROP_POS_MSEC))
        fallback = self._frame_index / self.fps
        self._frame_index += 1
        if math.isfinite(raw_ms) and raw_ms >= 0 and (self._last_pts is None or raw_ms / 1000 > self._last_pts + 1e-6):
            pts = raw_ms / 1000
        elif self.timing_mode == "cfr_fallback":
            pts = fallback
        else:
            raise RuntimeError("replay media timestamps are invalid and no validated CFR fallback is available")
        self._last_pts = pts
        now = self.clock()
        if self._started_monotonic is None:
            self._started_monotonic = now - pts
            self._source_epoch_s = self.wall_clock() - pts
        target = self._started_monotonic + pts
        delay = target - now
        if delay > 0:
            if self.wait is not None:
                if self.wait(delay):
                    return None
            else:
                while delay > 0:
                    if cancelled and cancelled():
                        return None
                    time.sleep(min(delay, 0.05))
                    delay = target - self.clock()
        return ReplayFrame(image, pts, (self._source_epoch_s or self.wall_clock()) + pts, self.timing_mode)

    def release(self) -> None:
        self.capture.release()
