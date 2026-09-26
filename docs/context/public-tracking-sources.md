# Public tracking-source review

Reviewed 2026-09-19 for the replay qualification requirement: fixed outdoor
daylight views, more than one hour per view, at least three views, and dense
ground truth for all visible people. This is a source review, not an
acquisition or qualification result. No source below is approved as a held-out
set from this review alone.

## Decision

No unauthenticated source reviewed here satisfies all four requirements. The
closest practical development source is WILDTRACK: seven static outdoor
cameras with public frame/annotation downloads. Its released ground truth is
only 400 frames at 2 fps, however, and the full original video is too large
for the 25 GiB acquisition cap. VIRAT has the strongest duration and track
coverage claim, but its ground-camera release is access-controlled by a data
protection agreement. Both require an explicit access and coverage decision
before they can enter a held-out qualification manifest.

## Sources and evidence

| Source | Access and provenance evidence | Coverage relevant to Vesta | Decision |
| --- | --- | --- | --- |
| [WILDTRACK](https://www.epfl.ch/labs/cvlab/data/data-wildtrack/) and its [CVPR paper](https://openaccess.thecvf.com/content_cvpr_2018/html/Chavdarova_WILDTRACK_A_Multi-Camera_CVPR_2018_paper.html) | Official EPFL page exposes seven Google Drive camera links, calibration, and research-use dataset terms. The page describes seven synchronized static cameras outside the ETH main building. | Official ground truth is 400 frames at 2 fps, with person IDs, 3-D locations, and image boxes; that is a short annotated interval rather than one hour of scored truth per camera. The publication reports roughly 1 h 50 min original video per camera, with about 25 GB per camera. | Best short development candidate if the terms are accepted. Full media exceeds the cap; sparse released labels cannot support the qualification gate. |
| [VIRAT](https://viratdata.org/) and [DIVA annotations](https://gitlab.kitware.com/viratdata/viratannotations) | The official VIRAT page describes the ground release as available under a VIRAT Video Dataset Protection Agreement. The annotations are linked from the official page; the page does not make the ground media an unauthenticated download. | Release 2.0 is described as about 8.5 hours of HD ground video in stationary outdoor scenes, with 12 event types in 11 scenes. The DIVA annotation description says full tracks cover all movers, in addition to activity labels. | Strongest duration/track candidate, but access approval and a media-to-annotation audit are prerequisites. Do not treat the public annotation repository as a usable video corpus by itself. |
| [MOT17 archive](https://motchallenge.net/data/MOT17/) | Official archive exposes [MOT17Labels.zip](https://motchallenge.net/data/MOT17/) (9.7 MB) and the 5.5 GB full archive. The current archive page is the primary source verified here for files and annotations; current licence terms were not independently re-verified because the MOTChallenge homepage returned HTTP 410 during this review. Preserve the historically cited CC BY-NC-SA 3.0 restriction only as a pending licence record, not as a confirmed current grant. | The archive lists 21 training and 21 test sequence variants, with precise frame-level boxes/IDs. Sequences are short: for example MOT17-02 is 20 s and MOT17-08 is 21 s; the longest listed test sequence is 1:25 and is from a moving platform. MOT17-08 is stationary but only 21 s. | Useful dev smoke source only. It has no hour-long fixed view or qualification-scale ordinary exposure. The host's extracted labels and 14.8 MB MOT17-02 raw preview are acquisition artifacts for dev inspection only. |
| [PETS 2009 annotations](https://antonmil.github.io/data/) and [official Reading page](https://www.cvg.reading.ac.uk/PETS2009/) | The annotation page states that annotations are manually placed/interpolated, include targets through total occlusion, and are supplied in CVML XML. It also states that PETS 2009 annotations are complete in View001 only. The Reading source describes permission for workshop and academic/industrial research; do not infer redistribution or commercial rights. | Short benchmark sequences, one annotated view, and no hour-long per-camera session. | Not suitable for the qualification corpus; potentially useful for a small annotation/parser smoke test. |
| [CAVIAR](https://groups.inf.ed.ac.uk/vision/DATASETS/CAVIAR/CAVIARDATA1/) | University of Edinburgh page provides direct MPEG/JPEG downloads, CVML ground truth, and a Creative Commons BY-SA notice. | 384x288 at 25 fps; indoor lobby/shopping-centre scenes, generally about 1,500 frames (roughly one minute). Two synchronized Lisbon views exist for some clips, but this is not outdoor, three-view, or hour-long. The page notes that some sequences have unboxed non-moving people or only selected target IDs. | Small indoor development source only; not exhaustive enough for qualification. |
| [EPFL multi-camera videos](https://www.epfl.ch/labs/cvlab/data/data-pom-index-php/) and [EPFL multi-view multi-class](https://www.epfl.ch/labs/cvlab/data/data-multi-view-multi-class/) | CVLab–EPFL provides direct video/calibration links for research use. | Outdoor campus/terrace clips use static cameras and multiple views, but are minutes long. Ground truth exists only for selected sequences and at regular intervals rather than every frame. | Useful multi-view geometry smoke source; duration and sparse labels fail the qualification gate. |
| [SOMPT22](https://sompt22.github.io/) | The official page describes static city-surveillance cameras on poles and links public training videos/annotations. It states non-commercial research use for the images/videos and CC BY 4.0 for annotations. | The page describes short videos and does not publish the per-camera session duration, three fixed views for one selection, or an exhaustive hour of person tracks. | Candidate for short dev review only until a source inventory proves duration, camera grouping, and label coverage. |
| [MTMMC](https://sites.google.com/view/mtmmc) | The official site describes 16 RGB/thermal cameras and provides annotations, but access requires a completed terms-and-conditions form and a signed agreement sent by email before the benchmark drive is shared. | The paper reports 25 recordings of about 5.5 minutes each across campus and factory environments, with indoor and outdoor cameras. This provides useful multi-camera short clips, but not more than one hour per fixed view. | Promising dense multi-camera development/curation source if approval is obtained. It is not an unauthenticated acquisition candidate, and no access request was sent in this review. |
| [P-DESTRE](https://p-destre.di.ubi.pt/download.html) | Official download page states CC BY-NC-SA 4.0 and frame-level annotations for every pedestrian, with IDs and boxes. | Captured by UAV rather than a fixed camera. The full video tar is 38.9 GB and the ROI archive 30.5 GB, both beyond the 25 GiB cap; it is not a fixed multi-view hour-long source. | Legally clear dense-label dev source if a bounded subset is later selected, but ineligible for this qualification contract. |

## Interpretation rules

- A source page's claim that tracks or boxes exist does not prove exhaustive
  all-person coverage for every frame. The frozen manifest must record the
  annotation interval, camera/view identity, and whether labels are full,
  sampled, event-only, or pending audit.
- A video download link does not itself establish a licence for redistribution
  or production use. Record the publisher terms and preserve non-commercial or
  share-alike restrictions where stated.
- Event annotations, cropped chips, and detector outputs cannot be promoted to
  raw-video crossing labels without a timestamp, camera, geometry, and visual
  audit. MOT17 labels are tracking boxes, not pre-reviewed Vesta line events.
- Daylight, outdoor status, fixed-camera status, and ordinary exposure require
  visual and timestamped inspection. They are not inferred from a filename,
  scene description, or publication abstract.

## Acquisition state and next step

The local/host development inventory remains the three verified MEVA clips in
`evaluation/manifests/crossing-meva-dev-v1.json`; selected intervals now have
independent visual audits, while broader clip labels remain pending, and the
clips remain development-only. The host has extracted the official MOT17
development artifacts for a bounded smoke: `MOT17Labels.zip` is
10,107,022 bytes (SHA-256
`0aa79322e91583369f42f17c4d79a0b145380d8732487bba59272048dc82b2b9`), and
the MOT17-02 preview is 14,780,307 bytes (SHA-256
`d560bc50e1942d5c7335c937c8ac513aa87bb41ea51ae21fa02f661151d5a066`),
960x540, 30 fps, 600 frames (20 s). Root's visual audit checked the
publisher boxes at frames 1, 301, and 600 after the documented 0.5 scale.
Only the extracted ground-truth/sequence metadata and preview are host
artifacts; the full ZIP is not treated as staged corpus media. The acquisition
record is
`runtime/evaluation/mot17-source/acquisition.json`; this remains development
evidence only. No source here has been downloaded as a held-out qualification
corpus, and no source currently supports the required 100 reviewed crossings
plus one ordinary hour per view.

The next bounded action is to use WILDTRACK or MOT17 only for a reproducible
short development smoke, while seeking publisher-approved access to VIRAT or
another source with both long fixed-camera media and exhaustive tracks. Any
new candidate must be added to a manifest with URL, publisher terms, file
hash, camera/session grouping, duration, annotation coverage, and explicit
visual-audit status before scoring.


## Independent review-candidate extraction

The development-only `evaluation.mot_crossing_candidates` command successfully
parsed the official MOT17-02-SDP publisher tracks. A finite line chosen from the
scene before extracting candidates, x=0.5 and y=0.45–0.90, produced six proposals.
The output is `runtime/evaluation/mot17-source/candidates.json`; all six remain
pending visual event audit. No detector has been scored on these proposals.
The module uses publisher boxes rather than Vesta predictions or its crossing
engine, accounts for one-indexed coordinates and frame timestamps, and rejects
frame gaps, duplicate records, invalid geometry, and ambiguous on-line points.
Eight focused tests and the full 212-test suite pass. The filtered proposals
are not exhaustive ground truth and establish no ordinary exposure.
