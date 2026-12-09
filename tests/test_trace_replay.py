import json
import tempfile
import unittest
from pathlib import Path

from evaluation.trace_replay import main, replay


def rec(t, track, x):
    return {"source_observed_at_s": 100 + t, "observations": [{"track_id": track, "ground_point": [x, 0.5]}]}


class TraceReplayTests(unittest.TestCase):
    def test_id_switch_crossing_only_with_stitching(self):
        manifest = {"clips": [{"line_id": "line_t", "line_start": [0.5, 0.2], "line_end": [0.5, 0.8],
                               "events": [{"line_id": "line_t", "direction": "b_to_a", "start_s": 0.5, "end_s": 1.5}]}]}
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.jsonl"
            trace.write_text("\n".join(json.dumps(r) for r in (rec(0, "1", 0.35), rec(1, "4", 0.65), rec(1.2, "4", 0.7))))
            self.assertEqual(replay(manifest, trace), [])
            self.assertEqual(replay(manifest, trace, 2.0, 0.4),
                             [{"track_id": "4", "direction": "b_to_a", "clip_s": 1.0, "in_truth": True}])
            path = Path(tmp) / "m.json"
            path.write_text(json.dumps(manifest))
            self.assertEqual(main([str(path), str(trace), "--stitch-s", "2", "--stitch-dist", "0.4"]), 0)


if __name__ == "__main__":
    unittest.main()
