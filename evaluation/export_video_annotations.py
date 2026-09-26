"""Export bounded, trace-derived video annotation artifacts."""
from __future__ import annotations
import argparse, hashlib, json, math
from pathlib import Path
from typing import Any, Iterable

TRACE_LIMIT = 64 * 1024 * 1024
ARTIFACT_LIMIT = 16 * 1024 * 1024

class AnnotationError(ValueError): pass

def _num(x):
    return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)
def _str(x): return isinstance(x,str) and bool(x)
def _box(x):
    if not isinstance(x,list) or len(x)!=4 or not all(_num(v) for v in x): raise AnnotationError("invalid normalized_box")
    if not (0<=x[0]<=x[2]<=1 and 0<=x[1]<=x[3]<=1): raise AnnotationError("invalid box bounds")
    return [float(v) for v in x]
def _read_trace(path: Path) -> list[dict[str,Any]]:
    if path.stat().st_size > TRACE_LIMIT: raise AnnotationError("trace exceeds 64 MiB")
    rows=[]
    with path.open("rb") as f:
        total=0
        for raw in f:
            total += len(raw)
            if total > TRACE_LIMIT: raise AnnotationError("trace exceeds 64 MiB")
            if not raw.strip(): continue
            try: row=json.loads(raw)
            except json.JSONDecodeError as e: raise AnnotationError("invalid trace JSONL") from e
            if not isinstance(row,dict): raise AnnotationError("trace rows must be objects")
            rows.append(row)
    return rows

def _track(obs, confidence_by_id):
    if not isinstance(obs,dict): raise AnnotationError("invalid observation")
    box=_box(obs.get("normalized_box"))
    tid=obs.get("track_id")
    if not _str(tid): raise AnnotationError("missing track id")
    conf=confidence_by_id.get(tid)
    if conf is not None and not _num(conf): raise AnnotationError("invalid confidence")
    return {"id":tid,"box":box,"confidence":float(conf) if conf is not None else None,"decision":None}

def _crossings(row):
    vals=row.get("crossings", [])
    if vals is None: return []
    if not isinstance(vals,list): raise AnnotationError("invalid line decisions")
    out=[]
    for item in vals:
        if not isinstance(item,dict): raise AnnotationError("invalid crossing")
        tid=item.get("track_id")
        if not _str(tid): raise AnnotationError("invalid crossing")
        reason=item.get("reason", "")
        if not isinstance(reason,str): reason = str(item.get("direction", ""))
        out.append((tid,reason))
    return out

def build_annotation(trace: Path, video: Path, run_id: str, duration_s: float, *, line_start=None, line_end=None, expected_start=None, expected_end=None) -> dict[str,Any]:
    if not _str(run_id) or not _num(duration_s) or duration_s < 0: raise AnnotationError("invalid run or duration")
    if not video.is_file(): raise AnnotationError("video is missing")
    rows=_read_trace(trace); frames=[]; events=[]; last=-1.0
    for row in rows:
        t=row.get("source_pts_s")
        if not _num(t) or t < 0 or t > duration_s or t <= last: raise AnnotationError("invalid or out-of-order PTS")
        last=float(t)
        obs=row.get("observations", [])
        if not isinstance(obs,list): raise AnnotationError("invalid observations")
        tracker=row.get("tracker_output", [])
        if not isinstance(tracker,list): raise AnnotationError("invalid tracker output")
        confidence_by_id={x.get("track_id"):x.get("confidence") for x in tracker if isinstance(x,dict) and _str(x.get("track_id"))}
        tracks=[_track(o, confidence_by_id) for o in obs]
        decisions=[]
        for decision in row.get("line_decisions", []):
            if not isinstance(decision,dict) or not _str(decision.get("track_id")) or not _str(decision.get("decision")): raise AnnotationError("invalid line decision")
            decisions.append({"track_id":decision["track_id"],"reason":decision["decision"]})
            for track in tracks:
                if track["id"] == decision["track_id"]: track["decision"] = decision["decision"]
        for tid,reason in _crossings(row):
            events.append({"id":f"crossing-{len(events)+1}","t":float(t),"end_t":min(float(duration_s),float(t)+2.0),"track_id":tid,"label":"Possible boundary crossing · Review","kind":"detected","reason":reason})
        frames.append({"t":float(t),"tracks":tracks,"decisions":decisions})
    geometry={"lines":[],"fences":[]}
    if line_start is not None or line_end is not None:
        if not (_point(line_start) and _point(line_end)): raise AnnotationError("invalid line geometry")
        geometry["lines"].append({"start":[float(x) for x in line_start],"end":[float(x) for x in line_end],"label":"Boundary line"})
    if expected_start is not None or expected_end is not None:
        if not (_num(expected_start) and _num(expected_end) and 0<=expected_start<=expected_end<=duration_s): raise AnnotationError("invalid expected bounds")
        events.append({"id":"expected-1","t":float(expected_start),"end_t":float(expected_end),"track_id":None,"label":"Expected boundary crossing","kind":"expected","reason":"operator-reviewed marker"})
    digest=hashlib.sha256();
    with video.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""): digest.update(chunk)
    result={"schema_version":1,"video_sha256":digest.hexdigest(),"run_id":run_id,"duration_s":float(duration_s),"frames":frames,"events":events,"geometry":geometry}
    encoded=json.dumps(result,separators=(",",":"),ensure_ascii=False).encode()
    if len(encoded)>ARTIFACT_LIMIT: raise AnnotationError("artifact exceeds 16 MiB")
    return result

def _point(x): return isinstance(x,(list,tuple)) and len(x)==2 and all(_num(v) and 0<=v<=1 for v in x)
def export_video_annotations(trace: Path, video: Path, run_id: str, duration_s: float, output: Path, **kwargs):
    result=build_annotation(trace, video, run_id, duration_s, **kwargs); out=Path(output); out.parent.mkdir(parents=True,exist_ok=True); out.write_text(json.dumps(result,separators=(",",":"),ensure_ascii=False)+"\n"); return result

def main():
    p=argparse.ArgumentParser(); p.add_argument("--trace",type=Path,required=True); p.add_argument("--video",type=Path,required=True); p.add_argument("--run-id",required=True); p.add_argument("--duration",type=float,required=True); p.add_argument("--output",type=Path,required=True); p.add_argument("--line-start",nargs=2,type=float); p.add_argument("--line-end",nargs=2,type=float); p.add_argument("--expected-start",type=float); p.add_argument("--expected-end",type=float)
    a=p.parse_args(); result=build_annotation(a.trace,a.video,a.run_id,a.duration,line_start=a.line_start,line_end=a.line_end,expected_start=a.expected_start,expected_end=a.expected_end); raw=json.dumps(result,separators=(",",":"),ensure_ascii=False)+"\n"; a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(raw)
if __name__=="__main__": main()
