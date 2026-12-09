"""Measure SFace cosine scores on LFW pairs and pick a match threshold.

    uv run --with pyarrow python -m evaluation.face_threshold --target-fpir 0.01 --gallery 100

The per-comparison false match rate is target_fpir / gallery.  Impostor scores
come from every different-identity image combination in LFW (tens of millions
of comparisons), so a 1e-4 tail is measured rather than extrapolated.  Genuine
scores use up to --per-id same-identity pairs per person so one prolific
identity does not dominate.

This is a 1:1 web-photo rate.  It says nothing about CCTV range, angle, blur or
lighting.  Record the result in BEHAVIOR_FACE_MATCH_THRESHOLD only after a
camera-specific check.  Needs pyarrow (not a project dependency) for the parquet.
"""

from __future__ import annotations

import argparse
import urllib.request
from pathlib import Path

import cv2
import numpy as np

from behavior.faces import Faces

HF = "https://huggingface.co/datasets/logasja/lfw/resolve/main/data/train-00000-of-00001.parquet"


def load_images(directory: Path):
    import pyarrow.parquet as pq

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "lfw.parquet"
    if not path.exists():
        urllib.request.urlretrieve(HF, path)  # nosec: fixed https URL
    table = pq.read_table(path)
    return table.column("label").to_pylist(), [c["bytes"] for c in table.column("image").to_pylist()]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--target-fpir", type=float, default=0.01)
    ap.add_argument("--gallery", type=int, default=100)
    ap.add_argument("--per-id", type=int, default=10)
    ap.add_argument("--data", type=Path, default=Path("datasets/lfw"))
    ap.add_argument("--sample", type=int, default=0, help="also write N genuine pairs and one other face as JPEGs to <data>/sample")
    args = ap.parse_args()

    faces = Faces(store=None)
    labels, blobs = load_images(args.data)
    keep, vecs = [], []
    for i, data in enumerate(blobs):
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        rows = faces._faces(img)
        if rows:
            keep.append(i)
            vecs.append(faces.embed(img, rows[0]))
    G, lab = np.stack(vecs).astype(np.float32), np.array([labels[i] for i in keep])

    rng = np.random.default_rng(0)
    gen = []
    for who in np.unique(lab):
        idx = np.flatnonzero(lab == who)
        if len(idx) < 2:
            continue
        pairs = {tuple(sorted(rng.choice(idx, 2, replace=False))) for _ in range(args.per_id * 3)}
        gen += [float(G[a] @ G[b]) for a, b in list(pairs)[: args.per_id]]
    genuine = np.array(gen)

    tail, total = [], 0
    for lo in range(0, len(G), 1024):
        block = G[lo:lo + 1024] @ G.T
        mask = (lab[lo:lo + 1024, None] != lab[None, :]) & (np.arange(lo, lo + len(block))[:, None] < np.arange(len(G))[None, :])
        total += int(mask.sum())
        tail.append(block[mask & (block > 0.2)])
    tail = np.sort(np.concatenate(tail))[::-1]
    fmr = args.target_fpir / args.gallery
    threshold = float(tail[max(0, int(np.ceil(fmr * total)) - 1)])
    print(f"images {len(blobs)} (no face detected in {len(blobs) - len(keep)}); {len(set(lab.tolist()))} identities")
    print(f"genuine pairs {len(genuine)} (mean {genuine.mean():.3f}); impostor comparisons {total}")
    print(f"target FPIR {args.target_fpir} / gallery {args.gallery} -> per-comparison FMR {fmr:g}")
    print(f"threshold (cosine) {threshold:.3f}")
    print(f"TAR at threshold {float((genuine >= threshold).mean()):.3f}")
    print("NOTE: 1:1 web-photo rate; says nothing about CCTV range, angle or lighting.")
    if args.sample:
        out = args.data / "sample"
        out.mkdir(exist_ok=True)
        done = 0
        for who in np.unique(lab):
            idx = np.flatnonzero(lab == who)
            if len(idx) >= 2 and done < args.sample:
                (out / f"p{done}_a.jpg").write_bytes(blobs[keep[idx[0]]])
                (out / f"p{done}_b.jpg").write_bytes(blobs[keep[idx[1]]])
                done += 1
        (out / "other.jpg").write_bytes(blobs[keep[int(np.flatnonzero(lab != lab[0])[0])]])


if __name__ == "__main__":
    main()
