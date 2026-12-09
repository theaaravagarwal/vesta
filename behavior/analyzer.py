"""Temporal analysis: frame sampling, YOLO tracking and VLM prompting."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


from .common import FFMPEG_TIMEOUT_S, FFPROBE_TIMEOUT_S, _valid_scene, _json


WINDOW_S, STRIDE_S = 8.0, 4.0
# Frames per second sent to the VLM. Frames dominate prompt tokens (~1k each at 768 px), so 1 fps roughly halves prefill.
SAMPLE_FPS = float(os.getenv("BEHAVIOR_SAMPLE_FPS") or 1.0)
if SAMPLE_FPS not in (0.5, 1.0, 2.0, 4.0):
    raise ValueError("BEHAVIOR_SAMPLE_FPS must be 0.5, 1, 2 or 4")
EVENT_POLICY = os.getenv("BEHAVIOR_EVENT_POLICY", "baseline")
if EVENT_POLICY not in {"baseline", "observable-v3", "baseline-r3"}:
    raise ValueError("BEHAVIOR_EVENT_POLICY must be baseline, baseline-r3 or observable-v3")
R3_ACTION_DEFINITIONS = (
    "Action definitions: climbing = body lifted onto or over a wall, fence, gate, railing or obstacle, or through a window; walking up or down stairs, ramps or escalators is NOT climbing and is not an event. "
    "boundary_entry = passing through a window or over/through a barrier that is not a normal passage; walking through a door, gate or doorway used normally is not an event. "
    "access_interaction = repeated or forceful pulling, pushing, kicking or prying at a closed door, window, gate or lock; opening or closing a door once is not an event. "
    "object_tampering = visibly striking, prying, cutting, breaking or damaging an object or fixture, including breaking glass; touching, picking up, carrying or putting down is not an event. "
    "other_observable_event = another concrete non-routine physical action (fall, fight, throwing an object at a window), described specifically. "
    "Choose the single action that best matches what the body is doing; if a person goes over a barrier use climbing, if they break something to get in use object_tampering. "
)
# Sent only when set. Thinking VLMs (e.g. qwen3-vl) need "none" so the reasoning
# trace does not consume the token budget of a strict-JSON answer.
# "first" sends the first 80 track observations; "even" spaces 80 across the window.
TRACK_SAMPLING = os.getenv("BEHAVIOR_TRACK_SAMPLING", "first").strip() or "first"
if TRACK_SAMPLING not in {"first", "even"}:
    raise ValueError("BEHAVIOR_TRACK_SAMPLING must be first or even")
# Unset keeps scale=min(768,iw); a width also upscales small sources.
FRAME_WIDTH = int(os.getenv("BEHAVIOR_FRAME_WIDTH") or 0)
if FRAME_WIDTH and not 224 <= FRAME_WIDTH <= 1920:
    raise ValueError("BEHAVIOR_FRAME_WIDTH must be between 224 and 1920")
REASONING_EFFORT = os.getenv("BEHAVIOR_VLM_REASONING_EFFORT", "").strip()


def _reasoning() -> dict:
    return {"reasoning_effort": REASONING_EFFORT} if REASONING_EFFORT else {}


class _AttemptError(RuntimeError):
    """One failed model attempt; `kind` feeds retry policy, trace and health."""

    def __init__(self, message: str, kind: str, retryable: bool = True):
        super().__init__(message)
        self.kind, self.retryable = kind, retryable


_GRAMMAR_MARK = "empty grammar stack"
_health_lock = threading.Lock()
_health = {"reachable": None, "last_ok_at": None, "last_error_kind": None, "last_error_at": None,
           "consecutive_failures": 0, "retries_total": 0}


def _health_note(kind: str | None, reached: bool, retry: bool = False) -> None:
    """Record one request outcome (kind None = success). Reachable = server answered without 5xx/timeout."""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with _health_lock:
        _health["reachable"] = reached
        _health["retries_total"] += 1 if retry else 0
        if kind is None:
            _health.update(last_ok_at=now, consecutive_failures=0)
        else:
            _health.update(last_error_kind=kind, last_error_at=now,
                           consecutive_failures=_health["consecutive_failures"] + 1)


def inference_health() -> dict:
    """In-process view of the last VLM request outcomes; never probes the server."""
    parts = urlsplit(TemporalAnalyzer.base_url)
    host = (parts.hostname or "") + (f":{parts.port}" if parts.port else "")  # no credentials
    with _health_lock:
        return {"base_url_host": host, "model": TemporalAnalyzer.model_name, **_health}


class TemporalAnalyzer:
    """Production analyzer. It samples every window before optional tracking."""

    model_name = os.getenv("BEHAVIOR_VLM_MODEL", "qwen2.5vl:3b")
    last_attempts: list = []  # per-window attempt records from the latest infer()
    base_url = os.getenv(
        "BEHAVIOR_VLM_BASE_URL", os.getenv("LLAMACPP_BASE_URL", "http://127.0.0.1:8078")
    ).rstrip("/")

    @staticmethod
    def _request_timeout_s() -> float:
        """Read the finite event-request deadline without changing service state."""
        raw = os.getenv("BEHAVIOR_EVENT_REQUEST_TIMEOUT_S", "180")
        try:
            timeout = float(raw)
        except ValueError as exc:
            raise RuntimeError("BEHAVIOR_EVENT_REQUEST_TIMEOUT_S must be a number") from exc
        if not 1 <= timeout <= 240:
            raise RuntimeError("BEHAVIOR_EVENT_REQUEST_TIMEOUT_S must be between 1 and 240")
        return timeout

    def _request_events(self, payload: dict, token_budget: int, attempt: int) -> tuple[dict, str, str]:
        """Issue one structured request and retain only safe diagnostic metadata."""
        import urllib.error
        import urllib.request

        request_payload = {**payload, "max_tokens": token_budget}
        req = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=_json(request_payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        timeout = self._request_timeout_s()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()[:2000].decode("utf-8", "replace")
            except Exception:
                body = ""
            kind = "grammar_stack" if _GRAMMAR_MARK in body.lower() else ("http_5xx" if exc.code >= 500 else "http_4xx")
            raise _AttemptError(
                f"event model request failed (attempt={attempt}, model={self.model_name}, "
                f"http_status={exc.code}, finish_reason=unavailable): HTTP {exc.code}",
                kind, retryable=exc.code >= 500,
            ) from exc
        except Exception as exc:
            raise _AttemptError(
                f"event model request failed (attempt={attempt}, model={self.model_name}, "
                f"request_timeout_s={timeout:g}, finish_reason=unavailable): {exc}",
                "timeout_or_connection",
            ) from exc
        if _GRAMMAR_MARK in raw.decode("utf-8", "replace").lower():
            raise _AttemptError(
                f"event model response failed (attempt={attempt}, model={self.model_name}, finish_reason=unknown): empty grammar stack",
                "grammar_stack")
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise _AttemptError(
                f"event model response failed (attempt={attempt}, model={self.model_name}, finish_reason=unknown): unparsable response",
                "malformed_response") from exc
        model = str(data.get("model") or self.model_name) if isinstance(data, dict) else self.model_name
        if _GRAMMAR_MARK in raw.decode("utf-8", "replace").lower():
            raise _AttemptError(
                f"event model response failed (attempt={attempt}, model={model}, finish_reason=unknown): empty grammar stack",
                "grammar_stack")
        usage = data.get("usage") if isinstance(data, dict) else None
        self._usage = {k: usage[k] for k in ("prompt_tokens", "completion_tokens") if isinstance(usage, dict) and k in usage}
        try:
            choice = data["choices"][0]
            finish_reason = str(choice.get("finish_reason") or "unknown")
            content = choice["message"]["content"]
        except Exception as exc:
            raise _AttemptError(
                f"event model response failed (attempt={attempt}, model={model}, finish_reason=unknown): malformed response",
                "malformed_response",
            ) from exc
        if finish_reason == "length":
            return {}, finish_reason, model
        if content is None or (isinstance(content, str) and not content.strip()):
            raise _AttemptError(
                f"event model response failed (attempt={attempt}, model={model}, finish_reason={finish_reason}): empty content",
                "empty_content")
        try:
            parsed = json.loads(content) if isinstance(content, str) else content
        except Exception as exc:
            raise _AttemptError(
                f"event model response failed (attempt={attempt}, model={model}, finish_reason={finish_reason}): malformed JSON",
                "malformed_json",
            ) from exc
        return parsed, finish_reason, model

    @staticmethod
    def _validate_event_output(parsed: object) -> list[dict]:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("events"), list):
            raise ValueError("events must be an array")
        events = parsed["events"]
        if len(events) > 4:
            raise ValueError("too many events")
        allowed_actions = {"climbing", "boundary_entry", "access_interaction", "object_tampering", "other_observable_event"}
        for event in events:
            if not isinstance(event, dict) or set(event) != {"start_s", "end_s", "action", "description", "evidence", "uncertainty"}:
                raise ValueError("invalid event fields")
            if event["action"] not in allowed_actions or not isinstance(event["description"], str) or not 1 <= len(event["description"]) <= 240:
                raise ValueError("invalid event action or description")
            if not isinstance(event["uncertainty"], str) or len(event["uncertainty"]) > 240:
                raise ValueError("invalid uncertainty")
            evidence = event["evidence"]
            if not isinstance(evidence, list) or not 1 <= len(evidence) <= 3 or any(not isinstance(item, str) or not 1 <= len(item) <= 160 for item in evidence):
                raise ValueError("invalid evidence")
        return events

    def metadata(self, path: Path) -> float:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, check=True, timeout=FFPROBE_TIMEOUT_S)
        return float(p.stdout.strip())

    def frames(self, path: Path, out: Path, start: float, end: float) -> list[Path]:
        out.mkdir(parents=True, exist_ok=True)
        # timestamps are encoded in filenames and generated chronologically.
        subprocess.run(["ffmpeg", "-y", "-ss", str(start), "-to", str(end), "-i", str(path),
                        "-vf", f"fps={SAMPLE_FPS},scale=" + (f"{FRAME_WIDTH}:-2" if FRAME_WIDTH else "'min(768,iw)':-2"), str(out / "%06d.jpg")],
                       capture_output=True, check=True, timeout=FFMPEG_TIMEOUT_S)
        return sorted(out.glob("*.jpg"))

    def track_video(self, path: Path, out: Path, duration: float) -> list[dict]:
        """Decode at 5 fps on CPU, then retain ByteTrack state for this video."""
        import cv2
        from ultralytics import YOLO

        model_path = Path(
            os.getenv(
                "BEHAVIOR_YOLO_MODEL",
                str(
                    Path(__file__).resolve().parent.parent
                    / "person-detect"
                    / "yolo26s.pt"
                ),
            )
        )
        if not model_path.is_file():
            raise RuntimeError(f"configured person model is unavailable: {model_path}")
        require_gpu = os.getenv("REQUIRE_GPU", "1").strip().lower() not in {
            "0",
            "false",
            "no",
        }
        if require_gpu:
            import torch

            if not torch.cuda.is_available():
                raise RuntimeError(
                    "GPU is required for person tracking but CUDA is unavailable"
                )
        device = os.getenv("BEHAVIOR_YOLO_DEVICE", "cuda:0" if require_gpu else "cpu")
        model = YOLO(model_path)  # one worker owns both model and a per-video tracker.
        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        step = max(1, round(fps / 5))
        index = 0
        out.mkdir(parents=True, exist_ok=True)
        samples = []
        try:
            while True:
                ok, image = cap.read()
                if not ok:
                    break
                if index % step == 0:
                    frame = out / f"track-{index:08d}.jpg"
                    if not cv2.imwrite(str(frame), image):
                        raise RuntimeError("could not prepare tracking frame")
                    samples.append((index / fps, frame))
                index += 1
        finally:
            cap.release()
        if not samples:
            raise RuntimeError("video decode produced no tracking frames")
        observations = []
        for stamp, frame in samples:
            rs = model.track(
                str(frame),
                persist=True,
                tracker="bytetrack.yaml",
                classes=[0],
                verbose=False,
                device=device,
            )
            if not rs or rs[0].boxes.id is None:
                continue
            ids = rs[0].boxes.id.tolist()
            boxes = rs[0].boxes.xyxy.tolist()
            observations.extend(
                {
                    "time_s": stamp,
                    "track_id": str(int(i)),
                    "box": [round(float(v), 1) for v in b],
                    "normalized_box": [round(float(v) / (rs[0].orig_shape[1] if k % 2 == 0 else rs[0].orig_shape[0]), 6) for k, v in enumerate(b)],
                }
                for i, b in zip(ids, boxes)
            )
        return observations

    def infer(
        self,
        frames: list[Path],
        start: float,
        end: float,
        scene: dict,
        tracks: list[dict] | None = None,
        capture_context: dict | None = None,
    ) -> list[dict]:
        import urllib.request

        timestamps = [round(start + i / SAMPLE_FPS, 3) for i in range(len(frames))]
        images = []
        for stamp, f in zip(timestamps, frames):
            images.append({"type": "text", "text": f"Frame timestamp: {stamp:.3f}s"})
            images.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/jpeg;base64,"
                        + base64.b64encode(f.read_bytes()).decode()
                    },
                }
            )
        focus_note = (
            "Each image has two panels of the SAME moment: full scene LEFT, enlarged detail RIGHT. These are not two people or two cameras. "
            if frames and frames[0].stem.endswith("-focus") else ""
        )
        if EVENT_POLICY == "observable-v3":
            prompt = (
                "Review the chronological frames for observable physical actions, using the supplied timestamps. "
                + focus_note
                + "Compare changes across frames. Return at most four concise events, one per continuous action. "
                "Action definitions: climbing = lifting the body onto or over a wall/fence/obstacle or climbing through a window; ordinary stairs are not climbing. "
                "boundary_entry = visibly passing through a window or over/through an unusual barrier; routine door entry is not a candidate. "
                "access_interaction = repeated forceful pulls, pushes or attempts at a closed access point; simply opening/closing a door is not enough. "
                "object_tampering = visible striking, prying, cutting or damaging an object; merely touching or standing beside it is not enough. "
                "other_observable_event = another concrete non-routine physical action such as a fall or physical conflict, described specifically. "
                "Standing, walking, talking, gathering, ordinary cart pushing, carrying items and routine vehicle interaction must not create events by themselves. "
                "For each event give first and last supporting timestamps, the specific physical action, and one to three distinct observations with timestamps. "
                "Do not infer identity, intent, guilt, authorization or traits from appearance. Uncertainty about intent does not erase a visible action: describe the action and state what cannot be determined. "
                "If no qualifying physical action is visible, return exactly {\"events\":[]}. Never emit a placeholder, generic person-presence alert or speculation without visible evidence. "
                f"Frame timestamps: {timestamps}. Window: {start:.2f}-{end:.2f}s. "
                f"Approved scene context (advisory, not proof): {_json(scene)}. "
                f"Capture context: {_json(capture_context or {})}. Mention a schedule only when explicitly supplied."
            )
        else:
            prompt = (
                "Review this chronological 8-second video window. "
                + focus_note
                + "Frames are ordered and correspond to these exact video timestamps: "
                f"{timestamps}. Create events only for concrete non-routine candidate behaviors worth human review: climbing, unusual boundary entry, repeated access interaction, possible object tampering, or another specifically observable non-routine action. "
                    "Routine walking, gathering, or carrying tools alone must produce an empty events list. Use action only from climbing, boundary_entry, access_interaction, object_tampering, other_observable_event. "
                    "Do not label criminality. Keep an observable candidate event when its interpretation is uncertain and explain that uncertainty. Mention after-hours only when capture context supplies an approved schedule. "
                    "For no qualifying observation, return exactly {\"events\":[]}; never create a placeholder event. "
                "Do not infer identity, intent, guilt, danger, or clothing-based traits. Geometry is advisory, not proof. "
                + (R3_ACTION_DEFINITIONS if EVENT_POLICY == "baseline-r3" else "")
                + "Return JSON {events:[{start_s,end_s,action,description,evidence,uncertainty}]}; use an empty array when no qualifying action is visible. "
                f"Window is {start:.2f}-{end:.2f}s; scene context: {_json(scene)}; "
                f"optional person-track observations (not evidence of involvement): {_json(self._prompt_tracks(tracks))}; capture context: {_json(capture_context or {})}"
            )
        event_schema = {
            "type": "object", "required": ["events"], "additionalProperties": False,
            "properties": {"events": {"type": "array", "items": {
                "type": "object", "required": ["start_s", "end_s", "action", "description", "evidence", "uncertainty"], "additionalProperties": False,
                "properties": {"start_s": {"type": "number"}, "end_s": {"type": "number"}, "action": {"type": "string", "enum": ["climbing", "boundary_entry", "access_interaction", "object_tampering", "other_observable_event"]}, "description": {"type": "string", "minLength": 1}, "evidence": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}, "uncertainty": {"type": "string"}}
            }}}
        }
        event_item = event_schema["properties"]["events"]["items"]
        event_schema["properties"]["events"]["maxItems"] = 4
        event_item["properties"]["description"]["maxLength"] = 240
        event_item["properties"]["evidence"]["maxItems"] = 3
        event_item["properties"]["evidence"]["items"]["maxLength"] = 160
        event_item["properties"]["uncertainty"]["maxLength"] = 240
        payload = (
            {
                "model": self.model_name,
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": prompt}, *images],
                    }
                ],
                "temperature": 0.0 if EVENT_POLICY == "observable-v3" else 0.1,
                **_reasoning(),
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "behavior_events",
                        "strict": True,
                        "schema": event_schema,
                    },
                },
            }
        )
        initial = min(4096, max(1, int(os.getenv("BEHAVIOR_EVENT_MAX_TOKENS", "1536"))))
        retry = min(4096, max(initial, int(os.getenv("BEHAVIOR_EVENT_RETRY_MAX_TOKENS", "3072"))))
        # Max requests per window: 3 = first try + one truncation retry (bigger token
        # budget) + one extra retry for a failed/empty/invalid/5xx/timeout attempt.
        backoff = max(0.0, float(os.getenv("BEHAVIOR_VLM_RETRY_BACKOFF_S", "2")))
        fallback = os.getenv("BEHAVIOR_VLM_JSON_FALLBACK", "0") == "1"
        budget, length_used, error_used = initial, False, False
        attempts: list[dict] = []
        self.last_attempts = attempts
        while True:
            n = len(attempts) + 1
            mode = "json_object" if fallback and error_used else "json_schema"
            body = payload if mode == "json_schema" else self._json_object_payload(payload, event_schema)
            record = {"attempt": n, "mode": mode, "max_tokens": budget}
            attempts.append(record)
            self._usage = {}
            try:
                parsed, finish_reason, model = self._request_events(body, budget, n)
                record.update(getattr(self, "_usage", {}), finish_reason=finish_reason)
                if finish_reason == "length":
                    record["outcome"] = "length"
                    _health_note("length", True, retry=n > 1)
                    if length_used:
                        raise RuntimeError(f"event model response failed (attempt={n}, model={model}, finish_reason=length): output truncated after retry{self._attempt_note(attempts)}")
                    import logging
                    logging.getLogger(__name__).warning("Retrying truncated event response: model=%s attempt=%s budget=%s", model, n, budget)
                    length_used, budget = True, retry
                    continue
                try:
                    events = self._validate_event_output(parsed)
                except ValueError as exc:
                    raise _AttemptError(f"event model response failed (attempt={n}, model={model}, finish_reason={finish_reason}): {exc}", "schema_invalid") from exc
                record["outcome"] = "ok"
                _health_note(None, True, retry=n > 1)
                return events
            except _AttemptError as exc:
                record["outcome"] = exc.kind
                _health_note(exc.kind, exc.kind not in {"timeout_or_connection", "http_5xx"}, retry=n > 1)
                if not exc.retryable or error_used:
                    raise RuntimeError(f"{exc}{self._attempt_note(attempts)}") from exc
                error_used = True
                if backoff:
                    time.sleep(backoff)

    @staticmethod
    def _prompt_tracks(tracks: list[dict] | None) -> list[dict]:
        tracks = tracks or []
        if TRACK_SAMPLING == "first":
            return tracks[:80]
        return [{k: v for k, v in t.items() if k != "box"} for t in tracks[::max(1, len(tracks) // 80)][:80]]

    @staticmethod
    def _attempt_note(attempts: list[dict]) -> str:
        return " [attempts: " + ", ".join(f"{a['attempt']}:{a['mode']}:{a.get('outcome', '?')}" for a in attempts) + "]"

    @staticmethod
    def _json_object_payload(payload: dict, schema: dict) -> dict:
        """Fallback request: json_object mode with the schema spelled out in the prompt."""
        messages = json.loads(json.dumps(payload["messages"]))
        messages[0]["content"][0]["text"] += " Respond with only a JSON object matching this JSON schema: " + _json(schema)
        return {**payload, "messages": messages, "response_format": {"type": "json_object"}}

    def suggest_scene(self, frame: Path) -> list[dict]:
        """Ask the same local VLM for editable, explicitly uncertain proposals."""
        import urllib.request

        if not frame.is_file():
            raise RuntimeError("Representative frame is unavailable")
        image = (
            "data:image/jpeg;base64," + base64.b64encode(frame.read_bytes()).decode()
        )
        text = (
            "Suggest visible scene regions from this frame only. Do not claim boundaries are exact. "
            "Return JSON {regions:[{id,label,kind,points:[[x,y],...]}]}; x/y must be normalized 0..1, "
            "kind must be fence, entrance, restricted, or other, each polygon has at least 3 points. "
            "For no reliable region return exactly {\"regions\":[]}. An illustrative valid region is "
            "{\"id\":\"entrance-1\",\"label\":\"visible entrance\",\"kind\":\"entrance\",\"points\":[[0.1,0.2],[0.3,0.2],[0.3,0.5]]}. "
            "These are unapproved editable proposals."
        )
        scene_schema = {
            "type": "object",
            "required": ["regions"],
            "additionalProperties": False,
            "properties": {
                "regions": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "required": ["id", "label", "kind", "points"],
                        "additionalProperties": False,
                        "properties": {
                            "id": {"type": "string", "minLength": 1, "maxLength": 80},
                            "label": {"type": "string", "minLength": 1, "maxLength": 120},
                            "kind": {"type": "string", "enum": ["fence", "entrance", "restricted", "other"]},
                            "points": {"type": "array", "minItems": 3, "maxItems": 32, "items": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number", "minimum": 0, "maximum": 1}}},
                        },
                    },
                }
            },
        }
        body = _json(
            {
                "model": self.model_name,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": text},
                            {"type": "image_url", "image_url": {"url": image}},
                        ],
                    }
                ],
                "temperature": 0.1,
                **_reasoning(),
                "max_tokens": int(os.getenv("BEHAVIOR_SCENE_MAX_TOKENS", "512")),
                "response_format": {"type": "json_schema", "json_schema": {"name": "scene_regions", "strict": True, "schema": scene_schema}},
            }
        ).encode()
        req = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=180) as response:
            data = json.loads(response.read())
        raw = data["choices"][0]["message"]["content"]
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(parsed, dict) or not isinstance(parsed.get("regions"), list):
            raise RuntimeError("model returned malformed scene output")
        regions = parsed["regions"]
        _valid_scene({"approved": False, "regions": regions, "schedule": None})
        return regions


    # --- crossing enrichment ---
    # The ask and the prohibition are separate so tests can check the ask alone.
    CROSSING_ASK = (
        "These frames come from a fixed camera just before and just after a tracker reported a person "
        "crossing a configured line. Describe only what is directly visible in the frames: clothing "
        "colors, carried objects, posture, movement direction in the image, and lighting or visibility."
    )
    CROSSING_LIMITS = (
        "Do not guess who the person is, why they are there, whether they are allowed, or how risky "
        "they are; never give scores or probabilities. If something is unclear, say so in uncertainty."
    )

    def describe_crossing(self, frames: list[bytes], context: str) -> dict:
        """One advisory VLM description of crossing evidence frames; raises on any failure."""
        import urllib.error
        import urllib.request

        if not frames:
            raise RuntimeError("no evidence frames")
        schema = {
            "type": "object",
            "required": ["description", "visible_details", "uncertainty"],
            "additionalProperties": False,
            "properties": {
                "description": {"type": "string", "minLength": 1, "maxLength": 300},
                "visible_details": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 160}},
                "uncertainty": {"type": "string", "maxLength": 300},
            },
        }
        text = (f"{self.CROSSING_ASK} {self.CROSSING_LIMITS} Context: {context} "
                "Return JSON {description, visible_details, uncertainty}.")
        images = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f).decode()}}
                  for f in frames]
        body = _json({
            "model": self.model_name,
            "messages": [{"role": "user", "content": [{"type": "text", "text": text}, *images]}],
            "temperature": 0.1,
            **_reasoning(),
            "max_tokens": 400,
            "response_format": {"type": "json_schema", "json_schema": {"name": "crossing_description", "strict": True, "schema": schema}},
        }).encode()
        req = urllib.request.Request(self.base_url + "/v1/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"})
        # A crossing description should never hold the worker as long as a full analysis window.
        timeout = float(os.getenv("BEHAVIOR_ENRICH_TIMEOUT_S", "60"))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"model request failed: HTTP {exc.code}") from exc
        except Exception as exc:
            raise RuntimeError(f"model request failed: {exc}") from exc
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except Exception as exc:
            raise RuntimeError("malformed model response") from exc
        if choice.get("finish_reason") == "length":
            raise RuntimeError("model output truncated")
        try:
            parsed = json.loads(content) if isinstance(content, str) else content
        except ValueError as exc:
            raise RuntimeError("model returned invalid JSON") from exc
        details = parsed.get("visible_details") if isinstance(parsed, dict) else None
        if (not isinstance(parsed, dict) or set(parsed) != {"description", "visible_details", "uncertainty"}
                or not isinstance(parsed["description"], str) or not 1 <= len(parsed["description"].strip()) <= 300
                or not isinstance(parsed["uncertainty"], str) or len(parsed["uncertainty"]) > 300
                or not isinstance(details, list) or len(details) > 5
                or any(not isinstance(d, str) or len(d) > 160 for d in details)):
            raise RuntimeError("model output did not match the description schema")
        return parsed

    VERIFY_ACTIONS = ("climbing", "boundary_entry", "access_interaction", "object_tampering", "other_observable_event")
    VERIFY_PROMPT = (
        "Definitions. climbing = body lifted onto or over a wall, fence, gate, railing or obstacle, or through a "
        "window; NOT stairs, ramps or escalators. boundary_entry = through a window or over/through a barrier that "
        "is not a normal passage; NOT a normally used door. access_interaction = repeated or forceful pulling, "
        "pushing, kicking or prying at a closed door, window, gate or lock; NOT opening a door once. "
        "object_tampering = visibly striking, prying, cutting, breaking or damaging an object or fixture; NOT "
        "touching or carrying. other_observable_event = another concrete non-routine physical action such as a "
        "fall or fight. Answer with the one action the frames actually show, or none if no listed action is "
        "visible. Do not infer identity or intent. Return JSON {action, reason}."
    )

    def verify_action(self, frames: list[Path], start: float, end: float, proposed_action: str, description: str) -> dict:
        """Second-pass forced choice over the same window; never raises, falls back to the proposed action."""
        import urllib.request

        fallback = {"action": proposed_action, "reason": "verifier unavailable"}
        try:
            if len(frames) > 8:
                frames = [frames[round(i * (len(frames) - 1) / 7)] for i in range(8)]
            images = []
            for i, f in enumerate(frames):
                stamp = start + i * (end - start) / max(1, len(frames) - 1) if len(frames) > 1 else start
                images.append({"type": "text", "text": f"Frame timestamp: {stamp:.3f}s"})
                images.append({"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(f.read_bytes()).decode()}})
            schema = {"type": "object", "required": ["action", "reason"], "additionalProperties": False,
                      "properties": {"action": {"type": "string", "enum": [*self.VERIFY_ACTIONS, "none"]},
                                     "reason": {"type": "string", "maxLength": 300}}}
            text = f"A first pass proposed: {proposed_action}: {description}\n{self.VERIFY_PROMPT}"
            body = _json({
                "model": self.model_name,
                "messages": [{"role": "user", "content": [{"type": "text", "text": text}, *images]}],
                "temperature": 0, **_reasoning(), "max_tokens": 200,
                "response_format": {"type": "json_schema", "json_schema": {"name": "action_check", "strict": True, "schema": schema}},
            }).encode()
            req = urllib.request.Request(self.base_url + "/v1/chat/completions", data=body,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self._request_timeout_s()) as response:
                data = json.loads(response.read())
            choice = data["choices"][0]
            if choice.get("finish_reason") == "length":
                return fallback
            content = choice["message"]["content"]
            parsed = json.loads(content) if isinstance(content, str) else content
            if (set(parsed) != {"action", "reason"} or parsed["action"] not in (*self.VERIFY_ACTIONS, "none")
                    or not isinstance(parsed["reason"], str)):
                return fallback
            return {"action": parsed["action"], "reason": parsed["reason"][:300]}
        except Exception:
            return fallback
