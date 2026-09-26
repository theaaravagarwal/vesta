# Crossing diagnostics

These are development observations, not public qualification or theft-recognition
results. No production recognition setting has been promoted.

## Reproducible baseline

The isolated compute-host runs use installed Ultralytics 8.4.23 and the existing
`yolo26s.pt`. The measured predictor arguments are `imgsz=640`, `conf=0.1`.
The installed BoT-SORT configuration has first-stage/new-track thresholds 0.25,
low threshold 0.1, and track buffer 30. These installed values take precedence
over changing online defaults. See the [official tracking documentation](https://docs.ultralytics.com/modes/track/)
for the distinction between detection, track initialization and association.

The opt-in JSONL trace records pre-tracker detector output, post-tracker output,
normalized observations, bottom-center footpoints, signed distance, segment
projection, and each crossing decision. Empty frames and unverified alignment
are distinguished. Files are bounded to 16 MiB by default; queue/file failures
are reported. A nonempty file is reported as present, not assumed complete.

Local generated artifacts are under `runtime/evaluation/`; host artifacts are
under `/home/software/vesta/runs/qualification-20260918/`. Both are excluded
from source control.

| Run | Processed / dropped frames | Candidate alerts | Observation |
| --- | --- | --- | --- |
| `trace-g336-baseline` (`imgsz=640`) | 461 / 139 | 0 | 2,205 raw boxes → 970 tracker boxes → 921 observations; target track continuity and the deadband state do not produce an alert. |
| `trace-g336-1280` (`imgsz=1280`) | 428 / 172 | 0 | 5,861 raw boxes → 3,824 tracker boxes → 3,824 observations; target coverage improves, but the target ID changes before the positive-side transition. |
| `trace-g336-baseline-repeat` (`imgsz=640`, prediction only) | 464 / 136 | 0 | Repeat prediction artifact; no JSONL trace was copied. |
| `trace-g336-1280-repeat` (`imgsz=1280`, prediction only) | 431 / 169 | 0 | Repeat prediction artifact; no JSONL trace was copied. |
| `trace-g479-baseline` | 276 / 24 | 0 | Thermal subject changes track ID across an early frame gap. |

The 640 G336 trace contains 461 frame records (460 records reported by the
writer metric), with raw detector output on every record. The line-decision
stage recorded 758 `outside_segment`, 130 `same_side`, 29 `hysteresis`, and
4 `new_track` decisions, with no emitted crossing. The target-like track ID 65
has 42 footpoint records from PTS 10.233–12.667 s. Its signed side ranges from
−0.002936 to +0.020593. It remains in `hysteresis` for 29 records, reaches
`new_track` at PTS 12.133 s with signed side +0.016531, then has 12
`same_side` records. The largest observed gap for this ID is 0.467 s
(10.567–11.033 s). Earlier ID 39 is a separate short track at PTS 5.867–6.000
s. These facts show a tracking/deadband interaction; they do not establish that
the line gate alone caused the miss.

The 1280 G336 trace contains 428 frame records (427 records reported by the
writer metric), with 5,861 raw boxes, 3,824 tracker boxes, and 3,824
observations. Its line decisions are 2,942 `outside_segment`, 825 `same_side`,
46 `hysteresis`, and 11 `new_track`, again with no emitted crossing. Track ID 6
has 164 footpoint records from PTS 0–8.400 s, signed side −0.07873 to −0.02281.
The target-side track ID 173 starts at PTS 10.000 s and has 95 records through
14.433 s, signed side −0.00563 to +0.03744; it has 46 `hysteresis` decisions,
then `new_track` at PTS 12.067 s (+0.015170), followed by 48 `same_side`
decisions. The ID 6→173 gap is 1.600 s. Higher resolution improved observed
coverage but did not yield an alert; this is a single diagnostic hypothesis,
not a promoted detector setting.

The G479 trace starts at media second 0 with track ID 1 on the left of x=0.63.
The next processed frame is at 0.8333 seconds. At second 1 the person is on the
right with track ID 4. A new track on the opposite side cannot establish a
same-track crossing. The measured gap and ID discontinuity are established;
model startup as the cause of that gap remains a hypothesis. This thermal clip
is outside the daylight qualification scope.

## Label boundary

`replay-meva-g336-daylight-dev-contrast-v1.json` freezes one crossing at clip
9–12 seconds (source 64–67) and an independently agent-reviewed ordinary interval
at clip 0–7 (source 55–62). Other intervals are excluded as uncertain. Seven
ordinary seconds cannot establish the required false-alert rate. Labels were
not generated from detector predictions; they are agent visual review, not
publisher or human-certified ground truth.

## Clear-view control and delivery verification

A separate 25-second development crop from the same G336 recording moves the
line away from the pole, to x=0.40 and y=0.55–0.75. Independent frame review
places its crossing at crop seconds 5–8 (source 80–83). The actual cropped
asset and labels are frozen in
`evaluation/manifests/replay-meva-g336-clear-dev-v1.json`. This is a positive-only
case, with no ordinary exposure claimed.

| Run | Processed / dropped frames | Matches | Conservative visible delivery bound |
| --- | --- | --- | --- |
| `clear-g336-640` | 598 / 152 | 1 TP, 0 FN | 3.30 s |
| `clear-g336-640-repeat` | 575 / 175 | 1 TP, 0 FN | 3.42 s |

Both runs used the preserved 640 configuration and produced playable evidence
and a real browser acknowledgment. The bound starts at the earliest independently
labeled crossing time, rather than the detector's later event timestamp. Scoring
reported no invalid records, unknown latency, or late alerts. Full qualification
remains **false**. Replaying the same episode twice is one unique episode, not
two. The obstructed line remains a reproducible miss.

The 1280 configuration is not promoted. All five distinct configuration slots
in the current cycle ledger are occupied, including instrumentation/harness
snapshots; only one recognition-setting experiment was attempted. Preserve the
ledger and existing snapshots. Additional data audits and repetitions of admitted
configurations can continue without silently resetting the experiment budget.
Local implementation verification reached 212 passing tests. Software tests do
not establish recognition accuracy.
