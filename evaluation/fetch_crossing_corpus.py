"""Acquire a bounded, audit-first MEVA crossing-corpus candidate set.

This tool selects public MEVA/MEVID video URLs by daylight, scene, date, and
camera view. It records source metadata and checksums, but never turns a file
name, publisher category, or missing annotation into an event or an ordinary
negative. Every downloaded clip starts as ``pending_visual_audit``. Contact
sheets are generated for independent workers before labels can be frozen.

Examples (run on the compute host)::

  python3 evaluation/fetch_crossing_corpus.py --stage dev --download
  python3 evaluation/fetch_crossing_corpus.py --stage held_out --download

The default cap is 25 GiB. The first stage is deliberately small: three
development-only views with three candidate clips per view. The held-out stage
uses three different views and date groups, with up to twenty clips per view.
A manifest with pending labels is a curation artifact, not a score or a claim
that crossings, ordinary exposure, or an outdoor scene are present.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from .qualification_ledger import PHASE_BUDGET_S, QualificationLedger, QualificationLedgerError


MEVID_URLS = "https://raw.githubusercontent.com/Kitware/mevid/main/mevid-v1-video-URLS.txt"
LICENSE_URL = "https://mevadata.org/resources/MEVA-data-license.txt"
ATTRIBUTION = "MEVA, Kitware Inc. and IARPA; Corona et al., WACV 2021"
MAX_BYTES = 25 * 1024**3
DEV_VIEWS = ("336", "339", "419")
HELD_OUT_VIEWS = ("639", "420", "330")
DEV_ONLY_VIEWS = frozenset(("336", "339", "419", "424", "479"))
TRUSTED_SOURCE_HOSTS = frozenset(("mevadata-public-01.s3.amazonaws.com",))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _metadata(url: str) -> dict[str, str] | None:
    name = Path(urlparse(url).path).name
    pieces = name.split(".")
    if len(pieces) < 7 or not pieces[-1].lower() == "avi":
        return None
    date, start, end, scene, camera = pieces[:5]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not re.fullmatch(r"G\d+", camera):
        return None
    try:
        hour = int(start.split("-", 1)[0])
    except ValueError:
        return None
    return {"name": name, "date": date, "start": start, "end": end,
            "scene": scene, "camera": camera[1:], "publisher_start_hour": str(hour),
            "source_id": name.removesuffix(".avi")}


def _trusted_source_url(url: str) -> bool:
    parsed = urlparse(url)
    return (parsed.scheme == "https" and parsed.netloc in TRUSTED_SOURCE_HOSTS
            and not parsed.params and not parsed.query and not parsed.fragment
            and parsed.path.lower().endswith(".avi"))


def load_urls(path: Path | None = None) -> list[str]:
    if path is not None:
        urls = path.read_text().splitlines()
    else:
        with urlopen(MEVID_URLS, timeout=60) as response:
            urls = response.read().decode().splitlines()
    candidates = {url.strip() for url in urls if url.strip() and not url.lstrip().startswith("#")}
    untrusted = sorted(url for url in candidates if not _trusted_source_url(url))
    if untrusted:
        raise ValueError(f"source URL is outside the trusted public MEVA host: {untrusted[0]}")
    return sorted(candidates)


def select_urls(urls: list[str], *, stage: str,
                views: tuple[str, ...] | None = None,
                count_per_view: int | None = None) -> list[dict[str, str]]:
    if stage not in {"dev", "held_out"}:
        raise ValueError("stage must be dev or held_out")
    views = tuple(views or (DEV_VIEWS if stage == "dev" else HELD_OUT_VIEWS))
    if stage == "held_out" and set(views) & DEV_ONLY_VIEWS:
        raise ValueError("held-out views overlap development-only cameras")
    per_view: dict[str, list[dict[str, str]]] = defaultdict(list)
    all_candidate_dates: set[str] = set()
    for url in urls:
        if not _trusted_source_url(url):
            raise ValueError(f"source URL is outside the trusted public MEVA host: {url}")
        info = _metadata(url)
        if not info:
            continue
        if info["scene"] != "school":
            continue
        all_candidate_dates.add(info["date"])
        if info["camera"] not in views:
            continue
        info["url"] = url
        per_view[info["camera"]].append(info)
    count = count_per_view if count_per_view is not None else (3 if stage == "dev" else 20)
    if count < 1:
        raise ValueError("count_per_view must be positive")
    all_dates = sorted(all_candidate_dates)
    if len(all_dates) < 2:
        raise ValueError("at least two source date groups are required for a disjoint split")
    midpoint = max(1, len(all_dates) // 2)
    split_dates = set(all_dates[:midpoint] if stage == "dev" else all_dates[midpoint:])
    selected = []
    for camera in views:
        candidates = sorted((item for item in per_view[camera] if item["date"] in split_dates),
                            key=lambda item: (item["date"], item["start"], item["name"]))
        selected.extend(candidates[:count])
    missing = [camera for camera in views if len([row for row in selected if row["camera"] == camera]) < count]
    if missing:
        raise ValueError(f"insufficient disjoint source-date candidates for views: {', '.join(missing)}")
    return selected


def existing_media_bytes(root: Path) -> int:
    """Return bytes counted by the corpus cap, excluding manifests and sheets."""
    media_suffixes = {".avi", ".mp4", ".mov", ".mkv"}
    return sum(path.stat().st_size for path in root.rglob("*")
               if path.is_file() and path.suffix.lower() in media_suffixes)


def recorded_asset_hashes(root: Path) -> dict[str, str]:
    """Read prior asset hashes so a resumed file cannot silently change."""
    hashes: dict[str, str] = {}
    for manifest_path in root.glob("*.json"):
        try:
            document = json.loads(manifest_path.read_text())
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        for asset in document.get("assets", []):
            relative = asset.get("path")
            digest = asset.get("sha256")
            if isinstance(relative, str) and isinstance(digest, str) and digest:
                hashes[relative] = digest
    return hashes


def _probe(path: Path, executable: str = "ffprobe", deadline: float | None = None) -> dict:
    try:
        result = subprocess.run(
            [executable, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height,avg_frame_rate,duration", "-of", "json", str(path)],
            check=True, capture_output=True, text=True, timeout=min(30, max(.1, deadline - time.monotonic())) if deadline else 30,
        )
        stream = (json.loads(result.stdout).get("streams") or [{}])[0]
        return {"width": stream.get("width"), "height": stream.get("height"),
                "fps": stream.get("avg_frame_rate"), "duration_s": float(stream.get("duration") or 0)}
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError):
        return {"probe_status": "unavailable", "probe_tool": executable}


def download(url: str, destination: Path, *, remaining: int, deadline: float | None = None) -> None:
    if not _trusted_source_url(url):
        raise ValueError("refusing download from an untrusted source URL")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        # Existing files were already included in existing_media_bytes().
        return
    temporary = destination.with_suffix(destination.suffix + ".part")
    size = 0
    try:
        timeout = min(120, max(.1, deadline - time.monotonic())) if deadline else 120
        with urlopen(url, timeout=timeout) as response:
            content_length = int(response.headers.get("Content-Length") or 0)
            if content_length > remaining:
                raise ValueError("download would exceed 25 GiB corpus cap")
            if content_length and shutil.disk_usage(destination.parent).free < content_length:
                raise OSError("insufficient free disk space for source asset")
            with temporary.open("wb") as output:
                while block := response.read(1024 * 1024):
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError("acquisition time budget exhausted")
                    size += len(block)
                    if size > remaining:
                        raise ValueError("download would exceed 25 GiB corpus cap")
                    output.write(block)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def contact_sheet(path: Path, destination: Path, executable: str = "ffmpeg", deadline: float | None = None) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    command = [executable, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
               "-vf", "fps=1/10,scale=320:-1,tile=5x4", "-frames:v", "1", str(destination)]
    try:
        subprocess.run(command, check=True, timeout=min(120, max(.1, deadline - time.monotonic())) if deadline else 120)
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    return str(destination)


def build_manifest(rows: list[dict], *, root: Path, stage: str,
                   selected: list[dict[str, str]], count_per_view: int | None = None,
                   views: tuple[str, ...] | None = None,
                   ffprobe: str = "ffprobe", ffmpeg: str = "ffmpeg") -> dict:
    selected_views = tuple(views or (DEV_VIEWS if stage == "dev" else HELD_OUT_VIEWS))
    clips = []
    for row, source in zip(rows, selected):
        asset_id = "replay_meva_" + hashlib.sha1(source["url"].encode()).hexdigest()[:16]
        relative = str(row["path"].relative_to(root))
        clips.append({
            "id": asset_id + "_" + source["camera"] + "_" + source["date"].replace("-", ""),
            "asset_id": asset_id,
            "path": relative,
            "sha256": row["sha256"],
            "source_id": source["source_id"],
            "view_id": "G" + source["camera"],
            "camera_id": "cam_meva_g" + source["camera"],
            "session_id": source["date"] + "_" + source["scene"],
            "split": "development" if stage == "dev" else "held_out",
            "label_status": "pending_visual_audit",
            "label_provenance": "publisher_video_metadata_only",
            "label_notes": "No crossing or ordinary label inferred; independent visual audit required.",
            "duration_s": row["probe"].get("duration_s"),
            "events": [],
            "ordinary_intervals": [],
            "gaps": [],
            "source_url": source["url"],
        })
    assets = []
    for row, source in zip(rows, selected):
        asset_id = "replay_meva_" + hashlib.sha1(source["url"].encode()).hexdigest()[:16]
        assets.append({"id": asset_id, "path": str(row["path"].relative_to(root)),
                       "sha256": row["sha256"], "bytes": row["bytes"],
                       "source_url": source["url"], "license": "CC-BY-4.0",
                       "license_url": LICENSE_URL, "attribution": ATTRIBUTION,
                       "source_metadata": source, "probe": row["probe"]})
    return {"schema_version": 1, "artifact_kind": "curation_candidate",
            "frozen_benchmark_schema_version": 2,
            "benchmark": "vesta-meva-crossing-corpus-v1",
            "stage": stage, "label_status": "pending_visual_audit",
            "dataset_cap_bytes": MAX_BYTES, "source_catalog": MEVID_URLS,
            "annotation_source": "https://mevadata.org/ (publisher metadata/boxes require separate acquisition; chip/tracklet identifiers are not raw-video PTS labels)",
            "selection": {"views": ["G" + view for view in selected_views],
                          "publisher_scene_metadata": "school",
                          "source_dates": sorted({source["date"] for source in selected}),
                          "candidate_count_per_view": count_per_view if count_per_view is not None else (3 if stage == "dev" else 20)},
            "qualification": {"environment": "unknown_pending_visual_audit",
                              "crossing_episodes": "unknown",
                              "ordinary_exposure_s": "unknown",
                              "ready_for_frozen_scoring": False},
            "tooling": {"ffprobe": ffprobe, "ffmpeg": ffmpeg},
            "assets": assets, "clips": clips,
            "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "notes": "Candidate corpus only. Filename scene/time metadata does not establish outdoor/daylight conditions. Crossing episodes, ordinary exposure, and boxes remain unknown until independent visual audit; no model predictions are used in curation."}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("dev", "held_out"), required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dataset-root", type=Path, default=Path("datasets/meva-crossing-corpus"))
    parser.add_argument("--url-list", type=Path)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--contact-sheets", action="store_true")
    parser.add_argument("--ffprobe", default="ffprobe", help="ffprobe executable or absolute path")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg executable or absolute path")
    parser.add_argument("--count-per-view", type=int, help="stage a smaller deterministic sample before the default stage size")
    parser.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    parser.add_argument("--cycle-ledger", type=Path, help="shared qualification ledger; required with --download")
    parser.add_argument("--timeout-seconds", type=float, help="acquisition/setup wall-clock cap; defaults to remaining 2h setup reserve")
    args = parser.parse_args(argv)
    if args.max_bytes <= 0 or args.max_bytes > MAX_BYTES:
        parser.error("--max-bytes must be between 1 and 25 GiB")
    if args.timeout_seconds is not None and (not args.download or args.timeout_seconds <= 0):
        parser.error("--timeout-seconds requires --download and must be positive")
    if args.download and args.cycle_ledger is None:
        parser.error("--download requires --cycle-ledger so acquisition is charged to setup_reserve")
    ledger = reservation = None
    started = time.monotonic()
    try:
        if args.download:
            ledger = QualificationLedger(args.cycle_ledger)
            remaining_setup = ledger.remaining("setup_reserve")
            requested_s = min(args.timeout_seconds if args.timeout_seconds is not None else remaining_setup, remaining_setup)
            try:
                reservation = ledger.admit("setup_reserve", requested_s=requested_s,
                                           config={"stage": args.stage, "download": True, "contact_sheets": args.contact_sheets})
            except QualificationLedgerError as exc:
                parser.error(str(exc))
        deadline = started + (reservation["reserved_s"] if reservation else float("inf"))
        urls = load_urls(args.url_list)
        selected = select_urls(urls, stage=args.stage, count_per_view=args.count_per_view)
        root = args.dataset_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        used = existing_media_bytes(root)
        prior_hashes = recorded_asset_hashes(root)
        rows = []
        for source in selected:
            if time.monotonic() >= deadline:
                raise TimeoutError("acquisition time budget exhausted")
            path = root / source["name"]
            was_existing = path.is_file()
            if args.download:
                download(source["url"], path, remaining=args.max_bytes - used, deadline=deadline)
            if not path.is_file():
                rows.append({"path": path, "bytes": None, "sha256": None, "probe": {"status": "not_downloaded"}})
                continue
            size = path.stat().st_size
            # `used` includes all media present before this run. Only a file that
            # appeared during this run increments the running total.
            if not was_existing:
                used += size
            if used > args.max_bytes:
                raise ValueError("corpus exceeds cap")
            relative = str(path.relative_to(root))
            prior_hash = prior_hashes.get(relative)
            digest = sha256(path)
            if was_existing and prior_hash and digest != prior_hash:
                raise ValueError(f"existing asset checksum changed since prior acquisition: {relative}")
            probe = _probe(path, args.ffprobe, deadline=deadline)
            if probe.get("probe_status") == "unavailable":
                print(f"warning: probe unavailable for {path}; use --ffprobe with an absolute executable", file=sys.stderr)
            rows.append({"path": path, "bytes": size, "sha256": digest, "probe": probe})
            if args.contact_sheets:
                contact_sheet(path, root / "contact-sheets" / (path.stem + ".jpg"), args.ffmpeg, deadline=deadline)
            print(f"{source['camera']} {source['date']} {path.name} bytes={size}", flush=True)
        manifest = build_manifest(rows, root=root, stage=args.stage, selected=selected,
                              count_per_view=args.count_per_view,
                              ffprobe=args.ffprobe, ffmpeg=args.ffmpeg)
        output = args.output or root / f"crossing-{args.stage}.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(manifest, indent=2) + "\n")
        print(f"wrote {output}; bytes={used}; labels=pending_visual_audit")
        return 0
    finally:
        if ledger is not None and reservation is not None:
            ledger.settle(reservation, elapsed_s=time.monotonic() - started)
            ledger.close()


if __name__ == "__main__":
    raise SystemExit(main())
