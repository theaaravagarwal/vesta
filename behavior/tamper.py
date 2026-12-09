"""Camera view-health check: flags a covered, defocused or repointed camera."""
import os

import cv2
import numpy as np


def _env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def enabled() -> bool:
    return os.environ.get("BEHAVIOR_TAMPER_CHECK") == "1"


class TamperMonitor:
    """Call update(gray_frame) once per check; returns the condition name only on
    the check that opens an episode, else None. Reference = first non-uniform
    frames seen after startup; every rule except `covered` is relative to it.

    ponytail: three global-image statistics. Dusk/dawn lighting changes or a big
    moving object can still read as defocused or repointed (NCC is brightness
    invariant, which helps only partly); a learned view-change model is the upgrade.
    """

    def __init__(self, *, confirm: int | None = None, warmup: int | None = None,
                 covered_std: float | None = None, sharp_frac: float | None = None,
                 min_similarity: float | None = None):
        self.confirm = int(confirm if confirm is not None else _env("BEHAVIOR_TAMPER_CONFIRM", 3))
        self.warmup = int(warmup if warmup is not None else _env("BEHAVIOR_TAMPER_WARMUP", 3))
        self.covered_std = covered_std if covered_std is not None else _env("BEHAVIOR_TAMPER_COVERED_STD", 4.0)
        self.sharp_frac = sharp_frac if sharp_frac is not None else _env("BEHAVIOR_TAMPER_SHARP_FRAC", 0.25)
        self.min_similarity = min_similarity if min_similarity is not None else _env("BEHAVIOR_TAMPER_MIN_SIMILARITY", 0.5)
        self.ref_thumb = None
        self.ref_sharp = 0.0
        self._warm: list[tuple[np.ndarray, float]] = []
        self.bad = self.good = 0
        self.active = False

    def classify(self, gray: np.ndarray) -> str | None:
        thumb = cv2.resize(gray, (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
        small = cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)
        sharp = float(cv2.Laplacian(small, cv2.CV_32F).var())
        if float(thumb.std()) < self.covered_std:
            return "covered"
        if self.ref_thumb is None:
            self._warm.append((thumb, sharp))
            if len(self._warm) >= self.warmup:
                self.ref_thumb = self._warm[-1][0]
                self.ref_sharp = float(np.median([s for _, s in self._warm]))
            return None
        a, b = thumb - thumb.mean(), self.ref_thumb - self.ref_thumb.mean()
        similarity = float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6))
        if similarity < self.min_similarity:
            return "repointed"
        if sharp < self.sharp_frac * self.ref_sharp:
            return "defocused"
        return None

    def update(self, gray: np.ndarray) -> str | None:
        label = self.classify(gray)
        if label:
            self.bad, self.good = self.bad + 1, 0
            if self.bad >= self.confirm and not self.active:
                self.active = True
                return label
        else:
            self.good, self.bad = self.good + 1, 0
            if self.good >= self.confirm:
                self.active = False
        return None
