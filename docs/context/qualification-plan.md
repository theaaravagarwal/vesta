# Public footage qualification

Accepted 2026-09-18. This is the current evaluation contract, superseding the
earlier two-hour exploratory replay budget. Implementation and measurements
must be distinguished from these requirements.

## What a pass means

A pass permits recommending a supervised demonstration of observable boundary
crossings in fixed outdoor daylight views. It does not establish theft
recognition, nighttime performance, or performance at the school camera.
The user does not need to supply footage or label a dataset.

| Gate | Required evidence |
| --- | --- |
| Crossings | At least 100 distinct held-out physical crossing episodes |
| Coverage | At least three held-out views, each with at least 20 crossings |
| Recall | At least 90% overall and on every qualifying view |
| Ordinary exposure | At least one audited valid hour on each qualifying view |
| False alerts | At most three unmatched alerts per valid ordinary hour on each view |
| Delivery | Each detected qualifying crossing visibly presented within ten seconds |
| Operation | Complete processing, playable evidence, no unexplained gaps or failed jobs |

Publish counts and uncertainty with every rate. Duplicate views of one physical
crossing cannot inflate the unique episode count. Duplicated alerts count as
extra predictions. Exclude unresolved label spans before freezing selection,
then acquire replacements rather than weakening coverage.

## Data and label contract

Start with official MEVA ground-camera footage and publisher annotations:
<https://mevadata.org/> and
<https://mevadata.org/resources/README-meva-kf1-data.html>.
Retain the CC BY 4.0 attribution and each asset's original URL and checksum.
MEVA includes staged activities; disclose that limitation.

Previously inspected G339, G419, G424, G479 and UCF609/610 material is
development-only. Separate cameras and recording sessions across splits;
simultaneous views of the same activity stay together. Define scene boundaries
before predictions. Publisher tracks can support crossing labels but activity
label absence is not evidence of an ordinary interval.

An independent reviewer audits positives and the entire claimed ordinary
exposure. Sparse contact sheets are triage aids, not complete negative-label
verification. Record publisher provenance, agent audit, disagreements,
adjudication and uncertainty separately; never call an agent audit human review.
Freeze labels, geometry, grouping and splits before inference.

## Execution and timing

Use installed detector weights first on software@100.64.0.7. Use a separate
runtime and loopback-only evaluation service; preserve the deployed service.
Access the browser through localhost/SSH. Do not access remote webcams.

Replay at real time through decoding, detection, tracking, crossing logic,
evidence creation and the actual visible dashboard. Map the earliest frozen
crossing timestamp to the replay epoch. Visible-browser acknowledgement
receipt is a conservative delivery upper bound, not an exact paint time.
Detector observation time alone is not a valid crossing latency origin.

Missing browser acknowledgement, source gaps, partial evidence, failed jobs,
unverified model identity and injected trackers cannot qualify. Keep the actual
runtime session identity with an explicit verified binding to benchmark context.

## Bounded experiment cycle

Maximum active host time is twelve hours: two hours acquisition/setup/reserve,
four development, five held-out, one reliability. Cap retained media at 25 GiB.
Development uses a frozen suite of at most twenty replay minutes, baseline,
at most four one-hypothesis variants, then repeated baseline and winner.
Record all variants, hashes, outcomes and costs in a durable ledger.

Freeze the winner before held-out execution. A viewed held-out result consumes
that selection, including failed or incomplete results. Do not tune against it
and call another run independent. A further cycle requires a fresh selection
and a new bounded budget; budget exhaustion is an incomplete result.

## Reliability and interface

Measure one, two and four replay cameras for ten minutes each; loops add load,
not independent accuracy samples. Separately inject a source stall and restart.
Require unhealthy state within ten seconds and recovery within thirty seconds
of restoration, with recorded gaps and no cross-camera evidence confusion.
Fault-injection time does not qualify as clean ordinary exposure.

The Test dashboard must show Not evaluated, Running, Incomplete, Failed or
Passed public benchmark, per-view counts and evidence, and stale status when
the running version differs from the qualified version. Do not recommend a
hands-on test before all gates pass. Preserve human review and existing visual
design. Restore the previous pinned code/config/model if a candidate regresses.

## Current verification

On 2026-09-18, a read-only SSH preflight reached the compute host. Its Python
reported PyTorch 2.10.0+cu128, CUDA available, and OpenCV 4.13.0. The installed
yolo26s.pt file exists and the disk has sufficient room for the acquisition cap.
These checks establish feasibility only, not detection quality.

The first acquisition completed with three development clips, 900.233333
seconds and 433,788,482 bytes. Independent read-only host checksum and ffprobe
checks matched the recorded inventory; see [acquisition status](crossing-acquisition.md).
Selected development intervals have been independently audited. No held-out recall, false-alert or delivery result
has been established.

The earlier isolated snapshot transfer was denied by the prior sandbox. After
the session resumed with unrestricted access, staging succeeded at
`/home/software/vesta/runs/qualification-20260918/code`. Real-detector development
smoke testing completed in an isolated runtime. The deployed service has
not been replaced. The ten-second thermal G479 development clip produced zero
alerts for one labeled crossing, with 274 processed frames and 26 dropped
frames. This is a measured development miss, not daylight qualification evidence.
Automatic Monitor refresh and a bounded wait for browser delivery receipts
have been implemented. Subsequent clear-view runs verified positive-alert browser delivery (see below).
Local verification reached 212 passing software tests; this is implementation
evidence only. A real desktop/mobile browser check exercises the report surface,
not real-detector qualification.

On 2026-09-20, a separate 20-second G336 daylight development crop ran with
the frozen real detector and config. It read 473 frames, dropped 127, reached
EOF without gaps or collector errors, and produced zero events for the
independently reviewed clip interval 9–12 seconds (source 64–67 seconds). The artifact is
`runtime/evaluation/daylight-20260919/predictions.json`. No dashboard receipt
exists because no candidate card was emitted, so delivery latency is unknown.
This result is a development smoke observation only. The artifact lacks the
per-frame detection/track/gate trace needed to distinguish frame-drop
continuity, tracker/resize or occlusion effects, and finite-line gating; no
cause is claimed and no tuning was performed.


Subsequent diagnostic runs reproduced the obstructed daylight miss at both 640
and 1280 input size. The larger size was rejected. A separate clear-view line in
the same recording detected its independently labeled crossing on two runs,
with complete evidence and real visible-browser delivery bounded by 3.30 and
3.42 seconds. These repeat one development episode; they are not independent
qualification observations. See [diagnostic evidence](crossing-diagnostics.md).
The required three-view corpus, ordinary hours, and untouched evaluation remain
incomplete; do not recommend user testing yet.
