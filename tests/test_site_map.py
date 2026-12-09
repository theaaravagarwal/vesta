import json
import math
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from behavior.site_map import Camera, HeightGrid, fov_polygon, image_to_ground, load_krtd, project, read_ply_xyz
from evaluation.meva_slot import clip_url, refuse_reserved, slot_rows

ROOT = Path(__file__).resolve().parents[1]
MEVA = ROOT / "runtime" / "meva"


def look_camera(center, target, f=1000.0, size=(1920, 1080)) -> Camera:
    """Pinhole camera at `center` looking at `target`, world z up."""
    c, t = np.array(center, float), np.array(target, float)
    z = (t - c) / np.linalg.norm(t - c)
    x = np.cross(z, [0, 0, 1.0]); x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.stack([x, y, z])
    K = np.array([[f, 0, size[0] / 2], [0, f, size[1] / 2], [0, 0, 1]])
    return Camera("SYN", K, R, -R @ c, np.zeros(5), *size)


class GeometryTest(unittest.TestCase):
    def test_ground_point_round_trip(self):
        cam = look_camera((0, 0, 10), (0, 30, 0))
        grid = HeightGrid.flat(0.0, half=200, cell=1.0)
        for point in ([0, 30, 0], [-8, 20, 0], [12, 45, 0]):
            (u, v), = project(cam, np.array([point]))[0]
            hit = image_to_ground(cam, u, v, grid)
            self.assertIsNotNone(hit)
            self.assertLess(np.linalg.norm(hit - point), 0.05, (point, hit))

    def test_wall_mounted_camera_ignores_its_own_building(self):
        cam = look_camera((0, 0, 8), (0, 25, 0))
        grid = HeightGrid.flat(0.0, half=50, cell=1.0)
        i = j = int((0 - grid.origin[0]) // grid.cell)
        grid.z[i - 2:i + 2, j - 2:j + 1] = 15.0  # building around and behind the camera
        (u, v), = project(cam, np.array([[0, 25, 0]]))[0]
        hit = image_to_ground(cam, u, v, grid)
        self.assertIsNotNone(hit)
        self.assertLess(np.linalg.norm(hit - [0, 25, 0]), 0.05)

    def test_ray_above_horizon_misses(self):
        cam = look_camera((0, 0, 10), (0, 30, 0))
        self.assertIsNone(image_to_ground(cam, cam.width / 2, 0, HeightGrid.flat(0.0), max_range=40))

    def test_ground_hit_beyond_range_is_dropped(self):
        cam = look_camera((0, 0, 10), (0, 110, 0))
        grid = HeightGrid.flat(0.0, half=200, cell=1.0)
        (u, v), = project(cam, np.array([[0, 90, 0]]))[0]
        self.assertIsNone(image_to_ground(cam, u, v, grid))  # default range is MAX_RANGE_M
        self.assertIsNotNone(image_to_ground(cam, u, v, grid, max_range=100))

    def test_fov_polygon_contains_visible_ground(self):
        cam = look_camera((0, 0, 10), (0, 30, 0))
        grid = HeightGrid.flat(0.0, half=200, cell=1.0)
        poly = np.array(fov_polygon(cam, grid, max_range=60), np.float32)
        ground = np.array([[x, y, 0] for x in range(-40, 41, 4) for y in range(-10, 70, 4)], float)
        px, front = project(cam, ground)
        visible = front & (px[:, 0] >= 0) & (px[:, 0] < cam.width) & (px[:, 1] >= 0) & (px[:, 1] < cam.height)
        visible &= np.hypot(ground[:, 0], ground[:, 1]) < 55
        self.assertGreater(visible.sum(), 20)
        for x, y, _ in ground[visible]:
            self.assertGreaterEqual(cv2.pointPolygonTest(poly, (float(x), float(y)), True), -0.5, (x, y))
        self.assertLess(cv2.pointPolygonTest(poly, (0.0, -20.0), False), 0)  # behind the camera

    def test_krtd_pads_odd_distortion_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.school.G999.krtd"
            path.write_text("1000 0 960\n0 1000 540\n0 0 1\n\n1 0 0\n0 1 0\n0 0 1\n\n0 0 5\n\n0.1 0.01 0\n")
            cam = load_krtd(path)
        self.assertEqual(cam.name, "G999")
        self.assertEqual((cam.width, cam.height), (1920, 1080))
        self.assertEqual(len(cam.D), 4)
        project(cam, np.array([[0, 0, 10.0]]))  # OpenCV accepts the padded vector

    def test_read_ply_xyz(self):
        verts = np.array([(1, 2, 3, 7), (4, 5, 6, 8)], dtype=[("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("red", "u1")])
        header = b"ply\nformat binary_little_endian 1.0\nelement vertex 2\nproperty float x\nproperty float y\nproperty float z\nproperty uchar red\nelement face 0\nproperty list uchar int vertex_indices\nend_header\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.ply"
            path.write_bytes(header + verts.tobytes())
            np.testing.assert_allclose(read_ply_xyz(path), [[1, 2, 3], [4, 5, 6]])


class SlotTest(unittest.TestCase):
    TABLE = "\n".join([
        "2018-03-11.16-20-01.16-25-01.school.G336 2018-03-11.16-20-00 a.G336.krtd 3-336 self 0 0",
        "2018-03-11.16-20-08.16-25-08.hospital.G341 2018-03-11.16-20-00 b.G341.krtd 3-336 x -210 30",
        "2018-03-11.16-20-00.16-25-00.school.G639 2018-03-11.16-20-00 c.G639.krtd 3-300 x 120 30",
        "2018-03-11.16-20-00.16-25-00.school.G419 2018-03-11.16-20-00 no-camera-model 3-420 x 0 0",
    ])

    def test_rows_parse_sync_fields(self):
        rows = slot_rows(self.TABLE, "2018-03-11.16-20-00", ["G336", "G341"])
        self.assertEqual([r["camera"] for r in rows], ["G336", "G341"])
        self.assertEqual(rows[1]["frame_offset"], -210)
        self.assertEqual(rows[1]["offset_precision_frames"], 30)

    def test_missing_model_or_camera_fails(self):
        with self.assertRaises(ValueError):
            slot_rows(self.TABLE, "2018-03-11.16-20-00", ["G419"])
        with self.assertRaises(ValueError):
            slot_rows(self.TABLE, "2018-03-11.16-20-00", ["G500"])

    def test_held_out_and_manifest_clips_refused(self):
        with self.assertRaises(ValueError):
            refuse_reserved(slot_rows(self.TABLE, "2018-03-11.16-20-00", ["G639"]), [])
        rows = slot_rows(self.TABLE, "2018-03-11.16-20-00", ["G336"])
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "m.json"
            manifest.write_text(json.dumps({"clips": ["2018-03-11.16-20-01.16-25-01.school.G336"]}))
            with self.assertRaises(ValueError):
                refuse_reserved(rows, [manifest])
            manifest.write_text("{}")
            refuse_reserved(rows, [manifest])

    def test_clip_url(self):
        self.assertEqual(clip_url("2018-03-11.16-20-01.16-25-01.school.G336"),
                         "https://mevadata-public-01.s3.amazonaws.com/drops-123-r13/2018-03-11/16/"
                         "2018-03-11.16-20-01.16-25-01.school.G336.r13.avi")


class GroundNearTest(unittest.TestCase):
    def test_off_grid_camera_is_nan(self):
        from behavior.site_map import ground_near
        grid = HeightGrid.flat(2.0, half=10, cell=1.0)
        self.assertEqual(ground_near(grid, 0, 0), 2.0)
        self.assertTrue(math.isnan(ground_near(grid, -50, 0)))  # west of the grid
        self.assertTrue(math.isnan(ground_near(grid, 0, -50)))  # south of the grid
        self.assertTrue(math.isnan(ground_near(grid, 50, 0)))


class RouteTest(unittest.TestCase):
    def test_slot_payload_and_guards(self):
        from flask import Flask
        from jinja2 import DictLoader
        from behavior.site_map import register_site_map
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "model").mkdir(); (root / "krtd").mkdir()
            HeightGrid.flat(0.0, half=100, cell=1.0).save(root / "model" / "height_1m.npz")
            cam = look_camera((0, 0, 10), (0, 30, 0))
            k = " ".join(map(str, cam.K.ravel())) + " " + " ".join(map(str, cam.R.ravel())) + " " + " ".join(map(str, cam.T)) + " 0 0 0 0 0"
            (root / "krtd" / "a.G336.krtd").write_text(k)
            slot = root / "slots" / "2018-03-11.16-20-00"; slot.mkdir(parents=True)
            (slot / "slot.json").write_text(json.dumps({"slot": slot.name, "license": "CC BY 4.0", "cameras": [
                {"camera": "G336", "clip": "c", "krtd": "a.G336.krtd", "camera_set": "3-336"}]}))
            app = Flask(__name__)
            app.jinja_loader = DictLoader({"site_map.html": "map"})
            register_site_map(app, root)
            client = app.test_client()
            self.assertEqual(client.get("/api/site-map").get_json()["slots"], [slot.name])
            data = client.get(f"/api/site-map/{slot.name}").get_json()
            self.assertEqual(data["cameras"][0]["name"], "G336")
            self.assertAlmostEqual(data["cameras"][0]["height_above_ground_m"], 10.0, places=1)
            self.assertGreater(data["covered_area_m2"], 100)
            self.assertLessEqual(data["covered_area_m2"], data["site_area_m2"])
            self.assertEqual(client.get("/api/site-map/2018-03-12.10-00-00").status_code, 404)
            self.assertEqual(client.get("/api/site-map/..%2Fx").status_code, 404)
            self.assertEqual(client.get("/api/site-map/ground.png").mimetype, "image/png")
            self.assertEqual(client.get("/site-map").status_code, 200)


@unittest.skipUnless((MEVA / "model" / "mutc_coarse.ply").is_file() and any((MEVA / "krtd").glob("*.krtd")),
                     "MEVA site model and camera files not downloaded")
class MevaConventionTest(unittest.TestCase):
    """Catches a wrong KRTD convention, which the synthetic tests cannot."""

    def test_cameras_sit_above_ground_and_see_the_site(self):
        xyz = read_ply_xyz(MEVA / "model" / "mutc_coarse.ply")
        grid = HeightGrid.from_points(xyz, 1.0)
        sample = xyz[:: max(1, len(xyz) // 200_000)]
        for path in sorted((MEVA / "krtd").glob("*.krtd")):
            cam = load_krtd(path)
            if cam.name in ("G299", "G330"):  # indoor, not in the shared frame
                continue
            c = cam.center
            i, j = int((c[0] - grid.origin[0]) // 1), int((c[1] - grid.origin[1]) // 1)
            ground = np.nanmin(grid.z[max(0, i - 5):i + 6, max(0, j - 5):j + 6])
            self.assertTrue(2 <= c[2] - ground <= 30, (cam.name, c[2] - ground))
            px, front = project(cam, sample)
            inside = front & (px[:, 0] >= 0) & (px[:, 0] < cam.width) & (px[:, 1] >= 0) & (px[:, 1] < cam.height)
            self.assertGreater(int(inside.sum()), 100, cam.name)
            self.assertTrue(math.isfinite(len(fov_polygon(cam, grid))))


if __name__ == "__main__":
    unittest.main()
