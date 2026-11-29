"""
Pure-python ML services for AirTrace.

Re-implements IDW, KNN, dead-zone detection, wifi sensing using
RuView's archived RSSI pipeline (feature_extractor.py + classifier.py)
with only numpy + scipy, no sklearn or SQLAlchemy dependency.

Sources (RuView):
- archive/v1/src/sensing/feature_extractor.py
- archive/v1/src/sensing/classifier.py
- docs/adr/ADR-021-vital-sign-detection-rvdna-pipeline.md
- docs/adr/ADR-013-feature-level-sensing-commodity-gear.md

NOTE: RuView's archived RSSI pipeline does not implement a validated
breaths-per-minute estimator. The breathing band (0.1-0.5 Hz) is used
only as a spectral feature. CSI paths can do zero-crossing BPM, but
the RSSI path cannot reliably claim a breathing rate. We surface the
spectral band power as "breathing-band power" and do NOT claim BPM
from RSSI here.
"""

from __future__ import annotations

import math
from typing import Any, Optional

import numpy as np
from scipy.fft import rfft, rfftfreq


# ------------------------------------------------------------------
# Mapping / interpolation
# ------------------------------------------------------------------


def idw_interpolation(
    measurements: list[dict[str, Any]],
    grid_points: list[tuple[float, float]],
    power: int = 2,
) -> list[Optional[float]]:
    """Inverse Distance Weighting interpolation for RSSI."""
    if not measurements:
        return [None] * len(grid_points)

    pts = [(m["x_coordinate"], m["y_coordinate"], m["rssi"]) for m in measurements if m.get("rssi") is not None]
    if not pts:
        return [None] * len(grid_points)

    results: list[Optional[float]] = []
    for gx, gy in grid_points:
        wsum = 0.0
        wtotal = 0.0
        hit_exact = False
        for px, py, rssi in pts:
            d = math.hypot(gx - px, gy - py)
            if d == 0:
                wsum = rssi
                wtotal = 1.0
                hit_exact = True
                break
            w = 1.0 / (d ** power)
            wsum += rssi * w
            wtotal += w
        results.append(wsum / wtotal if wtotal > 0 else None)
    return results


def knn_regression(
    measurements: list[dict[str, Any]],
    grid_points: list[tuple[float, float]],
    k: int = 3,
) -> list[Optional[float]]:
    """K-Nearest Neighbors regression for RSSI prediction."""
    if not measurements:
        return [None] * len(grid_points)

    pts = [(m["x_coordinate"], m["y_coordinate"], m["rssi"]) for m in measurements if m.get("rssi") is not None]
    if not pts:
        return [None] * len(grid_points)

    results: list[Optional[float]] = []
    for gx, gy in grid_points:
        dists = sorted((math.hypot(gx - px, gy - py), rssi) for px, py, rssi in pts)
        k_nearest = dists[:k]
        results.append(float(np.mean([r for _, r in k_nearest])) if k_nearest else None)
    return results


def get_coverage_bounds(measurements: list[dict[str, Any]]) -> dict[str, float]:
    xs = [m["x_coordinate"] for m in measurements if m.get("x_coordinate") is not None]
    ys = [m["y_coordinate"] for m in measurements if m.get("y_coordinate") is not None]
    if not xs or not ys:
        return {"min_x": 0, "max_x": 0, "min_y": 0, "max_y": 0}
    return {"min_x": min(xs), "max_x": max(xs), "min_y": min(ys), "max_y": max(ys)}


def filter_measurements(
    measurements: list[dict[str, Any]],
    room_id: Optional[str] = None,
    min_rssi: Optional[float] = None,
    max_rssi: Optional[float] = None,
    source: Optional[str] = None,
) -> list[dict[str, Any]]:
    out = measurements
    if room_id:
        out = [m for m in out if m.get("room_id") == room_id]
    if min_rssi is not None:
        out = [m for m in out if m.get("rssi") is not None and m["rssi"] >= min_rssi]
    if max_rssi is not None:
        out = [m for m in out if m.get("rssi") is not None and m["rssi"] <= max_rssi]
    if source:
        out = [m for m in out if m.get("source") == source]
    return out


def dead_zone_cells(
    measurements: list[dict[str, Any]],
    threshold_rssi: float = -80.0,
    grid_size: float = 1.0,
) -> dict[str, Any]:
    if not measurements:
        return {"dead_zone_cells": [], "threshold_rssi": threshold_rssi, "total_cells": 0}

    bounds = get_coverage_bounds(measurements)
    min_x, max_x = bounds["min_x"], bounds["max_x"]
    min_y, max_y = bounds["min_y"], bounds["max_y"]

    grid_points: list[tuple[float, float]] = []
    x = min_x
    while x <= max_x:
        y = min_y
        while y <= max_y:
            grid_points.append((x, y))
            y += grid_size
        x += grid_size

    rssi_values = idw_interpolation(measurements, grid_points, power=2)

    dead_zones = []
    for (gx, gy), rssi in zip(grid_points, rssi_values):
        if rssi is not None and rssi < threshold_rssi:
            dead_zones.append({
                "position": {"x": gx, "y": gy},
                "predicted_rssi": rssi,
                "distance_from_threshold": round(threshold_rssi - rssi, 2),
            })

    return {
        "dead_zone_cells": dead_zones,
        "threshold_rssi": threshold_rssi,
        "total_cells": len(grid_points),
        "dead_zone_percentage": round(len(dead_zones) / len(grid_points) * 100, 2) if grid_points else 0,
    }


# ------------------------------------------------------------------
# RuView-accurate RSSI sensing
# ------------------------------------------------------------------


def _parse_ts(m: dict[str, Any]) -> float:
    t = m.get("timestamp")
    if t is None:
        return 0.0
    if isinstance(t, float):
        return t
    if hasattr(t, "timestamp"):
        return t.timestamp()
    if hasattr(t, "isoformat"):
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
            return dt.timestamp()
        except Exception:
            return 0.0
    try:
        return float(t)
    except Exception:
        return 0.0


def _trim_to_window(sorted_ts: np.ndarray, sorted_rssi: np.ndarray, window_seconds: float = 30.0) -> tuple[np.ndarray, np.ndarray]:
    """RuView feature_extractor: keep samples within window_seconds of the latest."""
    if len(sorted_ts) == 0:
        return sorted_ts, sorted_rssi
    latest = sorted_ts[-1]
    cutoff = latest - window_seconds
    keep = sorted_ts >= cutoff
    return sorted_ts[keep], sorted_rssi[keep]


def extract_rssi_features(
    measurements: list[dict[str, Any]],
    window_seconds: float = 30.0,
) -> dict[str, Any]:
    """RuView feature_extractor.py: time-domain + spectral RSSI features.

    Window: default 30 s, at least 4 samples required.
    Sampling rate: inferred from timestamps; fallback 10 Hz.
    Preprocessing: DC removal + Hanning window before scipy.fft.rfft.
    Bands (inclusive): breathing 0.1-0.5 Hz, motion 0.5-3.0 Hz.
    """
    valid = [m for m in measurements if m.get("rssi") is not None]
    if len(valid) < 4:
        return {"samples": len(valid)}

    sorted_m = sorted(valid, key=_parse_ts)
    rssi = np.array([m["rssi"] for m in sorted_m], dtype=np.float64)
    timestamps = np.array([_parse_ts(m) for m in sorted_m], dtype=np.float64)

    timestamps, rssi = _trim_to_window(timestamps, rssi, window_seconds)
    n = len(rssi)
    if n < 4:
        return {"samples": int(n)}

    # sampling rate from mean inter-sample gap; fallback 10 Hz
    diffs = np.diff(timestamps)
    mean_dt = float(np.mean(diffs))
    if mean_dt <= 0:
        mean_dt = 0.1
        sample_rate = 10.0
    else:
        sample_rate = 1.0 / mean_dt

    # time-domain features (RuView extractor)
    rssi_mean = float(np.mean(rssi))
    rssi_var = float(np.var(rssi, ddof=1)) if n > 1 else 0.0
    rssi_std = float(np.std(rssi, ddof=1)) if n > 1 else 0.0
    rssi_range = float(np.ptp(rssi))
    q75, q25 = np.percentile(rssi, [75, 25])
    iqr = float(q75 - q25)
    mean_centered = rssi - rssi_mean
    if rssi_std > 0:
        skewness = float(np.mean(mean_centered ** 3) / (rssi_std ** 3))
    else:
        skewness = 0.0
    if rssi_std > 0:
        kurtosis = float(np.mean(mean_centered ** 4) / (rssi_std ** 4)) - 3.0
    else:
        kurtosis = 0.0

    # spectral features (RuView extractor): DC removal + Hanning, then rfft
    w = np.hanning(n)
    x = rssi - rssi_mean
    X = rfft(x * w)
    psd = (np.abs(X) ** 2) / n
    # drop the DC bin
    mag = np.abs(X[1:])
    freqs = rfftfreq(n, d=1.0 / sample_rate)[1:]
    psd_no_dc = psd[1:]

    total_power = float(np.sum(psd_no_dc)) if len(psd_no_dc) else 0.0
    dominant_idx = int(np.argmax(mag)) if len(mag) else 0
    dominant_freq = float(np.abs(freqs[dominant_idx])) if len(freqs) else 0.0
    dominant_power = float(mag[dominant_idx]) if len(mag) else 0.0

    # band power (inclusive bounds, RuView convention)
    def band_power(lo: float, hi: float) -> float:
        mask = (freqs >= lo) & (freqs <= hi)
        return float(np.sum(psd_no_dc[mask])) if np.any(mask) else 0.0

    breathing_band_power = band_power(0.1, 0.5)
    motion_band_power = band_power(0.5, 3.0)

    return {
        "samples": int(n),
        "sample_rate_hz": round(sample_rate, 3),
        "window_seconds": window_seconds,
        "rssi_mean": round(rssi_mean, 3),
        "rssi_variance": round(rssi_var, 3),
        "rssi_std": round(rssi_std, 3),
        "rssi_range": round(rssi_range, 3),
        "rssi_iqr": round(iqr, 3),
        "rssi_skewness": round(skewness, 3),
        "rssi_kurtosis": round(kurtosis, 3),
        "total_band_power": round(total_power, 4),
        "dominant_frequency_hz": round(dominant_freq, 4),
        "dominant_power": round(dominant_power, 4),
        "breathing_band_power": round(breathing_band_power, 6),
        "motion_band_power": round(motion_band_power, 6),
        "frequency_bins_hz": [round(float(f), 4) for f in freqs],
        "power_spectrum": [round(float(p), 6) for p in psd_no_dc],
    }


def detect_presence(
    measurements: list[dict[str, Any]],
    presence_variance_threshold: float = 0.5,
    motion_band_power_threshold: float = 0.1,
    window_seconds: float = 30.0,
) -> Optional[dict[str, Any]]:
    """RuView classifier.py: presence + motion classification from RSSI.

    Decision rules (source defaults):
      - PRESENT   if RSSI variance >= presence_variance_threshold
      - ABSENT    if RSSI variance <  presence_variance_threshold
      - ACTIVE    if PRESENT and motion-band power >= motion_band_power_threshold
      - PRESENT_STILL if PRESENT and motion-band power < motion_band_power_threshold

    Confidence: 0.6 * base + 0.2 * spectral + 0.2 * agreement, clipped [0,1].
    """
    feats = extract_rssi_features(measurements, window_seconds=window_seconds)
    if not feats or feats.get("samples", 0) < 4:
        return None

    variance = feats.get("rssi_variance", 0.0)
    motion_power = feats.get("motion_band_power", 0.0)
    breathing_power = feats.get("breathing_band_power", 0.0)

    present = variance >= presence_variance_threshold
    active = present and motion_power >= motion_band_power_threshold

    # base confidence from variance strength
    base = 0.5
    if present:
        base = min(1.0, 0.5 + 0.5 * min(1.0, variance / 4.0))
    else:
        base = max(0.0, 0.5 - 0.5 * min(1.0, presence_variance_threshold / max(variance, 0.01)))

    # spectral confidence
    if active:
        spectral = min(1.0, motion_power / max(motion_band_power_threshold, 0.0001))
    elif present:
        spectral = min(1.0, breathing_power / max(motion_band_power_threshold, 0.0001))
    else:
        spectral = 0.0

    # agreement: with only one receiver, default 1.0
    agreement = 1.0

    confidence = 0.6 * base + 0.2 * spectral + 0.2 * agreement
    confidence = float(np.clip(confidence, 0.0, 1.0))

    if active:
        presence = "PRESENT"
        movement_level = "ACTIVE"
    elif present:
        presence = "PRESENT"
        movement_level = "PRESENT_STILL"
    else:
        presence = "ABSENT"
        movement_level = "NONE"

    return {
        "presence": presence,
        "movement_level": movement_level,
        "confidence": int(round(confidence * 100)),
        "features": feats,
        "presence_variance_threshold": presence_variance_threshold,
        "motion_band_power_threshold": motion_band_power_threshold,
        "classification_rules": "RuView archived RSSI classifier (feature_extractor.py + classifier.py)",
    }


def detect_movement_pattern(
    measurements: list[dict[str, Any]],
    window_seconds: float = 30.0,
) -> Optional[dict[str, Any]]:
    """RuView-inspired change-rate / acceleration analysis over the RSSI trace.

    Computes RSSI change rate (dBm/s) and acceleration (dBm/s^2) from
    chronologically ordered samples within the window, plus a linear trend.
    Outputs a coarse qualitative motion label for the trace.
    """
    valid = [m for m in measurements if m.get("rssi") is not None]
    if len(valid) < 3:
        return None

    sorted_m = sorted(valid, key=_parse_ts)
    rssi = np.array([m["rssi"] for m in sorted_m], dtype=np.float64)
    timestamps = np.array([_parse_ts(m) for m in sorted_m], dtype=np.float64)

    timestamps, rssi = _trim_to_window(timestamps, rssi, window_seconds)
    n = len(rssi)
    if n < 3:
        return None

    dt = np.diff(timestamps)
    dt = np.where(dt == 0, 1.0, dt)
    v = np.diff(rssi) / dt  # dBm/s
    if len(v) < 2:
        a = np.array([0.0])
    else:
        a = np.diff(v)  # dBm/s^2

    mean_change = float(np.mean(np.abs(v)))
    mean_accel = float(np.mean(np.abs(a)))
    trend = float(np.polyfit(np.arange(n), rssi, 1)[0])  # dBm per sample index

    # qualitative label from accel magnitude (informational only)
    if mean_accel < 0.1:
        movement_type = "STATIONARY"
    elif mean_accel < 0.5:
        movement_type = "LOW_MOTION"
    elif mean_accel < 2.0:
        movement_type = "WALKING"
    else:
        movement_type = "RAPID_MOTION"

    return {
        "movement_type": movement_type,
        "mean_rssi_change_rate_dbm_per_s": round(mean_change, 3),
        "mean_acceleration_dbm_per_s2": round(mean_accel, 3),
        "rssi_trend_per_sample": round(trend, 3),
        "analysis_samples": int(n),
        "window_seconds": window_seconds,
    }


def detect_vital_signs(
    measurements: list[dict[str, Any]],
    window_seconds: float = 30.0,
) -> Optional[dict[str, Any]]:
    """RuView ADR-021 RSSI vital-sign pipeline.

    Extracts spectral features in the breathing band (0.1-0.5 Hz) and
    motion band (0.5-3.0 Hz) via Hanning-windowed rfft. This is the
    archived RSSI path: it provides spectral band power, NOT a validated
    breaths-per-minute or heart-rate estimate. We return the band powers
    and the dominant frequency, and explicitly do NOT claim a BPM value.

    For reference: RuView's CSI path (ADR-039) uses biquad IIR bandpass
    + zero-crossing BPM. That is not feasible on commodity RSSI and is
    not claimed here.
    """
    feats = extract_rssi_features(measurements, window_seconds=window_seconds)
    if not feats or feats.get("samples", 0) < 4:
        return None

    return {
        "breathing_band_power": feats.get("breathing_band_power", 0.0),
        "motion_band_power": feats.get("motion_band_power", 0.0),
        "dominant_frequency_hz": feats.get("dominant_frequency_hz", 0.0),
        "dominant_frequency_bpm": round(feats.get("dominant_frequency_hz", 0.0) * 60.0, 1),
        "total_band_power": feats.get("total_band_power", 0.0),
        "sample_rate_hz": feats.get("sample_rate_hz", 0.0),
        "samples_analyzed": feats.get("samples", 0),
        "analysis_window_seconds": window_seconds,
        "method": "rssi_fft_hanning",
        "note": "RSSI spectral features only; no validated BPM/heart-rate from commodity RSSI. See RuView ADR-021 and ADR-039.",
    }
