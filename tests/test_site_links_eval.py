import unittest

import numpy as np

from evaluation import site_links_eval as ev


def track(tid, cam, t0, t1, x0, y=0.0):
    return {"id": tid, "camera": cam, "points": [[t, x0 + (t - t0), y, ] for t in np.arange(t0, t1 + 0.1, 2.0)]}


def logger(y):
    return np.array([[t, t * 1.0, y] for t in range(0, 130, 10)], float)  # walks +x at 1 m/s


class LinksEvalTest(unittest.TestCase):
    def setUp(self):
        self.loggers = {"G1": logger(0.0), "G2": logger(30.0)}
        self.tracks = [track("A:1", "A", 0, 20, 0), track("B:1", "B", 25, 45, 25),
                       track("C:1", "C", 50, 70, 50, y=30.0), track("D:1", "D", 5, 40, 0, y=200.0)]

    def test_assign_gates(self):
        got = ev.assign_tracks(self.tracks, self.loggers)
        self.assertEqual(got, {"A:1": "G1", "B:1": "G1", "C:1": "G2", "D:1": None})

    def test_ambiguous_logger_unassigned(self):
        two = {"G1": logger(0.0), "G2": logger(0.4)}
        self.assertIsNone(ev.assign_tracks(self.tracks[:1], two)["A:1"])

    def test_precision_recall(self):
        assign = ev.assign_tracks(self.tracks, self.loggers)
        links = [{"id": "A:1~B:1", "a": "A:1", "b": "B:1"}, {"id": "B:1~C:1", "a": "B:1", "b": "C:1"},
                 {"id": "A:1~D:1", "a": "A:1", "b": "D:1"}]
        r = ev.evaluate_links(self.tracks, links, assign)
        self.assertEqual((r["supported"], r["contradicted"], r["unknown"]), (1, 1, 1))
        self.assertEqual(r["precision"], 0.5)
        self.assertEqual((r["recall_pairs_expected"], r["recall_pairs_linked"]), (1, 1))
        self.assertEqual(ev.evaluate_links(self.tracks, [], assign)["recall"], 0.0)

    def test_logger_paths_ranks_by_cameras(self):
        paths = ev.logger_paths(self.tracks, ev.assign_tracks(self.tracks, self.loggers))
        self.assertEqual(list(paths)[0], "G1")
        self.assertEqual([s["camera"] for s in paths["G1"]["segments"]], ["A", "B"])

    def test_default_gap_cap_is_15s(self):
        from behavior.site_links import auto_links
        a = track("A:1", "A", 0, 20, 0)
        near = track("B:1", "B", 30, 40, 30)   # 10 s after A ends
        late = track("C:1", "C", 50, 60, 50)   # 30 s after A ends
        ids = {l["id"] for l in auto_links([a, near, late], max_speed=2.0)}
        self.assertIn("A:1~B:1", ids)
        self.assertNotIn("A:1~C:1", ids)


if __name__ == "__main__":
    unittest.main()
