"""Low-fps live view: the collector publishes the latest frame only while a browser watches.

Monitoring aid only. Frames are overwritten in place, nothing is recorded.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterator

from .capture import validate_camera_id

log = logging.getLogger(__name__)
WATCH_TTL_S = 30.0
MAX_WIDTH = 960
JPEG_QUALITY = 70


def live_fps() -> int:
    try:
        value = int(os.getenv("BEHAVIOR_LIVE_FPS", "4"))
    except ValueError:
        value = 4
    return max(1, min(10, value))


def live_dir(runtime: Path) -> Path:
    path = Path(runtime) / "live"
    path.mkdir(parents=True, exist_ok=True)
    return path


def frame_path(runtime: Path, camera_id: str) -> Path:
    return live_dir(runtime) / f"{validate_camera_id(camera_id)}.jpg"


def watch_path(runtime: Path, camera_id: str) -> Path:
    return live_dir(runtime) / f"{validate_camera_id(camera_id)}.watch"


def touch_watch(runtime: Path, camera_id: str) -> None:
    watch_path(runtime, camera_id).touch()


def is_watched(runtime: Path, camera_id: str, now: float | None = None) -> bool:
    try:
        age = (now or time.time()) - watch_path(runtime, camera_id).stat().st_mtime
    except OSError:
        return False
    return age <= WATCH_TTL_S


def write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class LivePublisher:
    """Collector side. Call publish() per frame; it is cheap unless a frame is due and watched."""

    def __init__(self, runtime: Path, cv2_loader: Any, fps: int | None = None):
        self.runtime = Path(runtime)
        self.cv2_loader = cv2_loader
        self.interval = 1.0 / (fps or live_fps())
        self._last: dict[str, float] = {}

    def publish(self, camera_id: str, frame: Any, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if now - self._last.get(camera_id, -1e9) < self.interval:
            return False
        self._last[camera_id] = now  # rate-limit even when unwatched: one stat per interval
        try:
            if not is_watched(self.runtime, camera_id):
                return False
            cv2 = self.cv2_loader()
            height, width = frame.shape[:2]
            if width > MAX_WIDTH:
                frame = cv2.resize(frame, (MAX_WIDTH, max(1, round(height * MAX_WIDTH / width))),
                                   interpolation=cv2.INTER_AREA)
            ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
            if not ok:
                return False
            write_atomic(frame_path(self.runtime, camera_id), bytes(encoded))
            return True
        except Exception:
            log.warning("live frame publish failed for %s", camera_id, exc_info=True)
            return False


_streams = 0
_streams_lock = threading.Lock()


def acquire_stream(limit: int) -> bool:
    global _streams
    with _streams_lock:
        if _streams >= limit:
            return False
        _streams += 1
        return True


def release_stream() -> None:
    global _streams
    with _streams_lock:
        _streams = max(0, _streams - 1)


def mjpeg_parts(runtime: Path, camera_id: str, *, fps: int, max_s: float, no_frame_s: float,
                sleep: Any = time.sleep) -> Iterator[bytes]:
    """Yield multipart parts whenever the published frame changes; end on idle or max age."""
    path = frame_path(runtime, camera_id)
    started = last_frame = last_touch = time.monotonic()
    last_mtime = None
    touch_watch(runtime, camera_id)
    while True:
        now = time.monotonic()
        if now - started >= max_s or now - last_frame >= no_frame_s:
            return
        if now - last_touch >= 10:
            touch_watch(runtime, camera_id)
            last_touch = now
        try:
            st = path.stat()
            mtime = st.st_mtime_ns
            if mtime != last_mtime and time.time() - st.st_mtime <= no_frame_s:
                data = path.read_bytes()
                last_mtime = mtime
                last_frame = now
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + data + b"\r\n"
                continue
        except OSError:
            pass
        sleep(1.0 / fps)
