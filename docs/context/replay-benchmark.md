# Replay benchmark lane

The replay lane measures the fixed camera collector against a registered local
video source. It uses the sidecar's file source and isolated SQLite runtime;
`POST /api/videos` is not used, so upload/VLM timing cannot enter the result.
The runner starts a Flask test client in the same process and a real
`boundary_collector.py` subprocess against that runtime. It does not bind a
port or accept a production backend URL.

## Plan contract

Replay plans use `schema_version: 2` and contain `assets` and `clips`.

Each asset has a `replay_` registry id, repository or host-local `path`,
64-character `sha256`, optional `bytes`, `source_url`, and `license`. The
runner copies the verified file under its runtime replay root, calls
`replay-register`, and refuses a changed checksum. Staged corpus input is
bounded at 25 GiB; acquisition must preflight host disk capacity.

Each clip has `asset_id`, `source_id`, `view_id`, `camera_id`, `session_id`,
`line_id`, source start/end and duration, `split`, `label_status`, `events`,
`ordinary_intervals`, and `gaps`. Positive events carry an observable action,
line/camera identity, direction, and source-time span. The source/view/session
group cannot occur in both development and held-out. Missing identity is
unknown and cannot match as a wildcard. `uncertainty` and `label_provenance`
are retained in the frozen artifact; an unreviewed publisher label is never
silently converted into an ordinary negative.

Run `plan` after curation and before any prediction. It records
`labels_sha256` and `labels_frozen`; a `qualification_contract: "v1"` plan
also receives `qualification_frozen_sha256` for its qualification facts.

## Commands

Validate and freeze the bundled exploratory selection:

```bash
.venv/bin/python -m evaluation.replay_benchmark plan \
  evaluation/manifests/replay-meva-dev-v1.json \
  --output /tmp/replay-meva-dev-v1-frozen.json
.venv/bin/python -m evaluation.replay_benchmark validate \
  /tmp/replay-meva-dev-v1-frozen.json
```

The manifest points at a host-acquired MEVA hospital G479 door crop. Acquire
the source using the existing MEVA metadata and local `datasets/` policy, then
replace the manifest's path, size, and checksum with the values printed by the
acquisition step. The current agent-curated crossing is exploratory: it has
explicit uncertainty and visual-audit provenance, and is not a publisher or
human-reviewed ground-truth claim. Do not run it as held-out evidence.

Plan a budget without starting inference:

```bash
.venv/bin/python -m evaluation.replay_benchmark budget development --tuning-variants 2
.venv/bin/python -m evaluation.replay_benchmark budget held_out
.venv/bin/python -m evaluation.replay_benchmark budget capacity --cameras 1
.venv/bin/python -m evaluation.replay_benchmark budget capacity --cameras 2
.venv/bin/python -m evaluation.replay_benchmark budget capacity --cameras 4
```

One qualification cycle is capped at 12 host wall-clock hours: development 4h,
held-out 5h, reliability 1h, and acquisition/setup/reserve 2h. A shared cycle
ledger charges phase admission, limits development to a baseline plus four
configurations, freezes the held-out model/config, and retires held-out footage
or capture-session scope after access. These are operational bounds, not an
accuracy claim.

For an operator-run qualification, use one isolated runtime and one shared
ledger. The scored JSON is the machine-readable report.

```bash
.venv/bin/python -m evaluation.replay_benchmark plan MANIFEST.json --output /tmp/frozen.json
.venv/bin/python -m evaluation.replay_benchmark freeze-held-out /tmp/frozen.json \
  --model /path/to/local/person-tracker.pt --cycle-ledger /tmp/vesta-cycle.json
.venv/bin/python -m evaluation.replay_benchmark run /tmp/frozen.json \
  --phase held_out --runtime /tmp/vesta-replay-runtime \
  --cycle-ledger /tmp/vesta-cycle.json --model /path/to/local/person-tracker.pt \
  --serve-browser --browser-port 33265 --browser-ready /tmp/vesta-browser.ready \
  --output /tmp/predictions.json
.venv/bin/python -m evaluation.replay_benchmark score \
  /tmp/frozen.json /tmp/predictions.json --output /tmp/qualification-report.json
```

The run command requires an explicit local model path. It registers the file,
configures `source_kind: replay` and `replay_asset_id`, captures and approves a
source-specific reference view, starts the collector, and stops at EOF. No
inference was run while this lane was prepared.

The runtime path must be new or already marked isolated. `run` requires a
shared `--cycle-ledger`; every clip split must equal `--phase`, so a held-out
clip cannot run under development. With browser handoff, the runner writes the
loopback `/review` URL to `READY.url` after camera setup and waits until the
real browser harness writes `ready` to `READY`; it then starts the timed test
session. The browser must keep the Monitor visible. The runner never writes an
acknowledgement itself.

## Detector binding for the review report

The runner builds one canonical detector configuration for each run: the
default contains `max_cameras`, `replay_loop`, and the runner's code hashes.
It passes that exact object and the `--model` path into its isolated
`create_app` call. The run artifact exports the object unchanged as
`run.detector_config`; its digest is `execution.actual.config_sha256`.

To show a completed report in another local Vesta process, provide the deployed
model path and copy that exported object without editing it into the normal
application configuration. For example, the host's `create_app` configuration
uses this shape:

```python
create_app({
    "BEHAVIOR_BOUNDARY_YOLO_MODEL": "/path/to/local/person-tracker.pt",
    "BEHAVIOR_BOUNDARY_DETECTOR_CONFIG": artifact["run"]["detector_config"],
})
```

The dashboard hashes the local model file and this canonical object. It labels
the historical result as unverified or stale if either binding is absent or
different; it never asks an operator to recreate a configuration by hand.

## Local pipeline smoke observation

`runs/replay-development/pipeline-smoke.json` is an ignored local artifact
from a model-free pipeline check using `/tmp/vesta-replay-door.mp4`. The
registry, real decoder, reference approval, deterministic injected tracker,
evidence writer, and EOF path completed one 10-second, 300-frame pass in
10.014 seconds with one non-partial event and no recorded frame or evidence
drops. The captured collector reason was null. A later focused-test-only patch
preserves the EOF reason; the clip was not rerun merely to refresh that field.

This smoke check does not assess detector quality, crossing accuracy, or host
capacity. It records no model inference and must not be used as evaluation
evidence.

## Host real-detector development smoke (2026-09-19)

`/home/software/vesta/runs/qualification-20260918/smoke-20260919b/predictions.json`
is a real YOLO `yolo26s.pt` isolated **development** run of the 10-second G479
door crop. The headed browser opened the isolated Monitor before collection.
The collector reached EOF in 12.083 seconds with `processing_complete: true`,
`evidence_complete: true`, no evidence drops, and no recorded gaps. It read 274
frames and dropped 26; maximum measured inference time was 0.619 seconds.
The artifact contains no candidate alert, so it is an observed 0/1 miss against
this exploratory visual annotation. It did not produce dashboard ACK evidence,
because there was no candidate evidence card to render.

The first run's artifact records scheduling lag (maximum 0.276 seconds) and
inference timing but does not attribute individual dropped frames to a cause.
Initial model/runtime warm-up is plausible, but unproven; no threshold or model
setting was tuned from this thermal development clip. This is not held-out,
daylight/outdoor qualification evidence and makes no quality or latency claim.

## Daylight detector development smoke (2026-09-20)

`runtime/evaluation/daylight-20260919/predictions.json` records a real-detector
development smoke on a 20-second G336 daylight crop. The run used the frozen
model and config hashes recorded in the artifact, read 473 frames, dropped 127
frames, reached EOF cleanly, and reported no gaps, collector errors, or dropped
evidence. Maximum measured inference time was 0.613 seconds. It produced zero
candidate events for the independently reviewed clip interval 9–12 seconds
(source 64–67 seconds) on the horizontal line `start=[0.49,0.50]`,
`end=[0.55,0.50]`. This is an observed development result, not a recall,
false-alert, ordinary-exposure, or delivery claim. There was no candidate card,
so no dashboard acknowledgement existed; UI latency is unknown/not applicable,
not zero.

The artifact does not contain per-frame detections, track IDs, normalized
footpoints, signed line distances, projections, or gate rejection reasons, so
the zero-event cause is unconfirmed. Plausible hypotheses for instrumentation
are continuity loss from the 127 dropped frames, implicit tracker resize/config
effects for a roughly 55–65 pixel person, partial pole occlusion fragmenting a
track, or the boundary gate rejecting a footpoint outside the finite segment.
The boundary engine uses `YOLO.track(..., persist=True, classes=[0])`; its
signed-distance hysteresis is 0.015 (about 16 pixels at 1080p), and the segment
endpoint margin is 0.06. These are code facts and hypotheses, not a diagnosis.

Before any model or threshold change, a rerun should emit one trace row per
processed source frame containing media PTS, read/drop status, raw person
detections with confidence, track ID, normalized box/ground point, signed
distance, segment projection, prior/current side, and the rejection reason. It
should also record the effective detector image size, confidence/tracker
configuration, and source dimensions. That trace can distinguish detector
misses, tracker fragmentation, frame-loss timing, and boundary gating while
preserving the frozen model/config hashes.

## Readiness and denominators

Scoring matches one-to-one only when source, view, camera, session, line, and
direction context agree. A missing context field cannot match. Processing is
valid only when the artifact says `processing_complete: true`; evidence is
valid only when `evidence_complete: true` and no evidence was dropped or marked
partial. Any capture gap invalidates that clip's valid exposure. Attempted
exposure and valid exposure are emitted separately; invalid footage never
becomes a safe negative.

The report keeps ordinary exposure as the union of explicitly curated ordinary
intervals minus uncertainty intervals. It reports UI render latency only when
the collector's source observation and the dashboard acknowledgement are both
present. Missing acknowledgement is `unknown_latency`; the runner never writes
a fake ACK. The acknowledgement is an observed receipt upper bound, not an
exact browser-paint timestamp.

Qualification v1 requires three fixed daylight outdoor views, at least 20
expected crossings per view and 100 distinct episodes overall, at least 90%
recall per view and globally, and one valid audited ordinary hour per view with
at most three unmatched ordinary alerts per valid hour. It maps frozen source
PTS through the replay epoch for matched-alert delivery timing. Missing browser
receipt/proof, a gap, partial evidence, or model/config/ledger mismatch cannot
pass. The receipt is a conservative server-observed upper bound, not an exact
browser-paint claim.

Deterministic degradation helpers are available in
`evaluation/replay_scoring.py`: half resolution, CRF 35, pixel brightness ×0.5,
seeded 20% frame drops, and a five-second midpoint interruption. They use
`-copyts`/VFR output and verification records decoded frame counts and PTS so
source time is not silently rewritten. Degradations are applied after labels
are frozen and before predictions. The preparation-only environment did not exercise GPU, host, or browser paths;
the separate development smoke above records the limited real-host observation.

## Capacity-stage command

Run isolated replay stages only after freezing a manifest and selecting a local
tracker model:

```bash
uv run python -m evaluation.replay_capacity FROZEN_MANIFEST \
  --runtime /tmp/vesta-capacity-runtime --model /path/to/tracker.pt \
  --cycle-ledger /tmp/vesta-cycle.json --clip-id CLIP_ID --output /tmp/vesta-capacity.json
```

The command runs 1, 2, and 4 unique replay cameras through one looping
collector, with a 600-second default per stage and a 1,800-second total bound.
It records processed-frame deltas/rates, source PTS, dropped evidence, and
inference lag only when the collector provides it. It has no capacity acceptance
threshold and does not infer recall or detection quality. `--stage-seconds` may
run a shorter diagnostic, which is always incomplete. The stalled-source case
is covered by an injected unit fixture; no host stalled-source stage was run.
