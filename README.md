# Surveillance Unified

Project context, roadmap, and compute-host operations: **[docs/context/README.md](docs/context/README.md)**.

## Behavior review demo

The default application now analyzes uploaded videos into a timeline of candidate
behaviors with evidence clips, uncertainty, review corrections, and editable scene
context. It uses persistent person tracks and overlapping temporal windows; person
detection alone does not create an alert. The earlier live-camera prototype was removed;
`main.py` now holds only the shared YOLO and mosaic analysis pipeline that
`scripts/compute-check.py` exercises on the host.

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

## Analysis pipeline (`main.py`)

Used by `scripts/compute-check.py`; the review app in `behavior/` has its own worker.

1. YOLO (`yolo26s.pt`) filters frames containing people, biased toward high-motion samples.
2. Frames are tiled into 4×4 temporal mosaics spanning the clip's timeline (up to ~24 mosaics).
3. Each mosaic is captioned by the llama.cpp endpoint; a final pass scores the clip (0–100) and produces a written threat assessment.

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

Default review URL: **http://127.0.0.1:33263/review**

## Environment variables

**LLM**
- `LLAMACPP_BASE_URL` (default `http://127.0.0.1:8078`)
- `LLAMACPP_MODEL` (default `local-model`)

**Detection**
- `REQUIRE_GPU` (default `1`; `0` allows CPU fallback)
- `YOLO_FRAME_WORKERS` (default `4`)

Example (CPU fallback + custom LLM endpoint):

```bash
REQUIRE_GPU=0 LLAMACPP_BASE_URL=http://10.0.0.5:8080 ./run.sh
```

## Project layout

```
surveillance-unified/
├── main.py                # Shared YOLO + mosaic analysis pipeline (no routes)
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
