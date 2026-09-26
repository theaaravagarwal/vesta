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

Host feasibility (framework versions, CUDA, weights, disk headroom) is
recorded in [compute-host.md](compute-host.md) and
[crossing-acquisition.md](crossing-acquisition.md), which also holds the
acquisition inventory and its independent checksum verification. The thermal
G479 and daylight G336 development smoke misses are in
[replay-benchmark.md](replay-benchmark.md); the 640/1280 diagnostic reruns, the
rejected 1280 setting, and the clear-view delivery bounds are in
[crossing-diagnostics.md](crossing-diagnostics.md). Code and configuration for
those runs were staged at `/home/software/vesta/runs/qualification-20260918/code`;
the deployed service has not been replaced. Automatic Monitor refresh and a
bounded wait for browser delivery receipts are implemented.

These runs repeat one development episode and establish feasibility, not
qualification. No held-out recall, false-alert, or delivery result exists; the
required three-view corpus, ordinary hours, and untouched evaluation remain
incomplete. Do not recommend user testing yet.
