"""Bounded, reviewable fence geometry and evidence gating.

This module validates user-approved image-space geometry and evaluates explicit
facts supplied by a temporal model.  It does not recognize people, motion, or
intent and never derives evidence from geometric overlap alone.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Any, Mapping, Sequence

DIRECTIONS = frozenset({"entering", "exiting", "either"})
ACTIONS = frozenset({"fence_climb_attempt", "fence_crossing"})


def _point(value: Any, name: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{name} must be a pair")
    try:
        p = (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        raise ValueError(f"{name} must contain numbers") from None
    if not all(isfinite(x) and 0 <= x <= 1 for x in p):
        raise ValueError(f"{name} must contain finite normalized coordinates")
    return p


def _cross(a, b, c) -> float:
    return (b[0]-a[0])*(c[1]-b[1]) - (b[1]-a[1])*(c[0]-a[0])


@dataclass(frozen=True)
class Fence:
    id: str
    label: str
    quad: tuple[tuple[float, float], ...]
    protected_side: tuple[float, float]
    direction: str

    @property
    def top_edge(self) -> tuple[tuple[float, float], tuple[float, float]]:
        return self.quad[0], self.quad[1]

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "quad": [list(p) for p in self.quad],
                "protected_side": list(self.protected_side), "direction": self.direction,
                "top_edge": [list(p) for p in self.top_edge]}


def validate_fence(raw: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError("fence must be an object")
    ident, label = raw.get("id"), raw.get("label")
    if not isinstance(ident, str) or not ident.strip() or not isinstance(label, str) or not label.strip():
        raise ValueError("fence id and label are required")
    direction = raw.get("direction")
    if direction not in DIRECTIONS:
        raise ValueError("direction must be entering, exiting, or either")
    quad_raw = raw.get("quad")
    if not isinstance(quad_raw, (list, tuple)) or len(quad_raw) != 4:
        raise ValueError("quad must contain four points")
    quad = tuple(_point(p, "quad point") for p in quad_raw)
    # A strict convexity check also rejects duplicate points, collinear edges,
    # bow-ties, and other self-intersecting orderings.
    crosses = [_cross(quad[i], quad[(i + 1) % 4], quad[(i + 2) % 4]) for i in range(4)]
    if any(abs(c) < 1e-9 for c in crosses) or not (all(c > 0 for c in crosses) or all(c < 0 for c in crosses)):
        raise ValueError("quad must be a non-degenerate convex quadrilateral in top-left, top-right, base-right, base-left order")
    protected = _point(raw.get("protected_side"), "protected_side")
    # Protected side must actually identify one side of the fence; points on
    # the boundary are ambiguous and therefore rejected.
    if all(_cross(quad[i], quad[(i + 1) % 4], protected) * crosses[i] >= -1e-9 for i in range(4)):
        raise ValueError("protected_side must be outside the quad")
    return Fence(ident.strip(), label.strip(), quad, protected, direction).as_dict()


def validate_fences(fences: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return normalized copies of fences, rejecting malformed geometry."""
    if not isinstance(fences, (list, tuple)):
        raise ValueError("fences must be a list")
    result = [validate_fence(f) for f in fences]
    ids = [f["id"] for f in result]
    if len(ids) != len(set(ids)):
        raise ValueError("fence ids must be unique")
    return result


def validate_scene_revision(revision: Mapping[str, Any]) -> dict[str, Any]:
    """Validate an immutable approved camera scene revision with fence geometry."""
    if not isinstance(revision, Mapping) or revision.get("approved") is not True:
        raise ValueError("scene revision must be explicitly approved")
    rid = revision.get("revision_id", revision.get("id"))
    if not isinstance(rid, str) or not rid.strip():
        raise ValueError("scene revision id is required")
    fences = validate_fences(revision.get("fences", []))
    return {"revision_id": rid, "approved": True, "fences": fences}


def _observations(candidate: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    obs = candidate.get("source_observations", candidate.get("observations", []))
    return list(obs) if isinstance(obs, (list, tuple)) else []


def _fact(obs: Mapping[str, Any], key: str) -> Any:
    facts = obs.get("evidence_facts", obs.get("facts", {}))
    return facts.get(key) if isinstance(facts, Mapping) else obs.get(key)


def assess_candidate_event(candidate: Mapping[str, Any], revision: Mapping[str, Any]) -> dict[str, Any]:
    """Gate an explicit temporal candidate; return a review-safe assessment."""
    if not isinstance(candidate, Mapping):
        return {"status": "suppressed", "reason": "invalid_candidate"}
    try:
        scene = validate_scene_revision(revision)
    except ValueError as exc:
        return {"status": "suppressed", "reason": "stale_or_unapproved_geometry", "detail": str(exc)}
    if candidate.get("geometry_revision_id") != scene["revision_id"]:
        return {"status": "suppressed", "reason": "stale_geometry"}
    action = candidate.get("action")
    if action not in ACTIONS:
        return {"status": "suppressed", "reason": "unsupported_event"}
    obs = _observations(candidate)
    if len(obs) < 2:
        return {"status": "inspector_only", "reason": "insufficient_temporal_observations"}
    times = [o.get("timestamp_s") for o in obs if isinstance(o, Mapping)]
    if len(times) != len(obs) or any(isinstance(t, bool) or not isinstance(t, (int, float)) or not isfinite(t) or t < 0 for t in times) or times != sorted(times) or len(set(times)) != len(times):
        return {"status": "inspector_only", "reason": "temporally_unordered_observations"}
    if any(_fact(o, "occluded") or _fact(o, "broken_track") for o in obs):
        return {"status": "inspector_only", "reason": "occlusion_or_broken_track"}
    climb = [o for o in obs if _fact(o, "climb_motion") is True]
    if len(climb) < 1:
        return {"status": "suppressed", "reason": "no_explicit_climb_motion"}
    fence_id = candidate.get("fence_id")
    fence = next((f for f in scene["fences"] if f["id"] == fence_id), None)
    if fence is None:
        return {"status": "suppressed", "reason": "unknown_fence"}
    configured = fence["direction"]
    direction = candidate.get("direction")
    if direction not in {"entering", "exiting"} or (configured != "either" and direction != configured):
        return {"status": "suppressed", "reason": "wrong_or_unknown_direction"}
    if action == "fence_climb_attempt":
        return {"status": "supported", "supported": True, "reason": "temporal_climb_motion", "fence_id": fence_id}
    traversal = [o for o in obs if _fact(o, "visible_before_after_traversal") is True]
    if not traversal:
        return {"status": "suppressed", "reason": "missing_visible_before_after_traversal"}
    return {"status": "supported", "supported": True, "reason": "temporal_traversal", "fence_id": fence_id}


def validate_candidate_event(candidate: Mapping[str, Any], revision: Mapping[str, Any]) -> dict[str, Any]:
    return assess_candidate_event(candidate, revision)
