# MEVA crossing-corpus acquisition

The first development smoke sample is now verified on the compute host. The
read-only inventory is [crossing-meva-dev-v1.json](../../evaluation/manifests/crossing-meva-dev-v1.json): three official MEVID/MEVA school clips, all development split, 900.233333 seconds total, 433,788,482 bytes, with the source URLs and SHA-256 values recorded. The files are host-local under
`datasets/meva-crossing-corpus/`; they are not copied into this repository.

The clips remain `pending_visual_audit`. No crossing events, ordinary exposure,
outdoor conditions, or held-out qualification are asserted. MEVA annotation
chip/tracklet identifiers are not treated as raw-video PTS labels without a
separate mapping audit. The original G479 door crop remains a separate
development-only replay asset.

Host generation has produced overview and motion-sheet artifacts under
`datasets/meva-crossing-corpus/audit-contact-sheets/`. Their presence records
preparation only; `line_geometry` and `event_windows` remain unset until an
independent reviewer inspects the exact images. A non-frozen proposal is
recorded below.

An initial G336 proposal at source `132–138 s` was rejected after full-frame
coordinate recheck: the subject remains near x≈0.60 and the proposed segment
does not show an unambiguous signed side change. It is recorded as
`rejected_after_coordinate_recheck` in the development inventory. No G336 line
or event is frozen; the central pole and curved walkway require a better
perpendicular boundary selection.

The acquisition plan is
[crossing-meva-selection-v1.json](../../evaluation/manifests/crossing-meva-selection-v1.json).
It reserves G639, G420, and G330 for held-out selection because G336 is now in
development and G339/G419/G424/G479 are development-only. Held-out selection
still requires source-date disjointness, at least 100 reviewed crossing events
total with at least 20 per view, and at least one hour of reviewed ordinary
exposure per view.

To stage or resume the development sample on the host:

```bash
python3 evaluation/fetch_crossing_corpus.py \
  --stage dev --count-per-view 1 --download --contact-sheets \
  --ffprobe /absolute/path/to/ffprobe \
  --ffmpeg /absolute/path/to/ffmpeg \
  --output datasets/meva-crossing-corpus/crossing-dev-sample.json
```

The executable paths are explicit because the host's default `PATH` did not
contain the probe tools during the initial run. The script records unavailable
probe status rather than treating missing metadata as success. It enforces the
25 GiB media cap, checks known free disk space, verifies reused files against
prior manifest hashes, and refuses untrusted source hosts.

## Visual audit status

The exact staged source contact sheets have now been inspected. G336 and G339
show fixed daylight outdoor views; G419 shows an indoor stairwell and is not
eligible for the outdoor qualification set. These scene checks do not establish
crossing counts or ordinary exposure.

The first proposed G336 event at source 132–138 seconds was rejected after an
independent coordinate check: the proposed line did not have a verified
footpoint crossing. The inventory preserves its rejected status. No detector
prediction was used to select or validate this proposal.

Earlier worker SSH/SCP requests were sandbox-denied. Following the unrestricted
resume, the root process successfully copied the exact host audit artifacts for
local inspection. No older or unrelated source image was substituted. The helper
`evaluation/crossing_audit.py` generates review aids; sparse contact sheets alone
cannot certify crossing-free ordinary hours. A shorter G336 sidewalk sequence is
under review before any daylight detector run.
