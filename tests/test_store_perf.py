import importlib.util
import tempfile
import threading
import time
import unittest
from pathlib import Path

from behavior import BehaviorWorker, Store
from behavior.common import job_row, utcnow, video_row


class StoreThreadLocalTests(unittest.TestCase):
    def test_two_threads_write_and_read(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d))
            conns = {}

            def work(name):
                store.run("INSERT INTO camera_sources (camera_id,created_at) VALUES (?,?)", (name, "t"))
                conns[name] = store._tc()
                assert store.one("SELECT camera_id FROM camera_sources WHERE camera_id=?", (name,))

            threads = [threading.Thread(target=work, args=(n,)) for n in ("a", "b")]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(len(store.all("SELECT * FROM camera_sources")), 2)
            self.assertIsNot(conns["a"], conns["b"])
            self.assertIs(store._tc(), store._tc())
            store.close()

    def test_failed_write_rolls_back(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d))
            store.run("INSERT INTO camera_sources (camera_id,created_at) VALUES ('a','t')")
            with self.assertRaises(Exception):
                store.run("INSERT INTO camera_sources (camera_id,created_at) VALUES ('a','t')")
            store.run("INSERT INTO camera_sources (camera_id,created_at) VALUES ('b','t')")
            self.assertEqual(store.one("SELECT count(*) FROM camera_sources")[0], 2)
            store.close()


class WorkerWakeTests(unittest.TestCase):
    def test_worker_wakes_on_enqueue_without_poll(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d))
            worker = BehaviorWorker(store, analyzer=object())
            picked = threading.Event()
            worker.run_job = lambda jid: (store.run("UPDATE jobs SET status='done' WHERE id=?", (jid,)), picked.set())
            worker.start()
            time.sleep(0.3)  # let the loop settle into its wait
            now = utcnow()
            store.insert("videos", video_row("v1", "n", now, duration=1, status="queued", path="p", frame_path="f"))
            start = time.perf_counter()
            store.insert("jobs", job_row("j1", "v1", now))
            self.assertTrue(picked.wait(1.5))  # fallback poll is 2 s, so this proves the event
            self.assertLess(time.perf_counter() - start, 1.5)
            worker.stop_event.set()
            store.job_event.set()


class ComputeCheckImportTests(unittest.TestCase):
    def test_imports_without_main(self):
        path = Path(__file__).resolve().parents[1] / "scripts" / "compute-check.py"
        spec = importlib.util.spec_from_file_location("compute_check", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.check) and callable(module.query_vlm))


if __name__ == "__main__":
    unittest.main()
