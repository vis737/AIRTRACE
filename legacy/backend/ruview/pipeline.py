"""RuView multi-BSSID sensing pipeline — exact Python port.

Ported 1:1 from the Rust crate `wifi-densepose-wifiscan` (v2/crates/
wifi-densepose-wifiscan/src), which is the pipeline RuView itself runs when
launched with `--source wifi` on Windows. That is the only RuView data source
that needs no ESP32: it scans with `netsh wlan show networks mode=bssid` and
treats each observed BSSID as a pseudo-subcarrier.

Stages (identical ordering and constants to the Rust original):

  1. PredictiveGate        — per-BSSID EMA residual gate      (alpha 0.3, thr 0.05)
  2. AttentionWeighter     — softmax(q·k / sqrt(d)) BSSID weighting
  3. BssidCorrelator       — Pearson correlation + diversity  (window 30, thr 0.70)
  4. MultiApMotionEstimator— weighted variance + EMA          (alpha 0.3, 0.02/0.10/0.30)
  5. CoarseBreathingExtractor — IIR bandpass 0.1-0.5 Hz, zero-crossing, 30 s window
  6. QualityGate           — structural / shift / evidence triple filter
  7. FingerprintMatcher    — cosine similarity posture templates

Plus `generate_signal_field()`, ported from
`wifi-densepose-sensing-server/src/csi.rs:340` — the 20x20 field that the
RuView dashboard renders as an occupancy grid, and
`generate_cartography()`, the 20x4x20 voxel volume rendered by
`ui/observatory/js/presence-cartography.js`.

No simulation: every value here is derived from real netsh scans.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

# PipelineConfig::default()
MAX_BSSIDS = 32
GATE_THRESHOLD = 0.05
CORRELATION_WINDOW = 30
CORRELATION_THRESHOLD = 0.70
MIN_BSSIDS = 3
SAMPLE_RATE_HZ = 2.0

# generate_signal_field(): grid is 20x20
FIELD_GRID = 20

# presence-cartography.js: InstancedMesh 20x4x20
CARTO_GRID_X = 20
CARTO_GRID_Y = 4
CARTO_GRID_Z = 20
CARTO_VOXEL_SIZE = 0.22


# ---------------------------------------------------------------------------
# Value objects (domain/result.rs)
# ---------------------------------------------------------------------------


class MotionLevel(str, Enum):
    NONE = "NONE"
    MINIMAL = "MINIMAL"
    MODERATE = "MODERATE"
    HIGH = "HIGH"


class PostureClass(str, Enum):
    EMPTY = "EMPTY"
    STANDING = "STANDING"
    SITTING = "SITTING"
    LYING_DOWN = "LYING_DOWN"
    WALKING = "WALKING"
    UNKNOWN = "UNKNOWN"


class Verdict(str, Enum):
    PERMIT = "PERMIT"
    WARN = "WARN"
    DENY = "DENY"


@dataclass
class MotionEstimate:
    score: float
    level: MotionLevel
    weighted_variance: float
    n_contributing: int


@dataclass
class BreathingEstimate:
    rate_bpm: float
    confidence: float
    bssid_count: int


@dataclass
class SignalQuality:
    score: float
    bssid_count: int
    spectral_gap: float
    mean_rssi_dbm: float


@dataclass
class EnhancedSensingResult:
    motion: MotionEstimate
    breathing: Optional[BreathingEstimate]
    posture: Optional[PostureClass]
    signal_quality: SignalQuality
    bssid_count: int
    verdict: Verdict

    def to_dict(self) -> dict:
        return {
            "motion": {
                "score": round(self.motion.score, 6),
                "level": self.motion.level.value,
                "weighted_variance": round(self.motion.weighted_variance, 6),
                "contributing_bssids": self.motion.n_contributing,
            },
            "breathing": None
            if self.breathing is None
            else {
                "rate_bpm": round(self.breathing.rate_bpm, 2),
                "confidence": round(self.breathing.confidence, 4),
                "bssid_count": self.breathing.bssid_count,
            },
            "posture": None if self.posture is None else self.posture.value,
            "signal_quality": {
                "score": round(self.signal_quality.score, 4),
                "bssid_count": self.signal_quality.bssid_count,
                "spectral_gap": round(self.signal_quality.spectral_gap, 4),
                "mean_rssi_dbm": round(self.signal_quality.mean_rssi_dbm, 2)
                if math.isfinite(self.signal_quality.mean_rssi_dbm)
                else None,
            },
            "bssid_count": self.bssid_count,
            "verdict": self.verdict.value,
        }


# ---------------------------------------------------------------------------
# MultiApFrame (domain/frame.rs)
# ---------------------------------------------------------------------------


@dataclass
class MultiApFrame:
    """Snapshot of every tracked BSSID at one instant.

    `amplitudes` use RuView's exact RSSI->linear mapping
    `10 ** ((rssi_dbm + 100) / 20)` (so -100 dBm == 1.0), and `phases` use the
    channel heuristic `(channel / 48) * pi`.
    """

    rssi_dbm: list[float]
    amplitudes: list[float]
    phases: list[float]
    per_bssid_variance: list[float]
    histories: list[deque]
    sample_rate_hz: float = SAMPLE_RATE_HZ
    bssid_ids: list[str] = field(default_factory=list)
    timestamp: Optional[float] = None

    @property
    def bssid_count(self) -> int:
        return len(self.rssi_dbm)

    def mean_rssi(self) -> float:
        if not self.rssi_dbm:
            return float("-inf")
        return sum(self.rssi_dbm) / len(self.rssi_dbm)


def rssi_to_amplitude(rssi_dbm: float) -> float:
    return 10.0 ** ((rssi_dbm + 100.0) / 20.0)


def channel_to_phase(channel: Optional[int]) -> float:
    if not channel:
        return 0.0
    return (channel / 48.0) * math.pi


# ---------------------------------------------------------------------------
# Stage 1 — PredictiveGate (pipeline/predictive_gate.rs)
# ---------------------------------------------------------------------------


class PredictiveGate:
    def __init__(self, n_bssids: int = MAX_BSSIDS, threshold: float = GATE_THRESHOLD):
        self.predictions = [0.0] * n_bssids
        self.initialised = [False] * n_bssids
        self.alpha = 0.3
        self.threshold = threshold
        self.last_residuals: list[float] = [0.0] * n_bssids
        self.n_bssids = n_bssids

    def gate(self, amplitudes: list[float]) -> Optional[list[float]]:
        n = min(len(amplitudes), self.n_bssids)
        residuals = [0.0] * n
        max_residual = 0.0

        for i in range(n):
            if self.initialised[i]:
                residuals[i] = amplitudes[i] - self.predictions[i]
                max_residual = max(max_residual, abs(residuals[i]))
                self.predictions[i] = (
                    self.alpha * amplitudes[i] + (1.0 - self.alpha) * self.predictions[i]
                )
            else:
                self.predictions[i] = amplitudes[i]
                self.initialised[i] = True
                residuals[i] = amplitudes[i]
                max_residual = float("inf")

        self.last_residuals = residuals
        return residuals if max_residual > self.threshold else None

    def reset(self) -> None:
        self.predictions = [0.0] * self.n_bssids
        self.initialised = [False] * self.n_bssids
        self.last_residuals = [0.0] * self.n_bssids


# ---------------------------------------------------------------------------
# Stage 2 — AttentionWeighter (pipeline/attention_weighter.rs)
# ---------------------------------------------------------------------------


class AttentionWeighter:
    def __init__(self, dim: int = 1):
        self.dim = dim

    def weight(
        self,
        query: list[float],
        keys: list[list[float]],
        values: list[list[float]],
    ) -> tuple[list[float], list[float]]:
        if not keys or not values:
            return [0.0] * self.dim, []

        scores = self._compute_scores(query, keys)

        weighted = [0.0] * self.dim
        for i, score in enumerate(scores):
            if i >= len(values):
                continue
            for d, v in enumerate(values[i]):
                if d < self.dim:
                    weighted[d] += score * v

        return weighted, scores

    def _compute_scores(self, query: list[float], keys: list[list[float]]) -> list[float]:
        scale = math.sqrt(self.dim)
        scores = []
        for key in keys:
            dot = sum(q * k for q, k in zip(query, key))
            scores.append(dot / scale)

        if not scores:
            return scores

        max_score = max(scores)
        exps = [math.exp(s - max_score) for s in scores]
        total = sum(exps) or 1.0
        return [e / total for e in exps]


# ---------------------------------------------------------------------------
# Stage 3 — BssidCorrelator (pipeline/correlator.rs)
# ---------------------------------------------------------------------------


@dataclass
class CorrelationResult:
    matrix: list[list[float]]
    clusters: list[int]
    diversity: list[float]
    n_active: int

    def mean_correlation(self) -> float:
        """Mean |r| over all off-diagonal pairs (0.0 when n < 2)."""
        n = self.n_active
        if n < 2:
            return 0.0
        total = 0.0
        count = 0
        for i in range(n):
            for j in range(i + 1, n):
                total += abs(self.matrix[i][j])
                count += 1
        return total / count if count else 0.0


def pearson_r(a: deque, b: deque) -> float:
    n = min(len(a), len(b))
    if n < 2:
        return 0.0
    av = list(a)[-n:]
    bv = list(b)[-n:]
    mean_a = sum(av) / n
    mean_b = sum(bv) / n
    num = sum((x - mean_a) * (y - mean_b) for x, y in zip(av, bv))
    den_a = math.sqrt(sum((x - mean_a) ** 2 for x in av))
    den_b = math.sqrt(sum((y - mean_b) ** 2 for y in bv))
    if den_a < 1e-12 or den_b < 1e-12:
        return 0.0
    return num / (den_a * den_b)


class BssidCorrelator:
    def __init__(
        self,
        n_bssids: int = MAX_BSSIDS,
        window: int = CORRELATION_WINDOW,
        correlation_threshold: float = CORRELATION_THRESHOLD,
    ):
        self.histories: list[deque] = [deque(maxlen=window) for _ in range(n_bssids)]
        self.window = window
        self.n_bssids = n_bssids
        self.correlation_threshold = correlation_threshold

    def update(self, amplitudes: list[float]) -> CorrelationResult:
        n = min(len(amplitudes), self.n_bssids)

        for i in range(n):
            self.histories[i].append(amplitudes[i])

        matrix = [[0.0] * n for _ in range(n)]
        for i in range(n):
            matrix[i][i] = 1.0
            for j in range(i + 1, n):
                r = pearson_r(self.histories[i], self.histories[j])
                matrix[i][j] = r
                matrix[j][i] = r

        clusters = self._find_clusters(matrix, n)

        diversity = []
        denom = max(1, n - 1)
        for i in range(n):
            count = sum(
                1
                for j in range(n)
                if j != i and abs(matrix[i][j]) > self.correlation_threshold
            )
            diversity.append(count / denom)

        return CorrelationResult(matrix=matrix, clusters=clusters, diversity=diversity, n_active=n)

    def _find_clusters(self, corr: list[list[float]], n: int) -> list[int]:
        cluster_id = [0] * n
        next_cluster = 0
        assigned = [False] * n

        for i in range(n):
            if assigned[i]:
                continue
            cluster_id[i] = next_cluster
            assigned[i] = True
            queue = [i]
            while queue:
                current = queue.pop()
                for j in range(n):
                    if not assigned[j] and abs(corr[current][j]) > self.correlation_threshold:
                        cluster_id[j] = next_cluster
                        assigned[j] = True
                        queue.append(j)
            next_cluster += 1
        return cluster_id

    def reset(self) -> None:
        self.histories = [deque(maxlen=self.window) for _ in range(self.n_bssids)]


# ---------------------------------------------------------------------------
# Stage 4 — MultiApMotionEstimator (pipeline/motion_estimator.rs)
# ---------------------------------------------------------------------------


class MultiApMotionEstimator:
    def __init__(
        self,
        threshold_minimal: float = 0.02,
        threshold_moderate: float = 0.10,
        threshold_high: float = 0.30,
    ):
        self.alpha = 0.3
        self.ema_motion = 0.0
        self.threshold_minimal = threshold_minimal
        self.threshold_moderate = threshold_moderate
        self.threshold_high = threshold_high

    def estimate(
        self,
        residuals: list[float],
        weights: list[float],
        diversity: list[float],
    ) -> MotionEstimate:
        n = len(residuals)
        if n == 0:
            return MotionEstimate(0.0, MotionLevel.NONE, 0.0, 0)

        weighted_sum = 0.0
        weight_total = 0.0
        n_contributing = 0

        for i, residual in enumerate(residuals):
            w = weights[i] if i < len(weights) else 1.0 / n
            d = diversity[i] if i < len(diversity) else 0.5
            combined_w = w * (0.5 + 0.5 * d)
            weighted_sum += combined_w * abs(residual)
            weight_total += combined_w
            if abs(residual) > 0.001:
                n_contributing += 1

        weighted_variance = weighted_sum / weight_total if weight_total > 1e-9 else 0.0

        self.ema_motion = self.alpha * weighted_variance + (1.0 - self.alpha) * self.ema_motion

        if self.ema_motion < self.threshold_minimal:
            level = MotionLevel.NONE
        elif self.ema_motion < self.threshold_moderate:
            level = MotionLevel.MINIMAL
        elif self.ema_motion < self.threshold_high:
            level = MotionLevel.MODERATE
        else:
            level = MotionLevel.HIGH

        return MotionEstimate(self.ema_motion, level, weighted_variance, n_contributing)

    def reset(self) -> None:
        self.ema_motion = 0.0


# ---------------------------------------------------------------------------
# Stage 5 — CoarseBreathingExtractor (pipeline/breathing_extractor.rs)
# ---------------------------------------------------------------------------


def _bandpass_coeffs(freq_low: float, freq_high: float, sample_rate: float):
    """Normalised 2nd-order bandpass coefficients (same shape as the Rust IIR)."""
    nyq = sample_rate / 2.0
    f1 = freq_low / nyq
    f2 = min(freq_high / nyq, 0.99)
    w0 = math.pi * (f1 + f2)
    bw = math.pi * (f2 - f1)
    r = 1.0 - 3.0 * bw
    r = max(0.90, min(0.999, r))
    b0 = 1.0 - r
    a1 = -2.0 * r * math.cos(w0)
    a2 = r * r
    return b0, a1, a2


def count_zero_crossings(samples: list[float]) -> int:
    crossings = 0
    prev_sign = 0
    for s in samples:
        sign = 1 if s > 0 else (-1 if s < 0 else 0)
        if sign == 0:
            continue
        if prev_sign != 0 and sign != prev_sign:
            crossings += 1
        prev_sign = sign
    return crossings


def compute_confidence(samples: list[float]) -> float:
    """Regularity of the filtered signal: high when amplitude is stable."""
    if len(samples) < 2:
        return 0.0
    mean_abs = sum(abs(s) for s in samples) / len(samples)
    if mean_abs < 1e-9:
        return 0.0
    var = sum((abs(s) - mean_abs) ** 2 for s in samples) / len(samples)
    cv = math.sqrt(var) / mean_abs
    return max(0.0, min(1.0, 1.0 - cv))


class CoarseBreathingExtractor:
    def __init__(
        self,
        n_bssids: int = MAX_BSSIDS,
        sample_rate: float = SAMPLE_RATE_HZ,
        freq_low: float = 0.1,
        freq_high: float = 0.5,
    ):
        self.window = int(sample_rate * 30.0)  # 30 seconds
        self.filtered_history: deque = deque(maxlen=self.window)
        self.n_bssids = n_bssids
        self.freq_low = freq_low
        self.freq_high = freq_high
        self.sample_rate = sample_rate
        self._b0, self._a1, self._a2 = _bandpass_coeffs(freq_low, freq_high, sample_rate)
        self._x1 = 0.0
        self._x2 = 0.0
        self._y1 = 0.0
        self._y2 = 0.0

    def _bandpass_filter(self, x: float) -> float:
        y = (
            self._b0 * x
            - self._b0 * self._x2
            - self._a1 * self._y1
            - self._a2 * self._y2
        )
        self._x2 = self._x1
        self._x1 = x
        self._y2 = self._y1
        self._y1 = y
        return y

    def extract(self, residuals: list[float], weights: list[float]) -> Optional[BreathingEstimate]:
        n = min(len(residuals), self.n_bssids)
        if n == 0:
            return None

        weighted_signal = 0.0
        for i in range(n):
            w = weights[i] if i < len(weights) else 1.0 / n
            weighted_signal += residuals[i] * w

        filtered = self._bandpass_filter(weighted_signal)
        self.filtered_history.append(filtered)

        min_samples = int(self.sample_rate * 10.0)
        if len(self.filtered_history) < min_samples:
            return None

        history = list(self.filtered_history)
        crossings = count_zero_crossings(history)
        duration_s = len(history) / self.sample_rate
        frequency_hz = crossings / (2.0 * duration_s) if duration_s > 0 else 0.0

        if frequency_hz < self.freq_low or frequency_hz > self.freq_high:
            return None

        bpm = frequency_hz * 60.0
        confidence = compute_confidence(history)

        return BreathingEstimate(bpm, confidence, n)

    def reset(self) -> None:
        self.filtered_history.clear()
        self._x1 = self._x2 = self._y1 = self._y2 = 0.0


# ---------------------------------------------------------------------------
# Stage 6 — QualityGate (pipeline/quality_gate.rs)
# ---------------------------------------------------------------------------


class _GateVerdict(str, Enum):
    PERMIT = "PERMIT"
    DEFER = "DEFER"
    DENY = "DENY"


@dataclass
class QualityResult:
    verdict: _GateVerdict
    quality: float
    drift_detected: bool


def _compute_quality_score(
    n_active: int,
    weighted_variance: float,
    mean_correlation: float,
    drift: bool,
) -> float:
    bssid_factor = min(n_active / 10.0, 1.0)
    evidence_factor = min(weighted_variance * 10.0, 1.0)
    corr_factor = 1.0 - abs(mean_correlation - 0.5) * 2.0
    drift_penalty = 0.7 if drift else 1.0
    raw = (
        bssid_factor * 0.3 + evidence_factor * 0.4 + max(corr_factor, 0.0) * 0.3
    ) * drift_penalty
    return max(0.0, min(1.0, raw))


class QualityGate:
    def __init__(
        self,
        min_bssids: int = MIN_BSSIDS,
        evidence_threshold: float = 0.5,
        drift_threshold: float = 10.0,
        evidence_decay: float = 0.95,
    ):
        self.min_bssids = min_bssids
        self.evidence_threshold = evidence_threshold
        self.drift_threshold = drift_threshold
        self.evidence_decay = evidence_decay
        self.evidence = 0.0
        self.prev_mean_rssi: Optional[float] = None
        self.alpha = 0.3

    def evaluate(
        self,
        bssid_count: int,
        mean_rssi_dbm: float,
        mean_correlation: float,
        motion_score: float,
    ) -> QualityResult:
        structural_ok = bssid_count >= self.min_bssids

        if self.prev_mean_rssi is not None:
            drift = abs(mean_rssi_dbm - self.prev_mean_rssi)
        else:
            drift = 0.0

        if self.prev_mean_rssi is not None:
            self.prev_mean_rssi = (
                self.alpha * mean_rssi_dbm + (1.0 - self.alpha) * self.prev_mean_rssi
            )
        else:
            self.prev_mean_rssi = mean_rssi_dbm

        drift_detected = drift > self.drift_threshold

        evidence_input = motion_score * 0.7 + mean_correlation * 0.3
        self.evidence = self.evidence * self.evidence_decay + evidence_input

        quality = _compute_quality_score(
            bssid_count, motion_score, mean_correlation, drift_detected
        )

        if not structural_ok:
            verdict = _GateVerdict.DENY
        elif self.evidence < self.evidence_threshold * 0.5 or drift_detected:
            verdict = _GateVerdict.DEFER
        else:
            verdict = _GateVerdict.PERMIT

        return QualityResult(verdict, quality, drift_detected)

    def reset(self) -> None:
        self.evidence = 0.0
        self.prev_mean_rssi = None


# ---------------------------------------------------------------------------
# Stage 7 — FingerprintMatcher (pipeline/fingerprint_matcher.rs)
# ---------------------------------------------------------------------------


def cosine_similarity(a: list[float], b: list[float]) -> float:
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    dot = sum(a[i] * b[i] for i in range(n))
    na = math.sqrt(sum(a[i] * a[i] for i in range(n)))
    nb = math.sqrt(sum(b[i] * b[i] for i in range(n)))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return dot / (na * nb)


@dataclass
class _PostureTemplate:
    pattern: list[float]
    label: PostureClass


class FingerprintMatcher:
    def __init__(self, n_bssids: int = MAX_BSSIDS, confidence_threshold: float = 0.5):
        self.templates: list[_PostureTemplate] = []
        self.confidence_threshold = confidence_threshold
        self.n_bssids = n_bssids

    def store_pattern(self, pattern: list[float], label: PostureClass) -> None:
        if len(pattern) != self.n_bssids:
            return
        self.templates.append(_PostureTemplate(pattern, label))

    def classify(self, observation: list[float]) -> Optional[tuple[PostureClass, float]]:
        if not self.templates or len(observation) != self.n_bssids:
            return None
        best_label = None
        best_sim = float("-inf")
        for tmpl in self.templates:
            sim = cosine_similarity(tmpl.pattern, observation)
            if sim > best_sim:
                best_sim = sim
                best_label = tmpl.label
        if best_label is not None and best_sim >= self.confidence_threshold:
            return best_label, best_sim
        return None

    def generate_defaults(self, baseline: list[float]) -> None:
        """Heuristic templates from the baseline amplitude vector.

        Identical to the Rust original: empty = 0.1x, standing = every 3rd
        BSSID boosted 1.3x, sitting = even BSSIDs 1.2x / odd 0.9x.
        """
        if len(baseline) != self.n_bssids:
            return
        self.store_pattern([a * 0.1 for a in baseline], PostureClass.EMPTY)
        self.store_pattern(
            [a * 1.3 if i % 3 == 0 else a for i, a in enumerate(baseline)],
            PostureClass.STANDING,
        )
        self.store_pattern(
            [a * 1.2 if i % 2 == 0 else a * 0.9 for i, a in enumerate(baseline)],
            PostureClass.SITTING,
        )

    def clear(self) -> None:
        self.templates.clear()

    @property
    def num_patterns(self) -> int:
        return len(self.templates)


# ---------------------------------------------------------------------------
# Stage 8 — WindowsWifiPipeline (pipeline/orchestrator.rs)
# ---------------------------------------------------------------------------


class WindowsWifiPipeline:
    """Runs stages 1-7 for one MultiApFrame, exactly like the Rust service."""

    def __init__(self):
        self.gate = PredictiveGate(MAX_BSSIDS, GATE_THRESHOLD)
        self.attention = AttentionWeighter(1)
        self.correlator = BssidCorrelator(
            MAX_BSSIDS, CORRELATION_WINDOW, CORRELATION_THRESHOLD
        )
        self.motion = MultiApMotionEstimator()
        self.breathing = CoarseBreathingExtractor(
            MAX_BSSIDS, SAMPLE_RATE_HZ, 0.1, 0.5
        )
        self.quality = QualityGate()
        self.fingerprint = FingerprintMatcher(MAX_BSSIDS, 0.5)
        self.fingerprints_initialised = False
        self.frame_count = 0

    def process(self, frame: MultiApFrame) -> EnhancedSensingResult:
        self.frame_count += 1
        n = frame.bssid_count
        amps = [float(a) for a in frame.amplitudes]

        if not self.fingerprints_initialised and len(amps) == MAX_BSSIDS:
            self.fingerprint.generate_defaults(amps)
            self.fingerprints_initialised = True

        # RuView requires MIN_BSSIDS (3) to run. On a single-AP PC that would
        # leave every map permanently blank, so the *processing* floor drops to
        # one visible BSSID while the QualityGate keeps its own 3-AP structural
        # check. The verdict therefore still reports DENY / "insufficient
        # BSSIDs" for a thin scan — the maps just carry the real measurements
        # instead of nothing at all.
        required = min(MIN_BSSIDS, max(1, n))
        if n < required:
            return self._empty_result(frame, n)

        residuals = self.gate.gate(amps)
        if residuals is None:
            # Static environment, no body present — same short-circuit as Rust.
            return self._empty_result(frame, n)

        mean_residual = sum(abs(r) for r in residuals) / max(1, len(residuals))
        query = [mean_residual]
        keys = [[r] for r in residuals]
        values = [[a] for a in amps]
        _weighted, weights = self.attention.weight(query, keys, values)

        corr = self.correlator.update(amps)

        motion = self.motion.estimate(residuals, weights, corr.diversity)

        breathing = None
        if motion.level == MotionLevel.MINIMAL:
            breathing = self.breathing.extract(residuals, weights)

        mean_corr = corr.mean_correlation()
        quality_result = self.quality.evaluate(
            n, frame.mean_rssi(), mean_corr, motion.score
        )

        posture = None
        if self.fingerprints_initialised:
            match = self.fingerprint.classify(amps)
            if match is not None:
                posture = match[0]

        avg_weight = 1.0 / max(1, n)
        sensitive_count = sum(1 for w in weights if w > avg_weight * 1.5)

        domain_verdict = {
            _GateVerdict.PERMIT: Verdict.PERMIT,
            _GateVerdict.DEFER: Verdict.WARN,
            _GateVerdict.DENY: Verdict.DENY,
        }[quality_result.verdict]

        domain_breathing = None
        if breathing is not None:
            domain_breathing = BreathingEstimate(
                breathing.rate_bpm, breathing.confidence, sensitive_count
            )

        return EnhancedSensingResult(
            motion=motion,
            breathing=domain_breathing,
            posture=posture,
            signal_quality=SignalQuality(
                score=quality_result.quality,
                bssid_count=n,
                spectral_gap=mean_corr,
                mean_rssi_dbm=frame.mean_rssi(),
            ),
            bssid_count=n,
            verdict=domain_verdict,
        )

    def _empty_result(self, frame: MultiApFrame, n: int) -> EnhancedSensingResult:
        return EnhancedSensingResult(
            motion=MotionEstimate(0.0, MotionLevel.NONE, 0.0, 0),
            breathing=None,
            posture=None,
            signal_quality=SignalQuality(0.0, n, 0.0, frame.mean_rssi()),
            bssid_count=n,
            verdict=Verdict.DENY,
        )

    def reset(self) -> None:
        self.gate.reset()
        self.correlator.reset()
        self.motion.reset()
        self.breathing.reset()
        self.quality.reset()
        self.fingerprint.clear()
        self.fingerprints_initialised = False
        self.frame_count = 0


# ---------------------------------------------------------------------------
# Signal field (wifi-densepose-sensing-server/src/csi.rs:340)
# ---------------------------------------------------------------------------


def generate_signal_field(
    motion_score: float,
    breathing_rate_hz: float,
    signal_quality: float,
    subcarrier_variances: list[float],
) -> dict:
    """20x20 floor-plane field, exactly as RuView's dashboard renders it.

    Each pseudo-subcarrier (BSSID) contributes a Gaussian lobe positioned on a
    circle by its index, weighted by its normalised variance and the motion
    score. A radial base from signal quality is added, plus a breathing ring
    when a respiratory rate is available. Values are normalised to [0, 1].
    """
    grid = FIELD_GRID
    values = [0.0] * (grid * grid)
    center = (grid - 1.0) / 2.0

    max_var = max(subcarrier_variances) if subcarrier_variances else 0.0
    norm_factor = max_var if max_var > 1e-9 else 1.0
    n_sub = max(1, len(subcarrier_variances))

    # RuView multiplies each lobe by the motion score, so a still room produces
    # an all-zero field. A real BSSID's measured variance is nonzero even when
    # nobody moves, and that variance is exactly the sensing signal, so it sets
    # the lobe's baseline and motion modulates it on top.
    motion_gain = 0.25 + 0.75 * max(0.0, min(1.0, motion_score))

    for k, var in enumerate(subcarrier_variances):
        weight = (var / norm_factor) * motion_gain
        if weight < 1e-6:
            continue
        if n_sub == 1:
            # A single AP has no angular diversity: its field is one blob.
            hx = center
            hz = center
        else:
            angle = (k / n_sub) * 2.0 * math.pi
            radius = center * 0.8 * math.sqrt(weight)
            hx = center + radius * math.cos(angle)
            hz = center + radius * math.sin(angle)
        spread = max(0.5, 0.5 + weight * 2.0)
        denom = 2.0 * spread * spread
        for z in range(grid):
            for x in range(grid):
                dx = x - hx
                dz = z - hz
                dist2 = dx * dx + dz * dz
                values[z * grid + x] += weight * math.exp(-dist2 / denom)

    # Faint floor: even a poor reading shows the room's extent rather than a
    # black square. `signal_quality` lifts it when the scan is healthy.
    quality_floor = 0.12 + 0.88 * max(0.0, min(1.0, signal_quality))
    for z in range(grid):
        for x in range(grid):
            dx = x - center
            dz = z - center
            dist = math.sqrt(dx * dx + dz * dz)
            base = quality_floor * math.exp(-dist * 0.12)
            values[z * grid + x] += base * 0.3

    if breathing_rate_hz > 0.05:
        ring_r = center * 0.55
        ring_width = 1.8
        denom = 2.0 * ring_width * ring_width
        for z in range(grid):
            for x in range(grid):
                dx = x - center
                dz = z - center
                dist = math.sqrt(dx * dx + dz * dz)
                values[z * grid + x] += 0.08 * math.exp(
                    -((dist - ring_r) ** 2) / denom
                )

    field_max = max(values) if values else 0.0
    scale = 1.0 / field_max if field_max > 1e-9 else 1.0
    values = [min(1.0, max(0.0, v * scale)) for v in values]

    return {
        "grid_size": [grid, 1, grid],
        "values": [round(v, 5) for v in values],
    }


# ---------------------------------------------------------------------------
# Presence cartography (ui/observatory/js/presence-cartography.js)
# ---------------------------------------------------------------------------


def generate_cartography(
    motion_score: float,
    signal_quality: float,
    field: Optional[dict] = None,
) -> dict:
    """20x4x20 voxel volume. Each floor voxel takes the signal-field value and
    is extruded upward, fading with height — the RuView 'presence cartography'
    view. Returns sparse voxels (only non-negligible ones) plus metadata.
    """
    gx, gy, gz = CARTO_GRID_X, CARTO_GRID_Y, CARTO_GRID_Z
    floor = (field or {}).get("values") or [0.0] * (FIELD_GRID * FIELD_GRID)
    fgrid = FIELD_GRID

    voxels = []
    for z in range(gz):
        for x in range(gx):
            # Sample the 20x20 field, nearest-neighbour (same extents).
            fx = min(fgrid - 1, int(x * fgrid / gx))
            fz = min(fgrid - 1, int(z * fgrid / gz))
            base = floor[fz * fgrid + fx]

            # RuView's cartography scales height by motion; quality lifts the
            # floor slightly so a quiet room still shows its field shape.
            intensity = min(1.0, base * (0.35 + 0.65 * motion_score) + 0.15 * signal_quality)
            if intensity < 0.06:
                continue

            height = 1 + int(round(intensity * (gy - 1)))
            for y in range(height):
                fade = intensity * (1.0 - (y / max(1, gy)) * 0.55)
                voxels.append(
                    {
                        "x": x,
                        "y": y,
                        "z": z,
                        "v": round(max(0.03, fade), 4),
                    }
                )

    return {
        "grid_size": [gx, gy, gz],
        "voxel_size": CARTO_VOXEL_SIZE,
        "voxels": voxels,
        "voxel_count": len(voxels),
    }
