"""Automatic cross-camera track links with reviewer corrections.

A link means "possibly the same person (automatic, unreviewed)". It never names
anyone. Corrections (split / merge) are stored per slot and always win.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

import numpy as np

SLOT_RE = re.compile(r"^\d{4}-\d\d-\d\d\.\d\d-\d\d-\d\d$")
POSITION_SLACK_M = 3.0  # allowance for position error on handoffs


def link_id(a: str, b: str) -> str:
    return "~".join(sorted((a, b)))


def _prep(tracks):
    out = {}
    for t in tracks:
        pts = np.asarray(sorted(t["points"]), dtype=float)
        if len(pts) >= 1:
            out[t["id"]] = (t["camera"], pts)
    return out


def _at(pts, ts):
    return np.stack([np.interp(ts, pts[:, 0], pts[:, k]) for k in (1, 2, 3)], axis=1)


def _cosine(appearance, a, b):
    va, vb = appearance.get(a), appearance.get(b)
    if va is None or vb is None:
        return None
    va, vb = np.asarray(va, float), np.asarray(vb, float)
    return float(va @ vb / ((np.linalg.norm(va) * np.linalg.norm(vb)) or 1.0))


def auto_links(tracks, *, max_speed=None, max_gap_s=60, overlap_dist=None, appearance=None, min_similarity=0.6):
    max_speed = float(os.getenv("BEHAVIOR_LINK_MAX_SPEED", 2.0)) if max_speed is None else max_speed
    overlap_dist = float(os.getenv("BEHAVIOR_LINK_OVERLAP_M", 2.0)) if overlap_dist is None else overlap_dist
    data = _prep(tracks)
    ids = sorted(data, key=lambda i: (data[i][1][0, 0], i))  # by start time
    cands = []
    for i, a in enumerate(ids):
        cam_a, pa = data[a]
        for b in ids[i + 1:]:  # b starts no earlier than a
            cam_b, pb = data[b]
            if cam_a == cam_b:
                continue
            sim = _cosine(appearance, a, b) if appearance else None
            if sim is not None and sim < min_similarity:
                continue
            gap = float(pb[0, 0] - pa[-1, 0])
            if gap >= 0:  # handoff
                if gap > max_gap_s:
                    continue
                dist = float(np.linalg.norm(pb[0, 1:] - pa[-1, 1:]))
                if dist > max_speed * gap + POSITION_SLACK_M:
                    continue
                kind = "handoff"
            else:  # overlap in time
                ts = np.union1d(pa[:, 0], pb[:, 0])
                ts = ts[(ts >= pb[0, 0]) & (ts <= min(pa[-1, 0], pb[-1, 0]))]
                if not len(ts):
                    continue
                dist = float(np.median(np.linalg.norm(_at(pa, ts) - _at(pb, ts), axis=1)))
                if dist > overlap_dist:
                    continue
                kind, gap = "overlap", 0.0
            cands.append((dist, -(sim or 0.0), a, b, kind, gap, dist, sim))
    cands.sort(key=lambda c: c[:4])
    has_succ, has_pred, links = set(), set(), []
    for _, _, a, b, kind, gap, dist, sim in cands:
        if a in has_succ or b in has_pred:
            continue
        has_succ.add(a)
        has_pred.add(b)
        links.append({"id": link_id(a, b), "a": a, "b": b, "kind": kind, "gap_s": round(gap, 2),
                      "distance_m": round(dist, 2), "similarity": None if sim is None else round(sim, 3),
                      "auto_linked": True, "reviewed": False})
    return links


def apply_corrections(links, corrections):
    out = {l["id"]: l for l in links}
    for c in corrections:  # chronological: the latest action on a pair wins
        if c["action"] == "split":
            out.pop(c["link_id"], None)
        elif c["action"] == "merge":
            lid = link_id(c["a"], c["b"])
            a, b = sorted((c["a"], c["b"]))
            out[lid] = {"id": lid, "a": a, "b": b, "kind": "manual", "gap_s": None, "distance_m": None,
                        "similarity": None, "auto_linked": False, "reviewed": True}
    return list(out.values())


def paths(tracks, links):
    start = {t["id"]: min((p[0] for p in t["points"]), default=0) for t in tracks}
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for l in links:
        parent[find(l["a"])] = find(l["b"])
    groups = {}
    for x in list(parent):
        groups.setdefault(find(x), []).append(x)
    return sorted((sorted(g, key=lambda i: (start.get(i, 0), i)) for g in groups.values()),
                  key=lambda g: (start.get(g[0], 0), g[0]))


def appearance_vectors(requests, bins=(8, 4, 4)):
    """requests: {track_id: [(clip_path, t_s, (x0, y0, x1, y1) normalized), ...]} -> {track_id: unit vector}.

    # ponytail: HSV colour histogram of the person crop. Ceiling: clothing colour only, fooled by
    # lighting changes and similar clothes. Upgrade: Ultralytics model.embed() on crops (pooled
    # detector features, 1D vector from the second-to-last layer; not trained for re-ID) or a
    # real re-ID model.
    """
    import cv2

    out = {}
    for tid, crops in requests.items():
        hist = np.zeros(int(np.prod(bins)))
        for path, t, (x0, y0, x1, y1) in crops:
            cap = cv2.VideoCapture(str(path))
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, frame = cap.read()
            cap.release()
            if not ok:
                continue
            h, w = frame.shape[:2]
            crop = frame[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]
            if crop.size:
                hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
                hist += cv2.calcHist([hsv], [0, 1, 2], None, list(bins), [0, 180, 0, 256, 0, 256]).ravel()
        norm = np.linalg.norm(hist)
        if norm:
            out[tid] = hist / norm
    return out


def load_corrections(root, slot):
    try:
        return json.loads((Path(root) / "slots" / slot / "link_corrections.json").read_text())
    except (FileNotFoundError, ValueError):
        return []


def save_corrections(root, slot, corrections):
    d = Path(root) / "slots" / slot
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".links-", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(corrections, f, indent=1)
    os.replace(tmp, d / "link_corrections.json")


def register_site_links(app, root):
    from flask import Blueprint, abort, jsonify, request

    root = Path(root)
    bp = Blueprint("site_links", __name__)

    def tracks_for(slot):
        if not SLOT_RE.match(slot):
            abort(404)
        try:
            return json.loads((root / "slots" / slot / "tracks.json").read_text())["tracks"]
        except (FileNotFoundError, ValueError, KeyError):
            abort(404)

    def result(slot, tracks, corrections):
        links = apply_corrections(auto_links(tracks), corrections)
        return {"links": links, "paths": paths(tracks, links), "corrections": corrections}

    def record(slot, tracks, entry, drop=None):
        corrections = [c for c in load_corrections(root, slot) if c.get("link_id") != drop and c != entry]
        if entry:
            corrections.append(dict(entry, at=time.strftime("%Y-%m-%dT%H:%M:%S%z")))
        save_corrections(root, slot, corrections)
        return jsonify(result(slot, tracks, corrections))

    @bp.get("/api/site-map/<slot>/links")
    def site_links(slot):
        tracks = tracks_for(slot)
        return jsonify(result(slot, tracks, load_corrections(root, slot)))

    @bp.post("/api/site-map/<slot>/links/<lid>/split")
    def site_link_split(slot, lid):
        tracks = tracks_for(slot)
        current = apply_corrections(auto_links(tracks), load_corrections(root, slot))
        if lid not in {l["id"] for l in current}:
            abort(404)
        return record(slot, tracks, {"action": "split", "link_id": lid})

    @bp.post("/api/site-map/<slot>/links/merge")
    def site_link_merge(slot):
        tracks = tracks_for(slot)
        body = request.get_json(silent=True) or {}
        a, b = body.get("a"), body.get("b")
        known = {t["id"] for t in tracks}
        if a not in known or b not in known or a == b:
            return jsonify({"error": "a and b must be two different known track ids"}), 400
        return record(slot, tracks, {"action": "merge", "a": a, "b": b, "link_id": link_id(a, b)})

    @bp.post("/api/site-map/<slot>/links/<lid>/undo")
    def site_link_undo(slot, lid):
        tracks = tracks_for(slot)
        if not any(c.get("link_id") == lid for c in load_corrections(root, slot)):
            abort(404)
        return record(slot, tracks, None, drop=lid)

    app.register_blueprint(bp)
