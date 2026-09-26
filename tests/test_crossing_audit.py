import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation.crossing_audit import audit_clip, audit_commands


class CrossingAuditTests(unittest.TestCase):
    def test_commands_use_explicit_tool_and_review_parameters(self):
        source = Path("clip.avi")
        commands = audit_commands(source, Path("audit"), ffmpeg="/opt/ffmpeg",
                                  overview_period_s=5, scene_threshold=0.04)
        self.assertEqual(commands["overview"][0], "/opt/ffmpeg")
        self.assertTrue(any("fps=1/5" in arg for arg in commands["overview"]))
        self.assertTrue(any("gt(scene,0.04)" in arg for arg in commands["motion"]))
        self.assertIn("clip-motion-%02d.jpg", commands["motion"][-1])

    def test_audit_records_pending_status_and_exact_commands(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "clip.avi"
            source.write_bytes(b"fixture")
            output = root / "audit"
            with patch("evaluation.crossing_audit.subprocess.run") as run:
                run.return_value.stderr = ""
                record = audit_clip(source, output, ffmpeg="/opt/ffmpeg")
        self.assertEqual(run.call_count, 3)
        self.assertEqual(record["label_status"], "pending_visual_audit")
        self.assertEqual(record["ffmpeg"], "/opt/ffmpeg")
        self.assertEqual(run.call_args_list[0].args[0][0], "/opt/ffmpeg")
        self.assertEqual(record["motion_frame_pts_s"], [])


if __name__ == "__main__":
    unittest.main()
