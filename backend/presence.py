"""Rule-based presence and motion detection from temporal CSI variation.

No training and no model: an empty-room baseline is recorded, the window's
per-subcarrier variability is compared against it with hysteresis, and the motion
score is that variability expressed against the calibrated floor. This is the
Mode B detector that ships; ML presence models are optional upgrades and may only
replace it when trained on this room's data.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from backend.config import AppConfig
from backend.contracts import CsiFrame
from backend.features import temporal_variability


@dataclass(frozen=True)
class PresenceState:
    """What the detector believes right now."""

    calibrated: bool
    present: bool
    motion_score: int
    variability: float
    baseline: float | None
    threshold_on: float | None
    threshold_off: float | None

    @property
    def status(self) -> str:
        return "ok" if self.calibrated else "calibrating"


class PresenceDetector:
    """Empty-room baseline + adaptive threshold + hysteresis, per mode B."""

    MIN_BASELINE_SAMPLES = 8

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._window: deque[CsiFrame] = deque(maxlen=config.features.window_packets)
        self._baseline_samples: list[float] = []
        self._started_at: float | None = None
        self._baseline: float | None = None
        self._spread: float | None = None
        self._present = False
        self._last_variability = 0.0

    # -- calibration ------------------------------------------------------ #

    def start_calibration(self, now_s: float) -> None:
        """Forget the baseline and re-learn it from the next ``baseline_seconds``."""
        self._baseline_samples.clear()
        self._baseline = None
        self._spread = None
        self._present = False
        self._started_at = now_s
        self._window.clear()

    @property
    def calibrated(self) -> bool:
        return self._baseline is not None and self._spread is not None

    @property
    def threshold_on(self) -> float | None:
        if self._baseline is None or self._spread is None:
            return None
        return self._baseline + self._config.presence.onset_sigma * self._spread

    @property
    def threshold_off(self) -> float | None:
        if self._baseline is None or self._spread is None:
            return None
        return self._baseline + self._config.presence.release_sigma * self._spread

    # -- update ----------------------------------------------------------- #

    def update(self, frames: Iterable[CsiFrame], now_s: float) -> PresenceState:
        for frame in frames:
            self._window.append(frame)

        if self._started_at is None:
            self._started_at = now_s

        if len(self._window) < min(self._config.features.window_packets, 16):
            return self._state()

        variability = temporal_variability(self._window)
        self._last_variability = variability

        if not self.calibrated:
            self._baseline_samples.append(variability)
            elapsed = now_s - self._started_at
            if (
                elapsed >= self._config.presence.baseline_seconds
                and len(self._baseline_samples) >= self.MIN_BASELINE_SAMPLES
            ):
                samples = np.asarray(self._baseline_samples, dtype=float)
                self._baseline = float(np.median(samples))
                mad = float(np.median(np.abs(samples - self._baseline)))
                # Floor the spread so a very quiet room cannot make the detector
                # trigger on numerical noise.
                self._spread = max(mad * 1.4826, self._baseline * 0.15, 1e-6)
            return self._state()

        assert self.threshold_on is not None and self.threshold_off is not None
        if self._present:
            if variability < self.threshold_off:
                self._present = False
        elif variability > self.threshold_on:
            self._present = True
        return self._state()

    def _motion_score(self, variability: float) -> int:
        if not self.calibrated or not self._baseline:
            return 0
        full_scale = max(self._config.presence.motion_full_scale - 1.0, 1e-6)
        ratio = (variability - self._baseline) / (self._baseline * full_scale)
        return int(round(100 * min(1.0, max(0.0, ratio))))

    def _state(self) -> PresenceState:
        return PresenceState(
            calibrated=self.calibrated,
            present=self._present,
            motion_score=self._motion_score(self._last_variability),
            variability=self._last_variability,
            baseline=self._baseline,
            threshold_on=self.threshold_on,
            threshold_off=self.threshold_off,
        )
