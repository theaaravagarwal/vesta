# Site map (slice 1)

The site map page shows where the cameras sit, what ground each one covers, and where no camera sees. Slice 1 runs on a public MEVA slot from another site, not on the campus.

## What it shows

Open `/site-map` from the "Site map" link in the top bar. The page draws a top-down map with north up:

- camera positions,
- each camera's ground coverage polygon, filled blue with an outline,
- hatched blind spots where no camera sees.

A side panel holds the legend, the camera list, and a facts panel. Each camera in the list is a button that highlights its coverage on the map.

The facts panel states the data source ("Public MEVA replay (Muscatatuck site), not this campus."), the license, the frame, and the covered area.

The default slot is `2018-03-11.16-20-00`, with cameras G336, G341, and G436 from MEVA camera set 3-336. Clips in one set are frame-synced. G336 is about 170 m from G341 and G436. At a 60 m range, G336's coverage does not overlap theirs. The covered area is 2,650 m² of 129,860 m² of modelled ground.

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
4. Coverage comes from rays through 48 points around the image border. Each ray stops at its first hit or at 60 m. The polygon is the set of ground points those rays reach.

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
- Error grows with distance from the camera.
- G299 and G330 are excluded.
- Ground position error in metres is not measured yet. Slice 2 measures it once tracks exist.
- This is public data from another site. It makes no accuracy claim for the campus.

## What comes next

Slice 2 adds:

- tracks on the map, with real-time replay,
- a three.js 3D view with a top-down toggle,
- reviewer-drawn restricted zones that raise "restricted zone entry" candidates, kept advisory,
- a ground error measurement from cross-view consistency and hand-checked GPS.

Stop rule: if measured ground error is above 3 m, ship the top-down view only.

Slice 3 adds automatic cross-camera links, with split and merge correction. Slice 4 adds an opt-in staff face allowlist.
