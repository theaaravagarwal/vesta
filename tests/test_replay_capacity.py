import unittest

from evaluation.replay_capacity import CapacityRunner


class FakeCollector:
    pid = 1
    def terminate(self): pass
    def wait(self, timeout=None): pass


class FakeRunner:
    def __init__(self): self.plan = {"assets":[{"id":"replay_fixture01"}]}; self._collector = None; self.frames = 0; self.stopped = []
    def register(self, asset): return asset
    def start_collector(self, **kwargs): self._collector = FakeCollector(); self.loop = kwargs["replay_loop"]; self.max_cameras = kwargs["max_cameras"]
    def _start_camera(self, camera_id, asset_id, clip): pass
    def _api_json(self, method, path): self.frames += 1; return {"camera":{"collector":{"state":"running", "metrics":{"frames_read":self.frames, "frames_dropped":0, "media_timestamp_s":self.frames / 10, "evidence_dropped":0}}}}
    def _stop_camera(self, camera_id): self.stopped.append(camera_id)
    def start_isolated_service(self): pass
    def stop_isolated_service(self): pass


class StalledRunner(FakeRunner):
    def _api_json(self, method, path):
        self.frames += 1
        frame = 0 if "_00_" in path else self.frames
        return {"camera":{"collector":{"state":"running", "metrics":{"frames_read":frame, "frames_dropped":0, "media_timestamp_s":frame / 10, "evidence_dropped":0}}}}


class MetricRunner(FakeRunner):
    def _api_json(self, method, path):
        self.frames += 1
        return {"camera":{"collector":{"state":"running", "metrics":{"frames_read":self.frames, "frames_dropped":0, "media_timestamp_s":self.frames / 10, "evidence_dropped":0, "inference_last_s":.12, "inference_max_s":.3, "schedule_lag_last_s":.04, "schedule_lag_max_s":.08}}}}


class ReplayCapacityTests(unittest.TestCase):
    def test_short_stage_is_diagnostic_uses_one_looping_collector_and_all_cameras_progress(self):
        now = [0.0]
        def wait(seconds): now[0] += seconds
        runner = FakeRunner(); result = CapacityRunner(runner, clock=lambda: now[0], wait=wait).run_stage({"id":"clip_fixture", "asset_id":"replay_fixture01"}, cameras=2, stage_seconds=2)
        self.assertTrue(runner.loop); self.assertTrue(result["diagnostic_only"]); self.assertFalse(result["measurement_complete"])
        self.assertTrue(all(result["camera_progress"].values())); self.assertEqual(len(runner.stopped), 2)

    def test_rejects_unbounded_stage(self):
        with self.assertRaises(ValueError): CapacityRunner(FakeRunner()).run_stage({"id":"clip_fixture", "asset_id":"replay_fixture01"}, cameras=1, stage_seconds=601)

    def test_one_stalled_source_does_not_hide_other_camera_progress(self):
        now = [0.0]
        runner = StalledRunner()
        result = CapacityRunner(runner, clock=lambda: now[0], wait=lambda seconds: now.__setitem__(0, now[0] + seconds)).run_stage({"id":"clip_fixture", "asset_id":"replay_fixture01"}, cameras=2, stage_seconds=2)
        progress = list(result["camera_progress"].values())
        self.assertEqual(progress.count(False), 1)
        self.assertEqual(progress.count(True), 1)

    def test_full_length_stalled_stage_cannot_claim_capacity(self):
        now = [0.0]
        runner = StalledRunner()
        result = CapacityRunner(runner, clock=lambda: now[0], wait=lambda seconds: now.__setitem__(0, now[0] + seconds)).run_stage({"id":"clip_fixture", "asset_id":"replay_fixture01"}, cameras=2, stage_seconds=600)
        self.assertFalse(result["measurement_complete"])

    def test_run_starts_shared_collector_at_four_cameras_before_all_stages(self):
        now = [0.0]
        runner = FakeRunner()
        result = CapacityRunner(runner, clock=lambda: now[0], wait=lambda seconds: now.__setitem__(0, now[0] + seconds)).run({"id":"clip_fixture", "asset_id":"replay_fixture01"}, stage_seconds=1)
        self.assertEqual(runner.loop, True)
        self.assertEqual(runner.max_cameras, 4)
        self.assertFalse(result["capacity_measurement_complete"])

    def test_collector_duration_and_schedule_lag_contract_is_recorded(self):
        now = [0.0]
        result = CapacityRunner(MetricRunner(), clock=lambda: now[0], wait=lambda seconds: now.__setitem__(0, now[0] + seconds)).run_stage({"id":"clip_fixture", "asset_id":"replay_fixture01"}, cameras=1, stage_seconds=2)
        summary = next(iter(result["camera_summaries"].values()))
        self.assertEqual(summary["inference_duration_s"], .12)
        self.assertEqual(summary["schedule_lag_s"], .04)

    def test_global_deadline_reports_actual_stage_duration_and_truncation(self):
        now = [0.0]
        result = CapacityRunner(FakeRunner(), clock=lambda: now[0], wait=lambda seconds: now.__setitem__(0, now[0] + seconds)).run_stage(
            {"id":"clip_fixture", "asset_id":"replay_fixture01"}, cameras=1, stage_seconds=2, global_deadline=1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["actual_stage_seconds"], 1)
        self.assertFalse(result["completed"])


if __name__ == "__main__": unittest.main()
