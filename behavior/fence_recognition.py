"""Narrow multimodal inference for experimental, human-reviewed fence events.

This module deliberately does not decide that an event is valid.  It prepares
paired full-scene/fence-crop evidence, asks for observable temporal facts, and
returns only candidates for ``fence_geometry.assess_candidate_event`` to gate.
"""
from __future__ import annotations

import base64
import json
import math
import urllib.error
import urllib.request
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping, Sequence

from PIL import Image

from .analyzer import SAMPLE_FPS

REQUEST_TIMEOUT_S = 180
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_TOKENS = 2048
# Unbounded sixteen full-scene/crop pairs at the analyzer's 768px decode scale
# exceed the staged Ollama endpoint's 32k context.  Four evenly selected pairs
# retain temporal coverage while this bounds each transmitted image's tokens.
MAX_IMAGE_EDGE = 512
MAX_FRAME_PAIRS = 4


def sampled_timestamps(frames: Sequence[Path], start: float) -> list[float]:
    """Return the approximate ffmpeg sampling times used by ``TemporalAnalyzer.frames``."""
    return [round(float(start) + index / SAMPLE_FPS, 3) for index in range(len(frames))]


def selected_frame_pairs(frames: Sequence[Path], start: float) -> tuple[list[Path], list[float]]:
    """Keep at most four evenly spaced full-scene/fence-crop pairs.

    The original approximate sampling positions are retained, including both
    endpoints whenever downselection is necessary.
    """
    timestamps = sampled_timestamps(frames, start)
    if len(frames) <= MAX_FRAME_PAIRS:
        return list(frames), timestamps
    indices = [round(index * (len(frames) - 1) / (MAX_FRAME_PAIRS - 1)) for index in range(MAX_FRAME_PAIRS)]
    return [frames[index] for index in indices], [timestamps[index] for index in indices]


def _jpeg_data(image: Image.Image) -> str:
    out = BytesIO()
    encoded = image.copy()
    encoded.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE), Image.Resampling.LANCZOS)
    encoded.convert("RGB").save(out, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def _fence_crop(frame: Path, fences: Sequence[Mapping[str, Any]]) -> str:
    """Encode one crop covering the approved fence quadrilaterals plus margin."""
    with Image.open(frame) as image:
        width, height = image.size
        points = [point for fence in fences for point in fence["quad"]]
        xs = [float(point[0]) * width for point in points]
        ys = [float(point[1]) * height for point in points]
        left, right = min(xs), max(xs)
        top, bottom = min(ys), max(ys)
        # Expand the actual fence bounding rectangle on each side by 15%.
        margin_x = max(1.0, (right - left) * 0.15)
        margin_y = max(1.0, (bottom - top) * 0.15)
        box = (
            max(0, math.floor(left - margin_x)),
            max(0, math.floor(top - margin_y)),
            min(width, math.ceil(right + margin_x)),
            min(height, math.ceil(bottom + margin_y)),
        )
        return _jpeg_data(image.crop(box))


def _image_parts(frames: Sequence[Path], timestamps: Sequence[float], scene: Mapping[str, Any]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for frame, timestamp in zip(frames, timestamps):
        with Image.open(frame) as image:
            full = _jpeg_data(image)
        crop = _fence_crop(frame, scene["fences"])
        parts.extend((
            {"type": "text", "text": f"Full scene at timestamp {timestamp:.3f}s."},
            {"type": "image_url", "image_url": {"url": full}},
            {"type": "text", "text": f"Fence crop from that SAME frame at timestamp {timestamp:.3f}s."},
            {"type": "image_url", "image_url": {"url": crop}},
        ))
    return parts


_OBSERVATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["timestamp_s", "evidence_facts"],
    "properties": {
        "timestamp_s": {"type": "number"},
        "evidence_facts": {
            "type": "object",
            "additionalProperties": False,
            "required": ["climb_motion", "occluded", "broken_track", "visible_before_after_traversal"],
            "properties": {
                "climb_motion": {"type": "boolean"},
                "occluded": {"type": "boolean"},
                "broken_track": {"type": "boolean"},
                "visible_before_after_traversal": {"type": "boolean"},
            },
        },
    },
}

FENCE_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["candidates"],
    "properties": {
        "candidates": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action", "fence_id", "direction", "source_observations", "description"],
                "properties": {
                    "action": {"type": "string", "enum": ["fence_climb_attempt", "fence_crossing"]},
                    "fence_id": {"type": "string"},
                    "direction": {"type": "string", "enum": ["entering", "exiting"]},
                    "source_observations": {"type": "array", "minItems": 2, "items": _OBSERVATION_SCHEMA},
                    "description": {"type": "string", "minLength": 1, "maxLength": 300},
                },
            },
        },
    },
}


def _validate_candidates(value: Any, timestamps: Sequence[float], start: float, end: float) -> list[dict[str, Any]]:
    if not isinstance(value, Mapping) or set(value) != {"candidates"} or not isinstance(value["candidates"], list):
        raise ValueError("fence model response must be an object with a candidates array")
    if len(value["candidates"]) > 4:
        raise ValueError("too many fence candidates")
    allowed = {"action", "fence_id", "direction", "source_observations", "description"}
    candidates: list[dict[str, Any]] = []
    tolerance = 1 / SAMPLE_FPS + 1e-6
    for candidate in value["candidates"]:
        if not isinstance(candidate, Mapping) or set(candidate) != allowed:
            raise ValueError("invalid fence candidate fields")
        if candidate.get("action") not in {"fence_climb_attempt", "fence_crossing"}:
            raise ValueError("invalid fence action")
        if not isinstance(candidate.get("fence_id"), str) or not candidate["fence_id"].strip():
            raise ValueError("invalid fence id")
        if candidate.get("direction") not in {"entering", "exiting"}:
            raise ValueError("invalid fence direction")
        if not isinstance(candidate.get("description"), str) or not 1 <= len(candidate["description"]) <= 300:
            raise ValueError("invalid fence description")
        observations = candidate.get("source_observations")
        if not isinstance(observations, list) or len(observations) < 2:
            raise ValueError("fence candidates need at least two observations")
        clean_observations = []
        for observation in observations:
            if not isinstance(observation, Mapping) or set(observation) != {"timestamp_s", "evidence_facts"}:
                raise ValueError("invalid fence observation fields")
            stamp, facts = observation.get("timestamp_s"), observation.get("evidence_facts")
            if not isinstance(stamp, (int, float)) or isinstance(stamp, bool) or not math.isfinite(stamp):
                raise ValueError("invalid fence observation timestamp")
            if stamp < start or stamp > end or not any(abs(stamp - pts) <= tolerance for pts in timestamps):
                raise ValueError("fence observation timestamp is not a supplied sample PTS")
            if not isinstance(facts, Mapping) or set(facts) != {"climb_motion", "occluded", "broken_track", "visible_before_after_traversal"} or any(not isinstance(v, bool) for v in facts.values()):
                raise ValueError("invalid fence evidence facts")
            clean_observations.append({"timestamp_s": float(stamp), "evidence_facts": dict(facts)})
        candidates.append({"action": candidate["action"], "fence_id": candidate["fence_id"], "direction": candidate["direction"], "description": candidate["description"], "source_observations": clean_observations})
    return candidates


def infer_fence_candidates(analyzer: Any, frames: Sequence[Path], start: float, end: float, scene: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Make exactly one bounded fence-specific multimodal completion request."""
    if not frames:
        raise ValueError("no sampled frames for fence inference")
    selected_frames, timestamps = selected_frame_pairs(frames, start)
    fence_context = [
        {"id": f["id"], "label": f["label"], "quad": f["quad"],
         "protected_side": f["protected_side"], "requested_direction": f["direction"]}
        for f in scene["fences"]
    ]
    prompt = (
        "Review paired chronological full-scene and fence-crop images for observable fence traversal only. "
        "Each crop is from the same frame as its preceding full scene. Ordinary contact, standing near a fence, walking beside it, "
        "or an unclear pose is not a candidate. Emit fence_climb_attempt only for visible climbing motion; emit fence_crossing only "
        "when a completed traversal is visibly supported before and after. Do not infer identity, intent, authorization, guilt, or traits. "
        "Use only the supplied approximate sampling timestamps for every source observation; never invent a time. Set facts from visible evidence. "
        "If visibility is incomplete, set occluded or broken_track true so the candidate remains for an inspector rather than being asserted. "
        "Return {\"candidates\":[]} when no supported observable candidate exists. The approved geometry is supplied only to identify the fence; "
        "you must not claim approval or set a geometry revision. For each fence, entering means movement toward its protected_side and "
        "exiting means movement away from it. If direction cannot be visibly determined, return no candidate. "
        f"Window: {start:.3f}s to {end:.3f}s. Approximate sampling timestamps: {timestamps}. Fence context: {json.dumps(fence_context, separators=(',', ':'))}."
    )
    payload = {
        "model": getattr(analyzer, "model_name", "unknown"),
        "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, *_image_parts(selected_frames, timestamps, scene)]}],
        "temperature": 0.0,
        "max_tokens": MAX_TOKENS,
        "response_format": {"type": "json_schema", "json_schema": {"name": "fence_candidates", "strict": True, "schema": FENCE_RESPONSE_SCHEMA}},
    }
    request = urllib.request.Request(
        str(analyzer.base_url).rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        # Keep protocol diagnostics actionable without allowing an error page
        # to become an unbounded artifact.
        detail_raw = exc.read(8193)
        detail = detail_raw[:8192].decode("utf-8", errors="replace").strip()
        suffix = f": {detail}" if detail else ""
        raise RuntimeError(f"fence model request failed: HTTP {exc.code}{suffix}") from exc
    except Exception as exc:
        raise RuntimeError(f"fence model request failed: {exc}") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("fence model response exceeds 1 MiB")
    try:
        response = json.loads(raw)
        content = response["choices"][0]["message"]["content"]
        parsed = json.loads(content) if isinstance(content, str) else content
    except Exception as exc:
        raise ValueError("malformed fence model JSON response") from exc
    return _validate_candidates(parsed, timestamps, float(start), float(end))
