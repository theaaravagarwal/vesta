import json
import tempfile
import unittest
from pathlib import Path

from evaluation.mot_crossing_candidates import (
    MOTCandidateError, build_output, find_crossing_candidates, main, parse_gt, parse_seqinfo,
)


class MOTCrossingCandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.gt = self.temp / "gt.txt"
        self.seqinfo = self.temp / "seqinfo.ini"
        self.seqinfo.write_text("""[Sequence]\nname=MOT17-02-SDP\nframeRate=5\nseqLength=8\nimWidth=100\nimHeight=100\n""")

    def write_gt(self, rows):
        self.gt.write_text("\n".join(",".join(str(value) for value in row) for row in rows) + "\n")

    def test_true_finite_crossing_retains_frames_pts_and_direction(self):
        self.write_gt([
            (1, 7, 20, 20, 20, 20, 1, 1, .9),
            (2, 7, 60, 20, 20, 20, 1, 1, .8),
        ])
        seq = parse_seqinfo(self.seqinfo)
        candidates = find_crossing_candidates(parse_gt(self.gt), seq, (0.5, .2), (0.5, .8))
        self.assertEqual(len(candidates), 1)
        row = candidates[0]
        self.assertEqual(row["publisher_track_id"], 7)
        self.assertEqual(row["direction"], "b_to_a")
        self.assertEqual(row["before"]["frame"], 1)
        self.assertEqual(row["after"]["pts_s"], .2)
        self.assertAlmostEqual(row["before"]["footpoint"][0], .29)
        self.assertAlmostEqual(row["before"]["footpoint"][1], .39)
        self.assertAlmostEqual(row["line_intersection"][0], .5)
        self.assertEqual(row["status"], "pending_visual_audit")

    def test_crossing_outside_finite_segment_is_ignored(self):
        self.write_gt([(1, 1, 20, 0, 20, 10, 1, 1, 1), (2, 1, 60, 0, 20, 10, 1, 1, 1)])
        self.assertEqual(find_crossing_candidates(parse_gt(self.gt), parse_seqinfo(self.seqinfo),
                                                  (0.5, .2), (.5, .8)), [])

    def test_frame_gap_never_interpolates_crossing(self):
        self.write_gt([(1, 1, 20, 20, 20, 20, 1, 1, 1), (3, 1, 60, 20, 20, 20, 1, 1, 1)])
        self.assertEqual(find_crossing_candidates(parse_gt(self.gt), parse_seqinfo(self.seqinfo),
                                                  (.5, .2), (.5, .8)), [])

    def test_mot_coordinates_use_one_indexed_origin_without_clipping(self):
        self.write_gt([(1, 1, -5, -2, 20, 20, 1, 1, 1)])
        record = parse_gt(self.gt)[0]
        seq = parse_seqinfo(self.seqinfo)
        candidates = find_crossing_candidates([record], seq, (.5, .2), (.5, .8))
        self.assertEqual(candidates, [])
        output = build_output(self.gt, self.seqinfo, [], seq, min_visibility=.5,
                              line_start=(.5, .2), line_end=(.5, .8))
        self.assertIn("one-indexed", output["source"]["frame_origin"])

    def test_frame_beyond_seqinfo_is_rejected(self):
        self.write_gt([(9, 1, 20, 20, 20, 20, 1, 1, 1)])
        with self.assertRaisesRegex(MOTCandidateError, "seqLength"):
            find_crossing_candidates(parse_gt(self.gt), parse_seqinfo(self.seqinfo),
                                     (.5, .2), (.5, .8))

    def test_class_mark_and_visibility_filters(self):
        self.write_gt([
            (1, 1, 20, 20, 20, 20, 1, 2, 1),
            (2, 1, 60, 20, 20, 20, 1, 2, 1),
            (1, 2, 20, 20, 20, 20, 0, 1, 1),
            (2, 2, 60, 20, 20, 20, 1, 1, 1),
            (1, 3, 20, 20, 20, 20, 1, 1, .2),
            (2, 3, 60, 20, 20, 20, 1, 1, .2),
        ])
        self.assertEqual(find_crossing_candidates(parse_gt(self.gt), parse_seqinfo(self.seqinfo),
                                                  (.5, .2), (.5, .8)), [])

    def test_duplicate_and_nonfinite_geometry_are_rejected(self):
        self.write_gt([(1, 1, 20, 20, 20, 20, 1, 1, 1), (1, 1, 60, 20, 20, 20, 1, 1, 1)])
        with self.assertRaisesRegex(MOTCandidateError, "duplicate"):
            parse_gt(self.gt)
        self.write_gt([(1, 1, "nan", 20, 20, 20, 1, 1, 1)])
        with self.assertRaisesRegex(MOTCandidateError, "finite"):
            parse_gt(self.gt)

    def test_cli_writes_runtime_json_and_source_hashes(self):
        self.write_gt([(1, 1, 20, 20, 20, 20, 1, 1, 1), (2, 1, 60, 20, 20, 20, 1, 1, 1)])
        runtime = self.temp / "runtime"
        self.assertEqual(main(["--gt", str(self.gt), "--seqinfo", str(self.seqinfo),
                               "--line-start", "0.5,0.2", "--line-end", "0.5,0.8",
                               "--runtime", str(runtime)]), 0)
        output = json.loads((runtime / "mot-crossing-candidates.json").read_text())
        self.assertEqual(output["status"], "pending_visual_audit")
        self.assertEqual(len(output["candidates"]), 1)
        self.assertEqual(len(output["source"]["gt_sha256"]), 64)
        self.assertEqual(output["ordinary_intervals"], [])


if __name__ == "__main__":
    unittest.main()
