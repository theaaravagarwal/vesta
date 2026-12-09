# Night detection measurement (2026-12-08)

Advisory measurement of the production person detector (`yolo26s.pt`, class 0)
on public low-light and infrared images. Raw numbers:
`benchmarks/night-detector-2026-12-08.json`.

## What was measured

- LLVIP test split (3463 aligned pairs, 8302 person boxes), visible and
  infrared scored separately against the same labels.
- ExDark test split (734 images, 627 `People` boxes), People class only;
  other classes ignored.
- `model.val(classes=[0])` at default conf, plus a predict-and-match pass at
  conf 0.25 (greedy IoU 0.5). Batch 4-8 on the RTX 4060, no fine-tuning.

## Results

| Dataset | imgsz | P | R | mAP50 | mAP50-95 | Recall@0.25 | Precision@0.25 |
|---|---|---|---|---|---|---|---|
| LLVIP visible | 640 | 0.886 | 0.709 | 0.796 | 0.446 | 0.734 | 0.880 |
| LLVIP visible | 1280 | 0.830 | 0.630 | 0.726 | 0.395 | 0.597 | 0.895 |
| LLVIP infrared | 640 | 0.854 | 0.673 | 0.802 | 0.537 | 0.674 | 0.878 |
| LLVIP infrared | 1280 | 0.830 | 0.661 | 0.768 | 0.502 | 0.623 | 0.899 |
| ExDark People | 640 | 0.516 | 0.498 | 0.434 | 0.127 | 0.501 | 0.484 |
| ExDark People | 1280 | 0.444 | 0.372 | 0.320 | 0.084 | 0.346 | 0.409 |

## Reading it

- Dim street scenes (LLVIP): about a quarter to a third of people are missed at
  the alert threshold, on both modalities. Infrared is not better at finding
  people (recall@0.25 0.67 vs 0.73 visible) but its boxes fit better
  (mAP50-95 0.54 vs 0.45).
- ExDark (mixed dark photos, many tiny or partial people, loose boxes) is much
  worse: roughly half of people are missed at conf 0.25.
- imgsz 1280 made every result worse here. Likely cause: the model was not
  tuned for upscaled input and LLVIP images are already 1280x1024. Do not
  assume higher resolution helps at night; measure on Vesta's own footage.
- Night detection looks like it needs work (threshold tuning, fine-tuning on
  low-light data, or both), but these numbers do not say how much on campus.

## Caveats

- LLVIP is street surveillance, not campus; its license is non-commercial.
  ExDark is a still-photo set with different framing from a fixed camera.
- Single model, single run, no fine-tuning, no confidence intervals.
- Label quality differs: unmatched detections may be real people the
  annotators skipped, so precision is a lower bound.
- These are not deployment accuracy figures. Model output stays advisory
  candidate events with human review.
