import tempfile
import unittest
from pathlib import Path
from flask import Flask
from behavior import Store
from behavior.fence_setup import register_fence_setup

class Analyzer:
    def __init__(self, regions): self.regions = regions; self.calls = 0
    def suggest_scene(self, frame): self.calls += 1; return self.regions
class Worker:
    def __init__(self, regions):
        import threading
        self.analyzer = Analyzer(regions); self.model_lock = threading.Lock()

class FenceSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.store = Store(Path(self.tmp.name))
        self.store.boundary_ensure_camera("cam_test_camera")
        self.store.run("INSERT INTO boundary_view_revisions VALUES (?,?,?,?,?,?,?,?)", ("v1","cam_test_camera",1,str(Path(self.tmp.name) / "frame.jpg"),"[]","proposed","2026-01-01T00:00:00Z",None))
        self.store.run("INSERT INTO boundary_source_references VALUES (?,?,?,?)", ("revision","v1","rtsp",None))
        self.store.run("UPDATE boundary_cameras SET source_kind='rtsp',replay_asset_id=NULL WHERE camera_id='cam_test_camera'")
        Path(str(Path(self.tmp.name) / "frame.jpg")).write_bytes(b"x")
        self.app = Flask(__name__); self.worker = Worker([]); register_fence_setup(self.app, self.store, self.worker); self.client = self.app.test_client()
    def tearDown(self): self.tmp.cleanup(); Path(str(Path(self.tmp.name) / "frame.jpg")).unlink(missing_ok=True)
    def test_suggest_does_not_fabricate_semantics_or_start_collector(self):
        self.worker.analyzer.regions = [{"id":"f","label":"Fence","kind":"fence","points":[[.1,.1],[.8,.1],[.8,.7],[.1,.7]]}, {"kind":"fence","points":[[0,0],[1,0]]}]
        result = self.client.post('/api/cameras/cam_test_camera/fences/suggest')
        self.assertEqual(result.status_code, 200); fence = result.json["fences"][0]
        self.assertNotIn("protected_side", fence); self.assertNotIn("direction", fence)
        self.assertEqual(self.store.one("SELECT desired_state FROM boundary_cameras WHERE camera_id='cam_test_camera'")[0], "stopped")
    def test_propose_rejects_invalid_and_stale_reference(self):
        body = {"reference_revision_id":"v1", "fences":[{"id":"f","label":"F","quad":[[.1,.1],[.8,.1],[.8,.7],[.1,.7]],"protected_side":[.05,.4],"direction":"either"}]}
        self.assertEqual(self.client.post('/api/cameras/cam_test_camera/fences/propose', json={**body,"fences":[{**body['fences'][0],"quad":[[0,0],[1,1],[0,1],[1,0]]}]}).status_code, 400)
        self.assertEqual(self.client.post('/api/cameras/cam_test_camera/fences/propose', json={**body,"reference_revision_id":"old"}).status_code, 404)
        self.assertEqual(self.client.post('/api/cameras/cam_test_camera/fences/propose', json=[]).status_code, 400)
        self.assertEqual(self.client.post('/api/cameras/cam_test_camera/fences/suggest', json=[]).status_code, 400)
    def test_fence_only_approval_makes_latest_parent_current(self):
        body = {"reference_revision_id":"v1", "fences":[{"id":"f","label":"F","quad":[[.1,.1],[.8,.1],[.8,.7],[.1,.7]],"protected_side":[.05,.4],"direction":"either"}]}
        proposal = self.client.post('/api/cameras/cam_test_camera/fences/propose', json=body).json
        result = self.client.post('/api/cameras/cam_test_camera/fences/%s/approve' % proposal['id'])
        self.assertEqual(result.status_code, 200)
        cam_test_camera = self.store.one("SELECT active_revision_id,calibration_state,desired_state FROM boundary_cameras WHERE camera_id='cam_test_camera'")
        self.assertEqual(tuple(cam_test_camera), ('v1','calibrated','stopped'))

    def test_approval_rejects_changed_source_and_newer_view(self):
        body = {"reference_revision_id":"v1", "fences":[{"id":"f","label":"F","quad":[[.1,.1],[.8,.1],[.8,.7],[.1,.7]],"protected_side":[.05,.4],"direction":"either"}]}
        ident = self.client.post('/api/cameras/cam_test_camera/fences/propose',json=body).json['id']
        url='/api/cameras/cam_test_camera/fences/'+ident+'/approve'
        self.store.run("UPDATE boundary_cameras SET source_kind='replay',replay_asset_id='different'")
        self.assertEqual(self.client.post(url).status_code,409)
        self.store.run("UPDATE boundary_cameras SET source_kind='rtsp',replay_asset_id=NULL")
        self.store.run("INSERT INTO boundary_view_revisions VALUES (?,?,?,?,?,?,?,?)",('v2','cam_test_camera',2,str(Path(self.tmp.name)/'frame.jpg'),'[]','proposed','2026-01-02T00:00:00Z',None))
        self.assertEqual(self.client.post(url).status_code,409)
        self.assertEqual(self.store.one('SELECT status FROM boundary_fence_revisions WHERE id=?',(ident,))[0],'proposed')
        self.assertEqual(self.store.one('SELECT desired_state FROM boundary_cameras')[0],'stopped')

if __name__ == '__main__': unittest.main()
