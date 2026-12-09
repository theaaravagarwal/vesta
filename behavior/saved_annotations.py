"""Explicit, queued tracking replay for saved videos; never changes old events."""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, abort, jsonify, render_template

from .replay_source import sha256_file


def annotation_path(store, vid):
    return store.root / 'annotations' / (hashlib.sha256(vid.encode()).hexdigest() + '.json')


FACE_SAMPLES = 5
# Non-match states, most informative first: a face was found and compared (person),
# then a face was found but too small to compare, then no face was found.
_FACE_ORDER = ('person', 'face too small', 'face not visible')


def face_state_for(results):
    """Collapse per-frame match() results into one track state.

    Staff match only when at least min(2, n) sampled frames agree on the same name;
    otherwise the most informative non-match state. Returns (state, staff_name|None).
    """
    names = [r['name'] for r in results if r.get('state') == 'staff match (advisory)' and r.get('name')]
    if names:
        name = max(set(names), key=names.count)
        if names.count(name) >= min(2, len(results)):
            return 'staff match (advisory)', name
    seen = {r.get('state') for r in results}
    return next((s for s in _FACE_ORDER if s in seen), 'person'), None


def face_matcher(store, model_dir='runtime/models'):
    """A Faces.match callable, or None when matching is off. Never downloads weights."""
    from .faces import MODELS, Faces
    faces = Faces(store, model_dir)
    if faces.threshold() is None or not store.staff_face_embeddings():
        return None
    if not all((Path(model_dir) / name).is_file() for name in MODELS):
        return None
    return faces.match


def track_saved_video(path, duration, cancelled, progress, matcher=None):
    import cv2
    from ultralytics import YOLO
    model_path = Path(os.getenv('BEHAVIOR_YOLO_MODEL', str(Path(__file__).resolve().parent.parent / 'person-detect/yolo26s.pt')))
    if not model_path.is_file():
        raise ValueError('Configured person model is unavailable')
    model = YOLO(str(model_path))
    cap = cv2.VideoCapture(str(path))
    frames, next_sample, previous = [], 0., -1.
    samples = {}  # track id -> [(box area, person crop)], the FACE_SAMPLES largest
    started = time.monotonic()
    try:
        while True:
            if cancelled():
                raise InterruptedError('Annotated replay cancelled')
            if time.monotonic() - started > 1800:
                raise TimeoutError('Annotated replay exceeded its 30 minute limit')
            ok, image = cap.read()
            if not ok:
                break
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if previous >= 0 and t <= previous:
                # MEVA .avi reports 0 on its last frame(s): drop a stuck tail, but a later good stamp is a real fault
                while cap.grab():
                    if cap.get(cv2.CAP_PROP_POS_MSEC) / 1000 > previous:
                        raise ValueError('Source timestamps are unavailable or not increasing')
                break
            if not math.isfinite(t) or t < 0 or t <= previous:
                raise ValueError('Source timestamps are unavailable or not increasing')
            previous = t
            if t + .001 < next_sample:
                continue
            next_sample = t + .2
            result = model.track(image, persist=True, classes=[0], tracker='bytetrack.yaml', verbose=False,
                                 device=os.getenv('BEHAVIOR_YOLO_DEVICE', '0'))[0]
            tracks = []
            if result.boxes is not None and result.boxes.id is not None:
                for ident, box, confidence in zip(result.boxes.id.tolist(), result.boxes.xyxyn.tolist(), result.boxes.conf.tolist()):
                    tracks.append({'id':str(int(ident)), 'box':[max(0.,min(1.,float(v))) for v in box],
                                   'confidence':float(confidence), 'decision':None})
                    if matcher:
                        h, w = image.shape[:2]
                        x1, y1, x2, y2 = (int(v) for v in (box[0]*w, box[1]*h, box[2]*w, box[3]*h))
                        kept = samples.setdefault(tracks[-1]['id'], [])
                        area = (x2 - x1) * (y2 - y1)
                        if area > 0 and (len(kept) < FACE_SAMPLES or area > min(k[0] for k in kept)):
                            kept.append((area, image[y1:y2, x1:x2].copy()))
                            kept.sort(key=lambda k: -k[0])
                            del kept[FACE_SAMPLES:]
            frames.append({'t':t,'tracks':tracks,'decisions':[]})
            progress(min(95, int(t / duration * 95)))
            if len(frames) > 18000:
                raise ValueError('Annotated replay exceeds the sample limit')
    finally:
        cap.release()
    if not frames:
        raise ValueError('No frames decoded')
    states = {}
    for tid, kept in samples.items():
        results = []
        for _, crop in kept:
            try:
                results.append(matcher(crop, (0, 0, crop.shape[1], crop.shape[0])))
            except Exception:  # fail closed: no match, head stays blurred
                results.append({'state': 'person'})
        states[tid] = face_state_for(results)
    for frame in frames:
        for track in frame['tracks']:
            state, name = states.get(track['id'], ('person', None))
            track['face_state'], track['staff_match'] = state, name is not None
            if name:
                track['staff_name'] = name
    return frames


def run_annotation_job(worker, job):
    from .video_annotations import validate_annotations
    v = worker.store.one('SELECT * FROM videos WHERE id=?', (job['video_id'],))
    if not v or not Path(v['path']).is_file():
        raise ValueError('Saved source video is unavailable')
    path, duration = Path(v['path']), float(v['duration_s'] or 0)
    if not 0 < duration <= 3600:
        raise ValueError('Annotated replay requires a saved clip of at most one hour')
    source_hash = sha256_file(path)
    with worker.model_lock:
        frames = track_saved_video(path, duration, lambda:worker.cancelled(job['id']),
                                   lambda p:worker.setjob(job['id'],stage='tracking',progress=p),
                                   matcher=face_matcher(worker.store))
    if worker.cancelled(job['id']):
        raise InterruptedError('Annotated replay cancelled')
    # Existing event track IDs belong to a different inference run. Do not attach
    # those labels to the newly generated tracks, or imply this replay found them.
    artifact = {'schema_version':1,'video_sha256':source_hash,'run_id':job['id'],'duration_s':duration,
                'frames':frames,'events':[],'geometry':{'lines':[],'fences':[]}}
    artifact = validate_annotations(artifact)
    if sha256_file(path) != source_hash:
        raise ValueError('Saved source changed while annotations were generated')
    target = annotation_path(worker.store, v['id'])
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix('.tmp')
    encoded = json.dumps(artifact,separators=(',',':')).encode()
    if len(encoded) > 16 * 1024 * 1024:
        raise ValueError('Annotation artifact exceeds 16 MiB')
    temporary.write_bytes(encoded)
    temporary.replace(target)
    worker.setjob(job['id'],status='done',stage='done',progress=100,error=None)


def register_saved_annotations(app, store):
    bp = Blueprint('saved_annotations', __name__)

    @bp.get('/videos/<vid>/inspect')
    def inspect_video(vid):
        v=store.one('SELECT * FROM videos WHERE id=?', (vid,))
        if not v or v['status']=='evicted': abort(404)
        return render_template('annotated_review.html', video=dict(v))

    @bp.get('/api/videos/<vid>/annotations')
    def annotations(vid):
        from .video_annotations import validate_annotations
        v=store.one('SELECT * FROM videos WHERE id=?', (vid,))
        if not v or v['status']=='evicted' or not Path(v['path']).is_file(): abort(404)
        p=annotation_path(store,vid)
        if not p.is_file(): abort(404)
        if p.stat().st_size > 16*1024*1024: abort(422)
        try:
            artifact=validate_annotations(json.loads(p.read_text()))
            if artifact['video_sha256'] != sha256_file(v['path']): abort(409)
        except (ValueError, TypeError, KeyError): abort(422)
        return jsonify(artifact)

    @bp.get('/api/videos/<vid>/annotation-job')
    def annotation_job(vid):
        if not store.one('SELECT 1 FROM videos WHERE id=?',(vid,)): abort(404)
        j=store.one("SELECT * FROM jobs WHERE video_id=? AND type='annotations' ORDER BY created_at DESC LIMIT 1",(vid,))
        return jsonify({'job': store.job(j) if j else None})

    @bp.post('/api/videos/<vid>/annotations/replay')
    def replay(vid):
        with store.lock:
            v=store.one('SELECT * FROM videos WHERE id=?',(vid,))
            if not v or v['status']=='evicted' or not Path(v['path']).is_file(): abort(404)
            if v['status'] in ('queued','processing'): return jsonify(error='Wait for current analysis to finish'),409
            if not v['duration_s'] or not 0 < float(v['duration_s']) <= 3600: return jsonify(error='Clip must be at most one hour'),422
            existing=store.one("SELECT * FROM jobs WHERE video_id=? AND status IN ('queued','processing')",(vid,))
            if existing: return jsonify(error='This video already has an active job'),409
            if store.one("SELECT count(*) AS n FROM jobs WHERE status IN ('queued','processing') AND kind<>'enrich'")['n']>=8:
                return jsonify(error='Analysis queue is full'),429
            now=datetime.now(timezone.utc).isoformat();jid=uuid.uuid4().hex
            store.run('INSERT INTO jobs (id,video_id,type,status,progress,stage,error,created_at,updated_at,cancelled) VALUES (?,?,?,?,?,?,?,?,?,?)',(jid,vid,'annotations','queued',0,'queued',None,now,now,0))
        return jsonify({'job':store.job(store.one('SELECT * FROM jobs WHERE id=?',(jid,)))}),202

    app.register_blueprint(bp)
