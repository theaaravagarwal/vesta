"""Fetch one MEVA five-minute slot for the site map: clips, camera models,
the coarse site model and the slot's GPS log.

Example::

  uv run python -m evaluation.meva_slot --slot 2018-03-11.16-20-00 --cameras G336,G341,G436

Everything lands under runtime/meva/ (gitignored). Cameras reserved for
held-out evaluation and clips already named in any manifest are refused, so the
demo never touches evaluation data.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import zipfile
from pathlib import Path
from urllib.request import urlopen

from .fetch_crossing_corpus import HELD_OUT_VIEWS, download
from .meva_kpf import SOURCE

REPO = "https://gitlab.kitware.com/meva/meva-data-repo/-/raw/master/metadata"
CLIP_TABLE = f"{REPO}/meva-clip-camera-and-time-table.txt"
KRTD = f"{REPO}/camera-models/krtd/{{name}}"
GPS_ZIP = f"{REPO}/gps/gps-for-released-meva-data.zip"
SITE_MODEL = "https://mevadata-public-01.s3.amazonaws.com/mutc-3d-model/mutc_coarse.ply"
INDOOR = frozenset(("G299", "G330"))  # their models are not in the shared ENU frame
CLIP_RE = re.compile(r"\d{4}-\d\d-\d\d\.\d\d-\d\d-\d\d\.\d\d-\d\d-\d\d\.[a-z-]+\.G\d{3}")


def slot_rows(table: str, slot: str, cameras: list[str]) -> list[dict]:
    """Clip-table rows for the slot and cameras, with sync fields parsed."""
    rows = []
    for line in table.splitlines():
        parts = line.split()
        if len(parts) != 7 or parts[1] != slot:
            continue
        camera = parts[0].rsplit(".", 1)[-1]
        if camera not in cameras:
            continue
        if parts[2] == "no-camera-model":
            raise ValueError(f"{camera} has no camera model in slot {slot}")
        rows.append({"camera": camera, "clip": parts[0], "krtd": parts[2], "camera_set": parts[3],
                     "reference_clip": parts[4], "frame_offset": int(parts[5]),
                     "offset_precision_frames": int(parts[6])})
    missing = set(cameras) - {r["camera"] for r in rows}
    if missing:
        raise ValueError(f"slot {slot} lacks cameras: {', '.join(sorted(missing))}")
    return sorted(rows, key=lambda r: r["camera"])


def refuse_reserved(rows: list[dict], manifests: list[Path]) -> None:
    held = {f"G{v}" for v in HELD_OUT_VIEWS} | INDOOR
    bad = [r["camera"] for r in rows if r["camera"] in held]
    if bad:
        raise ValueError(f"refusing held-out or indoor cameras: {', '.join(bad)}")
    used = set()
    for path in manifests:
        used |= set(CLIP_RE.findall(path.read_text()))
    clash = [r["clip"] for r in rows if r["clip"] in used]
    if clash:
        raise ValueError(f"clips already used by a manifest: {', '.join(clash)}")


def clip_url(clip: str) -> str:
    date, start = clip.split(".")[:2]
    return SOURCE.format(date=date, hour=start.split("-")[0], basename=clip)


def _fetch(url: str, dest: Path) -> Path:
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        with urlopen(url, timeout=120) as response, part.open("wb") as out:
            shutil.copyfileobj(response, out, 1024 * 1024)
        part.replace(dest)
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", default="2018-03-11.16-20-00")
    parser.add_argument("--cameras", default="G336,G341,G436")
    parser.add_argument("--root", type=Path, default=Path("runtime/meva"))
    parser.add_argument("--no-video", action="store_true", help="metadata, models and GPS only")
    args = parser.parse_args(argv)
    root = args.root
    table = _fetch(CLIP_TABLE, root / "meta" / "meva-clip-camera-and-time-table.txt").read_text()
    rows = slot_rows(table, args.slot, [c.strip() for c in args.cameras.split(",") if c.strip()])
    refuse_reserved(rows, sorted(Path("evaluation/manifests").glob("*.json")))
    _fetch(SITE_MODEL, root / "model" / "mutc_coarse.ply")
    gps_zip = _fetch(GPS_ZIP, root / "meta" / "gps.zip")
    gpx = root / "gps" / f"{args.slot}.gpx"
    if not gpx.is_file():
        with zipfile.ZipFile(gps_zip) as archive:
            member = next((n for n in archive.namelist() if n.endswith(f"/{args.slot}.gpx")), None)
            if member:
                gpx.parent.mkdir(parents=True, exist_ok=True)
                gpx.write_bytes(archive.read(member))
    slot_dir = root / "slots" / args.slot
    for row in rows:
        _fetch(KRTD.format(name=row["krtd"]), root / "krtd" / row["krtd"])
        if not args.no_video:
            download(clip_url(row["clip"]), slot_dir / f"{row['clip']}.avi", remaining=8 * 1024**3)
    slot_dir.mkdir(parents=True, exist_ok=True)
    record = {"slot": args.slot, "gps": gpx.name if gpx.is_file() else None,
              "license": "CC BY 4.0, MEVA (Kitware Inc. and IARPA)", "cameras": rows}
    (slot_dir / "slot.json").write_text(json.dumps(record, indent=2))
    print(json.dumps({"slot": args.slot, "cameras": [r["camera"] for r in rows], "gps": record["gps"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
