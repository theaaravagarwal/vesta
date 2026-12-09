# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Reviewers examine short, consented single-camera video after it is uploaded. Their task is to decide whether an observable event is supported by the available evidence and record a correction when it is not.

## Product Purpose

Vesta is a human-reviewed safety aid for turning uploaded video into candidate observable events and a reviewable scene context. Success is a reviewer reaching a defensible decision with the source and clip evidence close at hand.

## Positioning

The product presents model output as an advisory candidate with evidence, uncertainty, and a correction path. It does not present an automated finding about intent, guilt, or authorization. Identity appears only as an advisory "staff match" for adult staff who opted in and were enrolled by hand. Students must never be enrolled. That rule is policy, enforced only by the required opt-in checkbox and the "adult staff only" notice. A wrong match is possible, because the false-match rate is nonzero.

## Operating Context

Review happens after video upload in a browser, often while an analysis job is still progressing. Capture time may be unknown. Reviewers can define advisory scene regions and optionally apply a schedule only when enough context exists.

## Capabilities and Constraints

- Upload one video and queue analysis; there is no camera access in this surface.
- Review events by seeking the source video or opening a compressed evidence clip.
- Confirm, dismiss, pin, and correct event records.
- Define normalized polygon regions as fence, entrance, restricted, or other, then approve the advisory scene context.
- AI scene suggestions remain editable and must not overwrite human edits.
- Staff allowlist: an adult staff member is enrolled from one photo, a name, and a required "staff opt-in recorded" checkbox. Only the embedding is stored, the photo is discarded, and each person can be deleted. A staff match never lowers an event's priority or hides an event. No match is shown unless a threshold is recorded.
- Site map: a top-down view and a 3D view with replay on the slot clock. It shows tracks and ground coverage for a public MEVA slot, not this campus.
- Restricted zones: reviewers draw zones (draft, then approved). They produce advisory "restricted zone entry" and "dwell" candidates.
- Cross-camera links: automatic and labelled "possibly the same person · auto-linked, unreviewed". Reviewers can split, merge or undo them, and corrections persist and win. Links never carry identity.
- A job can be cancelled while active or re-run when allowed by the service.
- Storage and worker state must be visible. When an ntfy topic is configured, the notification outbox delivers advisory "candidate needs review" notices and "camera not reporting" notices. An item shows as sent only after ntfy confirms receipt with a 2xx answer; otherwise it shows retrying, failed, or suppressed with a reason. Without a configured topic, items stay pending integration and are never delivered.
- The interface must not invent threat scores, probability claims, capture timestamps, schedules, or model availability.

## Evidence on Hand

The implementation contract and project context provide API response shapes and safety boundaries. Measurements so far use public data from other sources: MEVA footage (CC BY 4.0, a site other than this campus) for the site map and ground-error checks, and LFW web photos for the face threshold. The LFW threshold says nothing about children's false-match rate or about CCTV range, angle or lighting. No campus camera footage has been measured. Notice delivery through ntfy exists since 2026-12-08; its latency and the review burden it creates are unmeasured.

## Product Principles

- Put the evidence and reviewer decision in the same working area.
- Keep uncertainty specific and visible.
- Preserve the difference between model suggestion, human decision, and approved scene context.
- Make unknown information explicit instead of filling it in.
- Keep recovery actions close to failures and job state.

## Accessibility & Inclusion

The review surface supports keyboard operation, visible focus, semantic labels, status announcements, responsive reflow, and controls that do not rely on color alone.
