"""Measure cross-camera track links against the MEVA GPS loggers.

Each logger is one person (one fix / 10 s, UTC). A track is assigned to a logger only when it stays close to
it (gates below); a link is then supported (same logger), contradicted (different loggers) or unknown.
Recall: for each logger, consecutive assigned tracks on different cameras that the link rules would allow
vs. those actually linked.

  uv run python -m evaluation.site_links_eval --slot 2018-03-11.16-20-00 [--appearance]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from behavior.site_links import _prep, auto_links, link_id, link_params, pair_link
from .site_tracks import interp_xy, parse_gpx


def assign_tracks(tracks, loggers, *, max_median_m=5.0, near_m=8.0, min_frac=0.7, min_common=3, ambiguity_m=1.0):
    """{track_id: logger or None}. Needs the median distance <= max_median_m over the logger's covered samples
    and the logger within near_m for >= min_frac of ALL the track's samples. Unassigned when a second logger
    passes the gates with a median within ambiguity_m of the best (two people walking together)."""
    out = {}
    for t in tracks:
        a = np.asarray(sorted(t["points"]), float)
        passing = []
        for name, g in loggers.items():
            d = np.linalg.norm(interp_xy(a[:, 0], g) - a[:, 1:3], axis=1)
            ok = d[~np.isnan(d)]
            if len(ok) >= min_common and np.median(ok) <= max_median_m and np.mean(ok <= near_m) * len(ok) / len(d) >= min_frac:
                passing.append((float(np.median(ok)), name))
        passing.sort()
        out[t["id"]] = passing[0][1] if passing and not (len(passing) > 1 and passing[1][0] - passing[0][0] < ambiguity_m) else None
    return out


def evaluate_links(tracks, links, assign, **params):
    cam = {t["id"]: t["camera"] for t in tracks}
    verdicts = {"supported": 0, "contradicted": 0, "unknown": 0}
    for l in links:
        la, lb = assign.get(l["a"]), assign.get(l["b"])
        verdicts["unknown" if la is None or lb is None else "supported" if la == lb else "contradicted"] += 1
    decided = verdicts["supported"] + verdicts["contradicted"]
    data = _prep(tracks)
    pr = link_params(**params)
    linked = {l["id"] for l in links}
    by_logger, expected, hit, per_logger = {}, 0, 0, {}
    for tid, lg in assign.items():
        if lg and tid in data:
            by_logger.setdefault(lg, []).append(tid)
    for lg, ids in sorted(by_logger.items()):
        ids.sort(key=lambda i: (data[i][1][0, 0], i))
        exp = got = 0
        for a, b in zip(ids, ids[1:]):
            if cam[a] != cam[b] and pair_link(data[a][1], data[b][1], *pr):
                exp += 1
                got += link_id(a, b) in linked
        if exp:
            per_logger[lg] = {"expected": exp, "linked": got}
        expected, hit = expected + exp, hit + got
    return {"links": len(links), **verdicts, "precision": round(verdicts["supported"] / decided, 3) if decided else None,
            "tracks_assigned": sum(v is not None for v in assign.values()), "tracks_total": len(assign),
            "recall_pairs_expected": expected, "recall_pairs_linked": hit,
            "recall": round(hit / expected, 3) if expected else None, "per_logger": per_logger}


def logger_paths(tracks, assign):
    """Per logger: its assigned tracks in time order with camera and span (demo-path candidates)."""
    out = {}
    for t in sorted(tracks, key=lambda t: min(p[0] for p in t["points"])):
        if assign.get(t["id"]):
            ts = [p[0] for p in t["points"]]
            out.setdefault(assign[t["id"]], []).append({"track": t["id"], "camera": t["camera"], "t0": min(ts), "t1": max(ts)})
    return {k: {"cameras": len({s["camera"] for s in v}), "segments": v} for k, v in
            sorted(out.items(), key=lambda kv: -len({s["camera"] for s in kv[1]}))}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--slot", required=True)
    ap.add_argument("--root", default="runtime/meva")
    ap.add_argument("--appearance", action="store_true", help="also evaluate links gated by appearance.json")
    ap.add_argument("--min-similarity", type=float, default=0.6)
    a = ap.parse_args(argv)
    sdir = Path(a.root) / "slots" / a.slot
    tracks = json.loads((sdir / "tracks.json").read_text())["tracks"]
    loggers = parse_gpx(Path(a.root) / "gps" / f"{a.slot}.gpx", a.slot)
    assign = assign_tracks(tracks, loggers)
    out = {"slot": a.slot, "gates": {"max_median_m": 5.0, "near_m": 8.0, "min_frac": 0.7, "ambiguity_m": 1.0},
           "default_links": evaluate_links(tracks, auto_links(tracks), assign)}
    app_file = sdir / "appearance.json"
    if a.appearance and app_file.is_file():
        app = json.loads(app_file.read_text())
        for s in (0.5, 0.6, 0.7, 0.8):
            out[f"appearance_{s}"] = evaluate_links(tracks, auto_links(tracks, appearance=app, min_similarity=s), assign)
    out["logger_paths"] = dict(list(logger_paths(tracks, assign).items())[:8])
    out["assignment"] = assign
    (sdir / "link_eval.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k not in ("assignment",)}, indent=1))


if __name__ == "__main__":
    main()
