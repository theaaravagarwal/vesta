"""Deterministic, model-free video fixture for pilot boundary tests.

The fixture draws a moving rectangle and a fixed vertical line.  It is kept in
tests so integration tests can exercise OpenCV metadata/capture and source clip
plumbing without camera hardware or inference.
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def make_crossing_video(path: str | Path, *, frames: int = 24, fps: float = 12.0, width: int = 160, height: int = 96) -> Path:
    if frames < 2 or fps <= 0:
        raise ValueError("frames must be >= 2 and fps must be positive")
    output = Path(path)
    writer = cv2.VideoWriter(str(output), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    if not writer.isOpened():
        raise RuntimeError("OpenCV could not create fixture video")
    try:
        for index in range(frames):
            frame = np.zeros((height, width, 3), dtype=np.uint8)
            frame[:, width // 2 - 1 : width // 2 + 1] = (0, 180, 255)
            x = 8 + int((width - 24) * index / (frames - 1))
            frame[height // 2 - 8 : height // 2 + 8, x : x + 16] = (255, 255, 255)
            writer.write(frame)
    finally:
        writer.release()
    return output


class _Tensor:
    """Minimal stand-in for an ultralytics tensor: cpu()/int() return self, tolist() the value."""
    def __init__(self, value):
        self.value = value
    def cpu(self):
        return self
    def tolist(self):
        return self.value
    def int(self):
        return self


def plan(*, asset=None, clip=None, **top):
    """Frozen single-clip replay plan; `asset`/`clip` merge into the one default asset/clip."""
    from evaluation.replay_benchmark import freeze_labels
    base_asset = {"id": "replay_asset0001", "path": "clip.mp4", "sha256": "a" * 64,
                  "source_url": "https://example.test/clip", "license": "CC-BY-4.0"}
    base_clip = {"id": "clip-1", "asset_id": "replay_asset0001", "path": "clip.mp4", "sha256": "a" * 64,
                 "source_id": "source-1", "view_id": "view-1", "camera_id": "cam_test0001",
                 "session_id": "session-1", "line_id": "line_test0001", "split": "development",
                 "label_status": "reviewed", "duration_s": 30, "events": [{
                     "id": "truth-1", "action": "boundary_crossing", "line_id": "line_test0001",
                     "camera_id": "cam_test0001", "source_id": "source-1", "view_id": "view-1",
                     "session_id": "session-1", "direction": "b_to_a", "start_s": 5, "end_s": 8,
                 }], "ordinary_intervals": [{"start_s": 10, "end_s": 30}], "gaps": []}
    return freeze_labels({"schema_version": 2, "benchmark": "test", "assets": [{**base_asset, **(asset or {})}],
                          "clips": [{**base_clip, **(clip or {})}], **top})
