#!/usr/bin/env python3
"""Read-only local readiness report for a fixed-camera boundary pilot."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

# Support the documented direct CLI invocation from a checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from behavior.boundary import CameraSecrets
from behavior import Store
from behavior.replay_source import ReplayRegistry


def main() -> int:
    parser = argparse.ArgumentParser(description="Check boundary pilot local prerequisites without opening a camera")
    parser.add_argument("--runtime", default=os.getenv("BEHAVIOR_RUNTIME", "runtime/behavior"))
    parser.add_argument("--secrets-dir", default=os.getenv("BEHAVIOR_BOUNDARY_SECRETS_DIR", "runtime/behavior/camera-secrets"))
    parser.add_argument("--model", default=os.getenv("BEHAVIOR_BOUNDARY_YOLO_MODEL", ""))
    parser.add_argument("--replay-root", default=os.getenv("BEHAVIOR_BOUNDARY_REPLAY_ROOT", "datasets"))
    args = parser.parse_args()
    database = Path(args.runtime) / "behavior.sqlite3"
    if not database.is_file():
        print(json.dumps({"ready": False, "error": "behavior store is not initialized"}))
        return 2
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        cameras = [row[0] for row in connection.execute("SELECT camera_id FROM boundary_cameras ORDER BY camera_id")]
    finally:
        connection.close()
    secrets = CameraSecrets(Path(args.secrets_dir))
    report = []
    for camera_id in cameras:
        valid = False
        try:
            secrets.rtsp_url(camera_id)
            valid = True
        except ValueError:
            pass
        report.append({"camera_id": camera_id, "credential_file_valid": valid})
    model_available = bool(args.model) and Path(args.model).is_file()
    # Registration is operator-only. This report exposes safe metadata and
    # validates that each registered asset still resolves under its root.
    store = Store(Path(args.runtime), recover_jobs=False)
    registry = ReplayRegistry(store, Path(args.replay_root))
    replay_assets = []
    for asset in registry.assets():
        try:
            registry.resolve(asset["id"])
            replay_assets.append({"id": asset["id"], "valid": True, "timing_mode": asset["timing_mode"]})
        except ValueError:
            replay_assets.append({"id": asset["id"], "valid": False, "timing_mode": asset["timing_mode"]})
    print(json.dumps({"model_available_locally": model_available, "cameras": report,
                      "replay_root_available": Path(args.replay_root).is_dir(), "replay_assets": replay_assets}, separators=(",", ":")))
    return 0 if model_available and all(item["credential_file_valid"] for item in report) and all(item["valid"] for item in replay_assets) else 1


if __name__ == "__main__":
    raise SystemExit(main())
