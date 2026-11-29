"""Presence detector tests: calibration, onset, hysteresis release, motion score."""

from __future__ import annotations

import numpy as np
import pytest

from backend import contracts
from backend.config import get_config
from backend.contracts import CsiFrame
from backend.presence import PresenceDetector


def frame_with_amplitudes(seq: int, amplitudes: np.ndarray) -> CsiFrame:
    real = np.rint(amplitudes).astype(np.int8)
    interleaved = np.zeros(contracts.CSI_BYTES, dtype=np.int8)
    interleaved[1::2] = real  # real part, imaginary stays zero
    return CsiFrame(
        seq=seq,
        rx_ts_us=seq * 10_000,
        rssi=-50,
        noise_floor=-92,
        channel=6,
        csi=interleaved.tobytes(),
        source="live",
    )


def make_config():
    config = get_config()
    features = config.features.model_copy(update={"window_packets": 20, "hop_packets": 10})
    presence = config.presence.model_copy(update={"baseline_seconds": 0.4})
    return config.model_copy(update={"features": features, "presence": presence})


def feed(detector, rng, now, seq, amplitude_scale, jitter, count=5):
    frames = []
    for _ in range(count):
        base = amplitude_scale + rng.normal(0, jitter, contracts.CSI_SUBCARRIERS)
        frames.append(frame_with_amplitudes(seq, np.clip(base, 1, 127)))
        seq += 1
    state = detector.update(frames, now)
    return state, seq


def test_detector_starts_calibrating() -> None:
    detector = PresenceDetector(make_config())
    rng = np.random.default_rng(1)
    state, _ = feed(detector, rng, 0.0, 0, 30.0, 0.3)
    assert state.calibrated is False
    assert state.present is False


def test_presence_onset_and_hysteresis_release() -> None:
    detector = PresenceDetector(make_config())
    rng = np.random.default_rng(2)
    now = 0.0
    seq = 0

    # Empty room: tiny variation.
    for _ in range(12):
        now += 0.1
        _, seq = feed(detector, rng, now, seq, 30.0, 0.2)
    state, seq = feed(detector, rng, now, seq, 30.0, 0.2)
    assert state.calibrated is True
    assert state.present is False
    assert state.threshold_on is not None
    assert state.threshold_off < state.threshold_on

    # Someone walks in: large temporal variation.
    for _ in range(6):
        now += 0.1
        state, seq = feed(detector, rng, now, seq, 30.0, 12.0)
    assert state.present is True
    assert state.motion_score > 20

    # Room goes quiet again: release only below the lower threshold.
    for _ in range(4):
        now += 0.1
        state, seq = feed(detector, rng, now, seq, 30.0, 0.0)
    assert state.present is False


def test_recalibration_clears_state() -> None:
    detector = PresenceDetector(make_config())
    rng = np.random.default_rng(3)
    now = 0.0
    seq = 0
    for _ in range(12):
        now += 0.1
        _, seq = feed(detector, rng, now, seq, 30.0, 0.2)
    _, seq = feed(detector, rng, now, seq, 30.0, 0.2)
    assert detector.calibrated is True

    detector.start_calibration(now)
    assert detector.calibrated is False
    state, _ = feed(detector, rng, now + 0.1, seq, 30.0, 0.2)
    assert state.present is False
    assert state.calibrated is False


def test_motion_score_is_bounded() -> None:
    detector = PresenceDetector(make_config())
    rng = np.random.default_rng(4)
    now = 0.0
    seq = 0
    for _ in range(12):
        now += 0.1
        _, seq = feed(detector, rng, now, seq, 30.0, 0.2)
    state, seq = feed(detector, rng, now, seq, 30.0, 40.0)
    assert 0 <= state.motion_score <= 100
    assert state.motion_score == pytest.approx(100, abs=0)
