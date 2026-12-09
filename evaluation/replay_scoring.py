"""Fail-closed scoring and deterministic media degradations for replay runs."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from pathlib import Path
from typing import Any

from .metrics import temporal_iou


CONTEXT_FIELDS = ("source_id", "view_id", "camera_id", "session_id", "line_id")
QUALIFICATION_CONTRACT = "v1"
MIN_QUALIFICATION_VIEWS = 3
MIN_CROSSINGS = 100
MIN_CROSSINGS_PER_VIEW = 20
MIN_RECALL = 0.90
MIN_ORDINARY_EXPOSURE_S_PER_VIEW = 3600.0
MAX_UNMATCHED_ALERTS_PER_VALID_HOUR = 3.0
MAX_QUALIFICATION_LATENCY_S = 10.0


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def freeze_input_sha256(plan: dict[str, Any], predictions: dict[str, Any]) -> str:
    """Hash frozen labels and the exact collected artifact before scoring."""
    payload = {"labels_sha256": plan.get("labels_sha256"), "labels_frozen": plan.get("labels_frozen"), "predictions": predictions}
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def qualification_plan_sha256(plan: dict[str, Any]) -> str:
    """Hash the facts that must be frozen for qualification scoring.

    ``labels_sha256`` predates source PTS and daylight/view facts, so it cannot
    attest to the qualification inputs by itself.  This intentionally hashes
    the complete held-out label payload rather than silently accepting fields
    omitted from the original replay-plan freeze.
    """
    payload = {
        "qualification_contract": plan.get("qualification_contract"),
        "assets": [
            {"id": asset.get("id"), "sha256": asset.get("sha256")}
            for asset in plan.get("assets", []) if isinstance(asset, dict)
        ],
        "clips": [clip for clip in plan.get("clips", []) if isinstance(clip, dict)
                 and clip.get("split") == "held_out"],
    }
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def _same_context(expected: dict[str, Any], predicted: dict[str, Any]) -> bool:
    return all(isinstance(expected.get(key), str) and expected[key] == predicted.get(key) for key in CONTEXT_FIELDS)


def match_crossings(expected: list[dict[str, Any]], predicted: list[dict[str, Any]], threshold: float = 0.3,
                   point_tolerance_s: float = 0.0) -> list[tuple[int, int]]:
    """One-to-one matches that require full provenance, direction, and overlap."""
    if not 0 < threshold <= 1:
        raise ValueError("threshold must be in (0, 1]")
    def overlaps(prediction: dict[str, Any], truth: dict[str, Any]) -> bool:
        if not all(_finite(row.get(key)) for row in (prediction, truth) for key in ("start_s", "end_s")):
            return False
        point = prediction if prediction["start_s"] == prediction["end_s"] else truth if truth["start_s"] == truth["end_s"] else None
        if point is not None:
            other = truth if point is prediction else prediction
            return other["start_s"] - point_tolerance_s <= point["start_s"] <= other["end_s"] + point_tolerance_s
        return temporal_iou(prediction, truth) >= threshold
    edges = [[truth_index for truth_index, truth in enumerate(expected)
              if _same_context(truth, prediction)
              and isinstance(truth.get("direction"), str)
              and truth.get("direction") == prediction.get("direction")
              and overlaps(prediction, truth)]
             for prediction in predicted]
    assigned: dict[int, int] = {}

    def augment(prediction_index: int, seen: set[int]) -> bool:
        for truth_index in edges[prediction_index]:
            if truth_index in seen:
                continue
            seen.add(truth_index)
            if truth_index not in assigned or augment(assigned[truth_index], seen):
                assigned[truth_index] = prediction_index
                return True
        return False

    for prediction_index in range(len(predicted)):
        augment(prediction_index, set())
    return sorted((truth_index, prediction_index) for truth_index, prediction_index in assigned.items())


def _intervals(rows: Any, duration: float) -> list[tuple[float, float]]:
    result = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and _finite(row.get("start_s")) and _finite(row.get("end_s")):
            start, end = max(0.0, float(row["start_s"])), min(duration, float(row["end_s"]))
            if end > start:
                result.append((start, end))
    return sorted(result)


def _subtract(intervals: list[tuple[float, float]], exclusions: list[tuple[float, float]]) -> list[tuple[float, float]]:
    output = []
    for start, end in intervals:
        pieces = [(start, end)]
        for left, right in exclusions:
            next_pieces = []
            for piece_start, piece_end in pieces:
                if right <= piece_start or left >= piece_end:
                    next_pieces.append((piece_start, piece_end))
                else:
                    if piece_start < left:
                        next_pieces.append((piece_start, left))
                    if right < piece_end:
                        next_pieces.append((right, piece_end))
            pieces = next_pieces
        output.extend(pieces)
    return output


def _merge(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _overlaps(event: dict[str, Any], intervals: list[tuple[float, float]]) -> bool:
    if not _finite(event.get("start_s")) or not _finite(event.get("end_s")):
        return False
    start, end = float(event["start_s"]), float(event["end_s"])
    return any(start <= right and end >= left if start == end else start < right and end > left for left, right in intervals)


def _prediction_valid(prediction: Any) -> tuple[bool, list[str]]:
    if not isinstance(prediction, dict):
        return False, ["missing_processing"]
    reasons = []
    if prediction.get("status") != "done" or prediction.get("processing_complete") is not True:
        reasons.append("missing_processing")
    if prediction.get("evidence_complete") is not True:
        reasons.append("missing_evidence")
    if prediction.get("gaps"):
        reasons.append("gaps")
    return not reasons, reasons


def _latency(event: dict[str, Any]) -> float | None:
    start, rendered = event.get("source_observed_at_s"), event.get("dashboard_render_ack_received_at_s")
    if not _finite(start) or not _finite(rendered) or float(rendered) < float(start):
        return None
    return float(rendered) - float(start)


def _nonempty_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value)


def _qualification_execution_valid(execution: Any, run: Any) -> bool:
    """Accept only a measured real-detector run bound to frozen hashes."""
    if not isinstance(execution, dict) or execution.get("real_detector") is not True or execution.get("injected_tracker") is not False or execution.get("phase") != "held_out":
        return False
    actual, frozen = execution.get("actual"), execution.get("frozen")
    if not isinstance(actual, dict) or not isinstance(frozen, dict):
        return False
    for key in ("model_sha256", "config_sha256"):
        if not _nonempty_sha256(actual.get(key)) or not _nonempty_sha256(frozen.get(key)):
            return False
        if actual[key].lower() != frozen[key].lower():
            return False
    reservation = run.get("reservation") if isinstance(run, dict) else None
    ledger_digest = execution.get("ledger_reservation_sha256")
    return (isinstance(reservation, dict) and reservation.get("phase") == "held_out"
            and _nonempty_sha256(ledger_digest)
            and ledger_digest.lower() == hashlib.sha256(canonical_json(reservation)).hexdigest())


def _qualification_view_valid(value: Any) -> bool:
    return isinstance(value, dict) and value == {
        "real_video": True,
        "daylight": True,
        "setting": "outdoor",
        "fixed": True,
    }


def _event_identity_valid(event: dict[str, Any]) -> bool:
    return (
        all(isinstance(event.get(key), str) and event[key].strip() for key in CONTEXT_FIELDS)
        and isinstance(event.get("direction"), str) and event["direction"].strip()
        and _finite(event.get("start_s")) and _finite(event.get("end_s"))
        and float(event["end_s"]) >= float(event["start_s"])
    )


def _qualified_truth(clip: dict[str, Any]) -> list[dict[str, Any]]:
    """Give expected crossings their clip provenance before strict matching."""
    return [
        dict(event, **{key: event.get(key, clip.get(key)) for key in CONTEXT_FIELDS})
        for event in clip.get("events", []) if isinstance(event, dict)
    ]


def _qualification_source_bounds(clip: dict[str, Any]) -> tuple[float, float] | None:
    """Return the frozen source-time mapping for one replay clip."""
    start, end, duration = clip.get("source_start_s"), clip.get("source_end_s"), clip.get("duration_s")
    if not all(_finite(value) for value in (start, end, duration)):
        return None
    if float(start) < 0 or float(end) <= float(start) or float(duration) <= 0 or float(end) - float(start) < float(duration):
        return None
    return float(start), float(end)


def score_qualification(plan: dict[str, Any], predictions: dict[str, Any], *, threshold: float = 0.3,
                        point_tolerance_s: float = 0.0) -> dict[str, Any]:
    """Apply the accepted fail-closed, held-out qualification contract.

    The plan supplies the frozen source PTS for every expected crossing.  The
    run artifact supplies the measured replay epoch and browser ACK receipts;
    a detector cannot choose the source timestamp used for its own latency.
    """
    absent = plan.get("qualification_contract") != QUALIFICATION_CONTRACT
    if absent:
        return {
            "contract": None,
            "passed": False,
            "gates": {"qualification_contract_v1": False},
            "unqualified_reasons": ["qualification_contract_missing"],
            "views": {},
            "invalid": {},
            "unknown_latency": [],
            "late_latency": [],
        }

    clips = [clip for clip in plan.get("clips", []) if isinstance(clip, dict) and clip.get("split") == "held_out"]
    invalid: dict[str, list[str]] = {}
    execution_ok = _qualification_execution_valid(predictions.get("execution"), predictions.get("run"))
    freeze_ok = _nonempty_sha256(plan.get("qualification_frozen_sha256")) and plan.get("qualification_frozen_sha256", "").lower() == qualification_plan_sha256(plan)
    ordinary_by_view: dict[str, dict[tuple[str, str], list[tuple[float, float]]]] = {}
    truths_by_view: dict[str, list[dict[str, Any]]] = {}
    matches_by_view: dict[str, int] = {}
    all_unmatched_by_view: dict[str, int] = {}
    ordinary_unmatched_by_view: dict[str, int] = {}
    episode_matched: dict[str, bool] = {}
    episode_bindings: dict[str, tuple[str, float]] = {}
    episode_view_keys: set[tuple[str, str, str]] = set()
    unknown_latency: list[str] = []
    late_latency: list[str] = []
    metadata_ok = bool(clips)
    audit_ok = bool(clips)

    for clip in clips:
        clip_id = str(clip.get("id", "<missing>"))
        view_id = str(clip.get("view_id", "<missing>"))
        prediction = predictions.get(clip.get("id"))
        reasons: list[str] = []
        if clip.get("label_status") != "reviewed":
            reasons.append("labels_not_reviewed")
        if not _qualification_view_valid(clip.get("qualification_view")):
            reasons.append("view_not_verified_real_daylight_outdoor_fixed")
        if clip.get("gaps"):
            reasons.append("label_gaps")
        source_bounds = _qualification_source_bounds(clip)
        if source_bounds is None:
            reasons.append("missing_frozen_source_bounds")
        if not isinstance(prediction, dict):
            reasons.append("missing_run_artifact")
            prediction = {}
        ok, prediction_reasons = _prediction_valid(prediction)
        if not ok:
            reasons.extend(prediction_reasons)
        if prediction.get("errors") or prediction.get("uncertainty"):
            reasons.append("run_errors_or_uncertainty")
        events = prediction.get("events", [])
        if not isinstance(events, list) or any(not isinstance(event, dict) or not _event_identity_valid(event) for event in events):
            reasons.append("invalid_alert_provenance")
            events = []
        duration = float(clip.get("duration_s", 0) or 0)
        if source_bounds is not None and any(event["start_s"] < 0 or event["end_s"] > duration for event in events):
            reasons.append("alert_outside_frozen_source_bounds")
        uncertainty_rows = clip.get("uncertainty", [])
        if not isinstance(uncertainty_rows, list) or any(not isinstance(row, dict) or not _finite(row.get("start_s")) or not _finite(row.get("end_s")) or row["start_s"] < 0 or row["end_s"] > duration or row["end_s"] <= row["start_s"] for row in uncertainty_rows):
            reasons.append("invalid_frozen_uncertainty")
            uncertainty: list[tuple[float, float]] = []
        else:
            uncertainty = _merge(_intervals(uncertainty_rows, duration))
        ordinary_rows = clip.get("ordinary_intervals", [])
        if not isinstance(ordinary_rows, list) or any(not isinstance(row, dict) or not _finite(row.get("start_s")) or not _finite(row.get("end_s")) or row["start_s"] < 0 or row["end_s"] > duration or row["end_s"] <= row["start_s"] for row in ordinary_rows):
            reasons.append("invalid_audited_ordinary_intervals")
            ordinary: list[tuple[float, float]] = []
        else:
            ordinary = _merge(_subtract(_merge(_intervals(ordinary_rows, duration)), uncertainty))
        truth_all = _qualified_truth(clip)
        if not isinstance(clip.get("events"), list) or any(not _event_identity_valid(event) for event in truth_all):
            reasons.append("invalid_expected_crossing_provenance")
        truth = [event for event in truth_all if not _overlaps(event, uncertainty) and event.get("uncertainty") is None]
        for event in truth:
            episode = event.get("crossing_episode_id")
            if not isinstance(episode, str) or not episode.strip():
                reasons.append("missing_crossing_episode_id")
            else:
                episode_matched.setdefault(episode, False)
                view_key = (episode, view_id, str(clip.get("camera_id", "")))
                if view_key in episode_view_keys:
                    reasons.append("duplicate_crossing_episode_in_view")
                episode_view_keys.add(view_key)
                if source_bounds is not None and _finite(event.get("source_pts_s")):
                    binding = (str(clip.get("overlap_group", "")), source_bounds[0] + float(event["source_pts_s"]))
                    prior = episode_bindings.setdefault(episode, binding)
                    if prior != binding:
                        reasons.append("cross_view_episode_binding_mismatch")
            if not _finite(event.get("source_pts_s")):
                reasons.append("missing_frozen_source_pts")
            elif source_bounds is not None and not (float(event["start_s"]) <= float(event["source_pts_s"]) <= float(event["end_s"]) and source_bounds[0] <= source_bounds[0] + float(event["source_pts_s"]) <= source_bounds[1]):
                reasons.append("source_pts_outside_frozen_crossing")
        run_view = prediction.get("qualification_view")
        epoch = run_view.get("run_epoch_s") if isinstance(run_view, dict) else None
        if truth and not _finite(epoch):
            reasons.append("missing_run_epoch")
        if any(_overlaps(event, ordinary) for event in truth):
            reasons.append("ordinary_overlaps_expected_crossing")
        truths_by_view.setdefault(view_id, []).extend(truth)
        if reasons:
            invalid[clip_id] = sorted(set(reasons))
            if any(reason in {
                "labels_not_reviewed", "view_not_verified_real_daylight_outdoor_fixed",
                "invalid_expected_crossing_provenance", "missing_crossing_episode_id",
                "missing_frozen_source_pts", "missing_frozen_source_bounds",
                "source_pts_outside_frozen_crossing", "duplicate_crossing_episode_in_view",
                "cross_view_episode_binding_mismatch",
            } for reason in reasons):
                metadata_ok = False
            audit_ok = False
            continue

        matches = match_crossings(truth, events, threshold, point_tolerance_s)
        matched_predictions = {prediction_index for _, prediction_index in matches}
        matches_by_view[view_id] = matches_by_view.get(view_id, 0) + len(matches)
        all_unmatched_by_view[view_id] = all_unmatched_by_view.get(view_id, 0) + len(events) - len(matches)
        canonical_ordinary = [(source_bounds[0] + start, source_bounds[0] + end) for start, end in ordinary]
        ordinary_unmatched_by_view[view_id] = ordinary_unmatched_by_view.get(view_id, 0) + sum(
            index not in matched_predictions and _overlaps(
                dict(event, start_s=source_bounds[0] + float(event["start_s"]), end_s=source_bounds[0] + float(event["end_s"])),
                canonical_ordinary,
            )
            for index, event in enumerate(events)
        )
        for truth_index, prediction_index in matches:
            expected = truth[truth_index]
            episode_matched[expected["crossing_episode_id"]] = True
            event = events[prediction_index]
            source = float(epoch) + float(expected["source_pts_s"])
            receipt = event.get("dashboard_render_ack_received_at_s")
            event_id = str(event.get("id", f"{clip_id}:{prediction_index}"))
            if not _finite(receipt) or float(receipt) < source:
                unknown_latency.append(event_id)
            elif float(receipt) - source > MAX_QUALIFICATION_LATENCY_S:
                late_latency.append(event_id)
        # Exposure is deduplicated in immutable source time, not wall-clock
        # replay time: repeated or overlapping replays cannot inflate hours.
        source_key = (str(clip["source_id"]), str(clip["camera_session_group"]))
        ordinary_by_view.setdefault(view_id, {}).setdefault(source_key, []).extend(
            (source_bounds[0] + start, source_bounds[0] + end) for start, end in ordinary
        )

    views: dict[str, dict[str, Any]] = {}
    for view_id, truth in truths_by_view.items():
        ordinary_s = sum(
            end - start
            for intervals in ordinary_by_view.get(view_id, {}).values()
            for start, end in _merge(intervals)
        )
        expected = len(truth)
        matched = matches_by_view.get(view_id, 0)
        ordinary_unmatched = ordinary_unmatched_by_view.get(view_id, 0)
        hours = ordinary_s / 3600.0
        views[view_id] = {
            "expected_crossings": expected,
            "matched_crossings": matched,
            "recall": matched / expected if expected else None,
            "ordinary_valid_exposure_s": ordinary_s,
            "ordinary_valid_hours": hours,
            "unmatched_false_positives": all_unmatched_by_view.get(view_id, 0),
            "ordinary_unmatched_false_alerts": ordinary_unmatched,
            "ordinary_unmatched_false_alerts_per_valid_hour": ordinary_unmatched / hours if hours else None,
        }
    expected_total = len(episode_matched)
    matched_total = sum(episode_matched.values())
    gates = {
        "qualification_contract_v1": True,
        "qualification_plan_frozen": freeze_ok,
        "real_detector_and_frozen_model_config_binding": execution_ok,
        "heldout_metadata_verified": metadata_ok,
        "no_uncertainty_gaps_or_errors": audit_ok,
        "daylight_outdoor_fixed_views_at_least_3": len(views) >= MIN_QUALIFICATION_VIEWS,
        "distinct_crossing_episode_ids_at_least_100": len(episode_matched) >= MIN_CROSSINGS,
        "expected_crossings_at_least_20_per_view": bool(views) and all(item["expected_crossings"] >= MIN_CROSSINGS_PER_VIEW for item in views.values()),
        "recall_at_least_90_percent_each_view": bool(views) and all(item["recall"] is not None and item["recall"] >= MIN_RECALL for item in views.values()),
        "recall_at_least_90_percent_global": expected_total >= MIN_CROSSINGS and matched_total / expected_total >= MIN_RECALL if expected_total else False,
        "audited_valid_ordinary_at_least_3600s_per_view": bool(views) and all(item["ordinary_valid_exposure_s"] >= MIN_ORDINARY_EXPOSURE_S_PER_VIEW for item in views.values()),
        "ordinary_unmatched_false_alerts_per_valid_hour_at_most_3_each_view": bool(views) and all(item["ordinary_unmatched_false_alerts_per_valid_hour"] is not None and item["ordinary_unmatched_false_alerts_per_valid_hour"] <= MAX_UNMATCHED_ALERTS_PER_VALID_HOUR for item in views.values()),
        "qualifying_match_latency_known": not unknown_latency,
        "qualifying_match_latency_at_most_10s": not late_latency,
    }
    return {
        "contract": QUALIFICATION_CONTRACT,
        "passed": all(gates.values()),
        "gates": gates,
        "unqualified_reasons": [name for name, passed in gates.items() if not passed],
        "invalid": invalid,
        "views": views,
        "distinct_crossing_episode_ids": len(episode_matched),
        "expected_crossings": expected_total,
        "matched_crossings": matched_total,
        "global_recall": matched_total / expected_total if expected_total else None,
        "unknown_latency": unknown_latency,
        "late_latency": late_latency,
    }


def score_replay(plan: dict[str, Any], predictions: dict[str, Any], *, threshold: float = 0.3,
                 point_tolerance_s: float = 0.0) -> dict[str, Any]:
    """Score a frozen replay artifact without converting absent evidence into negatives."""
    # Lazy import keeps this helper importable by replay_benchmark itself.
    from .replay_benchmark import validate_replay_plan
    validate_replay_plan(plan)
    clips = plan.get("clips", []) if isinstance(plan, dict) else []
    if not isinstance(predictions, dict) or not isinstance(clips, list):
        raise ValueError("plan clips and predictions must be objects")
    attempted = valid = reviewed_valid = ordinary_attempted = ordinary_valid = heldout_ordinary_valid = 0.0
    tp = fp = fn = ordinary_false_alerts = gate_ordinary_false_alerts = 0
    invalid: dict[str, list[str]] = {}
    unknown_latency: list[str] = []
    late_latency: list[str] = []
    outcomes = []
    heldout_expected = heldout_matched = unavailable_expected = excluded_truth = excluded_predictions = 0
    labels_reviewed = True
    gate_ordinary: list[tuple[str, list[tuple[float, float]]]] = []
    for clip in clips:
        clip_id, duration = clip.get("id"), float(clip.get("duration_s", 0) or 0)
        prediction = predictions.get(clip_id)
        attempted_here = isinstance(prediction, dict) and prediction.get("attempted", True) is True
        ok, reasons = _prediction_valid(prediction)
        if attempted_here:
            attempted += duration
        if ok:
            valid += duration
        events = prediction.get("events", []) if isinstance(prediction, dict) else []
        if not isinstance(events, list) or any(not isinstance(event, dict) or not _finite(event.get("start_s")) or not _finite(event.get("end_s")) for event in events):
            events, ok, reasons = [], False, [*reasons, "invalid_events"]
        events = [dict(event) for event in events if isinstance(event, dict)]
        uncertainty = _intervals(clip.get("uncertainty"), duration)
        ordinary = _merge(_subtract(_merge(_intervals(clip.get("ordinary_intervals"), duration)), _merge(uncertainty)))
        reviewed = clip.get("label_status") == "reviewed"
        ordinary_attempted += sum(end - start for start, end in ordinary) if attempted_here else 0.0
        if ok:
            ordinary_valid += sum(end - start for start, end in ordinary)
            if clip.get("split") == "held_out" and reviewed:
                heldout_ordinary_valid += sum(end - start for start, end in ordinary)
                gate_ordinary.append((str(clip_id), ordinary))
        labels_reviewed = labels_reviewed and reviewed
        pairs: list[tuple[int, int]] = []
        if ok and reviewed:
            reviewed_valid += duration
            truth_all = [dict(event, **{key: event.get(key, clip.get(key)) for key in CONTEXT_FIELDS}) for event in clip.get("events", [])]
            truth = [event for event in truth_all if not _overlaps(event, uncertainty)]
            excluded_truth += len(truth_all) - len(truth)
            excluded_predictions += sum(_overlaps(event, uncertainty) for event in events)
            events = [event for event in events if not _overlaps(event, uncertainty)]
            pairs = match_crossings(truth, events, threshold, point_tolerance_s)
            pair_predictions = {index for _, index in pairs}
            tp += len(pairs); fp += len(events) - len(pairs); fn += len(truth) - len(pairs)
            if clip.get("split") == "held_out":
                heldout_expected += len(truth); heldout_matched += len(pairs)
            for index, event in enumerate(events):
                event_id = str(event.get("id", f"{clip_id}:{index}"))
                latency = _latency(event)
                if latency is None:
                    unknown_latency.append(event_id)
                elif latency > 10:
                    late_latency.append(event_id)
                if index not in pair_predictions and _overlaps(event, ordinary):
                    ordinary_false_alerts += 1
        if not ok:
            invalid[str(clip_id)] = reasons
            if reviewed and clip.get("split") == "held_out":
                unavailable_expected += sum(not _overlaps(event, uncertainty) for event in clip.get("events", []))
        outcomes.append({"id": clip_id, "split": clip.get("split"), "label_status": clip.get("label_status"), "attempted_exposure_s": duration if attempted_here else 0.0, "valid_exposure_s": duration if ok else 0.0, "reviewed_valid_exposure_s": duration if ok and reviewed else 0.0, "status": "valid" if ok else "invalid", "invalid_reasons": reasons})
    remaining = 3600.0
    for clip_id, intervals in gate_ordinary:
        selected = []
        for start, end in intervals:
            if remaining <= 0:
                break
            selected_end = min(end, start + remaining)
            selected.append((start, selected_end)); remaining -= selected_end - start
        prediction = predictions.get(clip_id, {})
        for event in prediction.get("events", []) if isinstance(prediction, dict) and isinstance(prediction.get("events"), list) else []:
            if isinstance(event, dict) and _overlaps(event, selected):
                gate_ordinary_false_alerts += 1
    gate_ordinary_valid = 3600.0 - remaining
    gates = {"labels_frozen": plan.get("labels_frozen") is True, "labels_reviewed": labels_reviewed,
             "processing_evidence_and_gaps_complete": not invalid, "render_latency_known": not unknown_latency,
             "render_latency_at_most_10s": not late_latency, "heldout_crossings_at_least_20": heldout_expected >= 20,
             "heldout_crossings_matched_at_least_90_percent": heldout_expected >= 20 and heldout_matched / heldout_expected >= .9,
             "heldout_ordinary_valid_exposure_at_least_1h": gate_ordinary_valid >= 3600,
             "heldout_ordinary_false_alerts_at_most_3": gate_ordinary_false_alerts <= 3}
    qualification = score_qualification(plan, predictions, threshold=threshold, point_tolerance_s=point_tolerance_s)
    passed = qualification["passed"]
    return {"input_sha256": freeze_input_sha256(plan, predictions), "passed": passed, "ready": passed,
            "operational_completed": not invalid and bool(clips), "gates": qualification["gates"], "qualification": qualification,
            "replay_gates": gates, "invalid": invalid,
            "execution": predictions.get("execution"), "run": predictions.get("run"),
            "unknown_latency": unknown_latency, "late_latency": late_latency, "true_positive": tp, "false_positive": fp,
            "false_negative": fn, "precision": tp / (tp + fp) if tp + fp else None, "recall": tp / (tp + fn) if tp + fn else None,
            "heldout_expected_crossings": heldout_expected, "heldout_matched_crossings": heldout_matched, "unavailable_expected_crossings": unavailable_expected,
            "attempted_exposure_s": attempted, "valid_exposure_s": valid, "reviewed_valid_exposure_s": reviewed_valid,
            "ordinary_attempted_exposure_s": ordinary_attempted, "ordinary_valid_exposure_s": ordinary_valid, "heldout_ordinary_valid_exposure_s": heldout_ordinary_valid,
            "gate_ordinary_valid_exposure_s": gate_ordinary_valid, "ordinary_false_alerts": ordinary_false_alerts, "gate_ordinary_false_alerts": gate_ordinary_false_alerts,
            "excluded_truth_events": excluded_truth, "excluded_prediction_events": excluded_predictions, "clip_outcomes": outcomes}


def degradation_command(source: Path, destination: Path, degradation: str, *, seed: int = 20, duration_s: float | None = None) -> list[str]:
    filters: list[str] = []
    if degradation == "half_resolution": filters = ["scale=iw/2:ih/2:flags=lanczos"]
    elif degradation == "brightness_half": filters = ["lutrgb=r=val*.5:g=val*.5:b=val*.5"]
    elif degradation == "drop20": filters = [f"select=gte(mod(n*37+{int(seed)}\\,100)\\,20)"]
    elif degradation == "interrupt_midpoint_5s":
        if not _finite(duration_s) or float(duration_s) <= 5: raise ValueError("interrupt_midpoint_5s requires duration_s > 5")
        middle = float(duration_s) / 2; filters = [f"select=not(between(t\\,{middle-2.5:g}\\,{middle+2.5:g}))"]
    elif degradation != "crf35": raise ValueError("unknown degradation")
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-copyts", "-i", str(source)]
    if filters: command += ["-vf", ",".join(filters)]
    command += ["-c:v", "libx264", "-crf", "35" if degradation == "crf35" else "23", "-fps_mode", "vfr", str(destination)]
    return command


def make_degraded_asset(source: Path, destination: Path, degradation: str, *, seed: int = 20, duration_s: float | None = None) -> dict[str, Any]:
    command = degradation_command(source, destination, degradation, seed=seed, duration_s=duration_s)
    destination.parent.mkdir(parents=True, exist_ok=True); subprocess.run(command, check=True)
    return {"degradation": degradation, "seed": seed, "source_time_preserved": True, "command": command}


def verify_degraded_asset(source: Path, destination: Path, degradation: str, *, seed: int = 20, duration_s: float | None = None) -> dict[str, Any]:
    """Return decoded count and PTS evidence; callers decide their fixture thresholds."""
    from behavior.replay_source import probe_frame_timestamps as probe  # local: behavior imports this module
    source_pts, output_pts = probe(Path(source)), probe(Path(destination))
    return {"source_decoded_frames": len(source_pts), "output_decoded_frames": len(output_pts), "source_timestamps": source_pts, "output_timestamps": output_pts, "degradation": degradation, "seed": seed, "duration_s": duration_s}
