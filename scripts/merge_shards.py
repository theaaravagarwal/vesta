"""Merge sim shards that split one manifest across hosts into a single run.

  python scripts/merge_shards.py <manifest> <out_dir> <shard_dir> [<shard_dir> ...]

Each shard dir is a ``runs/sim-<label>`` directory with ``predictions.json``
(written after every clip) and optionally ``candidates/``. The first shard that
finished a clip wins. The merged run keeps the first shard's ``run`` metadata
and fails if any manifest clip is missing, so a partial merge is never scored
as complete.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path


def merge(manifest: dict, shards: list[Path], out: Path) -> dict:
    merged: dict = {}
    for shard in shards:
        predictions = json.loads((shard / "predictions.json").read_text())
        for key, value in predictions.items():
            if key == "run":
                merged.setdefault("run", value)
            elif value.get("status") == "done":
                merged.setdefault(key, value)
        candidates = shard / "candidates"
        if candidates.is_dir():
            (out / "candidates").mkdir(parents=True, exist_ok=True)
            for f in candidates.glob("*.json"):
                if not (out / "candidates" / f.name).exists():
                    shutil.copy2(f, out / "candidates" / f.name)
    missing = [c["id"] for c in manifest["clips"] if c["id"] not in merged]
    if missing:
        raise SystemExit(f"{len(missing)} clips missing from all shards: {missing[:5]}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "predictions.json").write_text(json.dumps(merged, indent=2) + "\n")
    return merged


if __name__ == "__main__":
    manifest_path, out_dir, *shard_dirs = sys.argv[1:]
    result = merge(json.loads(Path(manifest_path).read_text()), [Path(s) for s in shard_dirs], Path(out_dir))
    print(f"merged {len(result) - ('run' in result)} clips into {out_dir}")
