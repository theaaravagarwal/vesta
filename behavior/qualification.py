"""Read a local, fail-closed public-qualification report for the review UI."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from evaluation.replay_scoring import canonical_json


REPORT_NAME = "qualification-report.json"
CONTRACT = "v1"
REQUIRED_GATES = (
    "qualification_contract_v1", "qualification_plan_frozen",
    "real_detector_and_frozen_model_config_binding", "heldout_metadata_verified",
    "no_uncertainty_gaps_or_errors", "daylight_outdoor_fixed_views_at_least_3",
    "distinct_crossing_episode_ids_at_least_100", "expected_crossings_at_least_20_per_view",
    "recall_at_least_90_percent_each_view", "recall_at_least_90_percent_global",
    "audited_valid_ordinary_at_least_3600s_per_view",
    "ordinary_unmatched_false_alerts_per_valid_hour_at_most_3_each_view",
    "qualifying_match_latency_known", "qualifying_match_latency_at_most_10s",
)
CODE_FILES = (
    "behavior/__init__.py",
    "behavior/boundary.py",
    "behavior/replay_source.py",
    "behavior/qualification.py",
    "scripts/boundary_collector.py",
    "evaluation/replay_benchmark.py",
    "evaluation/replay_scoring.py",
    "static/review.js",
    "static/review.css",
    "templates/review.html",
)


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def current_code_binding(root: Path | None = None) -> dict[str, str | None]:
    project = Path(root or Path(__file__).resolve().parents[1])
    return {relative: _sha256(project / relative) for relative in CODE_FILES}


def _sha256_value(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value)


def _execution_bound(execution: Any, run: Any) -> bool:
    if not isinstance(execution, dict) or execution.get("real_detector") is not True or execution.get("injected_tracker") is not False or execution.get("phase") != "held_out":
        return False
    actual, frozen = execution.get("actual"), execution.get("frozen")
    if not isinstance(actual, dict) or not isinstance(frozen, dict):
        return False
    if not all(_sha256_value(actual.get(key)) and _sha256_value(frozen.get(key)) and actual[key].lower() == frozen[key].lower()
               for key in ("model_sha256", "config_sha256")):
        return False
    reservation = run.get("reservation") if isinstance(run, dict) else None
    digest = execution.get("ledger_reservation_sha256")
    return (isinstance(reservation, dict) and reservation.get("phase") == "held_out" and _sha256_value(digest)
            and digest.lower() == hashlib.sha256(canonical_json(reservation)).hexdigest())


def current_detector_binding(model_path: Any, detector_config: Any) -> dict[str, Any] | None:
    """Measure the configured local detector, never trust a report's claim."""
    if not isinstance(model_path, (str, Path)) or not isinstance(detector_config, dict):
        return None
    digest = _sha256(Path(model_path))
    if digest is None:
        return None
    return {"model_sha256": digest, "config_sha256": hashlib.sha256(canonical_json(detector_config)).hexdigest()}


def _wilson(matches: Any, total: Any) -> dict[str, float] | None:
    if not isinstance(matches, int) or not isinstance(total, int) or total <= 0 or matches < 0 or matches > total:
        return None
    z = 1.959963984540054
    p = matches / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * total)) / total) / denominator
    return {"lower": max(0.0, centre - margin), "upper": min(1.0, centre + margin)}


def _empty(status: str, reason: str, binding: dict[str, str | None]) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "qualification": None,
        "views": [],
        "global": None,
        "binding": {"current_code_sha256": binding, "current": False},
        "can_recommend_hands_on": False,
        "caveat": "Recall intervals describe this reviewed sample only; correlated scenes do not support a population-performance claim.",
    }


def _historical(status: str, reason: str, qualification: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any]:
    """Keep measured historical metrics visible when currentness is unknown."""
    views = []
    raw_views = qualification.get("views")
    if isinstance(raw_views, dict):
        for view_id, row in sorted(raw_views.items()):
            if not isinstance(row, dict):
                continue
            matches, expected = row.get("matched_crossings"), row.get("expected_crossings")
            views.append({"view_id": str(view_id), "expected_crossings": expected, "matched_crossings": matches,
                          "recall": row.get("recall"), "recall_wilson_95": _wilson(matches, expected),
                          "ordinary_valid_hours": row.get("ordinary_valid_hours"),
                          "ordinary_unmatched_false_alerts_per_valid_hour": row.get("ordinary_unmatched_false_alerts_per_valid_hour")})
    matches, expected = qualification.get("matched_crossings"), qualification.get("expected_crossings")
    return {"status": status, "reason": reason, "qualification": qualification, "views": views,
            "global": {"expected_crossings": expected, "matched_crossings": matches, "recall": qualification.get("global_recall"),
                       "recall_wilson_95": _wilson(matches, expected),
                       "latency_failures": len(qualification.get("unknown_latency", [])) + len(qualification.get("late_latency", []))},
            "binding": binding, "can_recommend_hands_on": False,
            "caveat": "Recall intervals describe this reviewed sample only; correlated scenes do not support a population-performance claim."}


def qualification_report(runtime: Path, *, project_root: Path | None = None,
                         current_detector: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a render-safe report from one fixed local runtime path.

    This endpoint never accepts an uploaded artifact.  Missing, malformed, or
    stale records remain explicitly non-qualifying instead of inheriting a
    result from a manual pilot score.
    """
    binding = current_code_binding(project_root)
    path = Path(runtime) / REPORT_NAME
    if not path.is_file():
        return _empty("not_evaluated", "No local public-qualification report is available.", binding)
    try:
        artifact = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return _empty("incomplete", "The local qualification report could not be read.", binding)
    if not isinstance(artifact, dict):
        return _empty("incomplete", "The local qualification report is not an object.", binding)
    if artifact.get("state") == "running":
        return _empty("running", "A local public-qualification run is in progress.", binding)
    qualification = artifact.get("qualification")
    execution = artifact.get("execution")
    provenance = (artifact.get("run") or {}).get("provenance") if isinstance(artifact.get("run"), dict) else None
    reported_code = provenance.get("code_sha256") if isinstance(provenance, dict) else None
    if not isinstance(qualification, dict) or qualification.get("contract") != CONTRACT:
        return _empty("incomplete", "The report does not contain a completed public-qualification result.", binding)
    gates = qualification.get("gates")
    if not isinstance(gates, dict) or any(gates.get(name) is not True and gates.get(name) is not False for name in REQUIRED_GATES):
        return _empty("incomplete", "The report is missing required public-qualification gates.", binding)
    if not _execution_bound(execution, artifact.get("run")):
        return _historical("incomplete", "Real-detector model/config binding is missing or does not match its frozen record.", qualification,
                           {"current_code_sha256": binding, "current": False})
    if not isinstance(current_detector, dict) or any(not _sha256_value(current_detector.get(key)) for key in ("model_sha256", "config_sha256")):
        return _historical("incomplete", "Current detector version is unverified; historical results cannot recommend hands-on use.", qualification,
                           {"current_code_sha256": binding, "current": False})
    if not isinstance(reported_code, dict) or any(reported_code.get(name) != digest for name, digest in binding.items()):
        return _historical("stale", "The report was produced with different local code.", qualification,
                           {"current_code_sha256": binding, "reported_code_sha256": reported_code, "current": False})
    if any(execution["actual"][key].lower() != current_detector[key].lower() for key in ("model_sha256", "config_sha256")):
        return _historical("stale", "The current local detector model or configuration differs from this report.", qualification,
                           {"current_code_sha256": binding, "reported_code_sha256": reported_code, "current": False})
    failed_gates = [name for name in REQUIRED_GATES if gates.get(name) is False]
    incomplete_evidence = bool(qualification.get("invalid")) or bool(qualification.get("unknown_latency"))
    if failed_gates and incomplete_evidence:
        return _historical("incomplete", "The report has missing or invalid qualification evidence.", qualification,
                           {"current_code_sha256": binding, "reported_code_sha256": reported_code, "current": True,
                            "model_sha256": current_detector["model_sha256"], "config_sha256": current_detector["config_sha256"]})
    views = []
    raw_views = qualification.get("views")
    if isinstance(raw_views, dict):
        for view_id, row in sorted(raw_views.items()):
            if not isinstance(row, dict):
                continue
            matches, expected = row.get("matched_crossings"), row.get("expected_crossings")
            views.append({
                "view_id": str(view_id),
                "expected_crossings": expected,
                "matched_crossings": matches,
                "recall": row.get("recall"),
                "recall_wilson_95": _wilson(matches, expected),
                "ordinary_valid_hours": row.get("ordinary_valid_hours"),
                "ordinary_unmatched_false_alerts_per_valid_hour": row.get("ordinary_unmatched_false_alerts_per_valid_hour"),
            })
    matches, expected = qualification.get("matched_crossings"), qualification.get("expected_crossings")
    passed = not failed_gates
    return {
        "status": "passed" if passed else "failed",
        "reason": "Public qualification passed." if passed else "Public qualification did not meet every acceptance gate.",
        "qualification": qualification,
        "views": views,
        "global": {"expected_crossings": expected, "matched_crossings": matches, "recall": qualification.get("global_recall"),
                   "recall_wilson_95": _wilson(matches, expected),
                   "latency_failures": len(qualification.get("unknown_latency", [])) + len(qualification.get("late_latency", []))},
        "binding": {"current_code_sha256": binding, "reported_code_sha256": reported_code, "current": True,
                    "model_sha256": current_detector["model_sha256"], "config_sha256": current_detector["config_sha256"]},
        "can_recommend_hands_on": passed,
        "caveat": "Recall intervals describe this reviewed sample only; correlated scenes do not support a population-performance claim.",
    }
