"""Create auditable contact sheets for a staged crossing-corpus clip.

The output is a visual-review aid only. It does not infer people, crossings,
scene type, or labels. Use the same source file and explicit host ffmpeg path
when a reviewer needs to inspect the exact acquired asset.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path


def audit_commands(source: Path, output_dir: Path, *, ffmpeg: str = "ffmpeg",
                   overview_period_s: int = 10,
                   scene_threshold: float = 0.025) -> dict[str, list[str]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = source.stem
    return {
        "overview": [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
            "-vf", f"fps=1/{overview_period_s},scale=480:-1,tile=6x5",
            "-frames:v", "1", str(output_dir / f"{stem}-overview.jpg"),
        ],
        "motion": [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
            "-vf", f"select='gt(scene,{scene_threshold})',scale=640:-1,tile=4x5",
            "-q:v", "3", str(output_dir / f"{stem}-motion-%02d.jpg"),
        ],
        "motion_pts": [
            ffmpeg, "-hide_banner", "-loglevel", "info", "-i", str(source),
            "-vf", f"select='gt(scene,{scene_threshold})',showinfo",
            "-an", "-f", "null", "-",
        ],
    }


def _parse_pts(stderr: str) -> list[float]:
    return [float(value) for value in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", stderr)]


def audit_clip(source: Path, output_dir: Path, *, ffmpeg: str = "ffmpeg",
               overview_period_s: int = 10,
               scene_threshold: float = 0.025) -> dict:
    commands = audit_commands(source, output_dir, ffmpeg=ffmpeg,
                              overview_period_s=overview_period_s,
                              scene_threshold=scene_threshold)
    if not source.is_file():
        raise FileNotFoundError(source)
    pts_result = subprocess.run(commands["motion_pts"], check=True,
                                capture_output=True, text=True)
    motion_pts_s = _parse_pts(pts_result.stderr)
    for key in ("overview", "motion"):
        subprocess.run(commands[key], check=True)
    outputs = sorted(str(path) for path in output_dir.glob(f"{source.stem}-*.jpg"))
    return {
        "source": str(source),
        "output_dir": str(output_dir),
        "ffmpeg": ffmpeg,
        "overview_period_s": overview_period_s,
        "scene_threshold": scene_threshold,
        "motion_frame_pts_s": motion_pts_s,
        "motion_sheet_cell_order": "motion sheets contain 20 selected frames per sheet, row-major; map frame index to motion_frame_pts_s",
        "outputs": outputs,
        "label_status": "pending_visual_audit",
        "notes": "Images support independent review; no labels or event times are inferred.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--overview-period-s", type=int, default=10)
    parser.add_argument("--scene-threshold", type=float, default=0.025)
    args = parser.parse_args(argv)
    if args.overview_period_s <= 0:
        parser.error("--overview-period-s must be positive")
    if not 0 < args.scene_threshold <= 1:
        parser.error("--scene-threshold must be between 0 and 1")
    records = [audit_clip(source, args.output_dir, ffmpeg=args.ffmpeg,
                          overview_period_s=args.overview_period_s,
                          scene_threshold=args.scene_threshold)
               for source in args.sources]
    manifest = args.output_dir / "audit-manifest.json"
    manifest.write_text(json.dumps({"schema_version": 1, "records": records}, indent=2) + "\n")
    print(manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
