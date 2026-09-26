import json, tempfile, unittest, copy
from pathlib import Path
from evaluation.export_video_annotations import AnnotationError, build_annotation

class VideoAnnotationTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp()); self.video=self.d/'v.mp4'; self.video.write_bytes(b'video')
    def trace(self, rows):
        p=self.d/'trace.jsonl'; p.write_text(''.join(json.dumps(r)+'\n' for r in rows)); return p
    def row(self,t=0.5):
        return {'source_pts_s':t,'observations':[{'normalized_box':[.1,.2,.3,.4],'track_id':'t1'}], 'tracker_output':[{'track_id':'t1','confidence':.8}], 'crossings':[{'track_id':'t1','line_id':'l1','direction':'a_to_b'}], 'line_decisions':[{'track_id':'t1','decision':'emitted'}], 'unknown':'drop'}
    def test_schema_hash_and_strips_trace_fields(self):
        out=build_annotation(self.trace([self.row()]),self.video,'run',1.0,line_start=[0,0],line_end=[1,1])
        self.assertEqual(out['schema_version'],1); self.assertEqual(len(out['video_sha256']),64)
        self.assertNotIn('unknown',out['frames'][0])
        self.assertEqual(out['events'][0]['label'],'Possible boundary crossing · Review')
    def test_line_decisions_without_crossings_do_not_become_alerts(self):
        row=self.row();del row['crossings'];row['line_decisions'][0]['decision']='same_side'
        result=build_annotation(self.trace([row]),self.video,'r',1)
        self.assertEqual(result['events'],[])
        self.assertEqual(result['frames'][0]['decisions'][0]['reason'],'same_side')

    def test_rejects_pts_and_bounds(self):
        with self.assertRaises(AnnotationError): build_annotation(self.trace([self.row(0.8),self.row(0.2)]),self.video,'r',1)
        with self.assertRaises(AnnotationError): build_annotation(self.trace([self.row()]),self.video,'r',1,expected_start=.9,expected_end=.2)
    def test_public_validator_rejects_missing_event_id_binding_and_negative_pts(self):
        from behavior.video_annotations import validate_annotations
        result=build_annotation(self.trace([self.row()]),self.video,'r',1)
        missing=copy.deepcopy(result);del missing['events'][0]['track_id']
        negative=copy.deepcopy(result);negative['frames'][0]['t']=-.5
        boolean=copy.deepcopy(result);boolean['schema_version']=True
        for malformed in (missing,negative,boolean):
            with self.assertRaises(ValueError):validate_annotations(malformed)

    def test_rejects_large_trace(self):
        p=self.d/'big'; p.write_bytes(b'x'*(64*1024*1024+1))
        with self.assertRaises(AnnotationError): build_annotation(p,self.video,'r',1)
if __name__=='__main__': unittest.main()
