# Site map (slices 1–3)

The site map page shows where the cameras sit, what ground each one covers, where no camera sees, and where tracked people move. Slices 1 to 3 run on a public MEVA slot from another site, not on the campus.

## What it shows

Open `/site-map` from the "Site map" link in the top bar. The page draws a top-down map with north up:

- camera positions,
- each camera's ground coverage polygon, filled blue with an outline,
- hatched blind spots where no camera sees,
- tracks replayed on the slot clock,
- reviewer-drawn restricted zones, in draft or approved state,
- cross-camera links, dashed when automatic and solid when made by a reviewer.

A 3D view (three.js r170, vendored, MIT) sits beside the top-down map. A toggle switches between them.

Zones produce advisory "restricted zone entry" and "dwell" candidates. They use `BEHAVIOR_ZONE_MIN_POINTS` (default 3) and `BEHAVIOR_ZONE_DWELL_S` (default 30). A zone event is a candidate for review, not a finding.

Tracks come from `uv run python -m evaluation.site_tracks --slot 2018-03-11.16-20-00`. It needs `BEHAVIOR_YOLO_MODEL=person-detect/yolo26s.pt`. Track points are kept only within 80 m of their camera (`BEHAVIOR_SITE_MAP_RANGE_M`, default 80, the same range as the drawn coverage). On Apple MPS the slot gives 33 tracks and 969 points in about 3 minutes (G336 14 tracks, G341 11, G436 8). A 60 m range gave 12 tracks, all G336: every G341 and G436 point lies 60 to 80 m from its camera.

A side panel holds the legend, the camera list, and a facts panel. Each camera in the list is a button that highlights its coverage on the map.

The facts panel states the data source ("Public MEVA replay (Muscatatuck site), not this campus."), the license, the frame, and the covered area.

The default slot is `2018-03-11.16-20-00`, with cameras G336, G341, and G436 from MEVA camera set 3-336. Clips in one set are aligned on the seconds in their filenames. The alignment is checked against the clip table, and a mismatch beyond the stated precision stops `site_tracks` unless `--allow-clock-mismatch` is given. Alignment is about ±1 s, not frame-level. G336 is about 170 m from G341 and G436. At an 80 m range, G336's coverage does not overlap theirs. The covered area is 5,384 m² of 129,860 m² of modelled ground.

## Data and license

MEVA data is CC BY 4.0 (Kitware Inc. and IARPA).

Camera models are KRTD files, read as `x_cam = R·X + T` with OpenCV distortion. They use an ENU frame in metres, with origin 39.04977294 N, -85.52924953 E, and 205 m above WGS84. The indoor cameras G299 and G330 are the exception.

The site model `mutc_coarse.ply` is a walking-surface mesh in the same frame. It was made for mapping person detections to the ground.

MEVA also ships GPS: one fix per 10 s per actor logger, in UTC, not linked to person IDs. MEVA does not state logger accuracy, and slice 1 does not use it.

## How positions are computed

The geometry lives in `behavior/site_map.py`.

1. A 1 m height grid holds the highest surface in each cell, taken from the mesh vertices. 34% of cells are empty.
2. For each image ray, the code marches over the grid in 0.25 m steps to the first surface hit, then refines that hit.
3. Wall-mounted cameras start inside their building's column. A hit counts only after the ray first rises above the surface.
4. Coverage comes from rays through 48 points around the image border. Each ray stops at its first hit or at 80 m. The polygon is the set of ground points those rays reach.

No depth model is used.

Checks run on this code:

- A synthetic camera round trip lands within 5 cm.
- On the real data, every outdoor camera sits 2 to 30 m above nearby ground (observed 3 to 13 m), and site points project into its image.
- A visual check projected the textured model into G341. The white transit building lines up with where it appears in the video frame.

## How to fetch and run

```
uv run python -m evaluation.meva_slot --slot 2018-03-11.16-20-00 --cameras G336,G341,G436
./run.sh
```

Then open http://127.0.0.1:33263/site-map.

The fetch downloads about 452 MB of clips and an 87 MB model into `runtime/meva/`, which is gitignored. Set `BEHAVIOR_SITE_MAP_ROOT` to read from another directory.

The fetch refuses:

- held-out cameras (G639, G420, G330),
- indoor cameras (G299, G330),
- any clip already named in an evaluation manifest.

## Limits

- Coverage is at ground level only. Buildings clip a coverage edge, but shadows inside a view are not modelled.
- Empty grid cells let rays pass through them, so a gap in the mesh can show as coverage.
- Error does not grow steadily with distance in this slot (see the bands below). Do not read it as a distance model.
- G299 and G330 are excluded.
- Ground error is measured against MEVA GPS loggers only (see below). It understates true error.
- This is public data from another site. It makes no accuracy claim for the campus.

## Slices 2 and 3

Ground error against MEVA GPS loggers: 2.36 m median and 6.55 m p90, over per-track medians, from 30 of 33 tracks. Each track is matched to the nearest of 88 loggers, and distances are capped at 10 m.

| Camera | Tracks within 10 m | Median | p90 |
|---|---|---|---|
| G336 | 11 of 14 | 1.39 m | 6.51 m |
| G341 | 11 of 11 | 2.75 m | 4.27 m |
| G436 | 8 of 8 | 2.98 m | 5.48 m |

By camera-to-point distance (per point, matched tracks): under 40 m, 42 points, 6.5 m median; 40 to 60 m, 137 points, 1.35 m; 60 to 80 m, 691 points, 2.91 m median and 5.52 m p90. The under-40 m band is the worst (p90 6.81 m) but it is two tracks, both from G336 (G336:12 with 29 points, G336:2 with 4), plus 9 points from two others. The frames show clean foot points on open paving with no occlusion, and the matched logger projects onto empty pavement or off the image, 6.5 to 6.9 m away. The likely cause is that these people carry no logger and the nearest-neighbour match picked someone else's, so the band measures a bad association, not camera error. It is not a trend. G341 and G436 see people only at 60 to 80 m, where each pixel covers more ground, so their points are the least certain. `ground_error.json` holds these figures. Still understated: the logger fixes arrive every 10 s, and MEVA does not publish logger accuracy.

The cross-view check had no qualifying pairs in this slot. The stop rule (ship the top-down view only if ground error is above 3 m) was therefore inconclusive. The 3D view was kept.

Cross-camera links are proposed when:

- a track ends and another starts within 15 s (`BEHAVIOR_LINK_MAX_GAP_S`, default 15), and the distance fits a handoff at up to 2 m/s (`BEHAVIOR_LINK_MAX_SPEED`, default 2.0) plus 5 m slack, up to 60 m (`BEHAVIOR_LINK_MAX_HANDOFF_M`), or
- two tracks overlap within 5 m (`BEHAVIOR_LINK_OVERLAP_M`, default 5.0).

The 3-camera slot gave 8 handoff links, all between G341 and G436. Its only check was a nearest-logger proxy, which supported 1 of 8.

### 13-camera slot

`run.sh` now fetches 13 outdoor cameras for the same slot (about 2 GB). 10 of them produced tracks: 120 tracks and 4,663 points (G638 30, G328 24, G336 14, G339 13, G341 11, G424 8, G436 8, G506 8, G300 2, G509 2). Ground error against GPS (nearest logger, within 10 m): 98 of 120 tracks matched, 3.18 m median, 7.15 m p90. G424 is the weak camera: 4 of 8 tracks matched, 9.8 m median. The cross-view check now has 30 qualifying pairs, 1.35 m median and 2.81 m p90 (selection excludes large errors, so this understates error).

Automatic links: 20 (10 handoff, 10 overlap).

`uv run python -m evaluation.site_links_eval --slot 2018-03-11.16-20-00 [--appearance]` scores them against the loggers and writes `link_eval.json`. A track is assigned to a logger only if its median distance to that logger is at most 5 m, the logger is within 8 m for at least 70% of the track's samples, and no second logger is within 1 m of that median (two people walking together stay unassigned). A link is supported if both tracks share a logger, contradicted if they have different loggers, and unknown if either track has none.

| | Count |
|---|---|
| Links | 20 |
| Supported | 7 |
| Contradicted | 3 |
| Unknown (a track has no logger) | 10 |
| Precision (supported / decided) | 0.70 (7 of 10) |
| Recall (link pairs the rules allow that were linked) | 0.33 (2 of 6) |
| Tracks assigned to a logger | 57 of 120 |

Caveats:

- The truth covers only people who carried a logger. Half the links are unknown, so precision rests on 10 decided links. The interval is wide.
- Recall counts only consecutive tracks of one logger on different cameras that the link rules would allow. There are 6 such pairs, 5 of them for logger G583. It says nothing about people without a logger.
- Logger fixes are 10 s apart and MEVA does not publish their accuracy. Assignment and the 5 m and 8 m gates are my choices, not MEVA's.
- The sample is one 5-minute slot at one site. It does not predict the campus.

Appearance gating (HSV histograms from up to 5 boxes per track, `appearance.json`) did not help. Precision was 0.56, 0.63, 0.50 and 0.75 at similarity floors 0.5, 0.6, 0.7 and 0.8 (13, 15, 7 and 4 links, so the 0.8 figure rests on 4 links), and recall fell to 0 to 1 of 6. It is off by default. Set `BEHAVIOR_LINK_MIN_SIMILARITY` above 0 to turn it on.

Every link is labelled "possibly the same person · auto-linked, unreviewed". A reviewer can split, merge or undo it. Corrections are stored in `link_corrections.json` and win over later automatic links. Each one records the SHA-256 of `tracks.json`. After tracks are rebuilt, or a track id disappears, a correction is reported as stale and is not applied. Undo appends to the correction history instead of deleting. The Track links panel lists active corrections with an Undo button (a split link has no row), and shows how many stale corrections are not applied. `by` is recorded from `Tailscale-User-Login` only when Tailscale access is enabled. Writes take a single-process lock. Links never carry identity.

Staff matching is a separate feature. See [face-allowlist.md](face-allowlist.md).
