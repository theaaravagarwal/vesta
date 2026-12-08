# Annotated video and fence experiments

This implements the accepted benchmark/saved-video phase. It does not qualify
campus deployment, theft recognition, or live fence alerts.

## What is visible

`/benchmarks` has two source-video players: a clear crossing detected in two
replays of the same episode, and the independently audited obstructed crossing
that was missed. Each artifact is bound to its source video's SHA-256. Actual
tracker observations supply person boxes and two-second trails. The scene line
is configuration, not a detected object. Detector crossing markers come only
from emitted crossings, never from ordinary line decisions. The two-second
flag display is a UI highlight, not a measured action duration.

Demo hides expected and suppressed events. Inspector exposes expected markers,
track observations and gate decisions. Person IDs are temporary within one run,
not identities. Missing or stale observations disappear; gaps are not silently
bridged. These agent-audited development examples are not held-out truth.

Saved videos have an **Annotated replay** link. Its explicit tracking job uses
the existing person model on the compute host, a bounded shared queue, and
source decoder timestamps. It preserves old events and review decisions.
Because a new tracking run has new track IDs, old event labels are not attached
to new people. Source files missing decoder timestamps fail rather than receive
invented timing. Limits: one-hour source, 30-minute worker deadline, 18,000
sampled frames and 16 MiB artifact. An unavailable artifact retains native video
playback. Browser/live overlays are deferred.

## Fence setup

Camera setup links to an experimental editor. A captured reference is required.
AI suggestions are drafts. The reviewer supplies four ordered points (top left,
top right, base right, base left), a point on the protected side, and an explicit
entering/exiting/either direction for every panel. Multiple panels support bent
fences. Numeric controls support keyboard editing. Coordinates describe the
visible image surface and do not estimate physical height.

Save and approve are distinct actions. Approval checks the latest reference and
source binding atomically and keeps the collector stopped. Editing the view or
source invalidates the previously approved geometry. This configuration does
not enable a production fence recognizer.

## Experimental recognition

`python -m evaluation.fence_behavior_benchmark --video CLIP --geometry SCENE.json
--output RESULT.json` uses the existing multimodal endpoint with paired full
frames and fence crops. It requests observable climb attempts or completed
traversals, records all candidates and failures, and requires matching approved
geometry, ordered temporal evidence, explicit direction and visible climbing.
Completed crossings additionally require visible before/after traversal.
Occlusion, broken tracks and unresolved direction cannot become supported flags.
These are model-supplied observations, not independently verified facts.

Each window sends at most four evenly spaced full-frame/crop pairs (eight images),
including its first and last sampled positions. Each image is bounded to 512px
on its longest edge; selected approximate timestamps are recorded. Five
eight-second windows maximum are processed; sources over 120 seconds are
rejected and partial coverage is explicit. Approximate ffmpeg sample times are
not frame-exact decoded source PTS. No retries or new models are downloaded.
Each request is limited to 180 seconds, 2,048 output tokens and 1 MiB response.
Model/source/geometry provenance is recorded; unavailable model digest says
unknown. This experimental command does not write production review alerts.

The existing Mobius free sample is close, nighttime, handheld footage with a
person already atop the fence at its start. It is useful for protocol and
recognition diagnostics, but moving geometry and missing initial traversal
make it unsuitable as a fixed-camera qualification example. No static fence
approval should be fabricated for this clip.

## Evaluation and compute rules

Preserve the existing qualification ledger. The separate
`fence-annotations-20260920` development cycle has an aggregate 12 compute-hour
budget, 25 GiB media cap, one baseline plus at most four variants across all
hosts. Reservations precede inference. No work is automatically scheduled past
the authorized weekend. Primary compute remains `software@100.64.0.7`.
`software@100.64.0.1` is reachable; `robotics@100.64.0.9` currently lists Ubuntu
24.04 WSL rather than the previously remembered Alpine distribution. Neither
secondary host is pooled or required. Browser camera access remains local via
SSH; no new public listener or TLS configuration was introduced.

Qualification remains unmet. The accepted held-out target is at least 100
independent events over three views (20/view minimum), at least 90% recall
overall and per view, at least 20 climb attempts and 20 completed crossings with
90% recall per type, at least one ordinary hour per view with at most three
false alerts/hour/view, and browser alert delivery within ten seconds. Software
tests, repeat episodes, and short model diagnostics do not establish these.

Next recognition work needs independently audited fixed-view positives and
ordinary fence contact, frozen session-separated held-out footage, and one
measured change at a time. Broader observable door manipulation, object removal
and other site events need separate contracts and datasets; intent or guilt
must not be inferred.

## Verification and rollout

The real successful trace exports 575 frame records; the known miss exports
461 records and only the expected marker. A real two-second saved-video smoke
run on the primary GPU completed its queued tracking job and returned ten
samples with a source-bound annotation artifact. Browser checks cover both
players, seek/startup timing, marker visibility, mobile layout, and keyboard
fence editing followed by explicit approval. The latter used an isolated local
fixture and did not approve any real camera.

Host rollout is incremental: prior host-specific application and review-page
changes are preserved. Backups, the SQLite snapshot and installed-file manifest
are in `runs/annotation-deploy-20260920/` on the primary host. Only
`vesta-web.service` is gracefully reloaded; inference and collectors retain
their configuration. The SSH tunnel remains the entry point.


The primary-host protocol diagnostic initially exceeded the installed model's
32,768-token context: 39,000 prompt tokens at the original image budget, 35,032
at 512px and 34,344 at 384px. Reducing image count to four paired samples at
512px completed in 3.176 seconds with **zero candidates**. This fixed the request
failure but did not recover the visible fence action; no recognition change was
promoted and no accuracy success is claimed. The artifact is
`runs/fence-annotations-20260920/protocol-diagnostic.json`.

All attempted calls, including a missing-ffmpeg preflight, remain charged.
`attempt-audit.json` corrects the initially incomplete image-configuration
metadata without removing reservations: four distinct configurations and 11.024
seconds charged across the diagnostic calls and saved-replay smoke. The cycle
has about 4.1 MiB of new media/artifacts and no background experiment remains.
The original qualification ledger was not changed.

Existing scoped type-hierarchy detector exceptions in the local, untracked `.impeccable/config.json`
are retained: Jinja stylesheet links are not resolved by that detector, while
browser screenshots confirm distinct heading/body sizes. No new ignore was
added for the annotation player or fence editor.
