"""CSI decoding and the versioned feature vector.

Feature **version 1** is fixed here and in ``docs/CONTRACTS.md``. It is used by
live inference and by training through the same function, so a model can never see
a vector the pipeline does not produce. Any change to the numbers below requires a
``FEATURE_VERSION`` bump and a new model sidecar.

The vector is 221 floats with the default null-subcarrier settings, in this order:

    subcarrier_mean(52) subcarrier_std(52) subcarrier_min(52) subcarrier_max(52)
    variance_energy(3) rssi_stats(5) packet_rate_stats(5)

No fitted state, no randomness, no file or clock access: the same window always
produces the same bytes.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from backend import contracts
from backend.contracts import CsiFrame

# Feature v1 constants. ``config.yaml`` is validated against these, so the
# feature definition cannot drift by editing a tunable.
HAMPEL_WINDOW = 7
HAMPEL_SIGMA = 3.0
DROP_NULL = True

FEATURE_LENGTH = 221
FEATURE_LENGTH_KEEPING_NULLS = 169


def frame_iq(frame: CsiFrame) -> np.ndarray:
    """Complex CSI for one frame, shape ``(CSI_SUBCARRIERS,)``, imaginary first."""
    raw = np.frombuffer(frame.csi, dtype=np.int8).astype(np.float64)
    pairs = raw.reshape(contracts.CSI_SUBCARRIERS, 2)
    return pairs[:, 1] + 1j * pairs[:, 0]


def frame_amplitude(frame: CsiFrame, drop_null: bool = DROP_NULL) -> np.ndarray:
    """Amplitude per subcarrier, optionally without the DC/guard subcarriers."""
    amplitude = np.abs(frame_iq(frame))
    if drop_null:
        return amplitude[list(contracts.USED_SUBCARRIER_INDICES)]
    return amplitude


def amplitude_matrix(frames: Sequence[CsiFrame], drop_null: bool = DROP_NULL) -> np.ndarray:
    """Amplitude matrix of shape ``(len(frames), n_subcarriers)``."""
    if not frames:
        raise ValueError("amplitude_matrix needs at least one frame")
    return np.vstack([frame_amplitude(frame, drop_null=drop_null) for frame in frames])


def temporal_variability(frames: Sequence[CsiFrame]) -> float:
    """Mean per-subcarrier temporal standard deviation over the window."""
    matrix = amplitude_matrix(frames)
    if matrix.shape[0] < 3:
        raise ValueError("temporal_variability needs at least 3 frames")
    return float(np.mean(np.std(matrix, axis=0)))


# --------------------------------------------------------------------------- #
# Feature v1
# --------------------------------------------------------------------------- #


def hampel(
    matrix: np.ndarray, window: int = HAMPEL_WINDOW, sigma: float = HAMPEL_SIGMA
) -> np.ndarray:
    """Per-subcarrier Hampel filter, replacing time outliers with the local median.

    The window is truncated at the edges (never padded), which keeps the filter
    deterministic and free of fabricated samples.
    """
    if matrix.ndim != 2:
        raise ValueError("hampel expects a 2-D matrix")
    if window % 2 == 0:
        raise ValueError("hampel window must be odd")

    half = window // 2
    filtered = matrix.copy()
    for column in range(matrix.shape[1]):
        series = matrix[:, column]
        for index in range(series.size):
            low = max(0, index - half)
            high = min(series.size, index + half + 1)
            local = series[low:high]
            median = float(np.median(local))
            mad = float(np.median(np.abs(local - median)))
            if mad > 0 and abs(series[index] - median) > sigma * 1.4826 * mad:
                filtered[index, column] = median
    return filtered


def _rssi_stats(frames: Sequence[CsiFrame]) -> np.ndarray:
    rssi = np.asarray([float(frame.rssi) for frame in frames], dtype=np.float64)
    index = np.arange(rssi.size, dtype=np.float64)
    has_spread = rssi.size >= 2 and np.ptp(index) > 0
    slope = float(np.polyfit(index, rssi, 1)[0]) if has_spread else 0.0
    return np.asarray([rssi.mean(), rssi.std(), rssi.min(), rssi.max(), slope], dtype=np.float64)


def _packet_rate_stats(frames: Sequence[CsiFrame]) -> np.ndarray:
    timestamps = np.asarray([float(frame.rx_ts_us) for frame in frames], dtype=np.float64)
    if timestamps.size < 2:
        return np.zeros(5, dtype=np.float64)
    deltas_us = np.diff(timestamps)
    deltas_us = np.where(deltas_us <= 0, 1.0, deltas_us)
    instantaneous_pps = 1_000_000.0 / deltas_us
    sequence = np.asarray([frame.seq for frame in frames], dtype=np.int64)
    expected = int(sequence.max() - sequence.min() + 1)
    loss_ratio = 0.0 if expected <= 0 else max(0.0, 1.0 - sequence.size / expected)
    return np.asarray(
        [
            instantaneous_pps.mean(),
            instantaneous_pps.std(),
            deltas_us.mean() / 1000.0,
            deltas_us.std() / 1000.0,
            loss_ratio,
        ],
        dtype=np.float64,
    )


def extract_features(
    window: Sequence[CsiFrame],
    version: int = contracts.FEATURE_VERSION,
) -> np.ndarray:
    """Deterministic feature vector for one CSI window.

    Raises ``ValueError`` for an unknown version or a window shorter than three
    frames; a shorter window cannot describe temporal variation.
    """
    if version != contracts.FEATURE_VERSION:
        raise ValueError(
            f"unsupported feature version {version}; this build implements "
            f"{contracts.FEATURE_VERSION}"
        )
    if len(window) < 3:
        raise ValueError("extract_features needs at least 3 frames")

    amplitude = hampel(amplitude_matrix(window))

    subcarrier_mean = amplitude.mean(axis=0)
    subcarrier_std = amplitude.std(axis=0)
    subcarrier_min = amplitude.min(axis=0)
    subcarrier_max = amplitude.max(axis=0)

    rssi_values = np.asarray([float(frame.rssi) for frame in window], dtype=np.float64)
    variance_energy = np.asarray(
        [
            float(np.mean(np.var(amplitude, axis=0))),
            float(np.mean(np.abs(np.diff(amplitude, axis=0)))),
            float(np.var(rssi_values)),
        ],
        dtype=np.float64,
    )

    vector = np.concatenate(
        [
            subcarrier_mean,
            subcarrier_std,
            subcarrier_min,
            subcarrier_max,
            variance_energy,
            _rssi_stats(window),
            _packet_rate_stats(window),
        ]
    )

    expected = FEATURE_LENGTH if DROP_NULL else FEATURE_LENGTH_KEEPING_NULLS
    if vector.size != expected:
        raise AssertionError(
            f"feature v1 must be {expected} values, produced {vector.size}; "
            "bump FEATURE_VERSION and docs/CONTRACTS.md together"
        )
    return vector
