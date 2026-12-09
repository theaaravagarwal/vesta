# Multi-camera campus map: positions, depth, blind spots and demo data

> Haiku low-effort research brief, 2026-12-08; load-bearing claims spot-checked by a Fable fact-check

## 1. Placing cameras on a map

**Answer:** Use a per-camera ground-plane homography from surveyed points, with full PnP calibration when intrinsics are known. Error grows with distance from the camera, so the far edge of each view is the least reliable part of the map. The one quantified claim comes from simulation, not real footage.

- Error grows roughly quadratically with true distance in a 2026 study, but the abstract gives no meter values. [arXiv 2604.10805](https://arxiv.org/abs/2604.10805): "the error grows approximately quadratically with the true distance from the camera."
- The same paper says manual homography initialization errors become systematic distance distortions. [arXiv 2604.10805](https://arxiv.org/abs/2604.10805)
- WILDTRACK estimated pose with OpenCV solvePnP given intrinsics. [WILDTRACK, ar5iv](https://ar5iv.arxiv.org/html/1707.09299)
- OpenCV says that with known intrinsics, extrinsics come from solvePnP, not calibrateCamera. [OpenCV docs](https://docs.opencv.org/4.x/d5/d1f/calib3d_solvePnP.html)
- A 2013 line-sampling method reports under 15 cm average error at about 15 m. It is not a plain foot-point homography. [Springer 2013](https://link.springer.com/content/pdf/10.1007/11744085_11.pdf)
- NVIDIA's Metropolis toolkit maps cameras to a floor plan with a 3x3 homography from 2D-to-2D correspondences. Lens distortion should be corrected first. License not stated. [NVIDIA docs](https://docs.nvidia.com/vss/3.3.0/system-components/calibration/legacy-camera-calibration)

## 2. Depth models: needed or not?

**Answer:** For a ground-plane map, foot points plus a ground homography are enough on flat, visible ground. Monocular metric depth is a fallback for slopes and multi-level areas. No model was measured on campus footage, and licenses differ by checkpoint.

- Depth Pro gives metric depth without intrinsics. It produces a 2.25 MP map in 0.3 s on an unnamed GPU, roughly 3 FPS. No 16 GB figure was found. Code and weights use separate Apple licenses. [apple/ml-depth-pro](https://github.com/apple/ml-depth-pro)
- Depth Anything V2: Small is Apache-2.0; Base, Large and Giant are CC-BY-NC-4.0. Metric variants unstated. [DepthAnything/Depth-Anything-V2](https://github.com/DepthAnything/Depth-Anything-V2)
- Depth Anything 3 metric-large is listed Apache-2.0 in the repo table, but this claim is cited to the paper. Verify on the repo. [arXiv 2511.10647](https://arxiv.org/pdf/2511.10647)
- MoGe-2 code is MIT. Weight license not confirmed. [microsoft/moge](https://github.com/microsoft/moge)
- A single homography cannot map foot points on non-planar scenes such as stairs or slopes. [arXiv 2609.18582](https://arxiv.org/pdf/2609.18582) (search summary)

## 3. Cross-camera linking without face recognition

**Answer:** Appearance re-ID can rank candidate matches, but published accuracy drops sharply when clothing changes. Camera topology and travel-time priors help more, and can be inferred from reliable matches. Automatic cross-camera linking also runs against the repo's no-identity boundary.

- OSNet is about 2.2M parameters, roughly an order of magnitude smaller than ResNet50 re-ID models. Per-dataset numbers were not retrieved. [arXiv 1905.00953](https://arxiv.org/pdf/1905.00953)
- CLIP-ReID reports state of the art on person and vehicle re-ID. No mAP or Rank-1 figures were retrieved. [AAAI 2023](https://ojs.aaai.org/index.php/AAAI/article/view/25225)
- Clothes-changing is much harder. IFD reports Rank-1 of 99.0 same-clothes vs 65.3 cloth-changing on PRCC, and 81.4 vs 64.3 on LTCC. Same-day clothing results were not found. [arXiv 2501.05851](https://arxiv.org/pdf/2501.05851)
- The 2024 AI City Track 1 drew 726 teams. [arXiv 2404.09432](https://arxiv.org/html/2404.09432v1). Its move to HOTA with a 10% online-tracker bonus is from a search snippet, so verify it.
- A 2023 challenge system reports IDF1 95.36, but it uses offline clustering and does not transfer to live deployment. [arXiv 2304.09471](https://arxiv.org/pdf/2304.09471)
- Time-based topology breaks when a person's walking speed differs from the average. A distance-based, per-person alternative was proposed. [arXiv 1712.00158](https://ar5iv.arxiv.org/html/1712.00158)
- Topology can be inferred from reliable re-ID matches, then refined. [arXiv 1704.07085](https://arxiv.org/pdf/1704.07085)
- BoT-SORT is single-camera. BoT-SORT-ReID reports 80.2 IDF1 and 65.0 HOTA on MOT17. Cross-camera use is not addressed. [arXiv 2206.14651](https://arxiv.org/pdf/2206.14651)

## 4. Coverage, blind spots and live rendering

**Answer:** No mature open-source tool combines 3D building models, occlusion-aware viewsheds and placement optimization. Start with 2D FOV polygons on the floor plan. deck.gl over MapLibre is documented for track layers. Per-frame performance for thousands of moving points is unbenchmarked.

- deck.gl's MapLibre integration syncs cameras and supports `interleaved: true`. [deck.gl docs](https://deck.gl/docs/api-reference/mapbox/overview)
- An ICA 2025 abstract ranks MapLibre slow on static points from 50k upward. It does not test animation. [ICA 2025](https://ica-abs.copernicus.org/articles/10/14/2025/ica-abs-10-14-2025.pdf) (low)
- Adolphus (GPL-3.0) models multi-camera coverage. It has about 10 stars and unverified maintenance. [ezod/adolphus](https://github.com/ezod/adolphus)
- ArcGIS viewsheds are commercial and treat buildings as obstructions. [ArcGIS docs](https://developers.arcgis.com/documentation/spatial-analysis-services/3d-visual/3d-viewshed/)
- arXiv 2512.05171 has operators draw an FOV polygon and fit it to a floor plan. The authors say it is less accurate than other map methods. No code found. [arXiv 2512.05171](https://arxiv.org/html/2512.05171v1)
- An integer-programming placement method over voxels reports similar coverage with 30-70% of the sampling budget. Code not confirmed. [arXiv 2411.17942](https://arxiv.org/abs/2411.17942) (low)

## 5. Demo data

**Answer:** WILDTRACK and EPFL CAMPUS have usable calibration. CAMPUS is the closer match to outdoor campus footage. MEVA has an open license and a 3D site model, but no confirmed geo-registration, and its page dates from 2019. The AI City 2025 dataset is synthetic.

- WILDTRACK: 7 overlapping cameras, pinhole calibration, a 480x1440 ground grid (691,200 positions). Annotated zip is about 6.8 GB. License is research-use wording only. [EPFL WILDTRACK](https://epfl.ch/labs/cvlab/data/data-wildtrack)
- EPFL CAMPUS: 2 outdoor sequences from 3 cameras, with per-scene calibration and Tsai XML per view. Overlap is not quantified. Copyrighted by CVLab; research use. [EPFL CAMPUS](https://www.epfl.ch/labs/cvlab/data-pom-index-php)
- MEVA: CC BY-4.0. Ships KRTD camera models and a PLY site model (fine 293 MB, coarse 83 MB). Ground video is 328 h (516 GB) as of Dec 2019. Geo-registration not stated. [mevadata.org](https://mevadata.org)
- NVIDIA PhysicalAI-SmartSpaces (AI City 2025): CC BY-4.0, 504 cameras, per-camera intrinsics, extrinsics and homography, and a cartesian global frame. Synthetic. About 3.31 TB, or about 70 GB without depth maps. [Hugging Face](https://huggingface.co/datasets/nvidia/PhysicalAI-SmartSpaces)
- MMPTRACK: about 9.6 h from 23 calibrated Azure Kinect cameras, indoor. Research use under a signed agreement. [ICCV 2021 MMP](https://iccv2021-mmp.github.io/subpage/dataset.html)
- MultiviewX: synthetic, 6 cameras, ground plane at z=0. License and file format unverified. [arXiv 2109.12227](https://arxiv.org/pdf/2109.12227)
- DukeMTMC: 8 synchronized cameras on the Duke campus. License and size unchecked. [arXiv 2510.09731](https://arxiv.org/pdf/2510.09731) (low)

## Limits for Vesta

- **Monocular, no depth:** map positions are foot-point estimates. Error grows with distance, so show positions only inside each camera's calibrated area, and label the rest as approximate.
- **Planar-ground assumption:** a single homography fails on stairs, ramps and multi-level buildings. Use one ground plane per zone, or a depth model, for those areas.
- **Blind spots:** 2D FOV polygons show ground-level coverage only. Occlusion-aware 3D viewsheds would be custom work, since no open-source tool provides them.
- **Cross-camera linking:** clothing change sharply reduces accuracy in published tests. AGENTS.md forbids inferring identity. Any cross-camera match should be a human-confirmed candidate, not an automatic link.
- **Depth licenses:** several Depth Anything V2 and DA3 variants are non-commercial. Read the checkpoint license before deployment outside research.
- **Demo:** no dataset was confirmed with real campus footage, a geo-referenced world frame and an open license together. CAMPUS and WILDTRACK have calibration but research-only terms. MEVA's geo-registration is unconfirmed.
- Face recognition was not researched here.

## Conflicts and gaps

- **Conflicts:** the DA3 license is cited to the paper but comes from the repo table. The Depth Pro and UniDepthV2 KITTI/ETH3D reading was inferred from a garbled table (low). The WILDTRACK slope caveat did not appear in the fetched text.
- **Missing:** FPS on a 16 GB GPU for any depth model. Metric3D and UniDepthV2 licenses. Per-dataset re-ID mAP. Open-source viewshed libraries (GDAL, GRASS). Accuracy of OSM or orthophoto maps and phone-LiDAR scans. Per-frame rendering benchmarks. A head-to-head foot-point versus depth study on campus footage. GDPR and EU AI Act constraints on stored embeddings. The MEVA page is from 2019.

## Corrections from the fact-check

- MEVA KRTD camera models are metric and geo-registered. They use ENU metres with origin 39.04977294 N, -85.52924953 E, 205 m above WGS84, except the indoor cameras G299 and G330. Source: https://gitlab.kitware.com/meva/meva-data-repo/-/blob/master/metadata/camera-models/krtd/README.md. This replaces the "not stated" and "unconfirmed" geo-registration notes in section 5 and Limits for Vesta.
- WILDTRACK states no license. Its page says "all rights reserved", so treat it as unlicensed rather than research-use.
