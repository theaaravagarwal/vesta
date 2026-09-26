#!/usr/bin/env python3
"""Run the local fixed-camera collector sidecar.

It shares Vesta's SQLite store only on the same compute host.  The web service
writes desired states; this process owns RTSP connections, frames, and the
persisted tracker instance.  It never prints credential values.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

# Running this file directly makes Python put `scripts/`, rather than the
# checkout root, on sys.path.  The user service intentionally uses the same
# direct CLI form as the documented operator command.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from behavior import Store
from behavior.boundary import BoundaryCollectorService, CameraSecrets
from behavior.replay_source import ReplayRegistry


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Vesta's local boundary collector")
    parser.add_argument("--runtime", default=os.getenv("BEHAVIOR_RUNTIME", "runtime/behavior"))
    parser.add_argument("--secrets-dir", default=os.getenv("BEHAVIOR_BOUNDARY_SECRETS_DIR", "runtime/behavior/camera-secrets"))
    parser.add_argument("--model", default=os.getenv("BEHAVIOR_BOUNDARY_YOLO_MODEL", ""))
    parser.add_argument("--imgsz", type=int, default=None,
                        help="optional YOLO inference image size (320-1920, divisible by 32)")
    parser.add_argument("--max-cameras", type=int, default=int(os.getenv("BEHAVIOR_BOUNDARY_MAX_CAMERAS", "4")))
    parser.add_argument("--replay-root", default=os.getenv("BEHAVIOR_BOUNDARY_REPLAY_ROOT", "datasets"),
                        help="allowlisted local root for registered replay files")
    parser.add_argument("--replay-loop", action="store_true", help="explicitly loop replay assets; resets epochs and tracker state")
    parser.add_argument("--diagnostic-trace", type=Path,
                        help="opt-in JSONL replay diagnostic path, constrained under --runtime")
    parser.add_argument("--diagnostic-trace-max-bytes", type=int, default=16 * 1024 * 1024,
                        help="bounded diagnostic JSONL size (default: 16 MiB)")
    parser.add_argument("--once", action="store_true", help="reconcile desired state once, then exit")
    parser.add_argument("command", nargs="?", choices=("replay-register", "replay-list"),
                        help="local registry operation; never available over HTTP")
    parser.add_argument("--asset-id")
    parser.add_argument("--file", dest="replay_file")
    args = parser.parse_args()
    if args.max_cameras < 1 or args.max_cameras > 32:
        parser.error("--max-cameras must be between 1 and 32")
    if (args.imgsz is not None
            and (args.imgsz < 320 or args.imgsz > 1920 or args.imgsz % 32)):
        parser.error("--imgsz must be an integer from 320 to 1920 divisible by 32")
    if args.diagnostic_trace_max_bytes <= 0:
        parser.error("--diagnostic-trace-max-bytes must be positive")
    diagnostic_trace = None
    if args.diagnostic_trace is not None:
        runtime_root = Path(args.runtime).resolve()
        diagnostic_trace = (runtime_root / args.diagnostic_trace).resolve() if not args.diagnostic_trace.is_absolute() else args.diagnostic_trace.resolve()
        try:
            diagnostic_trace.relative_to(runtime_root)
        except ValueError:
            parser.error("--diagnostic-trace must be under --runtime")
    # Do not run Store's web-worker crash recovery from this separate process.
    store = Store(Path(args.runtime), recover_jobs=False)
    registry = ReplayRegistry(store, Path(args.replay_root))
    if args.command == "replay-register":
        if not args.asset_id or not args.replay_file:
            parser.error("replay-register requires --asset-id and --file")
        try:
            print(__import__("json").dumps(registry.register(args.asset_id, Path(args.replay_file)), separators=(",", ":")))
        except ValueError as exc:
            parser.error(str(exc))
        return 0
    if args.command == "replay-list":
        print(__import__("json").dumps({"assets": registry.assets()}, separators=(",", ":")))
        return 0
    service = BoundaryCollectorService(store, CameraSecrets(Path(args.secrets_dir)),
                                       model_path=args.model, max_cameras=args.max_cameras,
                                       inference_imgsz=args.imgsz,
                                       replay_root=Path(args.replay_root), replay_loop=args.replay_loop,
                                       diagnostic_trace_path=diagnostic_trace,
                                       diagnostic_trace_max_bytes=args.diagnostic_trace_max_bytes)
    if args.once:
        service.run_once()
        return 0

    def stop(_signal, _frame):
        service.stop()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    service.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
