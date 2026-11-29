"""Feature v1 must be pinned by hand-computed values, not just by its own output.

Two windows are checked against values worked out on paper:

* a flat window: every subcarrier amplitude is 10, RSSI constant, 10 ms spacing,
  so every block has an obvious answer;
* one outlier: a single 90 among a window of 9..13, which the Hampel filter must
  replace with the local median 11.

If someone "improves" ``extract_features`` by accident, these numbers change and
the version has to be bumped deliberately.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from backend import contracts
from backend.contracts import CsiFrame
from backend.features import (
    FEATURE_LENGTH,
    amplitude_matrix,
    extract_features,
    hampel,
)


def make_frame(
    seq: int,
    *,
    amplitudes: dict[int, int] | None = None,
    default: int = 10,
    rssi: int = -50,
    ts_us: int | None = None,
) -> CsiFrame:
    """Build a frame whose real part is ``value`` and imaginary part is 0."""
    values = [default] * contracts.CSI_SUBCARRIERS
    for index, value in (amplitudes or {}).items():
        values[index] = value
    raw = bytearray()
    for value in values:
        raw.append(0)  # imaginary
        raw.append(value & 0xFF)  # real
    return CsiFrame(
        seq=seq,
        rx_ts_us=seq * 10_000 if ts_us is None else ts_us,
        rssi=rssi,
        noise_floor=-95,
        channel=6,
        csi=bytes(raw),
    )


def flat_window() -> list[CsiFrame]:
    return [make_frame(seq) for seq in range(8)]


def test_flat_window_matches_hand_computed_vector() -> None:
    vector = extract_features(flat_window())
    assert vector.size == FEATURE_LENGTH == 221

    # 52 means, 52 stds, 52 mins, 52 maxes, all 10 / 0 / 10 / 10.
    assert np.allclose(vector[0:52], 10.0)
    assert np.allclose(vector[52:104], 0.0)
    assert np.allclose(vector[104:156], 10.0)
    assert np.allclose(vector[156:208], 10.0)

    # variance_energy: no temporal variance, no temporal difference, constant RSSI.
    assert np.allclose(vector[208:211], [0.0, 0.0, 0.0])

    # rssi_stats: mean, std, min, max, slope of a constant series.
    assert np.allclose(vector[211:216], [-50.0, 0.0, -50.0, -50.0, 0.0])

    # packet_rate_stats over 10 ms spacing: 100 pps, no jitter, contiguous seq.
    assert np.allclose(vector[216:221], [100.0, 0.0, 10.0, 0.0, 0.0])


def test_hampel_replaces_a_single_outlier_with_the_local_median() -> None:
    # Subcarrier 0 over 8 frames: 10, 12, 11, 90, 9, 13, 10, 10.
    # Subcarrier 6 is the first used one (0..5 are guard bins and are dropped).
    used = 6
    outliers = [10, 12, 11, 90, 9, 13, 10, 10]
    frames = [make_frame(seq, amplitudes={used: outliers[seq]}) for seq in range(8)]

    raw = amplitude_matrix(frames, drop_null=False)
    assert list(raw[:, used]) == [10, 12, 11, 90, 9, 13, 10, 10]
    assert list(hampel(raw)[:, used]) == [10, 12, 11, 11, 9, 13, 10, 10]

    vector = extract_features(frames)
    # mean of 10, 12, 11, 11, 9, 13, 10, 10 = 86 / 8
    assert vector[0] == pytest.approx(10.75)
    # population std of those values: sqrt(11.5 / 8)
    assert vector[52] == pytest.approx(math.sqrt(1.4375))
    assert vector[104] == pytest.approx(9.0)
    assert vector[156] == pytest.approx(13.0)
    # mean absolute temporal difference, spread over all 52 subcarriers
    assert vector[209] == pytest.approx(12.0 / (7 * 52))


def test_non_outlier_subcarriers_are_untouched() -> None:
    frames = [make_frame(seq, amplitudes={6: 90} if seq == 3 else None) for seq in range(8)]
    raw = amplitude_matrix(frames, drop_null=False)
    filtered = hampel(raw)
    # All-equal windows have MAD 0, so the filter deliberately leaves them alone.
    others = [column for column in range(raw.shape[1]) if column != 6]
    assert np.array_equal(filtered[:, others], raw[:, others])


def test_extract_features_is_deterministic() -> None:
    frames = flat_window()
    first = extract_features(frames)
    second = extract_features(frames)
    assert np.array_equal(first, second)
    assert first.dtype == np.float64


def test_amplitude_matrix_uses_only_used_subcarriers_by_default() -> None:
    matrix = amplitude_matrix(flat_window())
    assert matrix.shape == (8, 52)
    assert amplitude_matrix(flat_window(), drop_null=False).shape == (8, 64)


def test_reference_loop_matches_the_vectorised_block() -> None:
    window = [make_frame(seq, amplitudes={6 + seq: seq * 3 + 1}) for seq in range(5)]

    expected_means = []
    for index in contracts.USED_SUBCARRIER_INDICES:
        total = 0.0
        for frame in window:
            pairs = np.frombuffer(frame.csi, dtype=np.int8)
            total += abs(complex(int(pairs[2 * index + 1]), int(pairs[2 * index])))
        expected_means.append(total / len(window))

    vector = extract_features(window)
    assert np.allclose(vector[0:52], expected_means)


def test_unknown_version_is_rejected() -> None:
    with pytest.raises(ValueError, match="unsupported feature version"):
        extract_features(flat_window(), version=2)


def test_short_window_is_rejected() -> None:
    with pytest.raises(ValueError, match="at least 3 frames"):
        extract_features(flat_window()[:2])
