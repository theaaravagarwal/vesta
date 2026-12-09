import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("merge_shards", Path(__file__).resolve().parents[1] / "scripts" / "merge_shards.py")
merge_shards = importlib.util.module_from_spec(spec)
spec.loader.exec_module(merge_shards)


class MergeShardsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.manifest = {"clips": [{"id": "a"}, {"id": "b"}]}

    def shard(self, name, predictions, candidates=()):
        d = self.root / name
        (d / "candidates").mkdir(parents=True)
        (d / "predictions.json").write_text(json.dumps(predictions))
        for c in candidates:
            (d / "candidates" / c).write_text("{}")
        return d

    def test_union_keeps_first_done_and_candidates(self):
        s1 = self.shard("s1", {"run": {"model": "m"}, "a": {"status": "done", "events": [1]}, "b": {"status": "error"}}, ["va.json"])
        s2 = self.shard("s2", {"run": {"model": "x"}, "b": {"status": "done", "events": []}, "a": {"status": "done", "events": [2]}}, ["vb.json"])
        out = self.root / "out"
        merged = merge_shards.merge(self.manifest, [s1, s2], out)
        self.assertEqual(merged["run"], {"model": "m"})
        self.assertEqual(merged["a"]["events"], [1])
        self.assertEqual(merged["b"]["status"], "done")
        self.assertEqual(sorted(p.name for p in (out / "candidates").iterdir()), ["va.json", "vb.json"])

    def test_missing_clip_fails(self):
        s1 = self.shard("s1", {"a": {"status": "done", "events": []}})
        with self.assertRaises(SystemExit):
            merge_shards.merge(self.manifest, [s1], self.root / "out")


if __name__ == "__main__":
    unittest.main()
