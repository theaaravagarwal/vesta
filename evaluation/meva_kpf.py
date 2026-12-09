"""Cut labeled review segments from MEVA clips using the official KPF activities.

MEVA's human activity annotations (``<basename>.activities.yml``) say when a
person opens a door, enters through a structure or carries an object. None of
those is a Vesta alert on its own, so the segments built here are hard-negative
candidates: a reviewer confirms from the contact sheet that nothing qualifying
(climbing, forced access, tampering, unusual barrier entry) happens before the
segment is scored with ``events: []``.

  python -m evaluation.meva_kpf <annotation-root> <basename> --out datasets/meva-labels

Writes ``<out>/<basename>/segments.json`` plus one mp4 and one contact sheet per
segment. Media stays in ignored ``datasets/``.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
from pathlib import Path
from urllib.request import urlretrieve

from behavior.replay_source import ffprobe_json, sha256_file

SOURCE = "https://mevadata-public-01.s3.amazonaws.com/drops-123-r13/{date}/{hour}/{basename}.r13.avi"
# Activities worth a hard-negative look: routine door/structure use and object handling.
FOCUS = {
    "person_enters_scene_through_structure", "person_exits_scene_through_structure",
    "person_opens_facility_door", "person_closes_facility_door", "person_carries_heavy_object",
    "person_picks_up_object", "person_puts_down_object", "person_opens_trunk", "person_closes_trunk",
    "person_loads_vehicle", "person_unloads_vehicle",
}


def activities(path: Path) -> list[tuple[str, int, int]]:
    """(name, first_frame, last_frame) for every KPF act record."""
    out = []
    for line in path.read_text().splitlines():
        if "'act'" not in line:
            continue
        act = ast.literal_eval(line.lstrip("- ").strip())["act"]
        start, end = act["timespan"][0]["tsr0"]
        out.extend((name, int(start), int(end)) for name in act["act2"])
    return out


def windows(acts: list[tuple[str, float, float]], length: float, duration: float) -> list[dict]:
    """Merge focus activities into fixed-length windows centred on each cluster."""
    spans = sorted((s, e, n) for n, s, e in acts if n in FOCUS)
    out: list[dict] = []
    for s, e, n in spans:
        if out and s < out[-1]["end_s"]:
            out[-1]["activities"].append(n)
            continue
        mid = (s + min(e, s + length)) / 2
        start = max(0.0, min(mid - length / 2, duration - length))
        out.append({"start_s": round(start, 2), "end_s": round(start + length, 2), "activities": [n]})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("annotation_root", type=Path)
    parser.add_argument("basename")
    parser.add_argument("--out", type=Path, default=Path("datasets/meva-labels"))
    parser.add_argument("--length-s", type=float, default=30.0)
    parser.add_argument("--max-segments", type=int, default=4)
    args = parser.parse_args(argv)

    date, times = args.basename.split(".")[:2]
    found = list(args.annotation_root.rglob(f"{args.basename}.activities.yml"))
    if not found:
        raise SystemExit(f"no activities.yml for {args.basename}")
    out = args.out / args.basename
    out.mkdir(parents=True, exist_ok=True)
    source = out / "source.avi"
    url = SOURCE.format(date=date, hour=times[:2], basename=args.basename)
    if not source.exists():
        urlretrieve(url, source)
    stream = ffprobe_json(source, "stream=avg_frame_rate:format=duration")
    num, den = (stream["streams"][0]["avg_frame_rate"].split("/") + ["1"])[:2]
    fps = float(num) / float(den or 1)
    duration = float(stream.get("format", {}).get("duration") or 300.0)
    acts = [(n, s / fps, e / fps) for n, s, e in activities(found[0])]
    segments = windows(acts, args.length_s, duration)[: args.max_segments]
    for i, seg in enumerate(segments):
        stem = out / f"seg{i:02d}"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(seg["start_s"]), "-i", str(source),
                        "-t", str(args.length_s), "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                        f"{stem}.mp4"], check=True)
        # 15 frames (one per 2 s) tiled 5x3 at 384 px each: one image a reviewer can read.
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", f"{stem}.mp4", "-vf",
                        "fps=0.5,scale=384:-2,tile=5x3", "-frames:v", "1", f"{stem}-sheet.jpg"], check=True)
        seg.update(id=f"meva-{args.basename.split('.')[-1].lower()}-{date}-{times}-s{i:02d}",
                   path=str(Path(f"{stem}.mp4")), sheet=str(Path(f"{stem}-sheet.jpg")),
                   sha256=sha256_file(Path(f"{stem}.mp4")), duration_s=args.length_s,
                   activities_in_window=sorted({n for n, s, e in acts if s < seg["end_s"] and e > seg["start_s"]}))
    (out / "segments.json").write_text(json.dumps({
        "source_id": args.basename, "source_url": url, "fps": fps, "segments": segments}, indent=1))
    print(out / "segments.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
