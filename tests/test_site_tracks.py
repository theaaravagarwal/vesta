import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from evaluation import site_tracks as st

SLOT = "2018-03-11.16-20-00"
GPX = """<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/0">
<wpt lat="1" lon="1"><name>G1 start</name></wpt>
<trk><name>G1</name><trkseg>
<trkpt lat="39.04977294" lon="-85.52924953"><time>2018-03-11T20:20:00Z</time></trkpt>
<trkpt lat="39.05077294" lon="-85.52924953"><time>2018-03-11T20:20:10Z</time></trkpt>
</trkseg></trk></gpx>"""


class SiteTracksTest(unittest.TestCase):
    def test_clock(self):
        self.assertEqual(st.clip_start_s("2018-03-11.16-20-08.16-25-08.hospital.G341", SLOT), 8)
        cams = [{"clip": "2018-03-11.16-20-01.16-25-01.school.G336", "reference_clip": "self", "frame_offset": 0},
                {"clip": "2018-03-11.16-20-08.16-25-08.hospital.G341",
                 "reference_clip": "2018-03-11.16-20-01.16-25-01.school.G336", "frame_offset": -210}]
        self.assertEqual(st.table_start_s(cams[1], cams, SLOT, 30), 8)

    def test_clock_mismatch_fails(self):
        cam = {"camera": "G341", "offset_precision_frames": 30}
        st.check_clock(cam, 8, 8.9, 30)  # within 1 s + 0.5 s
        with self.assertRaises(SystemExit):
            st.check_clock(cam, 8, 10, 30)
        st.check_clock(cam, 8, 10, 30, allow=True)
        st.check_clock(cam, 8, None, 30)

    def test_enu(self):
        self.assertAlmostEqual(st.to_enu(*st.ORIGIN)[0], 0, 6)
        x, y = st.to_enu(st.ORIGIN[0] + 0.001, st.ORIGIN[1])
        self.assertAlmostEqual(x, 0, 6)
        self.assertAlmostEqual(y, 111, delta=1)

    def test_gpx_and_interp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.gpx"
            p.write_text(GPX)
            g = st.parse_gpx(p, SLOT)["G1"]
        self.assertEqual(g[:, 0].tolist(), [0, 10])
        xy = st.interp_xy(np.array([-1, 5, 11]), g)
        self.assertTrue(np.isnan(xy[0]).all() and np.isnan(xy[2]).all())
        self.assertAlmostEqual(xy[1][1], g[1, 2] / 2)

    def test_error_stats(self):
        line = lambda cam, dy: {"id": cam + ":1", "camera": cam, "points": [[t, t, dy, 0] for t in range(10)]}
        near = st.cross_view_error([line("A", 0), line("B", 2), {**line("C", 50), "id": "C:1"}])
        self.assertEqual(near["pairs_qualified"], 1)
        self.assertEqual(near["median_m"], 2.0)
        loggers = {"L": np.array([[0, 0, 3.0], [9, 9, 3.0]])}
        g = st.gps_error([line("A", 0), line("B", 50)], loggers)
        self.assertEqual((g["tracks_within_max_m"], g["median_m"]), (1, 3.0))
        g = st.gps_error([line("A", 0)], loggers, centers={"A": np.array([0.0, -30.0])})
        self.assertEqual(g["per_camera"]["A"]["median_m"], 3.0)
        self.assertEqual(g["by_distance_band_m"]["0-40"]["points"], 10)  # points at 30 m from the camera


if __name__ == "__main__":
    unittest.main()
