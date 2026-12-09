import json
import tempfile
import unittest
from pathlib import Path

from flask import Flask

from behavior.site_links import apply_corrections, auto_links, paths, register_site_links

SLOT = "2018-03-11.16-20-00"


def trk(tid, cam, pts):
    return {"id": tid, "camera": cam, "points": [[t, x, y, 0] for t, x, y in pts]}


A = trk("X:1", "X", [(0, 0, 0), (10, 10, 0)])
B = trk("Y:1", "Y", [(15, 15, 0), (30, 30, 0)])  # 5 m in 5 s
C = trk("Z:1", "Z", [(40, 31, 0), (50, 40, 0)])


class Links(unittest.TestCase):
    def test_handoff_and_speed_gate(self):
        links = auto_links([A, B])
        self.assertEqual([(l["a"], l["b"], l["kind"]) for l in links], [("X:1", "Y:1", "handoff")])
        self.assertTrue(links[0]["auto_linked"] and not links[0]["reviewed"])
        far = trk("Y:2", "Y", [(15, 200, 0), (30, 210, 0)])
        self.assertEqual(auto_links([A, far]), [])

    def test_overlap_and_same_camera(self):
        o = trk("Y:3", "Y", [(2, 2.5, 0.5), (8, 8.5, 0.5)])
        self.assertEqual(auto_links([A, o])[0]["kind"], "overlap")
        same = trk("X:2", "X", [(15, 15, 0), (20, 20, 0)])
        self.assertEqual(auto_links([A, same]), [])

    def test_one_successor_per_track(self):
        b2 = trk("Y:2", "Y", [(16, 15, 3), (30, 30, 3)])
        links = auto_links([A, B, b2])
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["b"], "Y:1")  # smaller distance wins

    def test_appearance_gate(self):
        app = {"X:1": [1, 0], "Y:1": [0, 1]}
        self.assertEqual(auto_links([A, B], appearance=app), [])
        app["Y:1"] = [1, 0]
        self.assertEqual(len(auto_links([A, B], appearance=app)), 1)

    def test_corrections_and_paths(self):
        links = auto_links([A, B, C])
        self.assertEqual(paths([A, B, C], links), [["X:1", "Y:1", "Z:1"]])
        lid = "X:1~Y:1"
        split = [{"action": "split", "link_id": lid}]
        after = apply_corrections(auto_links([A, B, C]), split)  # recomputation
        self.assertNotIn(lid, [l["id"] for l in after])
        merged = apply_corrections(after, split + [{"action": "merge", "a": "Y:1", "b": "X:1"}])
        m = [l for l in merged if l["id"] == lid][0]
        self.assertEqual((m["kind"], m["auto_linked"], m["reviewed"]), ("manual", False, True))


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name) / "slots" / SLOT
        d.mkdir(parents=True)
        (d / "tracks.json").write_text(json.dumps({"tracks": [A, B, C]}))
        app = Flask(__name__)
        register_site_links(app, self.tmp.name)
        self.c = app.test_client()
        self.base = f"/api/site-map/{SLOT}/links"

    def test_flow(self):
        r = self.c.get(self.base).get_json()
        self.assertEqual(len(r["links"]), 2)
        lid = r["links"][0]["id"]
        r = self.c.post(f"{self.base}/{lid}/split").get_json()
        self.assertEqual(len(r["links"]), 1)
        self.assertEqual(len(self.c.get(self.base).get_json()["links"]), 1)  # persisted
        self.assertTrue((Path(self.tmp.name) / "slots" / SLOT / "link_corrections.json").is_file())
        r = self.c.post(f"{self.base}/merge", json={"a": "X:1", "b": "Z:1"}).get_json()
        self.assertEqual(sorted(l["kind"] for l in r["links"]), ["handoff", "manual"])
        self.assertEqual(self.c.post(f"{self.base}/{lid}/undo").status_code, 200)
        self.assertEqual(len(self.c.get(self.base).get_json()["links"]), 3)  # split undone, merge stays
        self.assertEqual(self.c.post(f"{self.base}/{lid}/undo").status_code, 404)

    def test_undo_appends_dedupes_and_goes_stale(self):
        lid = "X:1~Y:1"
        self.c.post(f"{self.base}/{lid}/split")
        self.c.post(f"{self.base}/merge", json={"a": "X:1", "b": "Z:1"})
        self.c.post(f"{self.base}/merge", json={"a": "X:1", "b": "Z:1"})  # duplicate: no new entry
        self.c.post(f"{self.base}/{lid}/undo")
        log = json.loads((Path(self.tmp.name) / "slots" / SLOT / "link_corrections.json").read_text())
        self.assertEqual([c["action"] for c in log], ["split", "merge", "undo"])  # history kept
        self.assertEqual(log[2]["target"], 0)
        self.assertEqual(self.c.get(self.base).get_json()["stale_corrections"]["count"], 0)
        # a new tracks.json: old corrections no longer apply and are reported
        d = Path(self.tmp.name) / "slots" / SLOT
        (d / "tracks.json").write_text(json.dumps({"tracks": [A, B, C, trk("W:1", "W", [(60, 0, 0), (70, 1, 1)])]}))
        r = self.c.get(self.base).get_json()
        self.assertEqual(r["stale_corrections"]["count"], 1)
        self.assertEqual(sorted(l["kind"] for l in r["links"]), ["handoff", "handoff"])

    def test_unknown_ids_ignored(self):
        links = auto_links([A, B])
        gone = [{"action": "merge", "a": "X:1", "b": "Q:9", "link_id": "Q:9~X:1"}]
        self.assertEqual(apply_corrections(links, gone, None, {"X:1", "Y:1"}), links)

    def test_gates(self):
        near = trk("Y:4", "Y", [(2, 2, 4.5), (8, 8, 4.5)])  # 4.5 m off: inside the 5 m overlap gate
        self.assertEqual(auto_links([A, near])[0]["kind"], "overlap")
        long = trk("Y:5", "Y", [(35, 90, 0), (40, 95, 0)])  # gap 25 s, 80 m: past the 60 m cap
        self.assertEqual(auto_links([A, long], max_speed=10), [])
        late = trk("Y:6", "Y", [(50, 11, 0), (60, 12, 0)])  # gap 40 s: past the 30 s gap
        self.assertEqual(auto_links([A, late]), [])

    def test_errors(self):
        self.assertEqual(self.c.get("/api/site-map/2018-03-11.16-20-01/links").status_code, 404)
        self.assertEqual(self.c.get("/api/site-map/..%2f..%2fetc/links").status_code, 404)
        self.assertEqual(self.c.post(f"{self.base}/nope~nada/split").status_code, 404)
        self.assertEqual(self.c.post(f"{self.base}/merge", json={"a": "X:1", "b": "nope"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
