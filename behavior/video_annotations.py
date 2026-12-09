"""Validation and public sanitization for video annotation artifacts."""
from __future__ import annotations
from typing import Any
import re

from evaluation.replay_scoring import _finite

def _text(v): return isinstance(v,str)
def _point(v): return isinstance(v,list) and len(v)==2 and all(_finite(x) for x in v)
def validate_annotations(value: Any) -> dict[str, Any]:
    if not isinstance(value,dict) or type(value.get('schema_version')) is not int or value.get('schema_version') != 1: raise ValueError('invalid annotation schema')
    if not isinstance(value.get('video_sha256'),str) or not re.fullmatch(r'[0-9a-fA-F]{64}', value['video_sha256']): raise ValueError('invalid video hash')
    if not _text(value.get('run_id')) or not value['run_id'] or not _finite(value.get('duration_s')) or value['duration_s'] < 0: raise ValueError('invalid annotation metadata')
    frames=value.get('frames'); events=value.get('events'); geometry=value.get('geometry')
    if not isinstance(frames,list) or not isinstance(events,list) or not isinstance(geometry,dict): raise ValueError('invalid annotation collections')
    clean_frames=[]; previous_t=-1.0
    for frame in frames:
        if not isinstance(frame,dict) or not _finite(frame.get('t')) or frame['t'] < 0 or not previous_t < frame['t'] <= value['duration_s'] or not isinstance(frame.get('tracks'),list) or not isinstance(frame.get('decisions'),list): raise ValueError('invalid frame')
        previous_t=frame['t']; ids=set()
        tracks=[]
        for tr in frame['tracks']:
            if not isinstance(tr,dict) or not _text(tr.get('id')) or tr['id'] in ids or not isinstance(tr.get('box'),list) or len(tr['box']) != 4 or not all(_finite(x) for x in tr['box']) or not (0 <= tr['box'][0] <= tr['box'][2] <= 1 and 0 <= tr['box'][1] <= tr['box'][3] <= 1): raise ValueError('invalid track')
            ids.add(tr['id'])
            conf=tr.get('confidence');
            if conf is not None and (not _finite(conf) or not 0 <= conf <= 1): raise ValueError('invalid confidence')
            decision=tr.get('decision');
            if decision is not None and not _text(decision): raise ValueError('invalid decision')
            fs=tr.get('face_state','person'); staff=tr.get('staff_match') is True and fs=='staff match (advisory)' and _text(tr.get('staff_name'))
            if fs not in {'staff match (advisory)','person','face too small','face not visible'}: raise ValueError('invalid face state')
            t={'id':tr['id'],'box':[float(x) for x in tr['box']], 'confidence':float(conf) if conf is not None else None,'decision':decision,
               'face_state':fs if staff or fs!='staff match (advisory)' else 'person','staff_match':bool(staff)}
            if staff: t['staff_name']=tr['staff_name']
            tracks.append(t)
        decisions=[]
        for d in frame['decisions']:
            if not isinstance(d,dict) or not _text(d.get('track_id')) or not _text(d.get('reason')): raise ValueError('invalid decision')
            decisions.append({'track_id':d['track_id'],'reason':d['reason']})
        clean_frames.append({'t':float(frame['t']),'tracks':tracks,'decisions':decisions})
    clean_events=[]; event_ids=set()
    for e in events:
        if not isinstance(e,dict) or 'track_id' not in e or not _text(e.get('id')) or e['id'] in event_ids or not _finite(e.get('t')) or not _finite(e.get('end_t')) or not 0 <= e['t'] <= e['end_t'] <= value['duration_s'] or not _text(e.get('label')) or e.get('kind') not in {'detected','expected','suppressed'} or not _text(e.get('reason')): raise ValueError('invalid event')
        event_ids.add(e['id'])
        if e.get('track_id') is not None and not _text(e.get('track_id')): raise ValueError('invalid event track')
        clean_events.append({k:e[k] for k in ('id','t','end_t','track_id','label','kind','reason')})
    lines=geometry.get('lines',[]); fences=geometry.get('fences',[])
    if not isinstance(lines,list) or not isinstance(fences,list) or fences: raise ValueError('invalid geometry')
    clean_lines=[]
    for line in lines:
        if not isinstance(line,dict) or not _point(line.get('start')) or not _point(line.get('end')) or line['start'] == line['end'] or not _text(line.get('label')): raise ValueError('invalid line')
        if not all(0 <= x <= 1 for x in line['start'] + line['end']): raise ValueError('invalid line')
        clean_lines.append({'start':[float(x) for x in line['start']], 'end':[float(x) for x in line['end']], 'label':line['label']})
    return {'schema_version':1,'video_sha256':value['video_sha256'],'run_id':value['run_id'],'duration_s':float(value['duration_s']),'frames':clean_frames,'events':clean_events,'geometry':{'lines':clean_lines,'fences':[]}}

def sanitize_annotation(value: Any) -> dict[str, Any] | None:
    try: return validate_annotations(value)
    except ValueError: return None
