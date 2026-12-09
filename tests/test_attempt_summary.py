import json
import tempfile
import unittest
from pathlib import Path

from evaluation.attempt_summary import summarize


def window(*attempts):
    return {"attempts": json.dumps(list(attempts))}


class AttemptSummaryTests(unittest.TestCase):
    def test_totals_across_files(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.json").write_text(json.dumps({"windows": [
                window({"outcome": "length", "prompt_tokens": 100, "completion_tokens": 5},
                       {"outcome": "ok", "prompt_tokens": 110, "completion_tokens": 7}), window()]}))
            (Path(d) / "b.json").write_text(json.dumps({"windows": [
                window({"outcome": "ok", "prompt_tokens": 300, "completion_tokens": 8})]}))
            s = summarize(Path(d))
        self.assertEqual(s["windows"], 3)
        self.assertEqual(s["attempts_by_outcome"], {"length": 1, "ok": 2})
        self.assertEqual(s["prompt_tokens"], {"min": 100, "median": 110, "max": 300})
        self.assertEqual(s["completion_tokens_sum"], 20)


if __name__ == "__main__":
    unittest.main()
