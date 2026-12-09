import json
import tempfile
import unittest
from pathlib import Path

from behavior.site_map import HeightGrid, register_site_map, zone_events
from test_site_map import look_camera

SLOT = "2018-03-11.16-20-00"
SQUARE = [[0, 0], [10, 0], [10, 10], [0, 10]]


def walk(tid, ts, x=5.0):
    return {"id": tid, "camera": "G336", "points": [[t, x, 5.0, 0.0] for t in ts]}


class ZoneEventTest(unittest.TestCase):
    def zone(self, status="approved"):
        return [{"id": "z", "polygon": SQUARE, "status": status}]

    def test_entry_needs_min_points(self):
        self.assertEqual(zone_events([walk("a", [0, 1])], self.zone()), [])
        ev = zone_events([walk("a", [0, 1, 2])], self.zone())
        self.assertEqual([(e["kind"], e["start_t"], e["end_t"]) for e in ev], [("restricted zone entry", 0, 2)])

    def test_gap_outside_splits_the_run(self):
        track = {"id": "a", "points": [[0, 5, 5, 0], [1, 5, 5, 0], [2, 50, 5, 0], [3, 5, 5, 0], [4, 5, 5, 0]]}
        self.assertEqual(zone_events([track], self.zone()), [])

    def test_dwell_over_threshold(self):
        ev = zone_events([walk("a", [0, 10, 20, 31])], self.zone())
        self.assertEqual({e["kind"] for e in ev}, {"restricted zone entry", "dwell"})
        self.assertEqual([e["kind"] for e in zone_events([walk("a", [0, 10, 30])], self.zone())], ["restricted zone entry"])

    def test_draft_zone_produces_nothing(self):
        self.assertEqual(zone_events([walk("a", [0, 1, 2])], self.zone("draft")), [])


class ZoneRouteTest(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        from jinja2 import DictLoader
        self.tmp = tempfile.TemporaryDirectory()
        self.root = root = Path(self.tmp.name)
        (root / "model").mkdir(); (root / "krtd").mkdir()
        HeightGrid.flat(0.0, half=100, cell=1.0).save(root / "model" / "height_1m.npz")
        cam = look_camera((0, 0, 10), (0, 30, 0))
        (root / "krtd" / "a.G336.krtd").write_text(" ".join(map(str, [*cam.K.ravel(), *cam.R.ravel(), *cam.T])) + " 0 0 0 0 0")
        slot = root / "slots" / SLOT; slot.mkdir(parents=True)
        (slot / "slot.json").write_text(json.dumps({"slot": SLOT, "cameras": [
            {"camera": "G336", "clip": "c", "krtd": "a.G336.krtd", "camera_set": "3-336"}]}))
        self.slot = slot
        app = Flask(__name__)
        app.jinja_loader = DictLoader({"site_map.html": "map"})
        register_site_map(app, root)
        self.c = app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, zid="z1", **over):
        return self.c.put(f"/api/site-map/zones/{zid}", json={"name": "Yard", "polygon": SQUARE, **over})

    def test_validation(self):
        for bad in ({"name": ""}, {"name": "x" * 81}, {"polygon": SQUARE[:2]}, {"polygon": [[0, 0]] * 65},
                    {"polygon": [[0, 0], [1, 1], [float("nan"), 2]]}, {"polygon": [[0, 0], [1, 1], [9999, 2]]},
                    {"polygon": [[0, 0], [1, 1], ["a", 2]]}):
            self.assertEqual(self.put(**bad).status_code, 400, bad)
        self.assertEqual(self.put("../x").status_code, 404)
        self.assertEqual(self.c.get("/api/site-map/zones").get_json()["zones"], [])

    def test_draft_approve_edit_delete(self):
        self.assertEqual(self.put().get_json()["status"], "draft")
        self.assertEqual(self.c.post("/api/site-map/zones/z1/approve").get_json()["status"], "approved")
        self.assertEqual(self.put(name="Yard 2").get_json()["status"], "draft")  # editing resets
        self.assertEqual(self.c.post("/api/site-map/zones/nope/approve").status_code, 404)
        self.assertEqual(self.c.delete("/api/site-map/zones/z1").status_code, 200)
        self.assertEqual(self.c.get("/api/site-map/zones").get_json()["zones"], [])
        self.assertEqual(self.c.delete("/api/site-map/zones/z1").status_code, 404)

    def test_tracks_and_events_in_slot_payload(self):
        self.assertEqual(self.c.get(f"/api/site-map/{SLOT}").get_json()["tracks"], [])
        (self.slot / "tracks.json").write_text(json.dumps({
            "slot": SLOT, "clock": "slot", "cameras": {"G336": {"clip": "c", "time_offset_s": 0, "fps": 5}},
            "tracks": [walk("G336:1", [0, 1, 2])]}))
        self.put()
        data = self.c.get(f"/api/site-map/{SLOT}").get_json()
        self.assertEqual(len(data["tracks"]), 1)
        self.assertEqual(data["events"], [])  # draft zone
        self.c.post("/api/site-map/zones/z1/approve")
        data = self.c.get(f"/api/site-map/{SLOT}").get_json()
        self.assertEqual([e["kind"] for e in data["events"]], ["restricted zone entry"])
        self.assertEqual(data["events"][0]["zone_id"], "z1")

    def test_unknown_slot_and_traversal(self):
        for slot in ("2018-03-12.10-00-00", "..%2Fx", "..%2F..%2Fzones"):
            self.assertEqual(self.c.get(f"/api/site-map/{slot}").status_code, 404)
