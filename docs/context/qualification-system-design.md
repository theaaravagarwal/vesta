# Qualification system design

The qualification lane exercises Vesta's camera collector against public video
in an isolated runtime. Its purpose is to decide whether a fixed version merits
a supervised daylight crossing demonstration. The acceptance contract lives in
[qualification-plan.md](qualification-plan.md); implementation status and
measured results must be reported separately.

```mermaid
flowchart LR
  A[Official public video and annotations] --> B[Independent label audit]
  B --> C[Frozen grouped manifests]
  C --> D[Allowlisted replay registry]
  D --> E[Timestamp paced decoder]
  E --> F[Installed person detector and tracker]
  F --> G[Approved boundary rules]
  G --> H[Evidence writer and isolated database]
  H --> I[Loopback Flask service]
  I --> J[Local browser through SSH]
  J --> K[Visible event acknowledgement]
  C --> L[Qualification scorer]
  H --> L
  K --> L
  L --> M[Version bound readiness report]
```

## Responsibilities

The data worker owns source acquisition, attribution, hashes and draft labels.
A separate reviewer checks labels without predictions. The experiment worker
sees development results and freezes a candidate before held-out execution.
The scorer joins predictions to exact camera, source, session, boundary and
direction identities; a missing identity never acts as a wildcard.

The collector owns decoding, person tracking, fixed-view validation, crossing
rules, bounded evidence creation and source health. The HTTP service exposes
evidence to the ordinary dashboard. The browser acknowledges only visible
candidate presentation. The scorer computes latency from independent source
timing, not from the detector's potentially delayed observation.

## Isolation and provenance

Evaluation uses its own database, replay registry, media and loopback service.
It does not attach to the production runtime or operate remote webcams. The
installed model is reused; a dataset or model download is not a substitute for
an experiment justified by observed errors. Secrets, raw footage, model weights,
runtime databases and generated media remain outside version control.

Every result binds source hashes, frozen label geometry, model digest,
configuration, source-tree hashes, dependency versions and timing protocol.
Actual runtime session IDs are retained with an explicit benchmark mapping.
An injected tracker can establish software correctness but cannot create a
qualified model result. Existing reports without required evidence remain
unqualified. Unknown data is displayed as unknown, never zero.

## Failure and recovery

Media corruption, invalid timestamps, missing evidence, stale view geometry,
unavailable model, browser disconnect and timeouts are visible failures. Gaps
do not count as clean ordinary footage. Reliability fault injection uses
separate runs so intended interruptions cannot dilute accuracy metrics.

The cycle ledger bounds host work and records candidate and held-out use.
Inspecting a held-out output consumes that selection. Rollback means restoring
the previously pinned code, configuration and model; it does not require
retraining. A failed benchmark keeps the supervised-demo recommendation off.

## Dashboard contract

The existing Test surface is an operational report. It should first answer
whether evaluation is complete, then show which gates pass or fail and why.
Per-view recall, ordinary exposure, false alerts and measured delivery accompany
the exact evaluated version. An evaluated version differing from the running
version is stale. Reviewers retain evidence access and human correction.

## Tradeoffs and limits

Real-time replay costs wall time but includes queueing and presentation delay.
Published annotations plus independent agent audits reduce labeling effort but
are not new human ground truth. MEVA's staged setting and absent school footage
limit transfer claims. Physical distance cannot be inferred from image size
without calibration. Multi-camera load loops assess shared-resource behavior,
not independent recognition accuracy.

The requested formatted System Design template export is pending: the document
skill's required managed workspace dependency loader is not exposed in this
session. This Markdown design is maintained independently of that export.
