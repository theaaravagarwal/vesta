"""Replay a saved collector trace through CrossingEngine, e.g. to try ID stitching offline.

    python -m evaluation.trace_replay MANIFEST TRACE.jsonl [--stitch-s S --stitch-dist D]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from behavior.boundary import CrossingEngine
from evaluation.replay_benchmark import clip_line


def replay(manifest: dict, trace: Path, stitch_s: float = 0.0, stitch_dist: float = 0.1) -> list[dict]:
    clip = manifest["clips"][0]
    engine = CrossingEngine([clip_line(clip)], stitch_s=stitch_s, stitch_dist=stitch_dist)
    truth = [e for e in clip.get("events", []) if e.get("line_id") == clip["line_id"]]
    first, out = None, []
    for text in trace.read_text().splitlines():
        record = json.loads(text)
        at = record.get("source_observed_at_s")
        if at is None:
            continue
        first = at if first is None else first
        for c in engine.update(record.get("observations", []), at):
            t = c.crossed_at - first
            out.append({"track_id": c.track_id, "direction": c.direction, "clip_s": round(t, 3),
                        "in_truth": any(e["direction"] == c.direction and e["start_s"] <= t <= e["end_s"] for e in truth)})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--stitch-s", type=float, default=0.0)
    parser.add_argument("--stitch-dist", type=float, default=0.1)
    args = parser.parse_args(argv)
    crossings = replay(json.loads(args.manifest.read_text()), args.trace, args.stitch_s, args.stitch_dist)
    for row in crossings:
        print(json.dumps(row))
    print(json.dumps({"summary": {"crossings": len(crossings), "in_truth": sum(r["in_truth"] for r in crossings)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
