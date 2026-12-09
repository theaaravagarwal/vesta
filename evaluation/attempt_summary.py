"""Totals over exported candidate files: python -m evaluation.attempt_summary <candidates_dir> <out.json>"""
import json
import statistics
import sys
from collections import Counter
from pathlib import Path


def summarize(directory: Path) -> dict:
    windows, outcomes, prompt, completion = 0, Counter(), [], 0
    for path in sorted(directory.glob("*.json")):
        for w in json.loads(path.read_text()).get("windows", []):
            windows += 1
            for a in json.loads(w.get("attempts") or "[]"):
                outcomes[a.get("outcome", "unknown")] += 1
                if "prompt_tokens" in a:
                    prompt.append(a["prompt_tokens"])
                completion += a.get("completion_tokens", 0)
    return {"windows": windows, "attempts": sum(outcomes.values()), "attempts_by_outcome": dict(outcomes),
            "prompt_tokens": {"min": min(prompt), "median": statistics.median(prompt), "max": max(prompt)} if prompt else None,
            "completion_tokens_sum": completion}


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(json.dumps(summarize(Path(sys.argv[1])), indent=1))
