# Vesta roadmap, test cases and data sources (2026-12-08)

Produced by two Haiku research tracks with three-vote adversarial verification, a Fable overseer that ranked the findings, and a Haiku dataset scout with two independent checkers. Sources are linked inline.

**Correction after this was written.** The overseer assumed the sims ran with a 4096-token Ollama context. They did not. The sims call the `vesta-inference` Ollama on `127.0.0.1:8078`, whose process environment sets `OLLAMA_CONTEXT_LENGTH=32768`. The 4096 setting belongs to the system Ollama on port 11434, which Vesta doesn't use. Truncation is therefore unlikely to explain the weak smoke results. The rerun after the prompt fix records `prompt_tokens` per attempt, which settles it.

## 1. Candidate verdicts

| Candidate | Worth | Cost | Depends on | Verdict |
|---|---|---|---|---|
| Set `num_ctx` explicitly on .7, confirm with persisted `prompt_tokens`/`finish_reason` and `ollama ps` | High | Minutes | None | Do now ([Ollama context](https://docs.ollama.com/context-length)). |
| Rerun UCA smoke: baseline, observable-v3, qwen2.5vl 3b/7b | High | 1 GPU run each | Context fix | After context fix. Current numbers are confounded; do not drop any of them yet. |
| MEVA KPF manifest builder (positives and hard negatives, licence column) | High | 1 to 2 days | MEVA video fetched for chosen clips | Do now. Annotations are local; the video is not. |
| Camera-level eval split | High | Small, inside the builder | Manifest builder | Do with builder. Cross-dataset AUC falls to 0.499 ([arXiv 2606.29506](https://arxiv.org/abs/2606.29506)). |
| Operating point on every alert rate (threshold, clip length, matching rule) | High | Small | None | Do now in `record_run.py` output ([same](https://arxiv.org/abs/2606.29506)). |
| Scoring tolerance from MEVA timing (starts 1 s before door moves) | Med | Small | Manifest builder | After builder. Set point tolerance from it, then check IoU 0.3 ([MEVA definitions](https://gitlab.kitware.com/meva/meva-data-repo/-/raw/40f68e52b0affbdceb31f0f61417433863ffdc8b/documents/MEVA-Annotation-Definitions.pdf)). |
| Tracker config and fps audit | High | Half a day | None | Do now. Ultralytics assumes 30 fps without timing metadata, and its default tracker is not ByteTrack ([Ultralytics](https://docs.ultralytics.com/modes/track)). The G336 miss may sit here. |
| CrossingEngine ID stitching | Med | Built | MEVA crossing set | Keep off by default. It helped one trace and not another.  |
| `BEHAVIOR_TRACK_SAMPLING=even`, `BEHAVIOR_FRAME_WIDTH` | Med | Built | Context fix, manifest | Ablate after rerun, one variable at a time. |
| Ollama `format` JSON schema, repeated in prompt | Med | Small | Context fix | After rerun, as its own ablation ([Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)). |
| Multi-frame confirmation before raising an event | Med | 1 day | Labeled negatives | After manifest. The 52% to 4% figure does not transfer ([arXiv 2607.03131](https://arxiv.org/abs/2607.03131)). Thin evidence. |
| Night/IR/thermal person-detection check | High | 1 day | Dataset download | Do now, in parallel. Detector only, no VLM needed. |
| Staged consented break-in and night recordings | High | A recording session | People, site, camera | Schedule now. The only source of break-in recall. |
| ntfy `deny-all`, token handling, log grep for secrets | High | Hours | None | Do now ([ntfy config](https://docs.ntfy.sh/config/), [OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)). |
| ntfy `cache-file` so notices survive restart | Med | Minutes | None | Do with the above ([ntfy config](https://docs.ntfy.sh/config/)). |
| systemd `WatchdogSec` and `Restart=` | Med | Hours | None | Do now ([systemd](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)). |
| go2rtc API off untrusted networks, localhost restream | Med | Hours | Live camera | After a camera exists ([go2rtc](https://github.com/AlexxIT/go2rtc/blob/master/README.md)). |
| Start/end pairing test; CP-01 "unverified" state | Low | Small | None | Skip. The queue already holds every candidate as unreviewed, and CP-01 excludes video ([CP-01 scope](https://www.securityindustry.org/industry-standards/cp-01-2019/)). |
| i-LIDS layout, IEC 62676-4, TMA-VMS-01, NIST FIVE, MOT17 numbers | Low | None | None | Skip as reference only. i-LIDS data is withdrawn ([gov.uk](https://www.gov.uk/imagery-library-for-intelligent-detection-systems)). Keep one idea: stratify clips by lighting and angle ([NIST](https://www.nist.gov/node/1199546)). |
| "Abnormal clothes" detection | None | None | None | Skip. decisions.md bars clothing and appearance as alert criteria. Night person detection and observable actions cover the real goal. |

## 2. Ranked roadmap

1. Make the VLM measurable. Read one persisted attempt, confirm truncation, set `num_ctx` from measured `prompt_tokens` against 16 GB VRAM, and rerun the four smoke configurations unchanged.
2. Audit the tracker: which config loads, effective fps, and wall-clock `track_buffer` at Vesta's 5 fps uploads. Replay the G336 trace after any change.
3. Build the MEVA manifest with a camera-level split, a licence column, and hard negatives. Fetch only the video for selected clips.
4. Run the night/IR/thermal detector check on .1 (should fit in 3 GB; measure) while .7 runs VLM work.
5. Harden delivery and supervision: ntfy `deny-all`, cache file, log grep, systemd watchdog. None of it needs the GPU.
6. Record the staged consented set: climbing, forcing a door or window, tampering with a camera or lock, each in day, dusk, and IR night, plus routine negatives on the same camera.
7. Run ablations one variable at a time on the manifest: sampling, frame width, `format` schema, ID stitching, multi-frame confirmation. Record each with `record_run.py`.
8. Add camera tamper detection (cover, defocus, repoint). It is unbuilt and the research has no usable spec, so start with a frame-difference and sharpness check on staged clips.
9. Run a one-camera end-to-end soak, then repeat the acceptance catalogue on a second camera before any multi-camera claim.

## 3. Acceptance test catalogue

The gates (10 s latency, 0.90 recall, 3 unmatched alerts per hour) are project decisions with no external source. With small N, report counts and the operating point.

| Area | Scenario | Setup | Pass criterion | Data |
|---|---|---|---|---|
| Event accuracy | Person enters or exits through a structure | Held-out MEVA cameras, crossing engine | Strict recall at project gate, counts and operating point reported | MEVA |
| Event accuracy | Person opens facility door | Same | Same; event start within MEVA timing tolerance | MEVA |
| Event accuracy | Climbing, forced entry, tampering | Staged clips through the full pipeline | Each staged event yields one candidate of the right category | Staged |
| Hard negatives | Routine pick-up, put-down, carrying, talking, vehicle door or trunk | MEVA negatives | Zero tampering or forced-entry candidates; false alerts per hour reported | MEVA |
| Hard negatives | Self-closing door, person walking past a door | MEVA and staged | No door-forcing candidate | MEVA, staged |
| Night/IR | Person walking in an IR-lit scene | Detector only | Person-level recall reported per lighting stratum | Staged, public night set |
| Thermal | Person in thermal view | Detector on G479 clips | Recall reported; no claim if below gate | MEVA G479 |
| Night action | Climbing or forcing a door in IR | Full pipeline | Candidate raised; never labelled "after hours" unless capture time is known | Staged |
| Occlusion | Person passes behind a pillar or vehicle mid-crossing | Saved traces, stitching on and off | One crossing, not zero or two | MEVA traces, staged |
| Stream loss | RTSP feed drops | Kill the relay | One `camera_stale` notice per silent episode; repeats only after recovery and a new silence | Live or replayed feed |
| Tamper | Lens covered, defocused, repointed | Staged | One camera-health notice, no person events. New and thinly specified. | Staged |
| Alert delivery | New candidate | Local ntfy | `sent` only on 2xx; text has no footage, free text, scores or identity | Synthetic |
| Alert delivery | ntfy returns 500 or 429 | Mock server | Backoff from 30 s or `Retry-After`, then `failed` at max attempts | Synthetic |
| Alert delivery | Two candidates from the same camera within 60 s; replay source; alerts paused | Synthetic events | `suppressed` with the correct reason, nothing sent | Synthetic |
| Alert security | Anonymous publish and subscribe | ntfy with `deny-all` | Both rejected; logs contain no RTSP credentials or tokens | Local |
| Supervision | Worker hangs | Stop the keep-alive | Unit fails within `WatchdogSec` and restarts | Host |
| Review workflow | Confirm, dismiss, correct, pin | Keyboard only | Decisions persist across restart, stay separate from model output, state is not colour-only | UI test |
| Failure accounting | VLM returns malformed or truncated output | Forced failure | Clip counted as a miss in the strict score, attempt persisted | Synthetic |

## 4. Data strategy

MEVA gives positives only for routine events and negatives for the alarming ones. It can measure crossing recall and false-alert rate, never break-in recall.

Mapping to the label strings in `behavior/` and `evaluation/` (`boundary_entry`, `door_use`, `object_tampering`, `climbing`, `fence_crossing`):

- `person_enters_scene_through_structure` (756/111) and `person_exits_scene_through_structure` (727/120): positives for `boundary_entry` and CrossingEngine crossings. They are also hard negatives for `climbing`, `fence_crossing` and any VLM "unusual entry" candidate, because they are routine.
- `person_opens_facility_door` (387/118): positive for `door_use`, hard negative for forced entry.
- `person_closes_facility_door` (7/7): too thin to score. Use as hard negatives only.
- `person_picks_up_object` (689/45), `person_puts_down_object` (592/37), `person_carries_heavy_object` (421/13): hard negatives for `object_tampering`.
- `person_opens_vehicle_door` (188/58), `person_opens_trunk` (17): hard negatives for vehicle tampering.
- `person_talks_to_person` (653/139): hard negative for loitering-style false alerts.
- Vehicle activities: background negatives.
- G479 thermal clips: a separate stratum, never pooled with visible-light scores.

The 2020 MEVA paper says about 22 annotated hours are public, under CC-BY-4.0 ([arXiv 2012.00914](https://arxiv.org/abs/2012.00914)). The local 769-clip repo is the authority on what exists now.

For climbing, forced entry, tampering and night, staged recordings with written consent are the primary source; decisions.md already requires consented target-camera footage before any deployment claim. Record each action on the real camera type at about 50 ft or less, in day, dusk and IR night, with matched routine negatives.

Public supplements are candidates named from memory, with licence and access unverified. Confirm each before download, via Kaggle or direct links (no HF token):

- LLVIP for paired visible and infrared pedestrians.
- FLIR thermal and KAIST multispectral, which are driving viewpoints and so only sanity checks.
- UCF-Crime burglary and vandalism classes (UCA annotates UCF-Crime), for evaluation only.
- NWPU Campus for climbing classes: academic-only, reference only ([NWPU Campus](https://campusvad.github.io)).

Do not use scraped doorbell or social-media footage, VIRAT ground video without the per-user agreement ([VIRAT](https://viratdata.org)), re-identification or clothing-attribute datasets, face datasets, or the sequestered MEVA hours. Commit manifests and labels only; media stays out of git.

## 5. What not to do

- Do not alert on clothing, appearance, or anything implying identity, intent or guilt.
- Do not rank models or prompts on pre-fix results, or tune on the three development clips.
- Do not infer "after hours" from darkness.
- Do not add cameras, fine-tune, or self-train before the manifest exists.
- Do not pool thermal and visible scores, or report a rate without its operating point.

## Dataset candidates checked by the scout

Licences are as stated by each source and were not reviewed by a lawyer. Use all of these for internal evaluation only.

| Dataset | Access | Size | Use for Vesta | Licence |
|---|---|---|---|---|
| UCF-Crime with fence climbing | Kaggle `ibrahimarif31/ucf-crime-with-fence-climbing` | 4.0 GB | Climbing positives | CC0 per Kaggle metadata |
| UCF-Crime full videos | Kaggle `mission-ai/crimeucfdataset` | 18 GB | Burglary, vandalism and robbery positives, scored against UCA temporal labels | Not stated |
| UCA temporal annotations | github.com/Xuange923/Surveillance-Video-Understanding | Small | Event intervals for UCF-Crime | Research use only |
| DCSASS | Kaggle `mateohervas/dcsass-dataset` | 0.8 GB | Short labelled UCF-Crime segments | CC BY-NC-SA 4.0 |
| LLVIP | Kaggle `almalink/llvip-dataset` (original: github.com/bupt-ai-cz/LLVIP) | 4.0 GB | Night visible and infrared pedestrian detection from surveillance cameras | Non-commercial (original terms) |
| ExDark, YOLO format | Kaggle `huyle411/exdark-yolov11-format` | 0.3 GB | Low-light person detection | MIT per Kaggle; original terms unclear |
| NWPU Campus | campusvad.github.io | 76.6 GB | Fixed-camera fence climbing | Academic, non-commercial |
| MEVA | AWS `mevadata-public-01` with KPF annotations | 516 GB total | Door and structure hard negatives and crossing positives | CC BY 4.0 |
| KAIST multispectral, FLIR ADAS | Project page, request form | 36 GB, gated | Thermal pedestrians from a driving viewpoint; sanity checks only | Non-commercial |

The scout skipped datasets labelled by clothing, identity or appearance. The project bars those as alert criteria.

## Appendix: verified research syntheses

## Bottom line

Vesta's evidence is too thin to tune anything yet. Do three things first: fix the VLM context and tracker settings so results are measurable, build a licensed labeled set with hard negatives split by camera, and state an operating point with every alert rate. Change production defaults only after labeled evidence exists.

## Ranked actions

1. **Fix the VLM context and fps path (cheap, blocks everything).** Confirm the effective `num_ctx` with `ollama ps` and set it explicitly. The docs conflict on the default (see gaps). Source: [Ollama FAQ](https://docs.ollama.com/faq), [context-length page](https://docs.ollama.com/context-length).
2. **Build hard-negative event cases from MEVA.** MEVA defines door and structure activities as separate types, including person_opens_facility_door, person_closes_facility_door, person_enters_scene_through_structure and person_exits_scene_through_structure, so each maps one-to-one to a Vesta test case ([MEVA definitions](https://gitlab.kitware.com/meva/meva-data-repo/-/raw/40f68e52b0affbdceb31f0f61417433863ffdc8b/documents/MEVA-Annotation-Definitions.pdf)). Three rules supply negatives. Grabbing an already open door is not opens-door, but grabbing a door that has started closing is ([MEVA definitions](https://gitlab.kitware.com/meva/meva-data-repo/-/raw/40f68e52b0affbdceb31f0f61417433863ffdc8b/documents/MEVA-Annotation-Definitions.pdf)). Automatic closings are excluded from closes-door, so a self-closing door is a negative for human close ([same](https://gitlab.kitware.com/meva/meva-data-repo/-/raw/40f68e52b0affbdceb31f0f61417433863ffdc8b/documents/MEVA-Annotation-Definitions.pdf)). Object-handling labels (person_picks_up_object, person_puts_down_object, person_carries_heavy_object, person_sits_down) are confirmed among the first 28 activities and fit tampering negatives ([same](https://gitlab.kitware.com/meva/meva-data-repo/-/raw/40f68e52b0affbdceb31f0f61417433863ffdc8b/documents/MEVA-Annotation-Definitions.pdf)).
3. **Set scoring tolerance from MEVA timing.** A facility-door event starts 1 s before the door moves (or when the person first appears) and ends after the door stops ([MEVA definitions](https://gitlab.kitware.com/meva/meva-data-repo/-/raw/40f68e52b0affbdceb31f0f61417433863ffdc8b/documents/MEVA-Annotation-Definitions.pdf)). Use this to set the window, then test whether the temporal IoU >= 0.3 rule matches it.
4. **Report with an operating point.** A surveillance audit reports 31,931 false alarms per hour at a "favourable operating point" the abstract does not define ([arXiv 2606.29506](https://arxiv.org/abs/2606.29506)). Every false-alerts/hour figure in Vesta should state the threshold, clip length and matching rule.
5. **Split evaluation by camera or scene.** Same-dataset AUC averages 0.704, but cross-dataset AUC averages 0.499, which the paper calls chance ([arXiv 2606.29506](https://arxiv.org/abs/2606.29506)). Standard benchmarks train and test on one scene, so a fixed-camera claim needs a camera-level split ([same](https://arxiv.org/abs/2606.29506)).
6. **Ablate multi-frame confirmation.** Temporal voting before raising an event is a concrete, testable step. The abstract reports fire/smoke false alarms falling from 52% to 4%, but the paper does not state its matching or per-hour metric, so that number does not transfer ([arXiv 2607.03131](https://arxiv.org/abs/2607.03131)). Its knobs (multi-frame confirmation, confidence-weighted voting, cascaded filtering) are what a pre-registered threshold sweep should vary ([same](https://arxiv.org/abs/2607.03131)).
7. **Audit tracker config and fps.** ByteTrack matches high-score detections first, then low-score ones to unmatched tracklets, and deletes unmatched low-score detections as background ([ByteTrack](https://ar5iv.arxiv.org/html/2110.06864)). A lost tracklet survives 30 frames, so the wall-clock gap is buffer/fps: 1 s at 30 fps, 3 s at 10 fps ([same](https://ar5iv.arxiv.org/html/2110.06864)). Raising `track_buffer` is the documented fix for ID flicker ([Ultralytics](https://docs.ultralytics.com/modes/track)). Ultralytics falls back to 30 FPS without usable timing metadata, which distorts dwell and tripwire timers on low-fps cameras ([same](https://docs.ultralytics.com/modes/track)). Its default tracker is ultralytics-tracker.yaml with ReID on, not ByteTrack or BoT-SORT, so confirm which config loads ([same](https://docs.ultralytics.com/modes/track)).
8. **VLM sampling and budget.** Qwen3-VL samples video at fps=2 by default. A fixed frame count needs num_frames with fps set to None. Pixel budgets come from min_pixels and max_pixels, and total_pixels should stay under 24576 * 32 * 32 ([Qwen3-VL repo](https://github.com/qwenlm/qwen3-vl)). Vesta's 8 s window at 2 fps gives 16 frames, which matches this default. Qwen3-VL needs Ollama 0.12.7 or newer, and its 256K native context is not Ollama's default, so size the window explicitly ([Ollama library](https://ollama.com/library/qwen3-vl)). Pass the JSON schema in `format` and repeat it in the prompt ([Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)).
9. **Benchmark numbers are reference only.** ByteTrack scores 80.3 MOTA, 77.3 IDF1 and 63.1 HOTA on MOT17. BoT-SORT scores 80.5 MOTA, 80.2 IDF1 and 65.0 HOTA ([arXiv 2206.14651](https://arxiv.org/abs/2206.14651)). Neither is a fixed-camera, low-fps security result.

## Licensing

MEVA is CC-BY-4.0 with 144 annotated hours across 37 activity types, but only 22 hours are public. The other 122 are sequestered for NIST ActEV, so a fully public test set is about 22 hours ([arXiv 2012.00914](https://arxiv.org/abs/2012.00914)). NWPU Campus is academic-only and cannot be bundled in a commercial repo, though its climbing-fence and entry classes are useful references ([NWPU Campus](https://campusvad.github.io)). VIRAT ground video needs a per-user agreement and cannot be committed. VIRAT Aerial is Distribution A but is aerial footage, and the DIVA annotation license is not stated ([VIRAT](https://viratdata.org)). Commit manifests and labels that point to user-obtained media, with a license column for each source.

## Conflicts and gaps

- **Ollama context default conflicts.** The FAQ says 4096 flat. The context page sets it by VRAM tier, with under 24 GiB giving 4k. The effective value on a given build is unresolved, so measure it ([FAQ](https://docs.ollama.com/faq), [context-length](https://docs.ollama.com/context-length)).
- **Thinking models.** The structured-outputs page does not cover them. Low temperature for determinism is documented only generally. Qwen3-VL Thinking recommends up to 40960 output tokens, and Vesta's truncation should be checked against its output limit ([Qwen3-VL repo](https://github.com/qwenlm/qwen3-vl)). The README does not say when to choose Instruct or Thinking.
- **No accuracy evidence.** Current VLM results (0/8 and 1 TP / 2 FP / 7 FN) do not establish any model's accuracy on door or climbing events. The MEVA crossing manifests have one clip and one event each and no negatives.
- **Unverified mechanisms.** No verified claim shows that crossing ID stitching or frame width fixes the misses. Both need the planned experiments.
- **Incomplete label list.** Only 28 of 37 MEVA activities were visible.
- **Tracker claims.** The ByteTrack buffer numbers come from the paper, not from Vesta's fps. Vesta's 5 fps uploads imply a different wall-clock window, which the tracker audit must measure.

---

# Turning Vesta into a testable security system

The cheapest wins are in the service surface: ntfy access, credentials in logs, systemd supervision, and go2rtc exposure. These have concrete settings that tests can check. The hard part is evaluation. The sources give test patterns and scope warnings, but no usable video dataset and no numeric detection thresholds.

## 1. Alert channel and credentials (most actionable)

ntfy's defaults are unsafe for a private instance. Setting `auth-file` enables auth, but `auth-default-access` defaults to read-write, so anonymous clients can read and write every topic until the default changes ([ntfy config](https://docs.ntfy.sh/config/)). Set it to `deny-all` and test that unauthenticated publish and subscribe are both rejected ([ntfy config](https://docs.ntfy.sh/config/)). Treat ntfy tokens as credentials: each grants full account access, and each user is capped at 60 ([ntfy config](https://docs.ntfy.sh/config/)).

Alert persistence is a separate gap. The message cache defaults to 12h, and without `cache-file` or `database-url` it lives in memory and does not survive a restart ([ntfy config](https://docs.ntfy.sh/config/)). A restart test should show whether alerts must survive. Rate-limit tests can use the burst of 60 and one refill every 5 s ([ntfy config](https://docs.ntfy.sh/config/)).

For logs, OWASP advises against recording passwords, tokens, keys, and connection strings ([OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)). A privacy test should grep logs for RTSP URLs with credentials and for ntfy tokens. OWASP also recommends tamper-evident records, read-only log storage, and detection of stopped logging, and retention tests should check each ([OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)).

## 2. Service supervision

systemd's `WatchdogSec=` defaults to 0, which disables the watchdog, so the unit needs a non-zero value ([systemd](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)). A test can stop the keep-alive and expect a failed state within `WatchdogSec`, terminated by SIGABRT or `WatchdogSignal=` ([systemd](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)). Set `Restart=` to `on-failure`, `on-watchdog`, `on-abnormal`, or `always`, and check the unit file for one of these ([systemd](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)).

## 3. Camera ingest and exposure

go2rtc's RTSP server listens on TCP 8554 by default ([go2rtc](https://github.com/AlexxIT/go2rtc/blob/master/README.md)). With no filters, its output carries only the first video and first audio track, so load tests that expect several tracks need an explicit query filter ([go2rtc](https://github.com/AlexxIT/go2rtc/blob/master/README.md)). The `exec` and `echo` sources can run commands for anyone who reaches the API, so the API must stay off untrusted networks and only trusted sources should be defined ([go2rtc](https://github.com/AlexxIT/go2rtc/blob/master/README.md)).

Frigate's pattern is a useful reference. It reads a localhost restream without RTSP credentials, while remote clients need them, configured under `go2rtc.rtsp` ([Frigate restream](https://docs.frigate.video/configuration/restream)). Vesta's relay should be tested against the same split.

## 4. Event lifecycle and fixtures (Frigate, as a pattern)

Frigate is a different system, so these are test designs to copy, not Vesta facts. Its MQTT events send a first message once an object is not marked false positive, then a final message with `end_time` set. Tests should assert that start and end pair ([Frigate MQTT](https://docs.frigate.video/integrations/mqtt)). Its review items appear only when object tracking and recording are both on, so review fixtures must enable both ([Frigate review](https://docs.frigate.video/usage/review)). Review also sorts `person` and `car` into alerts by default and everything else into detections, with required zones refining the split ([Frigate review](https://docs.frigate.video/usage/review)).

## 5. Alert decision logic (analogy only)

SIA CP-01 is the closest published alert-verification standard. Cross zoning is off by default, and when enabled it needs two zone trips within a window that starts at the first trip. It recommends an error signal when a pair is not completed, so a lone trip is reported as unverified, not dropped ([CP-01](https://www.securityindustry.org/wp-content/uploads/2019/01/CP-01-2019-Draft-Rev-Final.pdf)). That maps well to Vesta's candidate queue: a single-signal candidate should stay visible as unverified.

Conflict: CP-01 covers control panels, and its text does not cover video verification ([CP-01 scope](https://www.securityindustry.org/industry-standards/cp-01-2019/)). Its timing numbers (entry delay 30 s to 4 min, cancel window of at least 5 min) are panel rules, not video rules ([CP-01](https://www.securityindustry.org/wp-content/uploads/2019/01/CP-01-2019-Draft-Rev-Final.pdf)).

## 6. Evaluation and datasets

IEC 62676-4 (BS EN IEC 62676-4:2025) covers planning through maintenance and aims to evaluate video surveillance performance objectively ([BSI](https://knowledge.bsigroup.com/products/video-surveillance-systems-for-use-in-security-applications-part-4-application-guidelines-1)). Gap: the BSI summary does not list response time, picture performance, tamper detection, or performance classes, so those need the full standard ([BSI](https://knowledge.bsigroup.com/products/video-surveillance-systems-for-use-in-security-applications-part-4-application-guidelines-1)).

i-LIDS defines scenarios that match Vesta's rules: sterile zone, parked vehicle, abandoned baggage, doorway, and a multi-camera tracking scenario ([gov.uk](https://www.gov.uk/imagery-library-for-intelligent-detection-systems)). Its event datasets are about 24 hours each, cut into 30 to 60 minute clips with 2 or 3 views ([gov.uk](https://www.gov.uk/imagery-library-for-intelligent-detection-systems)). Use that as a layout template. The guidance was withdrawn in 2015 and CAST stopped distributing the datasets in 2014, so Vesta needs its own data source ([gov.uk](https://www.gov.uk/imagery-library-for-intelligent-detection-systems)).

NIST FIVE (36 algorithms, 16 suppliers, 109 hours of video) found lighting was sometimes a problem and subjects did not have to face the camera ([NIST](https://www.nist.gov/node/1199546)). Accuracy ranged from about 60 to over 99 percent by condition ([NIST](https://www.nist.gov/node/1199546)). This supports stratifying test clips by lighting and angle. It does not support any identity feature, which Vesta's boundaries rule out.

TMA-VMS-01 aims at repeatable risk-decision procedures for video monitoring, but it is a draft with no numeric timing or verification requirements ([TMA](https://tma.us/standards/vms-01/)). No verified source backs Vesta's gates (10 s latency, recall 0.90, 3 unmatched alerts per hour), so those stay project decisions.

## Conflicts and gaps

- CP-01 timing patterns conflict with its exclusion of video. Use it for state-machine shape only.
- No verified source covers the VLM, tracker ID switches, IoU 0.3 matching, Wilson intervals, or Ollama context limits. Those choices need Vesta's own labeled evidence.
- The full IEC 62676-4 text is needed before any response-time or tamper test is written.

## Ranking by actionability

1. ntfy deny-all, token, and log-redaction tests (direct and cheap).
2. systemd watchdog and restart tests (direct).
3. go2rtc exposure and track-filter settings.
4. Frigate-style start and end event assertions.
5. CP-01 unverified-trip reporting (design).
6. i-LIDS scenario and layout templates.
7. IEC full text, TMA, and NIST (context only).