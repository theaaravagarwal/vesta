import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_defaults  # noqa: F401  (dev auth bypass + same-origin test client)
from behavior import create_app
from behavior.saved_annotations import annotation_path


class _Cap:
    """Fake capture: 3 frames, then the final frame reports t=0 (MEVA .avi) or, mid-stream, a backwards step."""
    def __init__(self, stamps): self.stamps, self.i = stamps, 0
    def read(self):
        self.i += 1; return self.i <= len(self.stamps), object()
    def grab(self): return self.read()[0]
    def get(self, prop): return self.stamps[self.i - 1] * 1000
    def release(self): pass


class _Model:
    def __init__(self, *_): pass
    def track(self, *a, **k):
        class R: boxes = None
        return [R()]


class TrackSavedVideoTests(unittest.TestCase):
    def run_track(self, stamps):
        import sys
        import types
        import cv2
        from behavior.saved_annotations import track_saved_video
        pt = Path(tempfile.mkdtemp()) / 'm.pt'; pt.write_bytes(b'x')
        with patch.dict(sys.modules, {'ultralytics': types.SimpleNamespace(YOLO=_Model)}), \
             patch.dict('os.environ', {'BEHAVIOR_YOLO_MODEL': str(pt)}), \
             patch.object(cv2, 'VideoCapture', lambda p: _Cap(stamps)):
            return track_saved_video('x.avi', 10, lambda: False, lambda p: None)

    def test_zero_timestamp_on_last_frame_keeps_the_clip(self):
        self.assertEqual([f['t'] for f in self.run_track([0.0, 0.2, 0.4, 0.0, 0.0])], [0.0, 0.2, 0.4])

    def test_non_monotonic_timestamp_mid_stream_still_fails(self):
        with self.assertRaises(ValueError): self.run_track([0.0, 0.4, 0.2, 0.6])


class SavedAnnotationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.app=create_app({'BEHAVIOR_RUNTIME':Path(self.tmp.name),'BEHAVIOR_START_WORKER':False})
        self.client=self.app.test_client();self.store=self.app.config['BEHAVIOR_STORE'];self.worker=self.app.config['BEHAVIOR_WORKER']
        self.path=self.store.media/'example.mp4';self.path.write_bytes(b'public-test-video')
        self.store.run('INSERT INTO videos(id,name,path,duration_s,status) VALUES (?,?,?,?,?)',('example','Example',str(self.path),5,'done'))

    def test_explicit_queue_deduplicates_and_does_not_change_video(self):
        self.assertEqual(self.client.get('/api/videos/example/annotations').status_code,404)
        r=self.client.post('/api/videos/example/annotations/replay');self.assertEqual(r.status_code,202)
        self.assertEqual(self.client.post('/api/videos/example/annotations/replay').status_code,409)
        self.assertEqual(self.store.one('SELECT status FROM videos')['status'],'done')
        self.assertEqual(self.client.post('/api/videos/missing/annotations/replay').status_code,404)

    def test_worker_publishes_hash_bound_tracking_without_inheriting_old_events(self):
        jid=self.client.post('/api/videos/example/annotations/replay').json['job']['id']
        frames=[{'t':0.,'tracks':[{'id':'1','box':[.1,.1,.2,.3],'confidence':.8,'decision':None}],'decisions':[]}]
        with patch('behavior.saved_annotations.track_saved_video',return_value=frames): self.worker.run_job(jid)
        r=self.client.get('/api/videos/example/annotations');self.assertEqual(r.status_code,200)
        self.assertEqual(r.json['events'],[]);self.assertEqual(r.json['video_sha256'],hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.path.write_bytes(b'changed');self.assertEqual(self.client.get('/api/videos/example/annotations').status_code,409)

    def test_tracking_failure_preserves_source_status_and_records_job_error(self):
        jid=self.client.post('/api/videos/example/annotations/replay').json['job']['id']
        with patch('behavior.saved_annotations.track_saved_video',side_effect=RuntimeError('decoder failed')): self.worker.run_job(jid)
        self.assertEqual(self.store.one('SELECT status FROM videos')['status'],'done')
        self.assertEqual(self.client.get('/api/videos/example/annotation-job').json['job']['status'],'error')
        self.assertFalse(annotation_path(self.store,'example').exists())

    def test_inspect_page_and_missing_media(self):
        r=self.client.get('/videos/example/inspect');self.assertEqual(r.status_code,200)
        self.assertIn(b'data-annotated-player',r.data)
        self.path.unlink();self.assertEqual(self.client.post('/api/videos/example/annotations/replay').status_code,404)
