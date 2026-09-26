"""Durable, fail-closed wall-clock budget ledger for a qualification cycle."""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path
from typing import Any


CYCLE_BUDGET_S = 12 * 60 * 60
PHASE_BUDGET_S = {
    "development": 4 * 60 * 60,
    "held_out": 5 * 60 * 60,
    "reliability": 60 * 60,
    "setup_reserve": 2 * 60 * 60,
}
# One baseline plus four one-hypothesis candidates. Repeats reuse a digest.
MAX_DEVELOPMENT_VARIANTS = 5


class QualificationLedgerError(RuntimeError):
    pass


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class QualificationLedger:
    """Small JSON ledger intentionally stored with the isolated runtime.

    A phase is charged at admission, not only after a successful run.  This
    prevents a timeout or interrupted held-out invocation from becoming free
    inspection/tuning time.
    """
    def __init__(self, path: Path, *, clock=time.monotonic):
        self.path, self.clock = Path(path), clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_handle = self.path.with_name(self.path.name + ".lock").open("a+")
        try:
            import fcntl
            fcntl.flock(self._lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (ImportError, OSError) as exc:
            raise QualificationLedgerError("qualification ledger is already active in another process") from exc
        if not self.path.exists():
            self._write({"version": 1, "entries": [], "held_out_config": None})

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise QualificationLedgerError("qualification ledger is unreadable") from exc
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            raise QualificationLedgerError("qualification ledger has an invalid schema")
        return data

    def close(self) -> None:
        if getattr(self, "_lock_handle", None) is not None:
            try:
                import fcntl
                fcntl.flock(self._lock_handle.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass
            self._lock_handle.close()
            self._lock_handle = None

    def __del__(self) -> None:
        self.close()

    def _write(self, data: dict[str, Any]) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
        temporary.replace(self.path)

    def freeze_held_out_config(self, config: dict[str, Any]) -> str:
        data = self._read()
        value = digest(config)
        prior = data.get("held_out_config")
        if prior is not None and prior != value:
            raise QualificationLedgerError("held-out model/config is already frozen")
        data["held_out_config"] = value
        self._write(data)
        return value

    def remaining(self, phase: str) -> float:
        if phase not in PHASE_BUDGET_S:
            raise QualificationLedgerError(f"unknown qualification phase: {phase}")
        data = self._read()
        used = sum(float(entry.get("reserved_s", 0)) for entry in data["entries"] if entry.get("phase") == phase)
        return max(0.0, PHASE_BUDGET_S[phase] - used)

    def admit(self, phase: str, *, requested_s: float, config: dict[str, Any] | None = None,
              manifest_sha256: str | None = None, heldout_scope: list[str] | None = None) -> dict[str, Any]:
        if phase not in PHASE_BUDGET_S or not isinstance(requested_s, (int, float)) or isinstance(requested_s, bool) or not math.isfinite(requested_s) or requested_s <= 0:
            raise QualificationLedgerError("invalid qualification phase reservation")
        data = self._read()
        total_used = sum(float(entry.get("reserved_s", 0)) for entry in data["entries"])
        phase_used = sum(float(entry.get("reserved_s", 0)) for entry in data["entries"] if entry.get("phase") == phase)
        if requested_s > PHASE_BUDGET_S[phase] - phase_used or requested_s > CYCLE_BUDGET_S - total_used:
            raise QualificationLedgerError("qualification wall-clock budget exhausted")
        if phase == "development":
            variants = {entry.get("config_sha256") for entry in data["entries"] if entry.get("phase") == phase}
            if config is not None:
                variants.add(digest(config))
            if len(variants) > MAX_DEVELOPMENT_VARIANTS:
                raise QualificationLedgerError("development permits at most four model/config variants")
        if phase == "held_out":
            expected = data.get("held_out_config")
            actual = digest(config or {})
            if not expected or expected != actual:
                raise QualificationLedgerError("held-out run requires the pre-frozen model/config")
            if not manifest_sha256:
                raise QualificationLedgerError("held-out run requires a frozen manifest digest")
            retired = [entry for entry in data["entries"] if entry.get("phase") == "held_out"]
            if any(entry.get("manifest_sha256") == manifest_sha256 for entry in retired):
                raise QualificationLedgerError("held-out manifest was already touched and is retired")
            scope = set(heldout_scope or [])
            if not scope:
                raise QualificationLedgerError("held-out run requires a semantic footage/session scope")
            prior_scope = [entry for entry in data["entries"]
                           if entry.get("phase") in {"development", "held_out"}]
            if any(scope.intersection(entry.get("heldout_scope", [])) for entry in prior_scope):
                raise QualificationLedgerError("held-out footage or capture session was already touched")
        elif phase == "development":
            scope = set(heldout_scope or [])
            reserved_heldout = [entry for entry in data["entries"] if entry.get("phase") == "held_out"]
            if any(scope.intersection(entry.get("heldout_scope", [])) for entry in reserved_heldout):
                raise QualificationLedgerError("development footage or capture session is reserved by held-out")
        entry = {"phase": phase, "reserved_s": float(requested_s), "started_monotonic_s": self.clock(),
                 "config_sha256": digest(config) if config is not None else None, "manifest_sha256": manifest_sha256,
                 "heldout_scope": sorted(set(heldout_scope or []))}
        data["entries"].append(entry)
        self._write(data)
        return entry

    def settle(self, entry: dict[str, Any], *, elapsed_s: float) -> None:
        """Return unused time after a clean in-process completion only."""
        if not isinstance(elapsed_s, (int, float)) or isinstance(elapsed_s, bool) or not math.isfinite(elapsed_s) or elapsed_s < 0:
            raise QualificationLedgerError("qualification elapsed time is invalid")
        data = self._read()
        for stored in data["entries"]:
            if stored == entry:
                stored["reserved_s"] = min(float(stored["reserved_s"]), max(0.0, float(elapsed_s)))
                stored["settled"] = True
                self._write(data)
                return
        raise QualificationLedgerError("qualification reservation is missing")
