# Behavior demo implementation contract

## HTTP interface

All JSON errors use `{ "error": "message" }` with an appropriate non-2xx status.
The default page is `/review`; `/` redirects there. The original `/legacy` UI was removed on 2026-09-26.

- `POST /api/videos`: multipart `video`, optional `captured_at` ISO8601 with offset and `timezone` IANA name. Returns 202 `{video, job}`. Upload queues analysis; no camera access.
- `GET /api/videos`: `{videos: [...]}` newest first.
- `GET /api/videos/<id>`: `{video, job, events, scene}`.
- `GET /api/videos/<id>/media`: source playback, with range support.
- `GET /api/videos/<id>/frame`: representative JPEG for scene annotation.
- `POST /api/videos/<id>/cancel`: cancel outstanding job.
- `POST /api/videos/<id>/analyze`: enqueue reanalysis, reject when already active.
- `POST /api/videos/<id>/scene/suggest`: queue AI scene suggestions (returns 202); use GET detail to poll scene status.
- `PUT /api/videos/<id>/scene`: `{approved: bool, regions: [{id, label, kind, points: [[x,y],...]}], schedule: {start: "19:00", end: "06:00", timezone: "America/Los_Angeles"} | null}`. Coordinates normalized 0..1; kinds `fence`, `entrance`, `restricted`, `other`; polygons >=3 points. Approved geometry is advisory context, not proof of crossing. No schedule inferred when capture time absent.
- `PATCH /api/events/<id>`: `{review_status: "unreviewed"|"confirmed"|"dismissed", pinned: bool, correction: string}`; partial updates allowed, server validates.
- `GET /api/events/<id>/clip`: compressed evidence playback.
- `GET /api/outbox`: `{items: [...]}` newest first. Statuses: `pending_integration` (no channel configured, or not yet attempted), `retrying`, `sent` (only after a confirmed ntfy 2xx), `failed` (max attempts reached), `suppressed` (`last_error` says `cooldown`, `already reviewed`, `test or replay session`, or `alerts paused`). Never falsely delivered.
- `POST /api/outbox/test`: sends one test notice synchronously. 200 `{ok: true, status_code}`; 502 `{ok: false, status_code, error}` on a failed delivery; 400 when no channel is configured. Added 2026-12-08.
- `GET /api/system`: `{storage: {used_percent, free_gb, paused, message}, worker: {alive}, model: string, config_version: string}`. `config_version` names the running event policy and focus-view variant, so a run that produces no events still records what produced it. Since 2026-12-08 it also has `alerts: {channel: "ntfy"|"none", configured, pending, retrying, failed, last_sent_at}`.

### Site map and staff faces (added 2026-12-09)

Writes (POST, PUT, DELETE) must send an `Origin` header matching the server, or `Sec-Fetch-Site: same-origin`. Requests with neither, or with a cross-site value, are rejected.

- `GET /site-map`: site map page.
- `GET /api/site-map`: available slots and whether the map model is ready.
- `GET /api/site-map/ground.png`: ground-plane image.
- `GET /api/site-map/<slot>`: slot payload with tracks, zones and zone events.
- `GET /api/site-map/zones`: list zones.
- `PUT /api/site-map/zones/<id>`: create or replace a zone polygon; the zone returns to draft.
- `POST /api/site-map/zones/<id>/approve`: approve a zone.
- `DELETE /api/site-map/zones/<id>`: delete a zone.
- `GET /api/site-map/<slot>/links`: cross-camera links with reviewer corrections applied.
- `POST /api/site-map/<slot>/links/<link_id>/split`: split an automatic link.
- `POST /api/site-map/<slot>/links/merge`: merge two tracks given as `{a, b}`.
- `POST /api/site-map/<slot>/links/<link_id>/undo`: undo a link correction.
- `GET /staff-faces`: staff face allowlist page.
- `GET /api/staff-faces`: enrolled people and whether a match threshold is recorded.
- `POST /api/staff-faces`: enroll a JPEG or PNG photo (multipart `photo`, `name`, `opt_in`).
- `DELETE /api/staff-faces/<face_id>`: remove an enrolled face.

## Response objects

Video: `{id, name, created_at, captured_at, timezone, duration_s, status, media_url, frame_url, error}`. Statuses queued/processing/done/error/cancelled/evicted. Timestamps are ISO8601 UTC strings except duration/offset fields.

Job: `{id, status, progress, stage, error}`; progress 0..100, statuses queued/processing/done/error/cancelled.

Event: `{id, video_id, start_s, end_s, action, description, evidence: [string], uncertainty: string, track_ids: [string], review_status, pinned, correction, clip_url, model, config_version}`. `uncertainty` is human-readable explanation, not probability. No 0–100 threat scores.

Scene: `{status: "empty"|"queued"|"processing"|"suggested"|"approved"|"error", approved, regions, schedule, error}`. Human edits/approval cannot be overwritten by stale suggestion jobs.

Outbox item: `{id, event_id, created_at, status, action, attempts, sent_at, last_error, kind, camera_id}`. `kind` is `candidate` or `camera_stale`; `camera_stale` rows use a synthetic `event_id` of `stale:<camera_id>:<last heartbeat>`, one per silent episode. `last_error` is a short code (`HTTP 500`, `network error (...)`, `cooldown`) and never contains the topic URL or token. Deduplicate by event ID.

## Ownership and integration

- Backend worker owns `behavior/`, and `tests/test_behavior*.py` (the legacy `main.py` was removed). Expose `behavior.create_app()` so dedicated host service can avoid importing legacy model/global workers. Also integrate `/review` and blueprint into main if feasible without circular imports; host defaults to `behavior:create_app()`.
- UI worker owns `templates/review.html`, `static/review.css`, `static/review.js` and design docs only. Use this contract; no backend edits.
- Host worker owns remote environment, user services, and local `deploy/`, `scripts/compute-check.py`, `scripts/remote-compute.sh`, `docs/context/compute-host.md`. Do not start final service until backend ready.
- Root owns evaluation tooling/docs, dependency manifest/lock and integration. No worker commits or pushes.

Retain reviewed/pinned evidence during reanalysis: reject reanalysis if protected events exist unless an explicit future revisioning flow is implemented. Pending outbox entries for removed events must not survive reanalysis/eviction. Keep media/SQLite outside Git in runtime/behavior; run one worker per application process and exactly one server process.
