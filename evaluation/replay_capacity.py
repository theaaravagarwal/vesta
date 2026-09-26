"""Bounded, isolated multi-camera replay capacity stages."""
from __future__ import annotations

import argparse
import copy
import json
import math
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from .replay_benchmark import CAPACITY_BUDGET_S, CAPACITY_CAMERA_COUNTS, ReplayRunner, _load
from .qualification_ledger import QualificationLedgerError

STAGE_SECONDS = 600
SETUP_BUDGET_S = 120


def _resources(process: Any | None) -> dict[str, Any]:
    result = {"cpu_percent": None, "rss_bytes": None, "gpu": "unknown"}
    try:
        import psutil
        if process is not None:
            probe = psutil.Process(process.pid)
            # A new Process object has no prior CPU sample; report CPU unknown
            # instead of emitting a meaningless initial zero.
            result.update(rss_bytes=probe.memory_info().rss)
    except Exception:
        pass
    try:
        output = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3, check=True).stdout.strip()
        result["gpu"] = output or "unknown"
    except Exception:
        pass
    return result


def _collector(detail: dict[str, Any]) -> dict[str, Any]:
    return (detail.get("camera", detail).get("collector") or {}) if isinstance(detail, dict) else {}


class CapacityRunner:
    def __init__(self, runner: ReplayRunner, *, clock: Callable[[], float] = time.monotonic, wait: Callable[[float], None] = time.sleep):
        self.runner, self.clock, self.wait = runner, clock, wait

    def run_stage(self, clip: dict[str, Any], *, cameras: int, stage_seconds: float = STAGE_SECONDS, model: str = "", global_deadline: float | None = None) -> dict[str, Any]:
        if cameras not in CAPACITY_CAMERA_COUNTS:
            raise ValueError("cameras must be 1, 2, or 4")
        if stage_seconds <= 0 or stage_seconds > STAGE_SECONDS:
            raise ValueError("stage_seconds must be within (0, 600]")
        deadline = global_deadline if global_deadline is not None else self.clock() + stage_seconds + SETUP_BUDGET_S
        asset = next(item for item in self.runner.plan["assets"] if item["id"] == clip["asset_id"])
        registered = self.runner.register(asset)
        camera_ids = [f"cam_capacity_{cameras}_{index:02d}_{clip['id'][-8:]}" for index in range(cameras)]
        started = []
        try:
            if self.runner._collector is None:
                self.runner.start_collector(model=model, max_cameras=4, replay_loop=True)
            for index, camera_id in enumerate(camera_ids):
                if self.clock() >= deadline:
                    raise TimeoutError("global capacity budget expired during setup")
                configured = copy.deepcopy(clip); configured["camera_id"] = camera_id; configured["id"] = f"{clip['id']}-capacity-{index}"
                self.runner._start_camera(camera_id, registered.get("id", asset["id"]), configured)
                started.append(camera_id)
            observations: list[dict[str, Any]] = []
            stage_started = self.clock()
            requested_stage_end = stage_started + stage_seconds
            stage_end = min(deadline, requested_stage_end)
            while self.clock() < stage_end:
                row = {"at_s": self.clock(), "resources": _resources(self.runner._collector), "cameras": {}}
                for camera_id in started:
                    collector = _collector(self.runner._api_json("GET", f"/api/cameras/{camera_id}"))
                    metrics = collector.get("metrics") or {}
                    number = lambda key: float(metrics[key]) if isinstance(metrics.get(key), (int, float)) and math.isfinite(metrics[key]) else None
                    row["cameras"][camera_id] = {"state": collector.get("state"), "processed_frames": metrics.get("frames_read"), "dropped_frames": metrics.get("frames_dropped"), "source_pts_s": metrics.get("media_timestamp_s"), "inference_duration_s": number("inference_last_s"), "inference_max_s": number("inference_max_s"), "schedule_lag_s": number("schedule_lag_last_s"), "schedule_lag_max_s": number("schedule_lag_max_s"), "evidence_dropped": metrics.get("evidence_dropped"), "reason": collector.get("reason")}
                observations.append(row)
                self.wait(min(1.0, max(0.0, stage_end - self.clock())))
            progress = {camera_id: bool(observations) and (observations[-1]["cameras"][camera_id]["processed_frames"] or 0) > (observations[0]["cameras"][camera_id]["processed_frames"] or 0) for camera_id in started}
            healthy = {camera_id: bool(observations) and observations[-1]["cameras"][camera_id]["state"] == "running" and observations[-1]["cameras"][camera_id]["source_pts_s"] is not None for camera_id in started}
            stage_finished = self.clock()
            actual_seconds = max(0.0, stage_finished - stage_started)
            truncated = stage_end < requested_stage_end or stage_finished < requested_stage_end
            measurement_complete = stage_seconds == STAGE_SECONDS and not truncated and actual_seconds >= STAGE_SECONDS and all(progress.values()) and all(healthy.values())
            summaries = {camera_id: {"processed_frame_delta": (observations[-1]["cameras"][camera_id]["processed_frames"] or 0) - (observations[0]["cameras"][camera_id]["processed_frames"] or 0), "processed_fps": ((observations[-1]["cameras"][camera_id]["processed_frames"] or 0) - (observations[0]["cameras"][camera_id]["processed_frames"] or 0)) / actual_seconds if actual_seconds > 0 else None, "actual_duration_s": actual_seconds, "inference_duration_s": observations[-1]["cameras"][camera_id]["inference_duration_s"], "inference_max_s": observations[-1]["cameras"][camera_id]["inference_max_s"], "schedule_lag_s": observations[-1]["cameras"][camera_id]["schedule_lag_s"], "schedule_lag_max_s": observations[-1]["cameras"][camera_id]["schedule_lag_max_s"]} for camera_id in started} if observations else {}
            return {"cameras": cameras, "stage_seconds": stage_seconds, "actual_stage_seconds": actual_seconds,
                    "diagnostic_only": stage_seconds != STAGE_SECONDS, "measurement_complete": measurement_complete,
                    "truncated": truncated, "observations": observations, "camera_progress": progress,
                    "camera_healthy": healthy, "camera_summaries": summaries,
                    "completed": not truncated and stage_finished <= deadline}
        finally:
            for camera_id in started:
                self.runner._stop_camera(camera_id)

    def run(self, clip: dict[str, Any], *, model: str = "", stage_seconds: float = STAGE_SECONDS) -> dict[str, Any]:
        started = self.clock(); deadline = started + CAPACITY_BUDGET_S
        reservation = None
        if hasattr(self.runner, "ledger"):
            try:
                reservation = self.runner.ledger.admit("reliability", requested_s=CAPACITY_BUDGET_S,
                                                       config={"model": model, "stages": list(CAPACITY_CAMERA_COUNTS)})
            except QualificationLedgerError as exc:
                raise RuntimeError(str(exc)) from exc
        stages = []
        try:
            self.runner.start_isolated_service()
            # Reserve the maximum admission capacity once; all 1/2/4 stages
            # share this collector rather than inheriting a one-camera limit.
            self.runner.start_collector(model=model, max_cameras=4, replay_loop=True)
            for cameras in CAPACITY_CAMERA_COUNTS:
                stages.append(self.run_stage(clip, cameras=cameras, stage_seconds=stage_seconds, model=model, global_deadline=deadline))
                if self.clock() >= deadline:
                    break
            return {"global_budget_s": CAPACITY_BUDGET_S, "elapsed_s": self.clock() - started, "stages": stages, "capacity_measurement_complete": len(stages) == 3 and [stage["cameras"] for stage in stages] == [1, 2, 4] and all(stage["measurement_complete"] and stage["completed"] for stage in stages), "note": "This records replay processing observations only. It has no capacity acceptance threshold and infers neither detection quality nor recall; short, stalled, unhealthy, or budget-truncated stages are incomplete diagnostics."}
        finally:
            if self.runner._collector is not None:
                self.runner._collector.terminate()
                try: self.runner._collector.wait(timeout=5)
                except subprocess.TimeoutExpired: self.runner._collector.kill()
            self.runner.stop_isolated_service()
            if reservation is not None:
                self.runner.ledger.settle(reservation, elapsed_s=self.clock() - started)
                self.runner.ledger.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run isolated 1/2/4-camera replay capacity stages")
    parser.add_argument("manifest", type=Path); parser.add_argument("--runtime", type=Path, required=True); parser.add_argument("--model", required=True); parser.add_argument("--output", type=Path, required=True); parser.add_argument("--clip-id", required=True); parser.add_argument("--stage-seconds", type=float, default=STAGE_SECONDS); parser.add_argument("--cycle-ledger", type=Path, required=True)
    args = parser.parse_args(argv); plan = _load(args.manifest); clip = next((row for row in plan.get("clips", []) if row.get("id") == args.clip_id), None)
    if not clip: parser.error("clip-id is not in manifest")
    result = CapacityRunner(ReplayRunner(plan, runtime=args.runtime, cycle_ledger_path=args.cycle_ledger)).run(clip, model=args.model, stage_seconds=args.stage_seconds)
    args.output.parent.mkdir(parents=True, exist_ok=True); args.output.write_text(json.dumps(result, indent=2) + "\n"); print(args.output); return 0


if __name__ == "__main__": raise SystemExit(main())
