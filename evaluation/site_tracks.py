"""Ground-plane tracks for one MEVA slot, plus ground-position error estimates.

Slot clock: seconds since slot start, local time (UTC-4). Clip start times come
from the clip file names; the slot table's frame_offset is only a cross-check
(self_frame = reference_frame + frame_offset, so a clip starting 7 s after the
reference has frame_offset = -7 * fps).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

ORIGIN = (39.04977294, -85.52924953)  # lat, lon of the ENU origin (WGS84)
LOCAL_UTC_OFFSET_H = -4
CLIP_RE = re.compile(r"^(\d{4}-\d\d-\d\d)\.(\d\d)-(\d\d)-(\d\d)\.")
SLOT_FMT = "%Y-%m-%d.%H-%M-%S"
SIZE = (1920, 1080)


def clip_start_s(clip: str, slot: str) -> float:
    """Seconds from slot start to the clip's first frame, from the clip name."""
    m = CLIP_RE.match(clip)
    t = datetime.strptime(f"{m[1]}.{m[2]}-{m[3]}-{m[4]}", SLOT_FMT)
    return (t - datetime.strptime(slot, SLOT_FMT)).total_seconds()


def table_start_s(cam: dict, cams: list[dict], slot: str, fps: float) -> float | None:
    """Start implied by frame_offset relative to the reference clip."""
    ref = next((c for c in cams if c["clip"] == cam["reference_clip"]), None)
    if ref is None:
        return None
    return clip_start_s(ref["clip"], slot) - cam["frame_offset"] / fps


def check_clock(cam: dict, name_s: float, table_s: float | None, fps: float, allow: bool = False) -> None:
    """Fail when the clip-name start and the clip-table start disagree by more than the table's precision + 0.5 s."""
    tol = cam.get("offset_precision_frames", 0) / fps + 0.5
    if table_s is not None and abs(name_s - table_s) > tol and not allow:
        raise SystemExit(f"{cam['camera']}: clip-name start {name_s} s and clip-table start {table_s} s differ by "
                         f"more than {tol:.2f} s; fix the data or pass --allow-clock-mismatch")


def to_enu(lat: float, lon: float, origin=ORIGIN) -> tuple[float, float]:
    """Local tangent-plane east/north metres on the WGS84 ellipsoid."""
    a, e2 = 6378137.0, 0.00669437999014
    phi = math.radians(origin[0])
    s = math.sin(phi)
    n = a / math.sqrt(1 - e2 * s * s)
    m = a * (1 - e2) / (1 - e2 * s * s) ** 1.5
    return (math.radians(lon - origin[1]) * n * math.cos(phi), math.radians(lat - origin[0]) * m)


def parse_gpx(path: Path, slot: str) -> dict[str, np.ndarray]:
    """{logger: array of (slot_clock_s, x, y)} from <trk> segments (UTC times)."""
    start_utc = datetime.strptime(slot, SLOT_FMT) - timedelta(hours=LOCAL_UTC_OFFSET_H)
    out = {}
    for trk in ET.parse(path).getroot().iter():
        if not trk.tag.endswith("}trk") and trk.tag != "trk":
            continue
        name, rows = None, []
        for el in trk.iter():
            tag = el.tag.rsplit("}", 1)[-1]
            if tag == "name" and name is None:
                name = el.text.strip()
            elif tag == "trkpt":
                ts = next(c.text for c in el if c.tag.rsplit("}", 1)[-1] == "time")
                t = datetime.strptime(ts.strip(), "%Y-%m-%dT%H:%M:%SZ")
                x, y = to_enu(float(el.get("lat")), float(el.get("lon")))
                rows.append((((t - start_utc).total_seconds()), x, y))
        if name and rows:
            out[name] = np.array(sorted(rows))
    return out


def interp_xy(times: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """pts rows (t, x, y, ...) -> (len(times), 2) positions; times outside the span are NaN."""
    x = np.interp(times, pts[:, 0], pts[:, 1])
    y = np.interp(times, pts[:, 0], pts[:, 2])
    out = np.stack([x, y], 1)
    out[(times < pts[0, 0]) | (times > pts[-1, 0])] = np.nan
    return out


def _stats(values: list[float]) -> dict:
    v = np.array(values)
    if not len(v):
        return {"median_m": None, "p90_m": None}
    return {"median_m": round(float(np.median(v)), 2), "p90_m": round(float(np.percentile(v, 90)), 2)}


def cross_view_error(tracks: list[dict], match_m: float = 5.0, min_common: int = 3) -> dict:
    arrs = [(t["id"], t["camera"], np.array(t["points"])) for t in tracks]
    pairs, pooled, considered = 0, [], 0
    for i, (_, ca, a) in enumerate(arrs):
        for _, cb, b in arrs[i + 1:]:
            if ca == cb:
                continue
            lo, hi = max(a[0, 0], b[0, 0]), min(a[-1, 0], b[-1, 0])
            ts = a[(a[:, 0] >= lo) & (a[:, 0] <= hi), 0]
            if len(ts) < min_common:
                continue
            considered += 1
            d = np.linalg.norm(interp_xy(ts, a[:, [0, 1, 2]]) - interp_xy(ts, b[:, [0, 1, 2]]), axis=1)
            if np.median(d) < match_m:
                pairs += 1
                pooled.extend(d.tolist())
    return {"pairs_overlapping_in_time": considered, "pairs_qualified": pairs, "match_median_under_m": match_m,
            "samples": len(pooled), **_stats(pooled),
            "note": "Only pairs whose median separation is under the match threshold; pairs from the same "
                    "person seen by two cameras. Selection excludes large errors, so this understates error."}


BANDS_M = (0, 40, 60, 80, math.inf)


def gps_error(tracks: list[dict], loggers: dict[str, np.ndarray], max_m: float = 10.0, min_common: int = 3,
              centers: dict[str, np.ndarray] | None = None) -> dict:
    """Per-track median distance to the nearest logger. With camera centres (x, y), also split by camera and by
    camera-to-point distance band (per-point errors on tracks that matched within max_m)."""
    per_track, used, per_cam, band_err = [], 0, {}, [[] for _ in BANDS_M[1:]]
    cam_total = {}
    for t in tracks:
        cam_total[t["camera"]] = cam_total.get(t["camera"], 0) + 1
        a = np.array(t["points"])
        best = None
        for name, g in loggers.items():
            d = np.linalg.norm(interp_xy(a[:, 0], g) - a[:, 1:3], axis=1)
            ok_d = d[~np.isnan(d)]
            if len(ok_d) >= min_common and (best is None or np.median(ok_d) < best[1]):
                best = (name, float(np.median(ok_d)), d)
        if best:
            used += 1
            per_track.append(best[1])
            if best[1] <= max_m:
                per_cam.setdefault(t["camera"], []).append(best[1])
                if centers and t["camera"] in centers:
                    r = np.linalg.norm(a[:, 1:3] - centers[t["camera"]], axis=1)
                    for i, (lo, hi) in enumerate(zip(BANDS_M, BANDS_M[1:])):
                        band_err[i].extend(best[2][(r >= lo) & (r < hi) & ~np.isnan(best[2])].tolist())
    ok = [d for d in per_track if d <= max_m]
    out = {"tracks_with_logger_overlap": used, "tracks_within_max_m": len(ok), "tracks_total": len(tracks),
           "max_match_m": max_m, **_stats(ok),
           "per_camera": {c: {"tracks_total": cam_total[c], "tracks_within_max_m": len(v), **_stats(v)}
                          for c, v in sorted(per_cam.items())},
           "note": "Nearest-neighbour association (understates error); GPS fixes are 10 s apart and linearly "
                   "interpolated; logger accuracy is not published. Only x,y used (GPX ele may be orthometric)."}
    if centers:
        out["by_distance_band_m"] = {f"{lo}-{hi}" if hi != math.inf else f">={lo}": {"points": len(v), **_stats(v)}
                                     for (lo, hi), v in zip(zip(BANDS_M, BANDS_M[1:]), band_err)}
        out["band_note"] = "Per-point error (not per-track median) over tracks matched within max_m, by camera-to-point distance."
    return out


def camera_centers(root: Path, slot: str) -> dict[str, np.ndarray]:
    from behavior.site_map import load_krtd
    meta = json.loads((root / "slots" / slot / "slot.json").read_text())
    return {c["camera"]: load_krtd(root / "krtd" / c["krtd"], c["camera"], SIZE).center[:2] for c in meta["cameras"]}


def build_tracks(root: Path, slot: str, stride: int, allow_clock_mismatch: bool = False) -> tuple[dict, dict]:
    from behavior.boundary import ground_point
    from behavior.saved_annotations import track_saved_video
    from behavior.site_map import MAX_RANGE_M, height_grid, image_to_ground, load_krtd
    sdir = root / "slots" / slot
    meta = json.loads((sdir / "slot.json").read_text())
    grid = height_grid(root)
    cams, tracks, info, runtime = {}, [], {}, {}
    for c in meta["cameras"]:
        import cv2
        path = sdir / f"{c['clip']}.avi"
        cap = cv2.VideoCapture(str(path))
        fps, dur = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT) / cap.get(cv2.CAP_PROP_FPS)
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        cap.release()
        off = clip_start_s(c["clip"], slot)
        alt = table_start_s(c, meta["cameras"], slot, fps)
        check_clock(c, off, alt, fps, allow_clock_mismatch)
        info[c["camera"]] = {"clip": c["clip"], "time_offset_s": off, "fps": fps}
        cam = load_krtd(root / "krtd" / c["krtd"], c["camera"], (w, h))
        t0 = time.time()
        frames = track_saved_video(path, dur, lambda: False, lambda pct: None)
        by_id: dict[str, list] = {}
        box_by_id: dict[str, list] = {}
        for fr in frames:
            for ob in fr["tracks"]:
                gp = ground_point({"normalized_box": ob["box"]})
                if gp is None:
                    continue
                g = image_to_ground(cam, gp[0] * w, gp[1] * h, grid, MAX_RANGE_M)
                if g is not None:
                    by_id.setdefault(ob["id"], []).append([round(off + fr["t"], 2), *[round(float(v), 2) for v in g]])
                    box_by_id.setdefault(ob["id"], []).append([round(v, 3) for v in ob["box"]])
        n = 0
        for ident, pts in by_id.items():
            pts, boxes = pts[::stride], box_by_id[ident][::stride]
            if len(pts) >= 3:  # "boxes": optional normalized x0,y0,x1,y1 per point, parallel to "points"
                tracks.append({"id": f"{c['camera']}:{ident}", "camera": c["camera"], "points": pts, "boxes": boxes})
                n += len(pts)
        runtime[c["camera"]] = {"seconds": round(time.time() - t0), "tracks": sum(t["camera"] == c["camera"] for t in tracks),
                                "points": n, "name_vs_table_start_s": [off, alt]}
        print(f"\n{c['camera']}: {runtime[c['camera']]}")
    return {"slot": slot, "clock": "seconds since slot start (local time)", "cameras": info, "tracks": tracks}, runtime


def build_appearance(root: Path, slot: str, doc: dict, samples: int = 5) -> dict:
    """{track_id: HSV histogram unit vector (list)} from up to `samples` boxes per track; {} without boxes."""
    from behavior.site_links import appearance_vectors
    sdir = root / "slots" / slot
    clips = {c["camera"]: sdir / f"{c['clip']}.avi" for c in json.loads((sdir / "slot.json").read_text())["cameras"]}
    req = {}
    for t in doc["tracks"]:
        if t.get("boxes"):
            n, off = len(t["points"]), doc["cameras"][t["camera"]]["time_offset_s"]
            req[t["id"]] = [(clips[t["camera"]], t["points"][i][0] - off, t["boxes"][i])
                            for i in sorted({round(k * (n - 1) / (samples - 1)) for k in range(samples)})]
    return {k: [round(float(x), 4) for x in v] for k, v in appearance_vectors(req).items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", required=True)
    ap.add_argument("--root", default="runtime/meva")
    ap.add_argument("--stride", type=int, default=1, help="keep every Nth ~5 Hz point")
    ap.add_argument("--allow-clock-mismatch", action="store_true", help="accept filename vs clip-table start disagreement")
    a = ap.parse_args()
    root = Path(a.root)
    out, runtime = build_tracks(root, a.slot, a.stride, a.allow_clock_mismatch)
    sdir = root / "slots" / a.slot
    (sdir / "appearance.json").write_text(json.dumps(build_appearance(root, a.slot, out), separators=(",", ":")))
    (sdir / "tracks.json").write_text(json.dumps(out, separators=(",", ":")))
    gpx = root / "gps" / f"{a.slot}.gpx"
    err = {"slot": a.slot, "cross_view": cross_view_error(out["tracks"]),
           "gps": gps_error(out["tracks"], parse_gpx(gpx, a.slot), centers=camera_centers(root, a.slot)) if gpx.is_file() else None, "runtime": runtime}
    (sdir / "ground_error.json").write_text(json.dumps(err, indent=1))
    print(json.dumps(err, indent=1))


if __name__ == "__main__":
    main()
