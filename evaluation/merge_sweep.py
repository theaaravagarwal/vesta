"""Re-score recorded predictions under different event-merge gaps, offline.

One continuous action is reported once per overlapping analysis window, so a
single action can leave several near-adjacent candidates. This sweep re-merges
the events a run already produced and re-scores them, which isolates the
post-processing choice from model sampling: no inference runs and the comparison
is deterministic. It cannot show what a different gap would have made the model
say, only how the recorded output would have been grouped.

  python evaluation/merge_sweep.py datasets/uca-development-v3.json \\
      runs/focus-off-2-predictions.json --gaps 0 0.5 1 2 4

Pre-gate candidates from scripts/sim.sh (--gate off shows what the keyword gate drops):

  python evaluation/merge_sweep.py MANIFEST --from-candidates OUT/candidates --gate off
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from behavior import _merge
from behavior.worker import is_stair_climb

try:  # invoked as a script from the repository root, or imported as a module
    from metrics import score
except ImportError:  # pragma: no cover - import style only
    from evaluation.metrics import score


def _mergeable(event: dict) -> dict:
    """Merging needs the full event shape; older artifacts may omit list fields."""
    return {
        **event,
        "evidence": list(event.get("evidence") or []),
        "track_ids": list(event.get("track_ids") or []),
    }


def sweep(manifest: dict, predictions: dict, gaps, threshold: float = 0.3) -> list[dict]:
    rows = []
    for gap in gaps:
        merged = {
            cid: (
                value
                if cid == "run"
                else {
                    **value,
                    "events": _merge(
                        [_mergeable(e) for e in value["events"]], gap=gap
                    ),
                }
            )
            for cid, value in predictions.items()
        }
        exact = score(manifest, merged, threshold)
        agnostic = score(manifest, merged, threshold, ignore_action=True)
        rows.append(
            {
                "gap_s": gap,
                "candidates": sum(
                    len(v["events"]) for c, v in merged.items() if c != "run"
                ),
                "action_aware_true_positive": exact["true_positive"],
                "action_aware_false_positive": exact["false_positive"],
                "action_aware_false_negative": exact["false_negative"],
                "action_agnostic_true_positive": agnostic["true_positive"],
                "action_agnostic_false_positive": agnostic["false_positive"],
                "action_agnostic_precision": agnostic["precision"],
                "action_agnostic_recall": agnostic["recall"],
                "evaluated_clips": agnostic["evaluated_clips"],
                "failed_predictions": agnostic["failed_predictions"],
            }
        )
    return rows


def predictions_from_candidates(manifest: dict, directory: Path, gate: str = "as-run") -> dict:
    """Build predictions from export_candidates files, matched by video name.

    ``as-run`` keeps what the keyword gate accepted; ``off`` keeps every
    candidate the model produced. Clips without a file are left out.
    """
    by_name = {Path(c["path"]).name: c["id"] for c in manifest["clips"]}
    predictions = {}
    for f in sorted(Path(directory).glob("*.json")):
        data = json.loads(f.read_text())
        cid = by_name.get(data.get("video", {}).get("name"))
        if cid is None:
            continue
        events = [
            c
            for c in data.get("candidates", [])
            if gate == "off" or c.get("decision") == "accepted"
        ]
        predictions[cid] = {"status": "done", "events": events}
    return predictions


def _print(rows):
    header = f"{'gap_s':>6} {'cands':>6} {'exactTP':>8} {'exFP':>5} {'exFN':>5} {'agnTP':>6} {'agnFP':>6} {'agnPrec':>8} {'agnRec':>7}"
    print(header)
    for r in rows:
        precision = r["action_agnostic_precision"]
        recall = r["action_agnostic_recall"]
        print(
            f"{r['gap_s']:>6g} {r['candidates']:>6} {r['action_aware_true_positive']:>8} "
            f"{r['action_aware_false_positive']:>5} {r['action_aware_false_negative']:>5} "
            f"{r['action_agnostic_true_positive']:>6} {r['action_agnostic_false_positive']:>6} "
            f"{'n/a' if precision is None else format(precision, '.3f'):>8} "
            f"{'n/a' if recall is None else format(recall, '.3f'):>7}"
        )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("manifest", type=Path)
    p.add_argument("predictions", type=Path, nargs="?")
    p.add_argument("--from-candidates", type=Path, metavar="DIR")
    p.add_argument("--gate", choices=["as-run", "off"], default="as-run")
    p.add_argument("--gaps", type=float, nargs="+", default=[0, 0.5, 1, 2, 4])
    p.add_argument("--demote-stairs", action="store_true", help="also score notify level: climbing events that is_stair_climb flags are kept as candidates but send no alert")
    p.add_argument("--iou", type=float, default=0.3)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    manifest = json.loads(a.manifest.read_text())
    if a.from_candidates:
        predictions = predictions_from_candidates(manifest, a.from_candidates, a.gate)
        kept = sum(len(v["events"]) for v in predictions.values())
        print(f"gate={a.gate}: kept {kept} candidates from {len(predictions)} clips")
    elif a.predictions:
        predictions = json.loads(a.predictions.read_text())
    else:
        p.error("give predictions or --from-candidates DIR")
    rows = sweep(manifest, predictions, a.gaps, a.iou)
    views = [("candidates (timeline)", rows)]
    if a.demote_stairs:
        notify = {
            c: v if c == "run" else {**v, "events": [e for e in v["events"] if not (e["action"] == "climbing" and is_stair_climb(_mergeable(e)))]}
            for c, v in predictions.items()
        }
        views.append(("notify (stair-demoted events send no alert)", sweep(manifest, notify, a.gaps, a.iou)))
    for title, vrows in views:
        print(title)
        _print(vrows)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(
            json.dumps(
                {
                    "manifest": str(a.manifest),
                    "predictions": str(a.predictions or a.from_candidates),
                    "gate": a.gate if a.from_candidates else None,
                    "temporal_iou_threshold": a.iou,
                    "note": "Offline re-merge of recorded events; no inference was run.",
                    "rows": rows,
                    **({"notify_rows": views[1][1]} if len(views) > 1 else {}),
                },
                indent=1,
            )
            + "\n"
        )
        print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
