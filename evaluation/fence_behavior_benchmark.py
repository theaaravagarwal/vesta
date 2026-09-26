"""Bounded offline experiment for reviewable fence-event candidates.

The artifact is evidence for an experiment, not a qualification result.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import tempfile
from pathlib import Path
from typing import Any

from behavior import TemporalAnalyzer
from behavior.fence_geometry import assess_candidate_event, validate_scene_revision
from behavior.fence_recognition import MAX_FRAME_PAIRS, MAX_IMAGE_EDGE, MAX_TOKENS, infer_fence_candidates, selected_frame_pairs

MAX_WINDOWS = 5
MAX_CLIP_S = 120.0


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _digest_json(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def run_benchmark(video: Path, geometry: dict, *, analyzer: Any = None, max_windows: int = MAX_WINDOWS) -> dict[str, Any]:
    """Run at most five 8-second windows, recording all model/decode failures."""
    video = Path(video)
    scene = validate_scene_revision(geometry)
    if not video.is_file():
        raise ValueError("video is missing")
    if not 1 <= max_windows <= MAX_WINDOWS:
        raise ValueError("max_windows must be 1..5")
    analyzer = analyzer or TemporalAnalyzer()
    source_duration = float(analyzer.metadata(video))
    if not math.isfinite(source_duration) or source_duration <= 0:
        raise ValueError("video duration must be positive")
    if source_duration > MAX_CLIP_S:
        raise ValueError("video duration exceeds 120-second experimental limit")

    windows: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for index in range(max_windows):
        start = index * 8.0
        if start >= source_duration:
            break
        end = min(source_duration, start + 8.0)
        try:
            with tempfile.TemporaryDirectory(prefix="fence-benchmark-") as temporary:
                frames = analyzer.frames(video, Path(temporary), start, end)
                _, selected_timestamps = selected_frame_pairs(frames, start)
                raw_candidates = infer_fence_candidates(analyzer, frames, start, end, scene)
            for candidate in raw_candidates:
                # Geometry approval and revision are server-derived and cannot be model output.
                trusted_candidate = {
                    key: candidate[key]
                    for key in ("action", "fence_id", "direction", "description", "source_observations")
                    if key in candidate
                }
                trusted_candidate["geometry_revision_id"] = scene["revision_id"]
                candidates.append({"window": index, "candidate": trusted_candidate,
                                   "assessment": assess_candidate_event(trusted_candidate, scene)})
            windows.append({"index": index, "start_s": start, "end_s": end,
                            "frame_count": len(frames), "selected_sampling_timestamps_s": selected_timestamps,
                            "status": "ok"})
        except Exception as exc:
            failures.append({"window": index, "start_s": start, "end_s": end, "reason": str(exc)})
            windows.append({"index": index, "start_s": start, "end_s": end, "status": "failed"})

    if not windows:
        raise ValueError("no windows processed")
    processed_seconds = sum(window["end_s"] - window["start_s"] for window in windows if window["status"] == "ok")
    source_hash = _digest_file(video)
    geometry_hash = _digest_json(scene)
    return {
        "schema_version": 1,
        "video": {"path": video.name, "source_duration_s": source_duration, "source_sha256": source_hash},
        "source_hash": source_hash,
        "coverage": {"source_duration_s": source_duration, "processed_duration_s": processed_seconds,
                     "source_coverage_ratio": processed_seconds / source_duration,
                     "sampling_timestamp_convention": "approximate ffmpeg fps sampling times"},
        "geometry": scene,
        "geometry_sha256": geometry_hash,
        "geometry_hash": geometry_hash,
        "windows": windows,
        "candidates": candidates,
        "failures": failures,
        "provenance": {"model_id": str(getattr(analyzer, "model_name", "unknown")),
                       "model_digest": str(getattr(analyzer, "model_digest", "unknown")), "max_windows": max_windows,
                       "request_limits": {"max_frame_pairs": MAX_FRAME_PAIRS, "max_image_edge_px": MAX_IMAGE_EDGE,
                                          "max_tokens": MAX_TOKENS}},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--geometry", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-windows", type=int, default=MAX_WINDOWS)
    args = parser.parse_args()
    result = run_benchmark(args.video, json.loads(args.geometry.read_text()), max_windows=args.max_windows)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
