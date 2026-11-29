"""CSI decoding helpers shared by the simulator, presence detector and training.

``extract_features`` (the versioned model input vector) arrives with M3; the
helpers here are the single place where raw CSI bytes become amplitudes, so the
imaginary-first byte order and the null-subcarrier table are applied once.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from backend import contracts
from backend.contracts import CsiFrame


def frame_iq(frame: CsiFrame) -> np.ndarray:
    """Complex CSI for one frame, shape ``(CSI_SUBCARRIERS,)``."""
    raw = np.frombuffer(frame.csi, dtype=np.int8).astype(np.float32)
    pairs = raw.reshape(contracts.CSI_SUBCARRIERS, 2)
    return pairs[:, 1] + 1j * pairs[:, 0]  # imaginary first, then real


def frame_amplitude(frame: CsiFrame, drop_null: bool = True) -> np.ndarray:
    """Amplitude per subcarrier, optionally without DC/guard subcarriers."""
    amplitude = np.abs(frame_iq(frame))
    if drop_null:
        return amplitude[list(contracts.USED_SUBCARRIER_INDICES)]
    return amplitude


def amplitude_matrix(frames: Sequence[CsiFrame], drop_null: bool = True) -> np.ndarray:
    """Amplitude matrix of shape ``(len(frames), n_subcarriers)``.

    Raises ``ValueError`` on an empty input rather than returning a silently
    mis-shaped array.
    """
    if not frames:
        raise ValueError("amplitude_matrix needs at least one frame")
    return np.vstack([frame_amplitude(frame, drop_null=drop_null) for frame in frames])


def temporal_variability(frames: Sequence[CsiFrame]) -> float:
    """Mean per-subcarrier temporal standard deviation over the window.

    This is the raw quantity the rule-based presence detector thresholds; motion
    moves the channel, which shows up as amplitude variation on most subcarriers.
    """
    matrix = amplitude_matrix(frames)
    if matrix.shape[0] < 3:
        raise ValueError("temporal_variability needs at least 3 frames")
    return float(np.mean(np.std(matrix, axis=0)))
