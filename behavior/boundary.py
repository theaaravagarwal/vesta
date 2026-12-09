"""Fixed-camera boundary collector primitives.

The collector is intentionally a local sidecar process.  The review web
process only writes desired state and reads its durable heartbeat; RTSP
credentials and decoded frames never cross the HTTP boundary.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .capture import validate_camera_id
from .live import LivePublisher
from .replay_source import ReplayCapture, ReplayRegistry
from .tamper import TamperMonitor, enabled as tamper_enabled

# Must be set before OpenCV's FFmpeg backend is imported. It keeps native
# connection diagnostics out of service stderr, where an RTSP URL can embed a
# credential. Python-level errors are separately redacted below.
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")
_NATIVE_STDERR_LOCK = threading.Lock()


VIEW_ID = re.compile(r"^view_[A-Za-z0-9]{16,64}$")
PREVIEW_ID = re.compile(r"^preview_[A-Za-z0-9]{16,64}$")
LINE_ID = re.compile(r"^line_[A-Za-z0-9_-]{8,64}$")
MAX_LINES = 24


def validate_id(value: object, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"{label} is invalid")
    return value


def _point(value: object) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("line points must be normalized [x,y] pairs")
    result = []
    for item in value:
        if not isinstance(item, (int, float)) or isinstance(item, bool) or not math.isfinite(item):
            raise ValueError("line points must be finite numbers")
        if not 0 <= float(item) <= 1:
            raise ValueError("line points must be between 0 and 1")
        result.append(round(float(item), 6))
    return result


def validate_lines(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_LINES:
        raise ValueError(f"lines must contain at most {MAX_LINES} entries")
    seen: set[str] = set()
    output = []
    for line in value:
        if not isinstance(line, dict) or set(line) - {"id", "label", "start", "end", "direction", "enabled"}:
            raise ValueError("invalid line fields")
        label = line.get("label", "")
        if not isinstance(label, str) or not (1 <= len(label.strip()) <= 80):
            raise ValueError("line label must be 1 to 80 characters")
        start, end = _point(line.get("start")), _point(line.get("end"))
        if math.dist(start, end) < 0.02:
            raise ValueError("line endpoints must be separated")
        direction = line.get("direction")
        if direction not in {"a_to_b", "b_to_a", "either"}:
            raise ValueError("line direction is invalid")
        enabled = line.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("line enabled must be boolean")
        line_id = line.get("id") or f"line_{uuid.uuid4().hex}"
        line_id = validate_id(line_id, LINE_ID, "line id")
        if line_id in seen:
            raise ValueError("line ids must be unique")
        seen.add(line_id)
        output.append({"id": line_id, "label": label.strip(), "start": start, "end": end,
                       "direction": direction, "enabled": enabled})
    return output


def ground_point(observation: dict[str, Any]) -> tuple[float, float] | None:
    value = observation.get("ground_point")
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            x, y = float(value[0]), float(value[1])
            if math.isfinite(x) and math.isfinite(y) and 0 <= x <= 1 and 0 <= y <= 1:
                return x, y
        except (TypeError, ValueError):
            return None
    box = observation.get("normalized_box")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        x1, y1, x2, y2 = [float(item) for item in box]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in (x1, y1, x2, y2)):
        return None
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        return None
    return (x1 + x2) / 2, y2


def _signed_distance(line: dict[str, Any], point: tuple[float, float]) -> tuple[float, float]:
    ax, ay = line["start"]
    bx, by = line["end"]
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    # Cross product / length is signed perpendicular distance. Projection
    # enforces a finite segment rather than treating the drawn line as infinite.
    signed = (dx * (point[1] - ay) - dy * (point[0] - ax)) / length
    projection = ((point[0] - ax) * dx + (point[1] - ay) * dy) / (length * length)
    return signed, projection


class ReplayDiagnosticTrace:
    """Bounded JSONL trace for explicitly requested replay diagnosis."""

    # ponytail: synchronous write on the capture thread; add a writer thread if trace I/O ever stalls replay
    def __init__(self, path: Path, *, max_bytes: int = 16 * 1024 * 1024):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._written_bytes = 0
        self._written_records = 0
        self._dropped = 0
        self._status = "active"
        self._stream = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._stream = self.path.open("x", encoding="utf-8")
        except OSError:
            self._status = "io_error"

    def emit(self, record: dict[str, Any]) -> None:
        encoded = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        size = len(encoded.encode("utf-8"))
        with self._lock:
            if self._stream is None:
                return
            if self._written_bytes + size > self.max_bytes:
                self._dropped += 1
                self._status = "file_cap"
                return
            try:
                self._stream.write(encoded)
                self._stream.flush()
            except OSError:
                self._status = "io_error"
                return
            self._written_bytes += size
            self._written_records += 1

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"path": str(self.path), "status": self._status,
                    "written_records": self._written_records, "written_bytes": self._written_bytes,
                    "dropped_records": self._dropped, "max_bytes": self.max_bytes}

    def flush(self, timeout_s: float = .5) -> None:
        return None  # writes are synchronous

    def close(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
            if self._status == "active":
                self._status = "closed"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Crossing:
    line_id: str
    track_id: str
    direction: str
    started_at: float
    crossed_at: float
    point: tuple[float, float]


class CrossingEngine:
    """Per-camera crossing state with segment bounds, hysteresis, and dedupe."""

    def __init__(self, lines: list[dict[str, Any]], hysteresis: float = 0.015,
                 endpoint_margin: float = 0.06, dedupe_s: float = 3.0,
                 stitch_s: float = 0.0, stitch_dist: float = 0.1):
        self.lines = [line for line in lines if line["enabled"]]
        self.hysteresis = hysteresis
        self.endpoint_margin = endpoint_margin
        self.dedupe_s = dedupe_s
        self.stitch_s = stitch_s
        self.stitch_dist = stitch_dist
        self._last: dict[tuple[str, str], tuple[float, tuple[float, float]]] = {}
        self._sides: dict[tuple[str, str], int] = {}
        self._observed_at: dict[tuple[str, str], float] = {}
        self._dedupe: dict[tuple[str, str, str], float] = {}
        self.last_decisions: list[dict[str, Any]] = []

    def reset(self) -> None:
        self._sides.clear()
        self._observed_at.clear()
        self._last.clear()
        self._dedupe.clear()

    def _stitch(self, key: tuple[str, str], point: tuple[float, float], timestamp: float,
                present: set[str]) -> int | None:
        """Inherit the side and start time of a just-lost nearby track on the same line (ID switch)."""
        best, best_d = None, self.stitch_dist
        for other, (seen, last) in self._last.items():
            if other[0] != key[0] or other[1] in present or other not in self._sides \
                    or not 0 <= timestamp - seen <= self.stitch_s:
                continue
            d = math.dist(point, last)
            if d <= best_d:
                best, best_d = other, d
        if best is None:
            return None
        self._observed_at[key] = self._observed_at.pop(best, timestamp)
        del self._last[best]
        return self._sides.pop(best)

    def update(self, observations: list[dict[str, Any]], timestamp: float) -> list[Crossing]:
        crosses: list[Crossing] = []
        self.last_decisions = []
        present = {str(o.get("track_id", "")) for o in observations}
        for observation in observations:
            track_id = str(observation.get("track_id", ""))
            point = ground_point(observation)
            if not track_id or point is None:
                self.last_decisions.append({"track_id": track_id or None, "ground_point": point,
                                            "decision": "missing_ground_point"})
                continue
            for line in self.lines:
                signed, projection = _signed_distance(line, point)
                detail = {"line_id": line["id"], "track_id": track_id, "ground_point": list(point),
                          "signed_side": signed, "projection": projection}
                if not -self.endpoint_margin <= projection <= 1 + self.endpoint_margin:
                    self.last_decisions.append({**detail, "decision": "outside_segment"})
                    continue
                if abs(signed) < self.hysteresis:
                    self.last_decisions.append({**detail, "decision": "hysteresis"})
                    continue
                side = 1 if signed > 0 else -1
                key = (line["id"], track_id)
                old = self._sides.get(key)
                if old is None and self.stitch_s > 0:
                    old = self._stitch(key, point, timestamp, present)
                self._sides[key] = side
                self._last[key] = (timestamp, point)
                if old is None:
                    self._observed_at[key] = timestamp
                    self.last_decisions.append({**detail, "side": side, "decision": "new_track"})
                    continue
                if old == side:
                    self._observed_at[key] = timestamp
                    self.last_decisions.append({**detail, "side": side, "decision": "same_side"})
                    continue
                direction = "a_to_b" if old < side else "b_to_a"
                if line["direction"] not in {"either", direction}:
                    self.last_decisions.append({**detail, "side": side, "previous_side": old,
                                                "direction": direction, "decision": "direction_filter"})
                    continue
                dedupe_key = (line["id"], track_id, direction)
                previous = self._dedupe.get(dedupe_key)
                if previous is not None and timestamp - previous < self.dedupe_s:
                    self.last_decisions.append({**detail, "side": side, "previous_side": old,
                                                "direction": direction, "decision": "dedupe"})
                    continue
                self._dedupe[dedupe_key] = timestamp
                started_at = self._observed_at.get(key, timestamp)
                self._observed_at[key] = timestamp
                crossing = Crossing(line["id"], track_id, direction, started_at, timestamp, point)
                crosses.append(crossing)
                self.last_decisions.append({**detail, "side": side, "previous_side": old,
                                            "direction": direction, "decision": "emitted"})
        return crosses



class CameraSecrets:
    """Read only a local, mode-0600 camera secret file; never return its URL."""

    def __init__(self, root: Path):
        self.root = Path(root).expanduser()

    def _path(self, camera_id: str) -> Path:
        validate_camera_id(camera_id)
        return self.root / f"{camera_id}.json"

    def configured(self, camera_id: str) -> bool:
        try:
            self.rtsp_url(camera_id)
            return True
        except ValueError:
            return False

    def rtsp_url(self, camera_id: str) -> str:
        path = self._path(camera_id)
        try:
            if path.stat().st_mode & 0o077:
                raise ValueError("camera secret permissions must be owner-only")
            parsed = json.loads(path.read_text(encoding="utf-8"))
            url = parsed.get("rtsp_url") if isinstance(parsed, dict) else None
        except FileNotFoundError as exc:
            raise ValueError("camera credentials are not configured locally") from exc
        except json.JSONDecodeError as exc:
            raise ValueError("camera credential file is invalid") from exc
        if not isinstance(url, str) or len(url) > 4096:
            raise ValueError("camera credential file is invalid")
        split = urlsplit(url)
        if split.scheme not in {"rtsp", "rtsps"} or not split.hostname or split.fragment:
            raise ValueError("camera credential file is invalid")
        return url


@dataclass
class _PendingCrossing:
    crossing: Crossing
    pre_frames: list[bytes]
    post_frames: list[bytes]
    sequence: int
    media_timestamp_s: float | None = None
    pre_media_timestamps: list[float | None] | None = None
    post_media_timestamps: list[float | None] | None = None
    epoch: int = 0


class _LatestCaptureReader:
    """Keep acquisition independent from inference, retaining one latest frame."""

    def __init__(self, capture: Any):
        self.capture = capture
        self.cancelled = threading.Event()
        self.condition = threading.Condition()
        self.latest = None
        self.eof = False
        self.error: RuntimeError | None = None
        self.dropped = 0
        self.thread = threading.Thread(target=self._run, daemon=True, name="boundary-replay-read")
        self.thread.start()

    def _run(self) -> None:
        try:
            while not self.cancelled.is_set():
                if isinstance(self.capture, ReplayCapture):
                    replay = self.capture.read(lambda: self.cancelled.is_set())
                    frame = (replay.image, replay.media_timestamp_s, replay.source_observed_at_s) if replay else None
                else:
                    ok, image = BoundaryCollectorService._quiet_native(self.capture.read)
                    frame = (image, None, time.time()) if ok else None
                with self.condition:
                    if frame is None:
                        self.eof = True
                        self.condition.notify_all()
                        return
                    if self.latest is not None:
                        self.dropped += 1
                    self.latest = frame
                    self.condition.notify_all()
        except RuntimeError as exc:
            with self.condition:
                self.error = exc
                self.condition.notify_all()

    def read(self):
        with self.condition:
            while self.latest is None and not self.eof and self.error is None and not self.cancelled.is_set():
                self.condition.wait(0.1)
            if self.error:
                raise self.error
            frame, self.latest = self.latest, None
            return frame

    def close(self) -> None:
        self.cancelled.set()
        self.thread.join(timeout=2)


class BoundaryCollectorService:
    """Single local collector process, coordinated through the shared SQLite store."""

    def __init__(self, store: Any, secrets: CameraSecrets, *, model_path: str | None = None,
                 tracker_factory: Callable[[str], Any] | None = None, max_cameras: int = 4,
                 pre_frames: int = 12, post_frames: int = 8, replay_root: Path | None = None,
                 replay_loop: bool = False, diagnostic_trace_path: Path | None = None,
                 diagnostic_trace_max_bytes: int = 16 * 1024 * 1024,
                 inference_imgsz: int | None = None):
        if (inference_imgsz is not None
                and (isinstance(inference_imgsz, bool) or not isinstance(inference_imgsz, int)
                     or inference_imgsz < 320 or inference_imgsz > 1920 or inference_imgsz % 32)):
            raise ValueError("inference_imgsz must be an integer from 320 to 1920 divisible by 32")
        self.store = store
        self.secrets = secrets
        self.model_path = model_path or os.getenv("BEHAVIOR_BOUNDARY_YOLO_MODEL", "")
        self.tracker_factory = tracker_factory
        self.max_cameras = max_cameras
        self.pre_frames = pre_frames
        self.post_frames = post_frames
        self.replay_registry = ReplayRegistry(store, replay_root) if replay_root else None
        self.replay_loop = replay_loop
        self.inference_imgsz = inference_imgsz
        self.diagnostic_trace = (ReplayDiagnosticTrace(diagnostic_trace_path, max_bytes=diagnostic_trace_max_bytes)
                                 if diagnostic_trace_path is not None else None)
        self.live = LivePublisher(self.store.root, self._cv2)
        self._stop = threading.Event()
        self._runners: dict[str, tuple[threading.Thread, threading.Event]] = {}
        self._lock = threading.Lock()
        # One model instance/process may use the GPU at a time. Tickets make
        # admission fair across camera threads instead of letting one replay
        # consume every inference turn.
        self._gpu_condition = threading.Condition()
        self._gpu_ticket = 0
        self._gpu_serving = 0

    def _track_fairly(self, tracker: Any, frame: Any):
        with self._gpu_condition:
            ticket = self._gpu_ticket
            self._gpu_ticket += 1
            while ticket != self._gpu_serving and not self._stop.is_set():
                self._gpu_condition.wait(0.1)
        try:
            track_kwargs = {"persist": True, "classes": [0], "verbose": False}
            if self.inference_imgsz is not None:
                track_kwargs["imgsz"] = self.inference_imgsz
            return tracker.track(frame, **track_kwargs)[0]
        finally:
            with self._gpu_condition:
                self._gpu_serving += 1
                self._gpu_condition.notify_all()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            runners = list(self._runners.values())
        for _, event in runners:
            event.set()
        for thread, _ in runners:
            thread.join(timeout=5)
        if self.diagnostic_trace is not None:
            self.diagnostic_trace.close()

    def run_forever(self, poll_s: float = 0.5) -> None:
        while not self._stop.wait(poll_s):
            self.run_once()

    def run_once(self) -> None:
        wanted = self.store.boundary_desired_cameras()
        active = set()
        for camera in wanted:
            camera_id, desired = camera["id"], camera["desired_state"]
            active.add(camera_id)
            if desired == "setup":
                if camera_id not in self._runners:
                    self._start(camera_id, self._setup_once)
            elif desired == "register":
                if camera_id not in self._runners:
                    self._start(camera_id, self._registration_once)
            elif desired == "running":
                if camera_id not in self._runners:
                    if len(self._runners) >= self.max_cameras:
                        self.store.boundary_status(camera_id, state="stopped", error="collector camera limit reached")
                    else:
                        self._start(camera_id, self._capture_loop)
            else:
                self._stop_camera(camera_id)
        with self._lock:
            stale = [camera_id for camera_id in self._runners if camera_id not in active]
        for camera_id in stale:
            self._stop_camera(camera_id)

    def _start(self, camera_id: str, target: Callable[[str, threading.Event], None]) -> None:
        cancelled = threading.Event()
        thread = threading.Thread(target=self._run_camera, args=(camera_id, cancelled, target), daemon=True,
                                  name=f"boundary-{camera_id[-8:]}")
        with self._lock:
            self._runners[camera_id] = (thread, cancelled)
        thread.start()

    def _run_camera(self, camera_id: str, cancelled: threading.Event,
                    target: Callable[[str, threading.Event], None]) -> None:
        try:
            target(camera_id, cancelled)
        except Exception as exc:
            # Error strings are deliberately generic: exceptions from OpenCV can
            # include an RTSP URL with embedded credentials.
            self.store.boundary_status(camera_id, state="error", error="collector failed")
        finally:
            with self._lock:
                self._runners.pop(camera_id, None)

    def _stop_camera(self, camera_id: str) -> None:
        with self._lock:
            runner = self._runners.get(camera_id)
        if runner:
            runner[1].set()

    @staticmethod
    def _cv2():
        import cv2
        # OpenCV/FFmpeg can otherwise write connection diagnostics containing an
        # RTSP URL (and embedded password) directly to service stderr.
        if hasattr(cv2, "setLogLevel"):
            cv2.setLogLevel(0)
        return cv2

    @staticmethod
    def _quiet_native(callable_):
        """Run OpenCV native work without allowing RTSP diagnostics onto stderr."""
        with _NATIVE_STDERR_LOCK:
            saved = os.dup(2)
            null = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(null, 2)
                return callable_()
            finally:
                os.dup2(saved, 2)
                os.close(saved)
                os.close(null)

    def _open(self, camera_id: str, config: dict[str, Any] | None = None):
        if config and config.get("source_kind") == "replay":
            if not self.replay_registry or not config.get("replay_asset_id"):
                raise RuntimeError("replay source is not configured locally")
            path, metadata = self.replay_registry.resolve(config["replay_asset_id"])
            return ReplayCapture(path, metadata, cv2_module=self._cv2())
        cv2 = self._cv2()
        try:
            params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 1000]
        except AttributeError as exc:
            raise RuntimeError("OpenCV RTSP timeouts are unavailable; refusing unbounded capture") from exc
        try:
            capture = self._quiet_native(lambda: cv2.VideoCapture(self.secrets.rtsp_url(camera_id), cv2.CAP_FFMPEG, params))
        except Exception as exc:
            raise RuntimeError("RTSP timeout-enabled capture could not open") from exc
        if not capture.isOpened():
            self._quiet_native(capture.release)
            raise RuntimeError("stream unavailable")
        return capture

    def _open_configured(self, camera_id: str, config: dict[str, Any]):
        # Retain the one-argument RTSP seam used by local diagnostic tests and
        # deploy integrations; replay is the only source needing config.
        return self._open(camera_id, config) if config.get("source_kind") == "replay" else self._open(camera_id)

    @staticmethod
    def _read_capture(capture: Any, cancelled: threading.Event):
        if isinstance(capture, ReplayCapture):
            frame = capture.read(lambda: cancelled.is_set())
            return (frame is not None, frame.image if frame else None,
                    frame.media_timestamp_s if frame else None,
                    frame.source_observed_at_s if frame else None)
        ok, frame = BoundaryCollectorService._quiet_native(capture.read)
        return ok, frame, None, None

    def _setup_once(self, camera_id: str, cancelled: threading.Event) -> None:
        self.store.boundary_status(camera_id, state="setup", error=None)
        try:
            capture = self._open_configured(camera_id, self.store.boundary_camera(camera_id) or {})
        except Exception:
            self.store.boundary_status(camera_id, state="error", error="reference capture could not open stream")
            return
        try:
            deadline = time.monotonic() + 12
            while not cancelled.is_set() and time.monotonic() < deadline:
                ok, frame, _media_timestamp, _observed = self._read_capture(capture, cancelled)
                if ok:
                    encoded_ok, encoded = self._cv2().imencode(".jpg", frame)
                    if encoded_ok:
                        self.store.save_boundary_preview(camera_id, bytes(encoded))
                        self.store.boundary_status(camera_id, state="stopped", error=None,
                                                   reason="reference frame captured")
                        self.store.boundary_set_desired(camera_id, "stopped")
                        return
                cancelled.wait(0.1)
            self.store.boundary_status(camera_id, state="error", error="reference capture timed out")
        finally:
            self._quiet_native(capture.release)

    def _registration_once(self, camera_id: str, cancelled: threading.Event) -> None:
        """Perform a single proposal off the request thread, then remain idle."""
        preview_id = self.store.boundary_registration_preview(camera_id)
        if not preview_id or cancelled.is_set():
            return
        self.store.boundary_status(camera_id, state="paused", error=None, alerts_paused=True,
                                   reason="reference registration is being reviewed")
        try:
            result = self.store.boundary_complete_registration(camera_id, preview_id)
        except Exception as exc:
            # Registration failure is calibration uncertainty, never permission
            # to fall back to a previously active image-plane mapping.
            message = str(exc)
            self.store.boundary_fail_registration(camera_id, message)
            self.store.boundary_status(camera_id, state="paused", error=None, alerts_paused=True,
                                       reason=message)
            return
        self.store.boundary_set_desired(camera_id, "stopped")
        self.store.boundary_status(camera_id, state="paused", error=None, alerts_paused=True,
                                   reason="registration proposed; manual approval is required")

    def _tracker(self):
        if not self.model_path or not Path(self.model_path).is_file():
            raise RuntimeError("person tracker model is unavailable locally")
        if self.tracker_factory:
            return self.tracker_factory(self.model_path)
        from ultralytics import YOLO
        return YOLO(self.model_path)

    @staticmethod
    def _tracker_output(result: Any, width: int, height: int) -> list[dict[str, Any]]:
        boxes = getattr(result, "boxes", None)
        if boxes is None or getattr(boxes, "xyxy", None) is None:
            return []
        xyxy = boxes.xyxy.cpu().tolist()
        ids = boxes.id.int().cpu().tolist() if getattr(boxes, "id", None) is not None else []
        classes = boxes.cls.int().cpu().tolist() if getattr(boxes, "cls", None) is not None else []
        confidences = boxes.conf.cpu().tolist() if getattr(boxes, "conf", None) is not None else []
        raw = []
        for index, box in enumerate(xyxy):
            if not isinstance(box, list) or len(box) != 4:
                continue
            raw.append({"bbox_xyxy": [float(value) for value in box],
                        "track_id": str(ids[index]) if index < len(ids) else None,
                        "class_id": int(classes[index]) if index < len(classes) else None,
                        "confidence": float(confidences[index]) if index < len(confidences) else None})
        return raw

    @staticmethod
    def _observations_from_raw(raw: list[dict[str, Any]], width: int, height: int) -> list[dict[str, Any]]:
        observations = []
        for detection in raw:
            box, track_id, class_id = detection["bbox_xyxy"], detection["track_id"], detection["class_id"]
            if track_id is None or class_id != 0:
                continue
            x1, y1, x2, y2 = box
            normalized = [max(0.0, min(1.0, x1 / width)), max(0.0, min(1.0, y1 / height)),
                          max(0.0, min(1.0, x2 / width)), max(0.0, min(1.0, y2 / height))]
            if normalized[2] > normalized[0] and normalized[3] > normalized[1]:
                observations.append({"track_id": track_id, "normalized_box": normalized})
        return observations

    def _install_replay_diagnostic_callback(self, tracker: Any) -> dict[str, Any] | None:
        """Snapshot postprocess detections before Ultralytics tracker filtering."""
        if self.diagnostic_trace is None or not hasattr(tracker, "add_callback"):
            return None
        holder: dict[str, Any] = {"available": False, "detections": []}

        def snapshot(predictor: Any) -> None:
            try:
                results = getattr(predictor, "results", [])
                result = results[0] if results else None
                shape = getattr(result, "orig_shape", None)
                if result is None or not isinstance(shape, (tuple, list)) or len(shape) < 2:
                    return
                holder["detections"] = self._tracker_output(result, int(shape[1]), int(shape[0]))
                holder["available"] = True
            except Exception:
                # Diagnostics must never alter tracker collection behavior.
                holder["available"] = False

        try:
            tracker.add_callback("on_predict_postprocess_end", snapshot)
            return holder
        except Exception:
            return None

    @staticmethod
    def _diagnostic_model_settings(tracker: Any) -> dict[str, Any]:
        values = getattr(getattr(tracker, "predictor", None), "args", None)
        if values is None:
            values = getattr(tracker, "overrides", {})
        output = {}
        for key in ("imgsz", "conf"):
            value = values.get(key) if isinstance(values, dict) else getattr(values, key, None)
            if isinstance(value, (int, float, str, list, tuple)) and not isinstance(value, bool):
                output[key] = value
        return output


    def _capture_loop(self, camera_id: str, cancelled: threading.Event) -> None:
        config = self.store.boundary_camera(camera_id)
        if not config or config["calibration_state"] != "calibrated" or not config["active_revision_id"]:
            self.store.boundary_status(camera_id, state="stopped", error=None, alerts_paused=True,
                                       reason="an approved reference view with enabled lines is required")
            return
        lines = config["lines"]
        if not any(line["enabled"] for line in lines):
            self.store.boundary_status(camera_id, state="stopped", error=None, alerts_paused=True,
                                       reason="an approved reference view with enabled lines is required")
            return
        try:
            tracker = self._tracker()
        except Exception:
            self.store.boundary_status(camera_id, state="error", error="person tracker model is unavailable locally")
            return
        session_id = config.get("desired_test_session_id") or f"bsess_{uuid.uuid4().hex}"
        is_replay = config.get("source_kind") == "replay"
        diagnostic_detector = self._install_replay_diagnostic_callback(tracker) if is_replay else None
        replay_provenance = (config.get("source") or {}).get("provenance") if is_replay else None
        metrics = {"frames_read": 0, "frames_dropped": 0, "evidence_dropped": 0, "epochs": 0,
                   "media_timestamp_s": None, "replay_source_epoch_s": None, "eof": False, "partial_evidence": False,
                   "evidence_pending": 0, "evidence_encoding": 0,
                   "inference_last_s": None, "inference_max_s": 0.0,
                   "schedule_lag_last_s": None, "schedule_lag_max_s": 0.0,
                   "schedule_lag_samples": 0}
        if self.diagnostic_trace is not None:
            metrics["diagnostic_trace"] = self.diagnostic_trace.status()
        test_session = session_id.startswith("tsess_")
        epoch, sequence = 0, 0
        self.store.boundary_session_start(session_id, camera_id, epoch, config["active_revision_id"])
        self.store.boundary_status(camera_id, state="connecting", session_id=session_id, epoch=epoch,
                                   sequence=sequence, error=None, alerts_paused=False, reason=None,
                                   source_kind=config.get("source_kind"), replay_asset_id=config.get("replay_asset_id"),
                                   source_provenance=replay_provenance or {}, metrics=metrics)
        engine = CrossingEngine(lines, stitch_s=_env_float("BEHAVIOR_CROSSING_STITCH_S", 0.0),
                                stitch_dist=_env_float("BEHAVIOR_CROSSING_STITCH_DIST", 0.1))
        # Live cameras only: replay and supervised tests must never page a phone.
        tamper_monitor = TamperMonitor() if tamper_enabled() and not is_replay and not test_session else None
        tamper_interval_s, last_tamper_check = _env_float("BEHAVIOR_TAMPER_INTERVAL_S", 5.0), 0.0
        pre: deque[bytes] = deque(maxlen=self.pre_frames)
        pre_media_timestamps: deque[float | None] = deque(maxlen=self.pre_frames)
        pending: list[_PendingCrossing] = []
        evidence_queue: deque[tuple[_PendingCrossing, bool]] = deque(maxlen=2)
        evidence_condition = threading.Condition()
        evidence_stopping = threading.Event()
        evidence_error: list[Exception] = []

        def evidence_worker() -> None:
            while True:
                with evidence_condition:
                    while not evidence_queue and not evidence_stopping.is_set():
                        evidence_condition.wait(0.1)
                    if not evidence_queue and evidence_stopping.is_set():
                        return
                    item, partial = evidence_queue.popleft()
                    metrics["evidence_pending"] = len(evidence_queue)
                    metrics["evidence_encoding"] = 1
                    evidence_condition.notify_all()
                try:
                    self.store.create_boundary_event(camera_id=camera_id, session_id=session_id, epoch=item.epoch,
                                                     sequence=item.sequence, revision_id=config["active_revision_id"],
                                                     crossing=item.crossing, pre_frames=item.pre_frames,
                                                     post_frames=item.post_frames, tracker_model=Path(self.model_path).name,
                                                     evidence_partial=partial, media_timestamp_s=item.media_timestamp_s,
                                                     pre_media_timestamps=item.pre_media_timestamps,
                                                     post_media_timestamps=item.post_media_timestamps)
                except Exception as exc:
                    evidence_error.append(exc)
                finally:
                    metrics["evidence_encoding"] = 0

        evidence_thread = threading.Thread(target=evidence_worker, daemon=True, name=f"boundary-evidence-{camera_id[-8:]}")
        evidence_thread.start()

        def enqueue_evidence(item: _PendingCrossing, partial: bool) -> bool:
            with evidence_condition:
                if len(evidence_queue) >= 2:
                    metrics["evidence_dropped"] += 1
                    return False
                evidence_queue.append((item, partial))
                metrics["evidence_pending"] = len(evidence_queue)
                evidence_condition.notify()
                return True
        test_frames: list[bytes] = []
        test_segment_started = time.monotonic()
        test_last_sample = 0.0
        session_started = test_segment_started
        capture = None
        replay_reader: _LatestCaptureReader | None = None
        last_frame_at = 0.0
        last_alignment_check = 0.0
        unverifiable_alignment_checks = 0
        alignment_uncertain = False
        capture_gap_started: float | None = None
        alignment_gap_started: float | None = None

        def record_gap(ended: float, reason: str) -> None:
            nonlocal capture_gap_started
            if test_session and capture_gap_started is not None:
                self.store.boundary_add_gap(session_id, capture_gap_started - session_started,
                                            ended - session_started, reason)
            capture_gap_started = None

        def pause_for_alignment(reason: str, image: bytes) -> None:
            nonlocal alignment_gap_started
            if test_session and alignment_gap_started is not None:
                self.store.boundary_add_gap(session_id, alignment_gap_started - session_started,
                                            time.monotonic() - session_started, "calibration_unverified")
                alignment_gap_started = None
            self.store.save_boundary_preview(camera_id, image)
            self.store.boundary_mark_calibration_uncertain(camera_id, reason)
            engine.reset()
            pre.clear()
            pre_media_timestamps.clear()
            pending.clear()
        try:
            while not cancelled.is_set() and not self._stop.is_set():
                current = self.store.boundary_camera(camera_id)
                if (not current or current["desired_state"] != "running" or
                        (test_session and current.get("desired_test_session_id") != session_id)):
                    break
                if current["calibration_state"] != "calibrated" or current["active_revision_id"] != config["active_revision_id"]:
                    self.store.boundary_status(camera_id, state="paused", session_id=session_id, epoch=epoch,
                                               sequence=sequence, alerts_paused=True,
                                               reason="reference view changed; approval and a new start are required")
                    break
                if capture is None:
                    try:
                        capture = self._open_configured(camera_id, config)
                        # Native OpenCV streams and replay files acquire in
                        # their own slot. Lightweight injected captures keep
                        # deterministic unit-test semantics.
                        replay_reader = (_LatestCaptureReader(capture) if isinstance(capture, ReplayCapture) or
                                         capture.__class__.__module__.startswith("cv2") else None)
                        epoch += 1
                        metrics["epochs"] = epoch
                        metrics["eof"] = False
                        engine.reset()
                        pre.clear()
                        pre_media_timestamps.clear()
                        record_gap(time.monotonic(), "capture_reconnected")
                        self.store.boundary_status(camera_id, state="running", session_id=session_id, epoch=epoch,
                                                   sequence=sequence, error=None, alerts_paused=False, reason=None, metrics=metrics)
                    except Exception:
                        if is_replay:
                            self.store.boundary_status(camera_id, state="error", session_id=session_id, epoch=epoch,
                                                       sequence=sequence, error="replay asset unavailable", alerts_paused=True,
                                                       reason="registered replay source could not open", metrics=metrics)
                            break
                        self.store.boundary_status(camera_id, state="reconnecting", session_id=session_id, epoch=epoch,
                                                   sequence=sequence, error="stream unavailable")
                        cancelled.wait(1.0)
                        continue
                try:
                    if replay_reader:
                        captured = replay_reader.read()
                        ok = captured is not None
                        frame = captured[0] if captured else None
                        media_timestamp_s = captured[1] if captured else None
                        source_observed_at_s = captured[2] if captured else None
                        metrics["frames_dropped"] = replay_reader.dropped
                    else:
                        ok, frame, media_timestamp_s, source_observed_at_s = self._read_capture(capture, cancelled)
                except RuntimeError:
                    if is_replay:
                        self.store.boundary_status(camera_id, state="error", session_id=session_id, epoch=epoch,
                                                   sequence=sequence, error="replay media read failed", alerts_paused=True,
                                                   reason="replay did not reach the registered end of file")
                        break
                    raise
                now = time.monotonic()
                if not ok:
                    if is_replay:
                        # EOF is a normal terminal state. It must never be
                        # treated like a failed RTSP connection and replayed.
                        partial_evidence = bool(pending)
                        for item in pending:
                            # The post-roll ended with the file, not a camera
                            # outage. Preserve what was captured and make the
                            # shortened evidence explicit for review.
                            enqueue_evidence(item, True)
                        pending.clear()
                        metrics["eof"] = True
                        metrics["partial_evidence"] = metrics["partial_evidence"] or partial_evidence
                        if self.replay_loop:
                            # A loop is an explicit operator mode. Its next
                            # pass is a new epoch with no tracker, pre-roll,
                            # or pending-evidence state carried across EOF.
                            if replay_reader:
                                replay_reader.close()
                                replay_reader = None
                            self._quiet_native(capture.release)
                            capture = None
                            engine.reset()
                            pre.clear()
                            pre_media_timestamps.clear()
                            self.store.boundary_status(camera_id, state="connecting", session_id=session_id, epoch=epoch,
                                                       sequence=sequence, error=None, alerts_paused=False,
                                                       reason="replay loop restarting; tracker state reset", metrics=metrics)
                            continue
                        self.store.boundary_status(camera_id, state="stopped", session_id=session_id, epoch=epoch,
                                                   sequence=sequence, error=None, alerts_paused=False,
                                                   reason="replay reached end of file", metrics=metrics)
                        self.store.boundary_set_desired(camera_id, "stopped")
                        break
                    if capture_gap_started is None:
                        capture_gap_started = now
                    if replay_reader:
                        replay_reader.close()
                        replay_reader = None
                    self._quiet_native(capture.release)
                    capture = None
                    engine.reset()
                    pre.clear()
                    pre_media_timestamps.clear()
                    continue
                if last_frame_at and now - last_frame_at > 2.5:
                    engine.reset()
                    pre.clear()
                    if capture_gap_started is None:
                        capture_gap_started = last_frame_at
                    record_gap(now, "capture_gap")
                last_frame_at = now
                sequence += 1
                metrics["frames_read"] = sequence
                self.live.publish(camera_id, frame)  # rate-limited, watched-only, never raises
                if tamper_monitor is not None and now - last_tamper_check >= tamper_interval_s:
                    last_tamper_check = now
                    if tamper_monitor.update(self._cv2().cvtColor(frame, self._cv2().COLOR_BGR2GRAY)):
                        # One row per episode; delivered like camera_stale (no cooldown/pause rules).
                        self.store.insert("outbox", {
                            "id": uuid.uuid4().hex, "event_id": f"tamper:{camera_id}:{uuid.uuid4().hex}",
                            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "status": "pending_integration", "action": "camera_tamper",
                            "kind": "camera_tamper", "camera_id": camera_id}, or_ignore=True)
                metrics["media_timestamp_s"] = media_timestamp_s
                if is_replay and metrics["replay_source_epoch_s"] is None and source_observed_at_s is not None and media_timestamp_s is not None:
                    # This is the reader's frame-origin epoch, captured before
                    # inference.  It allows an independently frozen source
                    # PTS label to be mapped to wall time even when no alert is
                    # produced for that clip.
                    metrics["replay_source_epoch_s"] = source_observed_at_s - media_timestamp_s
                evidence_timestamp_s = (media_timestamp_s if is_replay else source_observed_at_s or time.time())
                encoded_ok, encoded = self._cv2().imencode(".jpg", frame)
                image = bytes(encoded) if encoded_ok else b""
                if image:
                    # Fixed-view geometry is only valid while the reference
                    # still aligns. This bounded periodic check is deliberately
                    # conservative: a detected move pauses immediately, and
                    # three failed comparisons pause instead of guessing.
                    if now - last_alignment_check >= 5.0:
                        last_alignment_check = now
                        aligned, alignment_reason = self.store.boundary_reference_alignment(camera_id, image)
                        if aligned is True:
                            if alignment_uncertain:
                                # Do not connect track state across an interval
                                # where the fixed view could not be verified.
                                engine.reset()
                                pre.clear()
                                pre_media_timestamps.clear()
                            unverifiable_alignment_checks = 0
                            alignment_uncertain = False
                            if test_session and alignment_gap_started is not None:
                                self.store.boundary_add_gap(session_id, alignment_gap_started - session_started,
                                                            now - session_started, "calibration_unverified")
                                alignment_gap_started = None
                        else:
                            unverifiable_alignment_checks += 1
                            alignment_uncertain = True
                            if alignment_gap_started is None:
                                alignment_gap_started = now
                            if aligned is False or unverifiable_alignment_checks >= 3:
                                reason = alignment_reason if aligned is False else "reference alignment remained unverifiable"
                                pause_for_alignment(reason, image)
                                break
                    pre.append(image)
                    pre_media_timestamps.append(evidence_timestamp_s)
                    if test_session and now - test_last_sample >= 0.2:
                        test_frames.append(image)
                        test_last_sample = now
                    if test_session and now - test_segment_started >= 30 and test_frames:
                        self.store.create_boundary_test_segment(session_id, camera_id,
                                                                test_segment_started - session_started,
                                                                now - session_started, test_frames)
                        test_frames = []
                        test_segment_started = now
                if alignment_uncertain:
                    # Pixels may still be retained for a supervised test, but
                    # no boundary semantic is emitted until alignment verifies.
                    if self.diagnostic_trace is not None and is_replay:
                        self.diagnostic_trace.emit({"kind": "replay_frame", "stage": "alignment_unverifiable",
                                                    "camera_id": camera_id, "session_id": session_id,
                                                    "source_pts_s": media_timestamp_s,
                                                    "source_observed_at_s": source_observed_at_s,
                                                    "frame": {"width": frame.shape[1], "height": frame.shape[0]},
                                                    "raw_detector_available": False, "tracker_output": None,
                                                    "observations": None,
                                                    "line_decisions": [], "crossings": []})
                        metrics["diagnostic_trace"] = self.diagnostic_trace.status()
                    self.store.boundary_status(camera_id, state="running", session_id=session_id, epoch=epoch,
                                               sequence=sequence, last_frame_at=time.time(), error=None,
                                               alerts_paused=True, reason="reference alignment is temporarily unverifiable")
                    continue
                if is_replay and source_observed_at_s is not None:
                    lag = max(0.0, time.time() - source_observed_at_s)
                    metrics["schedule_lag_last_s"] = lag
                    metrics["schedule_lag_max_s"] = max(metrics["schedule_lag_max_s"], lag)
                    metrics["schedule_lag_samples"] += 1
                if diagnostic_detector is not None:
                    diagnostic_detector["available"] = False
                    diagnostic_detector["detections"] = []
                inference_started = time.monotonic()
                result = self._track_fairly(tracker, frame)
                inference_elapsed = time.monotonic() - inference_started
                metrics["inference_last_s"] = inference_elapsed
                metrics["inference_max_s"] = max(metrics["inference_max_s"], inference_elapsed)
                raw_detections = self._tracker_output(result, frame.shape[1], frame.shape[0])
                observations = self._observations_from_raw(raw_detections, frame.shape[1], frame.shape[0])
                crossing_timestamp = source_observed_at_s if is_replay and source_observed_at_s is not None else now
                crossings = engine.update(observations, crossing_timestamp)
                if self.diagnostic_trace is not None and is_replay:
                    self.diagnostic_trace.emit({"kind": "replay_frame", "camera_id": camera_id,
                                                "session_id": session_id, "source_pts_s": media_timestamp_s,
                                                "source_observed_at_s": source_observed_at_s,
                                                "frame": {"width": frame.shape[1], "height": frame.shape[0]},
                                                "model_settings": self._diagnostic_model_settings(tracker),
                                                "raw_detector_available": bool(diagnostic_detector and diagnostic_detector["available"]),
                                                "raw_detector_output": diagnostic_detector["detections"] if diagnostic_detector else None,
                                                "tracker_output": raw_detections, "observations": observations,
                                                "line_decisions": engine.last_decisions,
                                                "crossings": [{"line_id": item.line_id, "track_id": item.track_id,
                                                               "direction": item.direction} for item in crossings]})
                    metrics["diagnostic_trace"] = self.diagnostic_trace.status()
                ready = any(len(item.post_frames) + (1 if image else 0) >= self.post_frames for item in pending)
                if crossings or ready:
                    # A movement between periodic health checks cannot turn
                    # into an event: verify the actual candidate frame first.
                    aligned, alignment_reason = self.store.boundary_reference_alignment(camera_id, image)
                    if aligned is not True:
                        pause_for_alignment(alignment_reason if aligned is False else "reference alignment is unverifiable", image)
                        break
                for item in pending[:]:
                    if image:
                        item.post_frames.append(image)
                        if item.post_media_timestamps is not None:
                            item.post_media_timestamps.append(evidence_timestamp_s)
                    if len(item.post_frames) >= self.post_frames:
                        enqueue_evidence(item, False)
                        pending.remove(item)
                for crossing in crossings:
                    if len(pending) >= 2:
                        # Evidence work is bounded per camera; an overload is
                        # explicit in the durable collector reason/heartbeat.
                        metrics["evidence_dropped"] += 1
                        self.store.boundary_status(camera_id, state="running", session_id=session_id, epoch=epoch,
                                                   sequence=sequence, last_frame_at=time.time(), error=None,
                                                   alerts_paused=False, reason="evidence queue full; candidate dropped", metrics=metrics)
                        continue
                    if is_replay:
                        persisted_crossing = crossing
                    else:
                        ended_at = time.time()
                        persisted_crossing = Crossing(crossing.line_id, crossing.track_id, crossing.direction,
                                                      ended_at - (crossing.crossed_at - crossing.started_at),
                                                      ended_at, crossing.point)
                    pending.append(_PendingCrossing(persisted_crossing, list(pre), [], sequence, media_timestamp_s,
                                                    list(pre_media_timestamps), [], epoch))
                self.store.boundary_status(camera_id, state="running", session_id=session_id, epoch=epoch,
                                           sequence=sequence, last_frame_at=time.time(), error=None,
                                           alerts_paused=False, reason=None, metrics=metrics)
        finally:
            evidence_stopping.set()
            with evidence_condition:
                evidence_condition.notify_all()
            evidence_thread.join(timeout=10)
            if evidence_thread.is_alive():
                evidence_error.append(RuntimeError("evidence writer did not stop"))
            metrics["evidence_pending"] = len(evidence_queue)
            metrics["evidence_encoding"] = int(evidence_thread.is_alive())
            if replay_reader:
                replay_reader.close()
            if capture is not None:
                self._quiet_native(capture.release)
            if test_session and test_frames:
                try:
                    self.store.create_boundary_test_segment(session_id, camera_id,
                                                            test_segment_started - session_started,
                                                            time.monotonic() - session_started, test_frames)
                except Exception:
                    self.store.boundary_status(camera_id, state="error", error="test evidence segment could not be saved")
            self.store.boundary_session_end(session_id, "stopped")
            if evidence_error:
                self.store.boundary_status(camera_id, state="error", session_id=session_id, epoch=epoch,
                                           sequence=sequence, error="boundary evidence could not be saved", alerts_paused=True,
                                           reason="evidence worker failed", metrics=metrics)
            elif status := self.store.boundary_camera(camera_id):
                collector = status["collector"]
                if collector["state"] == "stopped":
                    self.store.boundary_status(camera_id, state="stopped", session_id=session_id, epoch=epoch,
                                               sequence=sequence, error=None, alerts_paused=False,
                                               reason=collector["reason"], metrics=metrics)
            if self.diagnostic_trace is not None:
                self.diagnostic_trace.flush()
                metrics["diagnostic_trace"] = self.diagnostic_trace.status()
            status = self.store.boundary_camera(camera_id)
            if (status and status["desired_state"] == "stopped" and status["calibration_state"] == "calibrated"
                    and status["collector"]["state"] not in {"error", "paused", "stopped"}):
                self.store.boundary_status(camera_id, state="stopped", session_id=session_id, epoch=epoch,
                                           sequence=sequence, error=None)
