# Decisions and provenance

## Decisions

- Treat this work as a human-reviewed safety aid. Model scores are uncalibrated outputs, not probabilities or determinations of misconduct.
- Build evaluation and configuration hygiene before adding more cameras or operational automation.
- First deliverable is uploaded public-footage behavior analysis; target-camera footage remains unavailable. Add consented target-camera examples before any deployment-quality claim.
- Do not assume cross-host GPU/VRAM pooling. Measure actual inference placement and contention before selecting a multi-camera design.
- Frigate is an architectural/workflow reference, not a dependency decision.
- Product scope clarified 2026-09-16: Vesta is a general AI-assisted, human-reviewed surveillance service. The current fence-facing camera and climbing clips are a diagnostic test case, not the default campus camera or the main event class. Most intended cameras will view relevant activity from roughly 50 ft or less; that is a planning assumption, not a measured image-quality guarantee. Camera-specific scene context and evaluation take priority over a universal fence rule.
- Deployment shape clarified 2026-09-16: the first working demo uses one camera, but the product must serve a network of cameras with a shared review workflow and centralized compute. Future camera identity, scene policy, health, retention, and evaluation results must remain per camera; a single-camera demo must not be treated as the final architecture or proof of multi-camera capacity.

## Infrastructure provenance

- Primary host verified directly through SSH during setup: `software@100.64.0.7`, Ubuntu 24.04, RTX 4090 Laptop GPU with 16 GB VRAM, 32 GB RAM; intended checkout path `/home/software/vesta`.
- Possible future host: `robotics@100.64.0.9`, Windows with SSH and WSL Alpine. This remains user-reported and uninspected. It is out of scope for implementation until separately authorized and validated.
- See [compute-host.md](compute-host.md) for the host notes maintained separately.

## Repository provenance

The configured Git remotes identify `theaaravagarwal/vesta` as origin and `flappybird1084/vesta` as upstream. No license file or license declaration was found in the inspected repository, so reuse and redistribution terms remain unresolved; do not infer permission from the fork relationship.

## Evidence boundaries

Repository behavior claims refer to the checked-out files and line references in [project status](project-status.md). Primary-host hardware was inspected; future-host notes are user-reported unless separately attributed in compute.md. No camera footage or evaluation labels were available during this documentation pass.

## Accepted implementation decisions (2026-09-15)

- Broad observable behavior candidates: climbing, unusual entry, possible tampering, and descriptions of other visible actions. Clothing and appearance alone are not alert criteria.
- Favor event recall initially, but report false alerts on routine people and preserve uncertainty.
- Scene boundaries are proposed by AI, then approved or edited with polygons. Capture time and schedules are optional; unknown time cannot imply after-hours activity.
- Timeline review cards provide confirm/dismiss/correction/pin. Notification outbox had no external delivery integration until 2026-12-08; see the alert delivery decisions below.
- Retention has no fixed expiry: clean under storage pressure, protecting confirmed incidents and pinned clips. Pause rather than delete protected evidence.
- Learning means collecting reviewed corrections; no automatic identity enrollment (superseded 2026-12-08, see below) or self-training. Future cross-camera work is incident-only path linking with uncertain matches (superseded 2026-12-08, see below).
- Primary host runs inference and future training; those workloads share 16 GB VRAM and must be scheduled, not assumed concurrent.

## Experiment hygiene decisions (2026-09-15)

- Event prompt policy and spatial focus views are independent settings. Coupling them meant the one recorded focus-capable configuration also changed the prompt, and the resulting suppression of every event could not be attributed to either change.
- The isolated experiment app refuses to start without an explicit variant selection rather than inheriting production defaults.
- Prediction artifacts carry the serving model and config version, so a run that produced no events still records the configuration that produced none.
- Neither focus views nor any other candidate is promoted by these changes; production defaults are unchanged and the known detection failures remain unresolved.
- Focus views were scored on 2026-09-15 and not promoted: fewer matched labeled events and lower precision than the control, plus one clip lost to an inference failure. `BEHAVIOR_FOCUS_VIEW=0` stays the production default and the code path stays available for further experiments.
- Event merging gained a gap tolerance (`BEHAVIOR_MERGE_GAP_S`) because overlapping windows report one action several times. It is recommended but not yet the default: the evidence comes from the same three development clips that exposed the problem.
- Benchmark records under `docs/context/benchmarks/` are generated by `evaluation/record_run.py` from run artifacts, never written by hand, and every record is linked from the runs index in the public benchmark. Tests enforce the links.

## Alert delivery decisions (2026-12-08)

User decision, 2026-12-08:

- Each new candidate event produces one advisory notice worded as "candidate needs review". It names the camera or video label and the action category and says the item is advisory and unreviewed. It never includes footage, model free text, threat levels, probabilities, identity or intent.
- Delivery goes through ntfy (`VESTA_NTFY_URL`, optional `VESTA_NTFY_TOKEN`). Without a URL, nothing is sent and rows stay `pending_integration`.
- A row becomes `sent` only after ntfy answers 2xx. Other answers retry with exponential backoff (30 s doubling, or the 429 `Retry-After`), up to `VESTA_ALERT_MAX_ATTEMPTS`, then `failed`. Redirects count as failures.
- Per-camera cooldown (`VESTA_ALERT_COOLDOWN_S`, default 60 s): another candidate from the same camera inside the window is marked `suppressed` with reason `cooldown`, never `sent`. Uploaded-video events have no camera and are not cooled down. Candidates that were already reviewed before delivery are `suppressed` with reason `already reviewed`, because the notice would call them unreviewed.
- Candidates from supervised test sessions or replay (non-live) sources are `suppressed` with reason `test or replay session`, and candidates from a camera whose collector reports alerts paused are `suppressed` with reason `alerts paused`. Neither may page a phone.
- A boundary camera that should be running but has stopped sending heartbeats gets one `camera_stale` notice per silent episode ("camera not reporting"). It repeats only after the camera reports again and falls silent again.
- With `BEHAVIOR_TAMPER_CHECK=1`, the live collector compares a downscaled grayscale frame every few seconds against a reference taken after startup. A covered (near-uniform), defocused (low sharpness) or repointed (low correlation) view that persists for several checks yields one `camera_tamper` notice per episode: "camera view may be obstructed or moved; needs review". It clears after the same number of healthy checks. Like `camera_stale`, it skips the cooldown, test/replay and paused rules at delivery; the collector never raises it for replay or test sessions. It is a heuristic and can misfire when lighting changes sharply; it never includes footage or model text.

ntfy hardening (recommended for any real deployment):

- Self-host ntfy with `auth-default-access: deny-all`, so an unguessed topic is not the only protection.
- Create one token for Vesta, limited to write-only on its topic, and set it as `VESTA_NTFY_TOKEN`. Give phones a separate read-only user.
- Set `cache-file` in the ntfy server config so notices survive a server restart.
- Logs must never contain the token, the topic URL or RTSP credentials. Vesta logs only the ntfy host and a status class, and send errors never include `str(exc)`.

## Event gate and merge decisions (2026-12-08)

Measured on the development splits of `evaluation/manifests/public-positives-v1.json` (33 clips, 43 labeled events) and `evaluation/manifests/meva-hard-negatives-v1.json` (67 clips, 0.56 h of routine activity). Model `qwen3-vl:8b-instruct`, baseline prompt (r2), 16 frames per 8 s window. The runs were split across hosts .7, .1 and .3 and merged with `scripts/merge_shards.py`. The keyword gate was then replayed offline from the recorded candidates. Labels come from Haiku and Sonnet review of contact sheets (see the manifests' `label_source`), and the held-out splits were not scored.

| Config | Exact-action matches (of 43) | Any-action recall | False alerts on positive clips | False alerts per hour, hard negatives |
|---|---|---|---|---|
| Gate on, merge gap 0 (old default) | 15 | 0.42 | 29 | 21.5 |
| Gate on, merge gap 4 s | 17 | 0.44 | 19 | 21.5 |
| Gate on, merge gap 8 s | 16 | 0.42 | 18 | 21.5 |
| Gate off, merge gap 0 | 22 | 0.81 | 99 | 112.8 |
| Gate off, merge gap 8 s | 21 | 0.74 | 58 | 98.5 |

- `BEHAVIOR_MERGE_GAP_S` now defaults to 4. Matches rose from 15 to 17 and duplicate alerts on positive clips fell from 29 to 19, with no change on the hard negatives. This met the rule set before scoring: recall up, false alerts per hour not worse.
- The keyword gate stays on. Turning it off roughly doubles recall but raises false alerts on routine footage about five times, which fails the same rule. The model often finds the right moment but names the wrong action. Better action wording or a second-pass check is the next thing to try, before loosening the gate.
- The model still misses more than half of the labeled events, and it raises about 21 false alerts per hour on hard negatives at this operating point. These are development numbers on public footage, not a deployment claim. The held-out splits stay unscored until a configuration is frozen.

## Frame rate frozen for held-out scoring (2026-12-08)

Same development splits, model and prompt as above, merge gap 4 s. The 8-frame run sends 8 frames per 8 s window (`BEHAVIOR_SAMPLE_FPS=1`) instead of 16.

| Frames per window | Exact-action matches (31 shared positive clips) | False alerts on positive clips | False alerts per hour, hard negatives (67 clips, 0.56 h) |
|---|---|---|---|
| 16 (old default) | 16 | 19 | 21.5 (12) |
| 8 | 17 | 10 | 16.1 (9) |

- `BEHAVIOR_SAMPLE_FPS` now defaults to 1. It met the rule set before scoring (false alerts per hour not worse) and was also better on positives and 1.75x faster on host .7. At gap 0 the 8-frame negatives gave 17.9 per hour (10).
- All 8-frame false alerts on negatives were "climbing", in 9 of 67 clips.
- This configuration is now frozen for held-out scoring. One held-out result was seen before freezing: on 2026-12-08 a host status check printed the 8-frame held-out positive score (strict precision 0.50, recall 0.35). The choice above rests only on the development numbers in this table.
- The fence recognition request (`behavior/fence_recognition.py`) takes its frames from the analyzer's extraction at `SAMPLE_FPS`, so it also sends fewer frames now. That change has no separate evidence.
- Run artifacts: `runs/shards/neg-fps1-analysis.txt`, `runs/shards/fps-analysis.txt` (gitignored).

## Identity and cross-camera reversal (2026-12-08)

Team lead decision, 2026-12-08, made after research, a fact-check and an LLM council. It reverses two earlier rules, listed under "Supersedes" below. It is not legal advice.

- D1 Face allowlist for adult staff only. A staff member is enrolled from one photo (for example a yearbook photo), a name, and a required "staff opt-in recorded" checkbox. Students must never be enrolled; the checkbox and the "adult staff only" notice are the only enforcement. Only the embedding is stored; the photo is discarded. Each person can be deleted. Embeddings are biometric data: local only, never in logs or notices, never in API list responses.
- D2 Person boxes carry text and an icon, never color alone: "staff match (advisory)", "person", "face too small", "face not visible". Red only when an observable event fires.
- D3 "Looks suspicious" is not a criterion. Red comes only from observable events: restricted zone entry, dwell, climbing, unusual entry. After-hours applies only with an approved schedule and a known capture time.
- D4 A covered face is a note only ("face not visible"). No priority change in v1.
- D5 Display blur fails closed, with stated limits. Campus video is fully blurred until current annotation data shows where people are. A failed or slow annotation fetch, a script that does not load, seeking, or a gap over 1 s keeps the full-frame blur, with a notice. Gaps up to 1 s hold the last boxes with whole-body blur. With current data, the head region (top 25% of each person box) is blurred unless the track is a staff match. Native fullscreen and picture-in-picture are disabled because they bypass the overlay. The blur is in the browser only; downloaded evidence stays raw and access-controlled. Known limits are in `face-allowlist.md`.
- D7 Cross-camera links are automatic and labelled "possibly the same person · auto-linked, unreviewed". A reviewer can split, merge or undo a link. Corrections persist and win. Links never carry identity.
- D10 No staff match is shown unless a threshold is recorded in `BEHAVIOR_FACE_MATCH_THRESHOLD`; unset means never. A staff match never lowers an event's priority or hides an event.

Threshold measurement (D10): LFW, 13,233 images, 5,749 identities; 87.3M impostor and 6,959 genuine comparisons; YuNet detector and SFace embedding via OpenCV. A per-comparison false-match rate of 1e-4 gives a cosine threshold of 0.429, with a true accept rate of 0.961. The 1% false-positive identification figure is per probe image against an assumed 100-person gallery. It is not a per-track or per-day rate. LFW is adult web photos, so it says nothing about a child's false-match rate or about CCTV range, angle or lighting. The variable is not set by default.

Limits: `match()` runs only in saved-annotation jobs, not in live analysis. Matching rules are in `face-allowlist.md`. The enrollment page at `/staff-faces` has no admin gate beyond the app's existing access controls. Legal limits for a California private K-12 campus are in `reports/Vesta California legal limits.md` and `reports/Vesta face recognition limits.md`. Counsel review is required before any real pilot.

Supersedes:

- From the 2026-09-15 learning decision: "no automatic identity enrollment". Enrollment is now manual and opt-in, and never automatic.
- From the 2026-09-15 learning decision: "Future cross-camera work is incident-only path linking with uncertain matches." Cross-camera links are now automatic, labelled unreviewed, and correctable (D7).
- The blanket rule in `AGENTS.md` and `PRODUCT.md` against any identity claim is narrowed to match D1 and D3.

See [face-allowlist.md](face-allowlist.md) and [site-map.md](site-map.md).

## Held-out result for the frozen configuration (2026-12-08)

Frozen configuration: `qwen3-vl:8b-instruct`, baseline prompt, 8 frames per 8 s window, merge gap 4 s (config version `temporal-v3-bounded-r2-gap4-fps1-evidence2`). Held-out splits, scored once: positives from `public-positives-v1.json`, hard negatives from `meva-hard-negatives-v2.json` (53 clips). The development negatives were `meva-hard-negatives-v1.json` development (67 clips), which is a subset of v2 development; no clip or source video is shared with the v2 held-out split, whose cameras (G300, G328, G331, G341, G421, G436, G509) are all absent from the development negatives.

| Split | Result |
|---|---|
| Positives (16 clips, 20 labeled events), exact action | 7 matched, 7 false alerts, 13 missed: precision 0.50 (95% Wilson 0.27-0.73), recall 0.35 (0.18-0.57) |
| Positives, any action | 9 matched, 5 false alerts, 11 missed: precision 0.64 (0.39-0.84), recall 0.45 (0.26-0.66) |
| Hard negatives (53 clips, 0.44 h routine activity) | 10 false alerts, 22.6 per hour (development was 16.1) |

- Every held-out false alert on routine footage was "climbing", one each in 10 of 53 clips. All 53 clips completed; none failed.
- The held-out false-alert rate is higher than on development and the positive intervals are wide. With 16 positive clips and under half an hour of negatives, this is a small public-footage check, not a deployment or campus-readiness claim.
- The positive score was seen once before freezing (noted above); this table is the first look at the negatives.
- The obvious next target is the "climbing" false alert on routine footage: it is the only false-alert class on both negative splits.
- Run artifacts (gitignored): `runs/shards/ho-neg-merged`, `runs/shards/ho-neg-sweep.json`, `runs/shards/sim-ho-pos-fps1`.

## Stair demotion for "climbing" alerts (2026-12-09)

Development splits only (held-out data is spent and was not used). Source: recorded 8-frame runs `runs/shards/neg-fps1-merged` (67 clips, 0.56 h) and `runs/shards/pos-fps1-merged` (31 of 33 positive clips ran), merge gap 4.

- Diagnosis: all 9 development false alerts on routine footage are people walking up or down a staircase that the model called "climbing" (cameras G329, G419, G508). Every description or evidence line names stairs, a staircase or a stairwell; contact sheets for two were checked, and one (G419 s03, "staircase railing") shows a walker behind a balustrade. The one stair-worded climbing event on positives (`fence-train-suspicious4`) is already a false alert there.
- Rule, fixed before scoring: promote only if development false-alert rate drops and exact-action matches on positives fall by at most 1.
- Change: a climbing candidate whose description or evidence matches `stair|stairs|staircase|stairwell|escalator` (`is_stair_climb` in `behavior/worker.py`) is demoted, not dropped. It stays in the review timeline with "Stairs mentioned: likely routine stair use; check before acting." appended to its uncertainty text. Its outbox row is created as `suppressed` with reason "stairs mentioned", so it sends no notification and the outbox shows why. Merged windows stay demoted only if every merged window is stair-worded. Env `BEHAVIOR_CLIMB_STAIR_VETO` (default 1; 0 restores the old behavior); config version gains `-stairsdemote`. This keeps the earlier favor-recall decision: no candidate is lost.
- Scoring is offline replay of recorded output (`merge_sweep.py --demote-stairs`, gap 4); the demotion is a post-model text rule, so it equals a flag-on run minus sampling noise. The replay drops demoted events before merging for the notify view; live merging keeps a mixed group alert-worthy, so live notify counts can differ slightly.

| View | Positives exact TP / FP / FN | Negatives FP | FP/h |
|---|---|---|---|
| Candidates (timeline), unchanged | 17 / 15 / 24 | 9 | 16.1 (clips 9/67, Wilson 7-24%) |
| Would notify, flag on | 17 / 14 / 24 | 0 | 0 (0/67, Wilson 0-5.4%) |

- Decision: promoted as a demotion; candidate-level recall and false-positive counts are unchanged and the notify-level rate on dev negatives drops from 16.1 to 0 per hour. Caveats: the pattern was written after reading the 9 false alerts, so the zero is in-sample; it depends on the model saying "stairs" in its own text; a real climb whose text mentions stairs would be demoted (visible in the timeline, no notification). The held-out splits are spent, so this has no untouched held-out estimate, and the 10 held-out false alerts were not inspected.
- Not tried: a stricter climbing definition in the prompt, a second-pass verification, or a track-geometry check.
