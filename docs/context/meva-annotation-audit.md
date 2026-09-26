# MEVA annotation audit

This note records what the published MEVA annotations can and cannot establish
for an observable crossing benchmark. It is a source-format audit, not a
curation record and not a qualification result.

## Primary sources

- The [MEVA dataset page](https://mevadata.org/) identifies the official
  `meva-data-repo` as the evolving KF1 metadata and annotation repository. It
  lists 64 hours / 769 five-minute clips of evaluation-level annotations and
  120.2 hours / 1,443 clips of training-level annotations.
- The [official data README](https://mevadata.org/resources/README-meva-kf1-data.html)
  defines ground-camera filenames as
  `YYYY-MM-DD.start.end.location.G###.r13.avi`, stored under date and hour.
  It also records that G639 was rotated/replaced in the 2020 update.
- The [Kitware DIVA KPF schema](https://kwiver-diva.readthedocs.io/en/latest/kpf.html)
  defines the YAML packet names and timestamp/geometry domains used below.
- The annotation repository is
  <https://gitlab.kitware.com/meva/meva-data-repo>; the MEVA page links its
  evaluation-level tree as `annotation/DIVA-phase-2/MEVA/kitware`.

For example, the source basename
`2018-03-11.16-15-04.16-20-04.school.G300` maps to
`2018-03-11.16-15-04.16-20-04.school.G300.r13.avi`; a public source URL is
<https://mevadata-public-01.s3.amazonaws.com/drops-123-r13/2018-03-11/16/2018-03-11.16-15-04.16-20-04.school.G300.r13.avi>.
The official MEVID catalog independently publishes this same basename and
S3 naming convention.

## YAML records and joins

The three per-clip files are conventionally named
`<basename>.geom.yml`, `<basename>.types.yml`, and
`<basename>.activities.yml`. A public MEVA/DIVA loader resolves them below a
`YYYY-MM-DD/<hour>/` directory, trying the start hour then end hour. This path
layout must be checked against each acquired official annotation root before
freezing a manifest.

The KPF records needed for a crossing audit are:

```yaml
- geom: {id0: detection_id, id1: track_id, ts0: frame_id,
         g0: "x1 y1 x2 y2", src: truth}
- types: {id1: track_id, cset3: {Person: 1.0}}
- act: {act2: {activity_name: 1.0}, id2: activity_id, src: truth,
        timespan: [{tsr0: [start_frame, end_frame]}],
        actors: [{id1: track_id, timespan: [{tsr0: [start_frame, end_frame]}]}]}
```

`ts0` and `tsr0` are domain-0 frame numbers; `ts1`, only if actually present,
is seconds from the start of the video. `g0` is an axis-aligned pixel box in
`x1 y1 x2 y2` order. Join `geom.id1` to `types.id1`, retain only `src: truth`
and exact `Person` typing, and preserve every activity and actor timespan
rather than assuming a single span.

The live GitLab host was not reachable during this audit, so no evaluation YAML
body is represented here as an observed sample. The field names above are from
the primary KPF schema; an implementation must first fetch and checksum one
small official `geom`, `types`, and `activities` triplet and reject a schema
deviation rather than treating this convention as an artifact guarantee.

For a reviewer-defined pixel line, calculate a candidate crossing from the
ordered, human-annotated track boxes, usually with the footpoint
`((x1 + x2) / 2, y2)`. Record the two supporting frame IDs, crossing direction,
line definition, and an independent reviewer decision. The activity label is
provenance and triage context; it is not the crossing label.

## Frame time mapping

Never freeze `source_pts_s = ts0 / 30` solely because five-minute examples are
often 30 fps. The official schema says `ts0` is a frame-number domain, while
`ts1` is the seconds domain. The public converter uses a nominal 30 fps / 9,000
frames only to make an ActEV file index. MEVA-specific reader documentation
also warns that OpenCV can return wrong frame IDs when frames are missing.

For each actual source asset, decode with PyAV or ffprobe/libav and build a
frozen map from the annotation's logical frame ID to decoded packet PTS times
the stream time base. Require every positive's support frames and every audited
ordinary boundary to map monotonically. If the mapping has a missing frame,
timestamp discontinuity, or unresolved orientation/transcode discrepancy,
exclude that span or reject the clip. The PTS map is source evidence, not a
model output.

## Coverage limit

The [MEVA paper](https://openaccess.thecvf.com/content/WACV2021/papers/Corona_MEVA_A_Large-Scale_Multiview_Multimodal_Video_Dataset_for_Activity_Detection_WACV_2021_paper.pdf)
states that, after activities and participating objects were identified,
objects were tracked for the duration of their involvement. Therefore these
tracks are activity-participant tracks, not an all-person census over the full
clip. Missing activity labels or tracks cannot establish an ordinary negative
interval.

Publisher tracks can identify potential crossings for independent human review.
Every claimed ordinary interval still needs independent review of the actual
video, with uncertainty and gaps excluded before freeze. The filename's
`school` location field does not prove daylight, outdoor framing, fixed view,
or a usable line.

## Reserved-view status and acquisition next step

G639, G420, and G330 remain reserved held-out candidates. The official README
only gives a camera-specific condition for G639: it was rotated/replaced, so
the selected `r13` asset and its pixel orientation must be recorded before any
line is defined. I found no primary-source camera-location record establishing
G420 or G330 as outdoor daylight views; do not infer it from the `school`
filename component.

Acquire only small annotation YAML and camera metadata first, not held-out
media or predictions. For each candidate, verify that all three YAML files
exist, retain their checksums and repository revision, count truthful `Person`
track/line intersections, and inspect the official camera metadata for view
orientation. Only then acquire enough disjoint-date media for independent
daylight/outdoor/fixed-view and full ordinary-exposure audit. If the YAML or
PTS mapping is unavailable, keep the candidate pending rather than deriving
labels from MEVID chips, file names, or detector output.
