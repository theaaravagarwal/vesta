# Surveillance Unified

Project context, roadmap, and compute-host operations: **[docs/context/README.md](docs/context/README.md)**.

## Behavior review demo

The default application now analyzes uploaded videos into a timeline of candidate
behaviors with evidence clips, uncertainty, review corrections, and editable scene
context. It uses persistent person tracks and overlapping temporal windows; person
detection alone does not create an alert. The earlier live-camera prototype and its
`main.py` pipeline were removed; `scripts/compute-check.py` is a standalone GPU check.

**Primary compute host:** `software@100.64.0.7`, checkout `/home/software/vesta`.
Access the running host through SSH, then open the local URL:

```bash
ssh -N -L 33263:127.0.0.1:33263 software@100.64.0.7
# open http://127.0.0.1:33263/review
```

On this computer, `./scripts/open-review.sh` starts the SSH tunnel if needed,
checks that Vesta responds, and opens the review page. It reuses an existing
working tunnel. The benchmark page is at `http://127.0.0.1:33263/benchmarks`.

To test with your computer's webcam, use **Test with your webcam** in the
review queue. Choose **Open camera**, **Record**, **Stop**, preview the clip, then
**Analyze recording**. The camera turns off when recording stops or you choose
**Close camera**. Recording is limited to 60 seconds, has no audio, and is sent
to the inference host only when you choose Analyze. Browser camera access
requires the `127.0.0.1` address above (or HTTPS); a plain remote HTTP address
will not work. This is clip review, not continuous live monitoring.

For a separately configured machine, `./run.sh` starts the new review app on
loopback. It requires FFmpeg/FFprobe, detector weights, and a configured local
vision endpoint; see the [host runbook](docs/context/compute-host.md).

- Persistent jobs and scene suggestions survive restart; failed analysis is explicit.
- Confirm/dismiss/pin events and save corrections. Notification delivery is not yet connected.
- Storage cleanup protects confirmed, pinned, and corrected evidence.
- No training, identity enrollment, or cross-camera identity matching runs automatically.
- [Evaluation tools](evaluation/README.md) fetch a small attributed public sample and
  report event metrics only when independently reviewed labels exist.

```bash
# Camera/model-free regression checks (Flask dependency required)
python -m unittest discover -s tests -v
# GPU/model execution checks on the configured host
./scripts/remote-compute.sh scripts/compute-check.py
```

## Prerequisites

- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/)
- `ffmpeg` + `ffprobe` on `PATH`
- CUDA GPU (default; set `REQUIRE_GPU=0` to allow CPU fallback)
- A running llama.cpp-compatible server exposing `POST /v1/chat/completions`

## Install & run

```bash
uv sync
git config core.hooksPath .githooks   # commit checks: secrets, size, tests
./run.sh
```

`./run.sh` runs `uv sync --frozen --extra host`. On first run it downloads the MEVA
demo slot (about 540 MB, CC BY 4.0) into `runtime/meva`, and it builds person tracks
for that slot if `person-detect/yolo26s.pt` exists. It then starts the server,
prints the `/site-map` and `/review` URLs, and opens the site map. Set `NO_BROWSER=1`
to skip opening it, for example on a remote host.

Default review URL: **http://127.0.0.1:33263/review**

The **Site map** page (`/site-map`) shows camera coverage, blind spots, and tracked
people on the demo slot; see [docs/context/site-map.md](docs/context/site-map.md). The
**Staff faces** page (`/staff-faces`) manages the adult-staff allowlist for advisory
face matches; see [docs/context/face-allowlist.md](docs/context/face-allowlist.md).

## Environment variables

**LLM**
- `LLAMACPP_BASE_URL` (default `http://127.0.0.1:8078`)
- `LLAMACPP_MODEL` (default `local-model`)

**Detection**
- `REQUIRE_GPU` (default `1`; `0` allows CPU fallback)

**Access (fail-closed)**
- The app refuses to start unless authentication is configured. Production sets
  `BEHAVIOR_TAILSCALE_AUTH=1`, `BEHAVIOR_TAILSCALE_ALLOWED_LOGIN`, and
  `BEHAVIOR_TAILSCALE_CANONICAL_ORIGIN`; see
  [Tailscale access](docs/context/tailscale-access.md).
- `VESTA_DEV_NO_AUTH=1` disables authentication for a loopback-only development
  server and logs a warning at startup. `./run.sh` sets it unless you set it yourself.
- Every `POST`, `PUT`, `PATCH`, or `DELETE` must come from the same origin.
  Browsers prove this with `Sec-Fetch-Site`/`Origin`; scripts must send an
  `Origin` header equal to the base URL they call (for example
  `curl -H "Origin: http://127.0.0.1:33263" ...`).

Example (CPU fallback + custom LLM endpoint):

```bash
REQUIRE_GPU=0 LLAMACPP_BASE_URL=http://10.0.0.5:8080 NO_BROWSER=1 ./run.sh
```

## Project layout

```
surveillance-unified/
├── behavior/              # Review app: Flask blueprint, store, worker
├── templates/, static/    # Review, fence setup, annotated player, benchmarks UI
├── run.sh
├── pyproject.toml
├── person-detect/         # YOLO weights (yolo26s.pt) + standalone demo
├── video-understanding/   # Earlier standalone experiments (reference)
└── runtime/               # Created on first run
    ├── uploads/           # User uploads
    ├── outputs/           # Source videos served for playback
    ├── cache/             # YOLO-filtered person-only clips + manifests
    └── behavior/          # Review app database, evidence clips, frames
```

## Key endpoints

Served by `behavior:create_app`; the full JSON contract is in
[docs/context/implementation-contract.md](docs/context/implementation-contract.md).

- `GET /review` — review UI; `GET /` redirects there
- `POST /api/videos`, `GET /api/videos`, `GET /api/videos/<id>` — upload and inspect
- `POST /api/videos/<id>/analyze`, `POST /api/videos/<id>/cancel` — analysis jobs
- `GET /api/videos/<id>/media`, `GET /api/videos/<id>/frame`, `GET /api/events/<id>/clip` — evidence
- `PUT /api/videos/<id>/scene`, `POST /api/videos/<id>/scene/suggest` — scene context
- `GET /api/cameras`, `PUT /api/cameras/<id>`, `POST /api/cameras/<id>/setup` — fixed cameras
- `POST /api/cameras/<id>/collector/<action>`, `GET /api/cameras/<id>/events` — boundary collector
- `POST /api/cameras/<id>/test-sessions/...` — test sessions and scoring
- `GET /cameras/<id>/fences/setup`, `GET /benchmarks`, `GET /videos/<id>/inspect` — setup and showcase pages
- `GET /api/system`, `GET /api/qualification`, `GET /api/outbox`

## Notes

- Supported video types: `.mp4`, `.mov`, `.avi`, `.mkv`, `.webm`.
- Person-class filtering is automatic from the YOLO label set.

## Related

- `person-detect/README.md` — standalone person-detection demo.
