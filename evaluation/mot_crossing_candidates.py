"""Generate pending visual-review crossing candidates from MOT17 tracks.

This module is deliberately independent from Vesta's detector and boundary
engine.  MOT publisher tracks are only a source for review candidates; this
tool never creates reviewed labels, ordinary intervals, or detector output.
MOT frame numbers are one-indexed, so frame 1 maps to source PTS 0.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Iterable


class MOTCandidateError(ValueError):
    """Input data or line geometry cannot produce safe review candidates."""


@dataclass(frozen=True)
class MOTRecord:
    frame: int
    track_id: int
    left: float
    top: float
    width: float
    height: float
    mark: float
    class_id: int
    visibility: float


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _finite_number(value: str, field: str, line_number: int) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise MOTCandidateError(f"line {line_number}: {field} must be numeric") from exc
    if not math.isfinite(number):
        raise MOTCandidateError(f"line {line_number}: {field} must be finite")
    return number


def _positive_int(value: str, field: str, line_number: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise MOTCandidateError(f"line {line_number}: {field} must be an integer") from exc
    if number <= 0:
        raise MOTCandidateError(f"line {line_number}: {field} must be positive")
    return number


def parse_gt(path: Path) -> list[MOTRecord]:
    """Parse a MOT17 ``gt.txt`` file and reject malformed geometry/duplicates."""
    records: list[MOTRecord] = []
    seen: set[tuple[int, int]] = set()
    with path.open(encoding="utf-8") as stream:
        for line_number, raw in enumerate(stream, 1):
            text = raw.strip()
            if not text or text.startswith("#"):
                continue
            fields = [field.strip() for field in text.split(",")]
            if len(fields) < 9:
                raise MOTCandidateError(f"line {line_number}: expected at least 9 MOT fields")
            frame = _positive_int(fields[0], "frame", line_number)
            track_id = _positive_int(fields[1], "track id", line_number)
            key = (frame, track_id)
            if key in seen:
                raise MOTCandidateError(f"line {line_number}: duplicate frame/track {frame}/{track_id}")
            seen.add(key)
            left = _finite_number(fields[2], "left", line_number)
            top = _finite_number(fields[3], "top", line_number)
            width = _finite_number(fields[4], "width", line_number)
            height = _finite_number(fields[5], "height", line_number)
            mark = _finite_number(fields[6], "mark", line_number)
            class_value = _finite_number(fields[7], "class", line_number)
            visibility = _finite_number(fields[8], "visibility", line_number)
            # MOT coordinates may extend outside the image at a crop edge;
            # retain them for audit. Width and height must still be positive.
            if width <= 0 or height <= 0:
                raise MOTCandidateError(f"line {line_number}: invalid non-positive MOT geometry")
            if class_value != int(class_value):
                raise MOTCandidateError(f"line {line_number}: class must be an integer")
            if not 0 <= visibility <= 1:
                raise MOTCandidateError(f"line {line_number}: visibility must be between 0 and 1")
            records.append(MOTRecord(frame, track_id, left, top, width, height,
                                     mark, int(class_value), visibility))
    return records


def parse_seqinfo(path: Path) -> dict[str, str | int | float]:
    """Read the MOT17 sequence metadata needed for normalized footpoints/PTS."""
    parser = configparser.ConfigParser()
    with path.open(encoding="utf-8") as stream:
        parser.read_file(stream)
    if not parser.has_section("Sequence"):
        raise MOTCandidateError("seqinfo.ini is missing [Sequence]")
    values = parser["Sequence"]
    required = ("name", "frameRate", "seqLength", "imWidth", "imHeight")
    missing = [field for field in required if field not in values]
    if missing:
        raise MOTCandidateError(f"seqinfo.ini is missing: {', '.join(missing)}")
    try:
        frame_rate = float(Fraction(values["frameRate"]))
        seq_length = int(values["seqLength"])
        width = int(values["imWidth"])
        height = int(values["imHeight"])
    except (ValueError, ZeroDivisionError) as exc:
        raise MOTCandidateError("seqinfo.ini has invalid frame rate or dimensions") from exc
    if not math.isfinite(frame_rate) or frame_rate <= 0 or seq_length <= 0 or width <= 0 or height <= 0:
        raise MOTCandidateError("seqinfo.ini requires positive finite rate and dimensions")
    return {"name": values["name"], "frame_rate": frame_rate, "seq_length": seq_length,
            "width": width, "height": height}


def _footpoint(record: MOTRecord, width: int, height: int) -> tuple[float, float]:
    # MOT boxes use one-indexed image coordinates. Image origin is top-left,
    # x increases rightward and y downward; retain out-of-frame points rather
    # than clipping them into normalized bounds.
    return ((record.left - 1 + record.width / 2) / width,
            (record.top - 1 + record.height) / height)


def _signed_side(line_start: tuple[float, float], line_end: tuple[float, float],
                 point: tuple[float, float]) -> tuple[float, float]:
    ax, ay = line_start
    bx, by = line_end
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 0 or not math.isfinite(length_sq):
        raise MOTCandidateError("line segment must have two distinct finite points")
    length = math.sqrt(length_sq)
    signed = (dx * (point[1] - ay) - dy * (point[0] - ax)) / length
    projection = ((point[0] - ax) * dx + (point[1] - ay) * dy) / length_sq
    return signed, projection


def _parse_point(value: Iterable[float] | str, name: str) -> tuple[float, float]:
    if isinstance(value, str):
        parts = value.replace(",", " ").split()
    else:
        parts = list(value)
    if len(parts) != 2:
        raise MOTCandidateError(f"{name} requires two normalized coordinates")
    try:
        point = (float(parts[0]), float(parts[1]))
    except (TypeError, ValueError) as exc:
        raise MOTCandidateError(f"{name} coordinates must be numeric") from exc
    if not all(math.isfinite(item) and 0 <= item <= 1 for item in point):
        raise MOTCandidateError(f"{name} coordinates must be finite and normalized to 0..1")
    return point


def find_crossing_candidates(records: list[MOTRecord], seqinfo: dict[str, str | int | float],
                             line_start: Iterable[float] | str, line_end: Iterable[float] | str,
                             *, min_visibility: float = 0.5) -> list[dict]:
    """Find adjacent-frame finite-segment side changes for eligible tracks."""
    if not math.isfinite(min_visibility) or not 0 <= min_visibility <= 1:
        raise MOTCandidateError("min_visibility must be between 0 and 1")
    start = _parse_point(line_start, "line start")
    end = _parse_point(line_end, "line end")
    _signed_side(start, end, start)  # validate non-degenerate line
    width, height = int(seqinfo["width"]), int(seqinfo["height"])
    frame_rate = float(seqinfo["frame_rate"])
    eligible: dict[int, list[tuple[MOTRecord, tuple[float, float]]]] = defaultdict(list)
    seen: set[tuple[int, int]] = set()
    for record in records:
        key = (record.frame, record.track_id)
        if key in seen:
            raise MOTCandidateError(f"duplicate frame/track {record.frame}/{record.track_id}")
        seen.add(key)
        if record.frame > int(seqinfo["seq_length"]):
            raise MOTCandidateError(f"frame {record.frame} exceeds seqLength {seqinfo['seq_length']}")
        if record.class_id == 1 and record.mark == 1 and record.visibility >= min_visibility:
            eligible[record.track_id].append((record, _footpoint(record, width, height)))
    candidates: list[dict] = []
    for track_id, points in eligible.items():
        points.sort(key=lambda item: item[0].frame)
        for (before, point_before), (after, point_after) in zip(points, points[1:]):
            if after.frame != before.frame + 1:
                continue
            signed_before, projection_before = _signed_side(start, end, point_before)
            signed_after, projection_after = _signed_side(start, end, point_after)
            # A point exactly on the line is ambiguous; never invent a side.
            if signed_before == 0 or signed_after == 0 or signed_before * signed_after >= 0:
                continue
            fraction = signed_before / (signed_before - signed_after)
            intersection = (point_before[0] + fraction * (point_after[0] - point_before[0]),
                            point_before[1] + fraction * (point_after[1] - point_before[1]))
            _, projection = _signed_side(start, end, intersection)
            if not 0 <= projection <= 1:
                continue
            direction = "a_to_b" if signed_before < signed_after else "b_to_a"
            candidates.append({
                "id": f"mot-crossing-{seqinfo['name']}-track{track_id}-f{before.frame:06d}-{after.frame:06d}",
                "status": "pending_visual_audit",
                "publisher_track_id": track_id,
                "direction": direction,
                "line_start": list(start),
                "line_end": list(end),
                "line_intersection": list(intersection),
                "before": {
                    "frame": before.frame, "pts_s": (before.frame - 1) / frame_rate,
                    "visibility": before.visibility, "footpoint": list(point_before),
                    "signed_side": signed_before, "segment_projection": projection_before,
                },
                "after": {
                    "frame": after.frame, "pts_s": (after.frame - 1) / frame_rate,
                    "visibility": after.visibility, "footpoint": list(point_after),
                    "signed_side": signed_after, "segment_projection": projection_after,
                },
                "uncertainty": "Publisher track side change is a review candidate only; inspect source frames and timing before labeling.",
            })
    return sorted(candidates, key=lambda row: (row["before"]["frame"], row["publisher_track_id"]))


def build_output(gt_path: Path, seqinfo_path: Path, candidates: list[dict],
                 seqinfo: dict[str, str | int | float], *, min_visibility: float,
                 line_start: Iterable[float] | str, line_end: Iterable[float] | str) -> dict:
    """Build an explicitly pending, publisher-track candidate document."""
    return {
        "schema_version": 1,
        "status": "pending_visual_audit",
        "purpose": "MOT17 publisher-track crossing candidates for independent source review; no detector output or reviewed labels.",
        "source": {
            "gt_path": str(gt_path), "gt_sha256": _sha256(gt_path),
            "seqinfo_path": str(seqinfo_path), "seqinfo_sha256": _sha256(seqinfo_path),
            "sequence": seqinfo["name"], "frame_origin": "MOT frame 1 maps to PTS 0; MOT box coordinates are one-indexed, image origin is top-left, x right and y down; normalized footpoints subtract one pixel and are not clipped.",
        },
        "filters": {"class_id": 1, "mark": 1, "min_visibility": min_visibility,
                    "contiguous_frames_only": True, "zero_on_line": "rejected"},
        "line": {"start": list(_parse_point(line_start, "line start")),
                 "end": list(_parse_point(line_end, "line end"))},
            "sequence": seqinfo,
        "candidates": candidates,
        "ordinary_intervals": [],
        "notes": [
            "Missing frames are never interpolated; discontinuities cannot create candidates.",
            "A footpoint exactly on the line is rejected because its side is ambiguous.",
            "Finite-segment intersection is required; infinite-line crossings are ignored.",
            "Every candidate remains pending_visual_audit until source frames are reviewed.",
        ],
    }


def _coordinate(value: str) -> tuple[float, float]:
    try:
        return _parse_point(value, "coordinate")
    except MOTCandidateError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gt", type=Path, required=True, help="MOT17 gt.txt")
    parser.add_argument("--seqinfo", type=Path, required=True, help="MOT17 seqinfo.ini")
    parser.add_argument("--line-start", type=_coordinate, required=True, metavar="X,Y")
    parser.add_argument("--line-end", type=_coordinate, required=True, metavar="X,Y")
    parser.add_argument("--min-visibility", type=float, default=0.5)
    parser.add_argument("--runtime", type=Path, default=Path("runtime"))
    parser.add_argument("--output", type=Path, default=Path("mot-crossing-candidates.json"))
    args = parser.parse_args(argv)
    try:
        seqinfo = parse_seqinfo(args.seqinfo)
        records = parse_gt(args.gt)
        candidates = find_crossing_candidates(records, seqinfo, args.line_start, args.line_end,
                                              min_visibility=args.min_visibility)
        output = build_output(args.gt, args.seqinfo, candidates, seqinfo,
                              min_visibility=args.min_visibility,
                              line_start=args.line_start, line_end=args.line_end)
        runtime = args.runtime.resolve()
        destination = args.output if args.output.is_absolute() else runtime / args.output
        destination = destination.resolve()
        destination.relative_to(runtime)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(output, indent=2) + "\n")
    except (MOTCandidateError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
