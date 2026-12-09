# Staff face allowlist

Status: code exists (`behavior/faces.py`, `/staff-faces`, `/api/staff-faces`). Matching runs only in saved-annotation jobs, not in live analysis. Decisions: [decisions.md](decisions.md), 2026-12-08.

## What it does

An adult staff member can be enrolled so that a person box in the review view can carry an advisory "staff match (advisory)" label. Nobody else is identified. Students must never be enrolled; the opt-in checkbox and the "adult staff only" notice are the only enforcement.

## Enrollment

- Adults on staff only, and only with their own consent.
- One photo (for example a yearbook photo), a name, and a required "staff opt-in recorded" checkbox.
- Only the face embedding is stored, on this machine. The photo is discarded.
- Each person can be deleted.
- The enrollment page has no admin gate beyond the app's existing access controls.

Embeddings are biometric data. They stay local. They never appear in logs, notices, or API list responses.

## Person box states

Each person box shows one text label and an icon. Color is never the only cue.

- "staff match (advisory)": only when a threshold is recorded and the score passes it.
- "person": no match, or no threshold.
- "face too small": the face is under `BEHAVIOR_FACE_MIN_PX`.
- "face not visible": no usable face. This is a note only. It does not change priority.

The annotated player shows the same state as text and an icon.

A staff match never lowers an event's priority or hides an event. Red appears only for observable events.

## Threshold

`BEHAVIOR_FACE_MATCH_THRESHOLD` is unset by default. Unset means no staff match is ever shown.

Measured on LFW (13,233 images, 5,749 identities; 87.3M impostor and 6,959 genuine comparisons) with YuNet and SFace through OpenCV. A per-comparison false-match rate of 1e-4 gives a cosine threshold of 0.429, with a true accept rate of 0.961. The 1% false-positive identification figure is per probe image against an assumed 100-person gallery, not per track or per day. Run `evaluation/face_threshold.py` to reproduce it.

Limits:

- These are 1:1 web-photo rates. They say nothing about CCTV range, angle, lighting, or motion blur.
- No measurement exists on campus footage. Re-measure on consented campus-like images before any use.
- The gallery size in the target is an assumption, not a deployment fact.

## Matching rules

- A face counts for a person box only when its centre lies in the central 50% of the box width and its width is 0.15 to 0.7 of the box width.
- Two qualifying faces give "person". The code never guesses whose face it is.
- A threshold outside (0, 1] counts as unset.
- A track is a staff match only when at least two sampled frames agree on one name.
- Enrollment rejects images over 25 megapixels.
- Model weights are checked against pinned SHA-256 hashes and are never downloaded during analysis.

## Blur (fails closed, with limits)

- Campus video is fully blurred by CSS until current annotation data shows where people are.
- A failed or slow annotation fetch, a script that does not load, seeking, or a gap over 1 s keeps the full-frame blur, with a notice.
- Gaps up to 1 s hold the last boxes with whole-body blur.
- With current data, the head region (the top 25% of each person box) is blurred unless the track is a staff match. The blur radius scales with head size.
- Native fullscreen and picture-in-picture are disabled because they bypass the overlay.
- Review-page source video and camera previews start blurred. A per-session "Show unblurred (reviewer)" button reveals them. The reviewer's own webcam preview is not blurred.
- The blur is in `static/annotated-player.js` and is browser-only. Downloaded evidence stays raw and access-controlled.

Known limits:

- A person the detector misses in a frame with no recent boxes is shown unblurred.
- Clip and event images elsewhere on the review page are not blurred.
- iOS native fullscreen handling is untested.

## Not wired yet

- `match()` is not called from live analysis. Saved-annotation jobs call it on up to 5 of the largest crops per track.
- Enrollment is manual and opt-in only. Nothing enrolls automatically.

## Legal notes

Not legal advice. For a California private K-12 campus:

- No audio recording (Penal Code 632).
- No cameras in restrooms or locker rooms (Labor Code 435).
- Voluntary local enrollment does not meet the elements of Labor Code 1051.
- FEHA protects religious head and face coverings (Gov. Code 12926(q), 12940(l)(2)). Decision D4 keeps covered faces to a note with no priority change.

Counsel review is required before any real pilot. See `reports/Vesta California legal limits.md` and `reports/Vesta face recognition limits.md`.
