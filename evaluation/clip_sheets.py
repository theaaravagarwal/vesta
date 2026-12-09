"""Turn public clips or frame sequences into review clips plus contact sheets.

Each input becomes an H.264 mp4 and a 5x3 contact sheet sampled evenly across
the clip, so a labeler can mark event intervals by the labeling guide.

  python -m evaluation.clip_sheets --out datasets/positives/fence --frames "<dir>/Fence Climbing 1_frame_*.jpg" ...
  python -m evaluation.clip_sheets --out datasets/positives/dcsass --videos a.mp4 b.mp4 --hint "UCF-Crime Burglary"

Writes ``<out>/batch.json`` ({segments: [{id, path, sheet, duration_s, step_s, hint}]}).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

from behavior.replay_source import ffprobe_json, sha256_file

TILES = 15


def _run(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True)


def prepare(source: list[str], clip_id: str, out: Path, frames_fps: float) -> dict:
    mp4 = out / f"{clip_id}.mp4"
    if source[0] == "frames":
        _run(["-framerate", str(frames_fps), "-pattern_type", "glob", "-i", source[1],
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", str(mp4)])
    else:
        _run(["-i", source[1], "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", str(mp4)])
    duration = float(ffprobe_json(mp4, "format=duration")["format"]["duration"])
    step = duration / TILES
    sheet = out / f"{clip_id}-sheet.jpg"
    _run(["-i", str(mp4), "-vf", f"fps=1/{step:.4f},scale=384:-2,tile=5x3", "-frames:v", "1", str(sheet)])
    return {"id": clip_id, "path": str(mp4), "sheet": str(sheet), "sha256": sha256_file(mp4),
            "duration_s": round(duration, 2), "step_s": round(step, 3), "frames": TILES}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--frames", nargs="*", default=[], help="glob patterns, one per frame sequence")
    parser.add_argument("--videos", nargs="*", default=[])
    parser.add_argument("--frames-fps", type=float, default=30.0, help="assumed rate of frame sequences")
    parser.add_argument("--prefix", default="clip")
    parser.add_argument("--hint", default="")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    sources = [("frames", g) for g in args.frames] + [("video", v) for v in args.videos]
    segments = []
    for source in sources:
        name = Path(source[1]).name
        if "*" in name:  # a frame glob is named by its directory
            name = Path(source[1]).parent.name
        stem = re.sub(r"[^a-z0-9]+", "-", name.split("_frame")[0].split(".")[0].lower()).strip("-")
        try:
            seg = prepare(list(source), f"{args.prefix}-{stem}", args.out, args.frames_fps)
        except (subprocess.CalledProcessError, KeyError, ValueError) as exc:
            print(f"skip {source[1]}: {exc}")
            continue
        seg["hint"] = args.hint
        segments.append(seg)
    (args.out / "batch.json").write_text(json.dumps({"segments": segments}, indent=1))
    print(args.out / "batch.json", len(segments))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
