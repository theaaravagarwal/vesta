"""Bounded, curated benchmark showcase routes.

The showcase is intentionally separate from qualification and collector
state.  It reads one operator-curated ``report.json`` and serves only assets
named by that report from an allowlisted root.  Runtime traces, arbitrary
paths, and remote media are never exposed.
"""

from __future__ import annotations

import json
import math
import hashlib
from pathlib import Path
from typing import Any

from flask import Blueprint, abort, jsonify, render_template, send_file
from .video_annotations import sanitize_annotation

_annotation_cache: dict[tuple[str, int, int], dict[str, Any] | None] = {}

def _safe_relative(value: Any) -> str | None:
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    p = Path(value)
    return None if p.is_absolute() or ".." in p.parts else value

def _load_annotation(path: Path) -> dict[str, Any] | None:
    try:
        stat = path.stat(); key = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError: return None
    if key in _annotation_cache: return _annotation_cache[key]
    result = None
    if stat.st_size <= 16 * 1024 * 1024:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            result = sanitize_annotation(value)
        except (OSError, ValueError, TypeError): pass
    if len(_annotation_cache) >= 8:
        _annotation_cache.clear()
    _annotation_cache[key] = result
    return result

def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""): digest.update(chunk)
    return digest.hexdigest()
def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _safe_asset_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        return None
    return value


def _normalized_point(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    if not all(_finite_number(item) and 0 <= item <= 1 for item in value):
        return None
    return [float(value[0]), float(value[1])]


def _sanitize_report(value: Any) -> dict[str, Any] | None:
    """Return only the small curated schema, or ``None`` on any mismatch."""
    if not isinstance(value, dict):
        return None
    hero = value.get("hero")
    assets = value.get("assets")
    runs = value.get("runs")
    overall = value.get("overall")
    dataset = value.get("dataset")
    if not isinstance(hero, dict) or not isinstance(assets, dict) or not isinstance(runs, list):
        return None
    if not isinstance(overall, dict) or not isinstance(dataset, dict):
        return None
    clean_assets: dict[str, str] = {}
    for asset_id, filename in assets.items():
        if not isinstance(asset_id, str) or not asset_id or not isinstance(filename, str):
            return None
        safe_filename = _safe_asset_path(filename)
        if safe_filename is None:
            return None
        clean_assets[asset_id] = safe_filename
    if not all(isinstance(hero.get(key), str) and hero[key] for key in ("title", "description", "video_asset")):
        return None
    if hero["video_asset"] not in clean_assets:
        return None
    annotation_file = _safe_relative(hero.get("annotation_file")) if "annotation_file" in hero else None
    if "annotation_file" in hero and annotation_file is None:
        return None
    evidence_asset = hero.get("evidence_asset")
    if evidence_asset is not None and (not isinstance(evidence_asset, str) or evidence_asset not in clean_assets):
        return None
    clean_runs: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, dict):
            return None
        string_fields = ("id", "label", "outcome", "notes")
        if not all(isinstance(run.get(field), str) for field in string_fields):
            return None
        if "delivery_bound_s" not in run:
            return None
        if any(isinstance(run.get(field), bool) or not isinstance(run.get(field), int) or run[field] < 0
               for field in ("hits", "expected")):
            return None
        if run["hits"] > run["expected"]:
            return None
        delivery_bound = run.get("delivery_bound_s")
        if delivery_bound is not None and (not _finite_number(delivery_bound) or delivery_bound < 0):
            return None
        clean_runs.append({field: run[field] for field in (*string_fields, "hits", "expected")})
        clean_runs[-1]["delivery_bound_s"] = delivery_bound
    if not isinstance(overall.get("qualified"), bool) or not isinstance(overall.get("summary"), str):
        return None
    dataset_fields = ("name", "source_url", "attribution")
    if not all(isinstance(dataset.get(field), str) for field in dataset_fields):
        return None
    source_url = dataset["source_url"]
    if not (source_url.startswith("https://") or source_url.startswith("http://")):
        source_url = ""
    line_start = _normalized_point(hero.get("line_start")) if "line_start" in hero else None
    line_end = _normalized_point(hero.get("line_end")) if "line_end" in hero else None
    if ("line_start" in hero or "line_end" in hero) and (line_start is None or line_end is None):
        return None
    crossing_s = hero.get("crossing_s")
    if crossing_s is not None and (not _finite_number(crossing_s) or crossing_s < 0):
        return None
    result = {
        "hero": {field: hero[field] for field in ("title", "description", "video_asset")},
        "assets": clean_assets,
        "runs": clean_runs,
        "overall": {"qualified": overall["qualified"], "summary": overall["summary"]},
        "dataset": {"name": dataset["name"], "source_url": source_url, "attribution": dataset["attribution"]},
    }
    result["hero"]["evidence_asset"] = evidence_asset or ""
    if annotation_file is not None:
        result["hero"]["annotation_file"] = annotation_file
    if line_start is not None:
        result["hero"]["line_start"], result["hero"]["line_end"] = line_start, line_end
    if crossing_s is not None:
        result["hero"]["crossing_s"] = float(crossing_s)
    comparison = value.get("comparison")
    if comparison is not None:
        if not isinstance(comparison, dict) or not all(isinstance(comparison.get(k), str) and comparison[k]
                                                        for k in ("title", "description", "video_asset", "annotation_file")):
            return None
        if comparison["video_asset"] not in clean_assets:
            return None
        comparison_annotation = _safe_relative(comparison["annotation_file"])
        if comparison_annotation is None:
            return None
        result["comparison"] = {"title": comparison["title"], "description": comparison["description"],
                                 "video_asset": comparison["video_asset"], "annotation_file": comparison_annotation}
    return result


def _load_report(root: Path) -> dict[str, Any] | None:
    try:
        with (root / "report.json").open(encoding="utf-8") as stream:
            return _sanitize_report(json.load(stream))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _media_path(root: Path, report: dict[str, Any], asset_id: str) -> Path | None:
    filename = report["assets"].get(asset_id)
    if filename is None:
        return None
    root_resolved = root.resolve()
    candidate = (root_resolved / filename).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        return None
    if candidate.suffix.lower() not in {".mp4", ".webm", ".mov", ".m4v", ".avi"}:
        return None
    return candidate if candidate.is_file() else None


def register_benchmark_showcase(app: Any, root: Path) -> Blueprint:
    """Register the curated ``/benchmarks`` UI and media routes."""
    root_path = Path(root).resolve()
    blueprint = Blueprint("benchmark_showcase", __name__)

    @blueprint.get("/benchmarks")
    def benchmarks_page():
        return render_template("benchmarks.html", report=_load_report(root_path))

    @blueprint.get("/benchmarks/results.json")
    def benchmark_results():
        report = _load_report(root_path)
        if report is None:
            abort(404)
        return jsonify(report)

    @blueprint.get("/benchmarks/annotations.json")
    def benchmark_annotations():
        report = _load_report(root_path)
        if report is None:
            abort(404)
        filename = report["hero"].get("annotation_file")
        if not filename:
            abort(404)
        annotation_path = (root_path / filename).resolve()
        try:
            annotation_path.relative_to(root_path)
        except ValueError:
            abort(404)
        annotation = _load_annotation(annotation_path)
        if annotation is None:
            abort(404)
        video_path = _media_path(root_path, report, report["hero"]["video_asset"])
        if video_path is None:
            abort(404)
        if annotation.get("video_sha256") != _sha256(video_path):
            return jsonify({"error": "annotation video hash mismatch"}), 409
        return jsonify(annotation)

    @blueprint.get("/benchmarks/comparison/annotations.json")
    def comparison_annotations():
        report = _load_report(root_path)
        comparison = report.get("comparison") if report else None
        if not comparison:
            abort(404)
        path = (root_path / comparison["annotation_file"]).resolve()
        try:
            path.relative_to(root_path)
        except ValueError:
            abort(404)
        annotation = _load_annotation(path)
        video = _media_path(root_path, report, comparison["video_asset"])
        if annotation is None or video is None:
            abort(404)
        if annotation.get("video_sha256") != _sha256(video):
            return jsonify({"error": "annotation video hash mismatch"}), 409
        return jsonify(annotation)

    @blueprint.get("/benchmarks/media/<asset_id>")
    def media(asset_id: str):
        report = _load_report(root_path)
        if report is None:
            abort(404)
        path = _media_path(root_path, report, asset_id)
        if path is None:
            abort(404)
        return send_file(path, conditional=True)

    app.register_blueprint(blueprint)
    return blueprint
