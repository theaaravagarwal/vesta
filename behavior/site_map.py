"""Place cameras and image points on a metric site map.

Cameras use KRTD models (x_cam = R @ X + T, OpenCV distortion). Ground is a
height grid built from a surface mesh's vertices; image rays are marched over
that grid, so slopes and building blocks are handled without a depth model.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


# One range for drawn coverage, track points and links; far ground is the least accurate.
MAX_RANGE_M = float(os.environ.get("BEHAVIOR_SITE_MAP_RANGE_M", "80"))


@dataclass(frozen=True)
class Camera:
    name: str
    K: np.ndarray
    R: np.ndarray
    T: np.ndarray
    D: np.ndarray
    width: int
    height: int

    @property
    def center(self) -> np.ndarray:
        return -self.R.T @ self.T


def load_krtd(path: Path, name: str | None = None, size: tuple[int, int] | None = None) -> Camera:
    v = np.array(Path(path).read_text().split(), dtype=float)
    K, R, T, D = v[:9].reshape(3, 3), v[9:18].reshape(3, 3), v[18:21], v[21:]
    valid = (4, 5, 8, 12, 14)
    if len(D) not in valid:  # OpenCV accepts only these lengths; trailing terms are zero
        D = np.pad(D, (0, min(n for n in valid if n >= len(D)) - len(D)))
    # ponytail: image size defaults to twice the principal point; pass size when the video differs
    w, h = size or (round(2 * K[0, 2]), round(2 * K[1, 2]))
    return Camera(name or Path(path).stem.rsplit(".", 1)[-1], K, R, T, D, w, h)


def project(cam: Camera, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """World points (N,3) -> pixels (N,2) and a mask of points in front of the camera."""
    pts = np.ascontiguousarray(points, dtype=float).reshape(-1, 3)
    depth = (pts @ cam.R.T + cam.T)[:, 2]
    px, _ = cv2.projectPoints(pts, cv2.Rodrigues(cam.R)[0], cam.T, cam.K, cam.D)
    return px.reshape(-1, 2), depth > 0


def ray(cam: Camera, u: float, v: float) -> np.ndarray:
    """Unit world direction of the ray through pixel (u, v)."""
    n = cv2.undistortPoints(np.array([[[u, v]]], dtype=float), cam.K, cam.D).reshape(2)
    d = cam.R.T @ np.array([n[0], n[1], 1.0])
    return d / np.linalg.norm(d)


class HeightGrid:
    """Max surface height per cell; NaN where the mesh has no vertex."""

    def __init__(self, z: np.ndarray, origin: tuple[float, float], cell: float):
        self.z, self.origin, self.cell = z, origin, cell

    @classmethod
    def from_points(cls, xyz: np.ndarray, cell: float = 1.0) -> "HeightGrid":
        lo = xyz[:, :2].min(0)
        ij = ((xyz[:, :2] - lo) // cell).astype(int)
        z = np.full(ij.max(0) + 1, -np.inf)
        np.maximum.at(z, (ij[:, 0], ij[:, 1]), xyz[:, 2])
        z[np.isinf(z)] = np.nan
        return cls(z, (float(lo[0]), float(lo[1])), cell)

    @classmethod
    def flat(cls, z: float = 0.0, half: float = 500.0, cell: float = 1.0) -> "HeightGrid":
        n = int(2 * half / cell)
        return cls(np.full((n, n), z), (-half, -half), cell)

    def at(self, x: float, y: float) -> float:
        i, j = int((x - self.origin[0]) // self.cell), int((y - self.origin[1]) // self.cell)
        if 0 <= i < self.z.shape[0] and 0 <= j < self.z.shape[1]:
            return float(self.z[i, j])
        return math.nan

    def save(self, path: Path) -> None:
        np.savez_compressed(path, z=self.z, origin=self.origin, cell=self.cell)

    @classmethod
    def load(cls, path: Path) -> "HeightGrid":
        d = np.load(path)
        return cls(d["z"], tuple(float(v) for v in d["origin"]), float(d["cell"]))


def read_ply_xyz(path: Path) -> np.ndarray:
    """Vertex positions of a binary little-endian PLY (float x, y, z first)."""
    raw = Path(path).read_bytes()
    end = raw.index(b"end_header\n") + len(b"end_header\n")
    header = raw[:end].decode("ascii").splitlines()
    if "format binary_little_endian 1.0" not in header:
        raise ValueError("only binary little-endian PLY is supported")
    count, fields, in_vertex = 0, [], False
    sizes = {"float": "<f4", "double": "<f8", "uchar": "u1", "char": "i1", "int": "<i4", "uint": "<u4", "short": "<i2", "ushort": "<u2"}
    for line in header:
        parts = line.split()
        if parts[:2] == ["element", "vertex"]:
            count, in_vertex = int(parts[2]), True
        elif parts[:1] == ["element"]:
            in_vertex = False
        elif in_vertex and parts[:1] == ["property"]:
            fields.append((parts[2], sizes[parts[1]]))
    verts = np.frombuffer(raw, np.dtype(fields), count=count, offset=end)
    return np.stack([verts["x"], verts["y"], verts["z"]], 1).astype(float)


def image_to_ground(cam: Camera, u: float, v: float, grid: HeightGrid,
                    max_range: float = MAX_RANGE_M, step: float = 0.25) -> np.ndarray | None:
    """First surface hit of the ray through pixel (u, v), or None within max_range."""
    c, d = cam.center, ray(cam, u, v)
    horizontal = math.hypot(d[0], d[1]) or 1e-9
    t, t_max = step, max_range / horizontal
    free = False  # wall-mounted cameras start inside a building column; ignore it until the ray is above the surface
    while t <= t_max:
        p = c + t * d
        z = grid.at(p[0], p[1])
        if math.isnan(z) or p[2] > z:
            free = True
        elif free:
            # refine between the last free sample and this hit
            lo, hi = t - step, t
            for _ in range(12):
                mid = (lo + hi) / 2
                q = c + mid * d
                zq = grid.at(q[0], q[1])
                lo, hi = (lo, mid) if (not math.isnan(zq) and q[2] <= zq) else (mid, hi)
            q = c + hi * d
            return np.array([q[0], q[1], grid.at(q[0], q[1])])
        t += step
    return None


def fov_polygon(cam: Camera, grid: HeightGrid, max_range: float = MAX_RANGE_M, samples: int = 12) -> list[list[float]]:
    """Ground-level coverage outline (x, y): rays along the image border, clipped
    at the first surface hit or max_range. Interior occlusion is not modeled."""
    w, h = cam.width - 1, cam.height - 1
    border = ([(w * i / samples, h) for i in range(samples + 1)]
              + [(w, h * (samples - i) / samples) for i in range(1, samples + 1)]
              + [(w * (samples - i) / samples, 0) for i in range(1, samples + 1)]
              + [(0, h * i / samples) for i in range(1, samples)])
    c, outline = cam.center, []
    for u, v in border:
        hit = image_to_ground(cam, u, v, grid, max_range)
        if hit is None:
            d = ray(cam, u, v)
            flat = np.array([d[0], d[1]])
            norm = np.linalg.norm(flat)
            if norm < 1e-6:
                continue
            hit = c[:2] + flat / norm * max_range
        outline.append([round(float(hit[0]), 2), round(float(hit[1]), 2)])
    return outline


# --- Web view -----------------------------------------------------------------

SLOT_RE = re.compile(r"^\d{4}-\d\d-\d\d\.\d\d-\d\d-\d\d$")
INDOOR_CAMERAS = frozenset(("G299", "G330"))  # models not in the shared ENU frame


def height_grid(root: Path) -> HeightGrid:
    cached = root / "model" / "height_1m.npz"
    if cached.is_file():
        return HeightGrid.load(cached)
    grid = HeightGrid.from_points(read_ply_xyz(root / "model" / "mutc_coarse.ply"), 1.0)
    grid.save(cached)
    return grid


def ground_png(grid: HeightGrid) -> bytes:
    """Shaded height map, x right and y up; cells without surface are transparent."""
    z = grid.z.T[::-1]
    known = ~np.isnan(z)
    lo, hi = np.nanpercentile(z, [2, 98])
    gray = (200 + 40 * np.clip((np.nan_to_num(z, nan=lo) - lo) / max(hi - lo, 1e-6), 0, 1)).astype(np.uint8)
    rgba = np.dstack([gray, gray, gray, np.where(known, 255, 0).astype(np.uint8)])
    return cv2.imencode(".png", rgba)[1].tobytes()


def ground_near(grid: HeightGrid, x: float, y: float, r: int = 5) -> float:
    """Lowest known surface within r cells of (x, y); NaN if the point is off the grid or the area is unknown."""
    i, j = int((x - grid.origin[0]) // grid.cell), int((y - grid.origin[1]) // grid.cell)
    nx, ny = grid.z.shape
    if not (0 <= i < nx and 0 <= j < ny):
        return math.nan
    near = grid.z[max(0, i - r):i + r + 1, max(0, j - r):j + r + 1]
    return float(np.nanmin(near)) if np.isfinite(near).any() else math.nan


def slot_payload(root: Path, slot: str, grid: HeightGrid, max_range: float = MAX_RANGE_M) -> dict:
    record = json.loads((root / "slots" / slot / "slot.json").read_text())
    cameras, mask = [], np.zeros(grid.z.shape[::-1], np.uint8)
    for row in record["cameras"]:
        if row["camera"] in INDOOR_CAMERAS:
            continue
        cam = load_krtd(root / "krtd" / row["krtd"], row["camera"])
        fov = fov_polygon(cam, grid, max_range)
        cells = np.array([[(x - grid.origin[0]) / grid.cell, (y - grid.origin[1]) / grid.cell] for x, y in fov], np.int32)
        cv2.fillPoly(mask, [cells], 1)
        c = cam.center
        ground = ground_near(grid, c[0], c[1])
        cameras.append({"name": cam.name, "clip": row["clip"], "camera_set": row["camera_set"],
                        "center": [round(float(v), 2) for v in c], "fov": fov,
                        "height_above_ground_m": None if math.isnan(ground) else round(float(c[2]) - ground, 1)})
    known = ~np.isnan(grid.z.T)
    nx, ny = grid.z.shape
    return {
        "slot": slot, "license": record.get("license"), "gps": record.get("gps"),
        "source_note": "Public MEVA replay (Muscatatuck site), not this campus.",
        "frame": "ENU metres, origin 39.04977294 N, -85.52924953 E, 205 m",
        "max_range_m": max_range,
        "bounds": [grid.origin[0], grid.origin[1], grid.origin[0] + nx * grid.cell, grid.origin[1] + ny * grid.cell],
        "site_area_m2": int(known.sum() * grid.cell ** 2),
        "covered_area_m2": int((mask.astype(bool) & known).sum() * grid.cell ** 2),
        "cameras": cameras,
    }


# ponytail: one process, one lock; several workers need a file lock (fcntl.flock) around load-modify-save
_ZONE_LOCK = threading.Lock()
ZONE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def load_zones(root: Path) -> list[dict]:
    try:
        return json.loads((Path(root) / "zones.json").read_text())
    except (FileNotFoundError, ValueError):
        return []


def save_zones(root: Path, zones: list[dict]) -> None:
    """Atomic write: temp file in the same directory, then replace."""
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".zones-", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(zones, f, indent=1)
    os.replace(tmp, Path(root) / "zones.json")


def check_zone(body, bounds) -> tuple[str, list[list[float]]]:
    """Return (name, polygon) or raise ValueError with a reviewer-readable reason."""
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ValueError("name must be 1-80 characters")
    poly = body.get("polygon")
    if not isinstance(poly, list) or not 3 <= len(poly) <= 64:
        raise ValueError("polygon needs 3-64 points")
    x0, y0, x1, y1 = bounds
    out = []
    for p in poly:
        if (not isinstance(p, list) or len(p) != 2 or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in p)
                or not (x0 <= p[0] <= x1 and y0 <= p[1] <= y1)):
            raise ValueError("points must be finite [x, y] inside the site bounds")
        out.append([float(p[0]), float(p[1])])
    return name.strip(), out


def zone_events(tracks: list[dict], zones: list[dict], min_points: int = 3, dwell_s: float = 30.0) -> list[dict]:
    """Advisory candidates from approved zones only: a run of >= min_points consecutive points inside is an
    entry; a run lasting longer than dwell_s is also a dwell. Nothing here knows identity, intent or time of day."""
    events = []
    for z in zones:
        if z.get("status") != "approved":
            continue
        poly = np.array(z["polygon"], np.float32).reshape(-1, 1, 2)
        for tr in tracks:
            run: list[float] = []
            for pt in [*tr["points"], None]:
                if pt is not None and cv2.pointPolygonTest(poly, (float(pt[1]), float(pt[2])), False) >= 0:
                    run.append(pt[0])
                    continue
                if len(run) >= min_points:
                    base = {"track_id": tr["id"], "zone_id": z["id"], "start_t": run[0], "end_t": run[-1]}
                    events.append({"kind": "restricted zone entry", **base})
                    if run[-1] - run[0] > dwell_s:
                        events.append({"kind": "dwell", **base})
                run = []
    return sorted(events, key=lambda e: (e["start_t"], e["track_id"]))


def register_site_map(app, root: Path):
    from flask import Blueprint, Response, abort, jsonify, render_template, request

    root = Path(root)
    bp = Blueprint("site_map", __name__)
    cache: dict = {}

    def grid() -> HeightGrid:
        if "grid" not in cache:
            cache["grid"] = height_grid(root)
        return cache["grid"]

    def available() -> list[str]:
        return sorted(p.parent.name for p in (root / "slots").glob("*/slot.json") if SLOT_RE.match(p.parent.name))

    @bp.get("/site-map")
    def site_map_page():
        return render_template("site_map.html")

    @bp.get("/api/site-map")
    def site_map_slots():
        return jsonify({"slots": available(), "model_ready": (root / "model" / "mutc_coarse.ply").is_file()
                        or (root / "model" / "height_1m.npz").is_file()})

    @bp.get("/api/site-map/ground.png")
    def site_map_ground():
        try:
            data = cache.get("png") or cache.setdefault("png", ground_png(grid()))
        except FileNotFoundError:
            abort(404)
        return Response(data, mimetype="image/png", headers={"Cache-Control": "max-age=3600"})

    def bounds() -> list[float]:
        g = grid()
        nx, ny = g.z.shape
        return [g.origin[0], g.origin[1], g.origin[0] + nx * g.cell, g.origin[1] + ny * g.cell]

    def zone_or_404(zid):
        zones = load_zones(root)
        zone = next((z for z in zones if z["id"] == zid), None)
        if zone is None:
            abort(404)
        return zones, zone

    @bp.get("/api/site-map/zones")
    def site_map_zones():
        return jsonify({"zones": load_zones(root)})

    @bp.put("/api/site-map/zones/<zid>")
    def site_map_zone_put(zid):
        if not ZONE_ID_RE.match(zid):
            abort(404)
        try:
            name, poly = check_zone(request.get_json(silent=True), bounds())
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except FileNotFoundError:
            abort(404)
        with _ZONE_LOCK:
            zones = [z for z in load_zones(root) if z["id"] != zid]
            zone = {"id": zid, "name": name, "kind": "restricted", "polygon": poly, "status": "draft",
                    "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            save_zones(root, zones + [zone])  # editing always returns a zone to draft
        return jsonify(zone)

    @bp.post("/api/site-map/zones/<zid>/approve")
    def site_map_zone_approve(zid):
        with _ZONE_LOCK:
            zones, zone = zone_or_404(zid)
            zone.update(status="approved", updated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            save_zones(root, zones)
        return jsonify(zone)

    @bp.delete("/api/site-map/zones/<zid>")
    def site_map_zone_delete(zid):
        with _ZONE_LOCK:
            zones, zone = zone_or_404(zid)
            save_zones(root, [z for z in zones if z is not zone])
        return jsonify({"deleted": zid})

    @bp.get("/api/site-map/<slot>")
    def site_map_slot(slot):
        if not SLOT_RE.match(slot) or slot not in available():
            abort(404)
        try:
            if slot not in cache:
                cache[slot] = slot_payload(root, slot, grid())
        except FileNotFoundError:
            abort(404)
        out = dict(cache[slot], tracks=[], events=[], zones=load_zones(root))
        try:
            doc = json.loads((root / "slots" / slot / "tracks.json").read_text())
        except (FileNotFoundError, ValueError):
            doc = None
        if doc:
            out.update(tracks=doc.get("tracks", []), track_cameras=doc.get("cameras", {}), clock=doc.get("clock"))
            out["events"] = zone_events(out["tracks"], out["zones"], int(os.environ.get("BEHAVIOR_ZONE_MIN_POINTS", 3)),
                                        float(os.environ.get("BEHAVIOR_ZONE_DWELL_S", 30)))
        return jsonify(out)

    app.register_blueprint(bp)
    return bp
