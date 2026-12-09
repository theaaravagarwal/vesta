# Project context

Working notes for the Vesta campus-camera project. These documents separate inspected repository facts from user-reported infrastructure and from future proposals.

- [Project status](project-status.md)
- [Operations status — 2026-09-25](operations-status-2026-09-25.md)
- [Roadmap](roadmap.md)
- [Evaluation and data handling](evaluation-and-data.md)
- [Public footage qualification contract](qualification-plan.md) — current
  100-crossing, three-view daylight gate and twelve-hour experiment budget
- [Qualification system design](qualification-system-design.md)
- [Supervised pilot plan](pilot-plan.md)
- [Live view](live-view.md) — low-fps Monitor aid, published only while watched
- [Decisions and provenance](decisions.md)
- [Compute host notes](compute-host.md) (maintained separately)
- [Compute hardware and network measurements](compute.md)

## Scope today

The default service is now an uploaded-video temporal behavior review workflow with durable jobs, evidence clips, human corrections, approved scene regions and a notification outbox. The earlier live-camera prototype (RTSP viewing and person-triggered recording) was removed on 2026-09-26. The project has one camera in current use and no real footage available for a measured evaluation. No accuracy or campus-readiness claim is established. On 2026-12-09 the app added a multi-camera site map (`/site-map`) built on the public MEVA replay, not this campus, and an opt-in adult-staff face allowlist (`/staff-faces`) with no match threshold set by default.

Frigate is a reference for event review, recording retention, and detection workflows, not an adopted dependency or a commitment to replace this app. See [Frigate Review](https://docs.frigate.video/usage/review/) and [Frigate object detectors](https://docs.frigate.video/configuration/object_detectors/).

- [Implementation API contract](implementation-contract.md)
- [Continuous browser camera demo](continuous-camera.md)
- [Inference reliability investigation](inference-reliability.md)
- [VLM swap preparation](vlm-swap.md) — candidate models and serving status
- [Rejected door-contact validation experiment](door-event-validation.md)
- [Evaluation tooling](../../evaluation/README.md)
- [MEVA crossing acquisition plan](../../evaluation/manifests/crossing-meva-selection-v1.json) — pending download and independent visual audit
- [MEVA annotation audit](meva-annotation-audit.md) — source schema and coverage limitations
- [MEVA crossing acquisition record](crossing-acquisition.md) — verified development inventory and held-out gaps
- [Replay benchmark lane](replay-benchmark.md) — isolated collector replay,
  frozen plans, budgets, and fail-closed scoring
- [Accepted implementation plan](implementation-plan.md)
- [Verification results and limitations](verification.md)

- [Public labeled-video benchmark](public-benchmark.md) — recorded runs index;
  each scored run has a generated record in [benchmarks/](benchmarks/)

- [Broader dataset survey and Mobius sample test](dataset-survey.md)
- [Mobius versus distant-surveillance clip diagnosis](clip-diagnosis.md)

- [Crossing diagnostic runs](crossing-diagnostics.md) — measured detector/tracker failures and bounded experiments

- [Public tracking sources](public-tracking-sources.md) — duration, annotation coverage, and access checks

- [Annotated video and fence experiments](annotated-video-and-fences.md): player behavior, approval flow, limits, and evaluation boundaries.

- [Site map (slices 1–3)](site-map.md) — public MEVA camera positions, coverage, tracks, 3D view, zones, and cross-camera links.
- [Staff face allowlist](face-allowlist.md) — opt-in adult staff matching, threshold limits, blur, and legal notes.
