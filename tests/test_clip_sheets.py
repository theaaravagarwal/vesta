import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evaluation import clip_sheets


class ClipSheetIdTest(unittest.TestCase):
    def test_frame_globs_are_named_by_directory(self):
        out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out)
        seen = []
        with mock.patch.object(clip_sheets, "prepare", side_effect=lambda src, cid, o, fps: seen.append(cid) or {"id": cid}):
            clip_sheets.main(["--out", str(out), "--prefix", "fence", "--frames", "a/train-seq-1/*.jpg", "a/test-seq-2/*.jpg"])
        self.assertEqual(seen, ["fence-train-seq-1", "fence-test-seq-2"])


if __name__ == "__main__":
    unittest.main()
