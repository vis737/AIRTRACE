"""Evaluation that reports baselines, not just the model.

Three questions, three honest answer formats:

* **Mode A** — how well is RSSI predicted at a place the model never saw? Reported
  against two baselines (training mean and inverse-distance weighting) with
  leave-one-cell-out and a spatial block hold-out.
* **Mode C** — how often is the zone right, against predicting the most common zone?
  With a bootstrap interval that resamples *sessions*: two windows from one session
  are not independent evidence.
* **Presence** — what does a threshold chosen on one session do on another? Precision,
  recall, false positives per hour of empty room, and detection latency.

Every composite result carries the baseline it must be compared with. A metric
without its baseline is not reported.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from sklearn.ensemble import ExtraTreesRegressor, HistGradientBoostingClassifier
from sklearn.metrics import confusion_matrix, f1_score
from sklearn.model_selection import GroupKFold

from backend.config import AppConfig
from backend.dataset import (
    CellSample,
    DatasetError,
    WindowSample,
    leave_one_cell_out,
    spatial_block_holdout,
)
from backend.features import temporal_variability
from backend.sessions import Session

BOOTSTRAP_ITERATIONS = 2000

#: Fallback leaf size when cross-validation cannot run, and the value the survey
#: started with. sklearn's default of 20 silently flattens a 12-cell survey into
#: "always predict the majority zone", which looks like a baseline result rather
#: than a bug.
CLASSIFIER_MIN_LEAF = 2

#: Boosting rounds for cross-validation and for the final fit. Kept equal so the
#: leaf size is chosen for the model that is actually shipped.
CLASSIFIER_MAX_ITER = 200

#: Leaf sizes tried by session-grouped cross-validation. Ties prefer the larger
#: leaf: with equal accuracy, the more regularised model is the safer choice.
MIN_LEAF_CANDIDATES: tuple[int, ...] = (2, 5, 10, 20, 40)
CV_FOLDS = 5


# --------------------------------------------------------------------------- #
# Regression (Mode A)
# --------------------------------------------------------------------------- #


def regression_scores(predicted: np.ndarray, actual: np.ndarray) -> dict[str, float]:
    """MAE, RMSE and bias in dB; the units are dB because RSSI is."""
    if predicted.shape != actual.shape:
        raise ValueError("predicted and actual must have the same shape")
    if predicted.size == 0:
        raise ValueError("nothing to score")
    error = predicted - actual
    return {
        "mae_db": round(float(np.mean(np.abs(error))), 3),
        "rmse_db": round(float(np.sqrt(np.mean(error**2))), 3),
        "bias_db": round(float(np.mean(error)), 3),
        "n": int(predicted.size),
    }


def _xy(samples: list[CellSample]) -> np.ndarray:
    return np.asarray([[sample.x, sample.y] for sample in samples], dtype=float)


def _rssi(samples: list[CellSample]) -> np.ndarray:
    return np.asarray([sample.rssi for sample in samples], dtype=float)


def _fit_regressor(train: list[CellSample], config: AppConfig) -> ExtraTreesRegressor:
    model = ExtraTreesRegressor(
        n_estimators=config.spatial.n_estimators,
        random_state=config.spatial.random_state,
        min_samples_leaf=1,
        n_jobs=1,
    )
    return model.fit(_xy(train), _rssi(train))


def idw_predict(train: list[CellSample], targets: np.ndarray, power: float = 2.0) -> np.ndarray:
    """Inverse-distance weighted mean of the training cells at each target point."""
    train_xy = _xy(train)
    train_rssi = _rssi(train)
    out = np.empty(targets.shape[0], dtype=float)
    for index, point in enumerate(targets):
        distances = np.hypot(train_xy[:, 0] - point[0], train_xy[:, 1] - point[1])
        nearest = float(distances.min())
        if nearest < 1e-9:
            out[index] = float(train_rssi[int(np.argmin(distances))])
            continue
        weights = 1.0 / distances**power
        out[index] = float(np.sum(weights * train_rssi) / np.sum(weights))
    return out


def _fold_scores(
    train: list[CellSample], test: list[CellSample], config: AppConfig
) -> dict[str, Any]:
    actual = _rssi(test)
    targets = _xy(test)
    model = _fit_regressor(train, config)
    predicted = model.predict(targets)
    mean_baseline = np.full_like(actual, float(np.mean(_rssi(train))))
    idw_baseline = idw_predict(train, targets, config.spatial.idw_power)
    return {
        "model": regression_scores(predicted, actual),
        "mean_baseline": regression_scores(mean_baseline, actual),
        "idw_baseline": regression_scores(idw_baseline, actual),
    }


def _aggregate(folds: list[dict[str, Any]]) -> dict[str, Any]:
    def pooled(key: str, field: str) -> float:
        values = [fold[key][field] for fold in folds]
        return round(float(np.mean(values)), 3)

    return {
        "folds": len(folds),
        "model": {
            "mae_db": pooled("model", "mae_db"),
            "rmse_db": pooled("model", "rmse_db"),
        },
        "mean_baseline": {"mae_db": pooled("mean_baseline", "mae_db")},
        "idw_baseline": {"mae_db": pooled("idw_baseline", "mae_db")},
        "best_baseline_mae_db": round(
            min(pooled("mean_baseline", "mae_db"), pooled("idw_baseline", "mae_db")), 3
        ),
    }


def evaluate_mode_a(
    samples: list[CellSample],
    config: AppConfig,
    *,
    cells_per_side: int = 2,
    max_folds: int | None = None,
) -> dict[str, Any]:
    """Leave-one-cell-out and corner-block hold-out, each against both baselines."""
    for sample in samples:
        if sample.session_id == "":
            raise DatasetError("cell sample without a session id")
    folds = []
    for cell, train, test in leave_one_cell_out(samples)[: max_folds or None]:
        scored = _fold_scores(train, test, config)
        scored["cell"] = cell
        scored["beats_baseline"] = scored["model"]["mae_db"] < min(
            scored["mean_baseline"]["mae_db"], scored["idw_baseline"]["mae_db"]
        )
        folds.append(scored)

    train, held = spatial_block_holdout(samples, config, cells_per_side)
    block = _fold_scores(train, held, config)
    return {
        "loco": {
            **_aggregate(folds),
            "cells": [
                {
                    "cell": fold["cell"],
                    "model_mae_db": fold["model"]["mae_db"],
                    "mean_baseline_mae_db": fold["mean_baseline"]["mae_db"],
                    "idw_baseline_mae_db": fold["idw_baseline"]["mae_db"],
                    "beats_baseline": fold["beats_baseline"],
                }
                for fold in folds
            ],
            "cells_beaten_by_baseline": [
                fold["cell"] for fold in folds if not fold["beats_baseline"]
            ],
        },
        "block": {
            **_aggregate([block]),
            "held_out_cells": sorted({sample.cell for sample in held}),
        },
    }


# --------------------------------------------------------------------------- #
# Classification (Mode C zones)
# --------------------------------------------------------------------------- #


def _features(samples: list[WindowSample]) -> np.ndarray:
    return np.vstack([sample.features for sample in samples])


def _zones(samples: list[WindowSample]) -> list[str]:
    return [sample.zone or "unknown" for sample in samples]


def select_min_samples_leaf(
    train: list[WindowSample],
    config: AppConfig,
    *,
    candidates: tuple[int, ...] = MIN_LEAF_CANDIDATES,
    folds: int = CV_FOLDS,
) -> dict[str, Any]:
    """Choose the zone classifier's leaf size without ever seeing the sealed data.

    Folds are whole sessions, not random windows: windows from one session share a
    place, a time and a person, so a shuffled split would choose the leaf size that
    memorises fastest. The sealed sessions are not an argument to this function,
    which is what stops the choice from quietly becoming a tuning step on the test
    set; callers pass the training sessions only.
    """
    sessions = sorted({sample.session_id for sample in train})
    labels = {sample.zone or "unknown" for sample in train}
    reason: str | None = None
    if len(sessions) < 2 or len(labels) < 2:
        reason = "needs at least two training sessions and two zones"
    else:
        features = _features(train)
        y = np.asarray(_zones(train))
        groups = np.asarray([sessions.index(sample.session_id) for sample in train])
        splitter = GroupKFold(n_splits=min(folds, len(sessions)))
        scores: dict[str, float] = {}
        scored_windows = 0
        for leaf in candidates:
            correct = total = 0
            for train_index, test_index in splitter.split(features, y, groups):
                if len(set(y[train_index])) < 2:
                    continue
                model = HistGradientBoostingClassifier(
                    max_iter=CLASSIFIER_MAX_ITER,
                    min_samples_leaf=leaf,
                    random_state=config.spatial.random_state,
                )
                model.fit(features[train_index], y[train_index])
                correct += int(np.sum(model.predict(features[test_index]) == y[test_index]))
                total += int(test_index.size)
            scores[str(leaf)] = round(correct / total, 4) if total else 0.0
            scored_windows = max(scored_windows, total)
        if scored_windows == 0:
            reason = "no cross-validation fold had two zones to train on"
        else:
            chosen = max(candidates, key=lambda leaf: (scores[str(leaf)], leaf))
            return {
                "chosen": chosen,
                "candidates": list(candidates),
                "scores": scores,
                "folds": int(splitter.get_n_splits()),
                "sessions": len(sessions),
                "training_sessions": sessions,
                "windows": scored_windows,
                "method": (
                    f"{min(folds, len(sessions))}-fold cross-validation grouped by "
                    "training session only"
                ),
                "reason": None,
            }

    return {
        "chosen": CLASSIFIER_MIN_LEAF,
        "candidates": list(candidates),
        "scores": {},
        "folds": 0,
        "sessions": len(sessions),
        "training_sessions": sessions,
        "windows": len(train),
        "method": "not run",
        "reason": reason,
    }


def evaluate_mode_c(
    train: list[WindowSample],
    test: list[WindowSample],
    config: AppConfig,
    *,
    sealed_id: str | None = None,
    bootstrap_iterations: int = BOOTSTRAP_ITERATIONS,
    min_leaf: int | None = None,
    min_leaf_selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Zone accuracy on held-out sessions against the majority-class baseline.

    The leaf size is chosen by ``select_min_samples_leaf`` on ``train`` when the
    caller does not pass one, so no code path can tune it on the sealed data.
    """
    if not train or not test:
        raise DatasetError("zone evaluation needs both training and held-out windows")
    labels = sorted({label for label in _zones(test) if label != "unknown"})
    if len(labels) < 2:
        raise DatasetError(
            "the held-out sessions cover fewer than two zones; zone accuracy is undefined"
        )

    if min_leaf_selection is None:
        min_leaf_selection = select_min_samples_leaf(train, config)
    chosen_leaf = int(min_leaf_selection["chosen"]) if min_leaf is None else int(min_leaf)

    classifier = HistGradientBoostingClassifier(
        max_iter=CLASSIFIER_MAX_ITER,
        min_samples_leaf=chosen_leaf,
        random_state=config.spatial.random_state,
    )
    y_train = _zones(train)
    if len(set(y_train)) < 2:
        raise DatasetError("training windows cover fewer than two zones; nothing to learn")
    classifier.fit(_features(train), y_train)

    y_true = _zones(test)
    y_pred = [str(value) for value in classifier.predict(_features(test))]
    matrix = confusion_matrix(y_true, y_pred, labels=labels)

    counts = {label: y_true.count(label) for label in labels}
    majority_label = max(counts, key=lambda label: counts[label])
    accuracy = float(np.mean([pred == true for pred, true in zip(y_pred, y_true, strict=True)]))

    per_session: list[dict[str, Any]] = []
    for session_id in sorted({sample.session_id for sample in test}):
        indices = [index for index, sample in enumerate(test) if sample.session_id == session_id]
        correct = sum(1 for index in indices if y_pred[index] == y_true[index])
        per_session.append({"session_id": session_id, "correct": correct, "total": len(indices)})

    return {
        "accuracy": round(accuracy, 4),
        "majority_label": majority_label,
        "majority_baseline": round(counts[majority_label] / len(y_true), 4),
        "macro_f1": round(
            float(f1_score(y_true, y_pred, labels=labels, average="macro", zero_division=0)), 4
        ),
        "confusion": {"labels": labels, "matrix": matrix.tolist()},
        "zones": counts,
        "windows": len(y_true),
        "sessions": len(per_session),
        "per_session": per_session,
        "bootstrap_ci": bootstrap_accuracy_ci(
            per_session, iterations=bootstrap_iterations, seed=config.spatial.random_state
        ),
        "sealed_session": sealed_id,
        "min_leaf": chosen_leaf,
        "min_leaf_selection": min_leaf_selection,
    }


def bootstrap_accuracy_ci(
    per_session: list[dict[str, Any]],
    *,
    iterations: int = BOOTSTRAP_ITERATIONS,
    seed: int = 42,
    level: float = 0.95,
) -> dict[str, Any]:
    """Percentile interval from resampling sessions with replacement.

    With a single held-out session the interval is not reported: resampling one
    session measures nothing, and saying so is more useful than a narrow fake.
    """
    if len(per_session) < 2:
        return {
            "reported": False,
            "reason": (
                "needs at least two held-out sessions; resampling one session is not evidence"
            ),
        }
    totals = np.asarray([row["total"] for row in per_session], dtype=float)
    correct = np.asarray([row["correct"] for row in per_session], dtype=float)
    rng = np.random.default_rng(seed)
    draws = np.empty(iterations, dtype=float)
    for index in range(iterations):
        sample = rng.integers(0, len(per_session), size=len(per_session))
        draws[index] = correct[sample].sum() / totals[sample].sum()
    low, high = np.percentile(draws, [(1 - level) / 2 * 100, (1 + level) / 2 * 100])
    return {
        "reported": True,
        "low": round(float(low), 4),
        "high": round(float(high), 4),
        "level": level,
        "iterations": iterations,
        "sessions": len(per_session),
    }


# --------------------------------------------------------------------------- #
# Presence
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PresenceTrace:
    """Per-window variability scores for one labelled session."""

    session_id: str
    condition: str
    scores: np.ndarray
    hop_seconds: float

    @property
    def duration_seconds(self) -> float:
        return float(len(self.scores) * self.hop_seconds)


def presence_trace(session: Session, config: AppConfig) -> PresenceTrace:
    """Sliding-window variability over one session, plus the hop it represents."""
    if session.label is None:
        raise DatasetError(f"session {session.id} has no label")
    frames = list(session.frames)
    window = config.features.window_packets
    hop = config.features.hop_packets
    duration = session.duration_s
    frames_per_second = len(frames) / duration if duration > 0 else 0.0
    hop_seconds = hop / frames_per_second if frames_per_second > 0 else 0.0
    scores = [
        temporal_variability(frames[start : start + window])
        for start in range(0, max(0, len(frames) - window + 1), hop)
    ]
    condition = (
        session.label.condition if session.label.condition != "unknown" else session.label.kind
    )
    return PresenceTrace(
        session_id=session.id,
        condition=condition,
        scores=np.asarray(scores, dtype=float),
        hop_seconds=float(hop_seconds),
    )


def choose_presence_threshold(empty_scores: np.ndarray, sigma: float = 3.0) -> dict[str, float]:
    """Choose a threshold from *one* empty session, exactly as the live detector does."""
    if empty_scores.size == 0:
        raise ValueError("cannot choose a threshold from no empty windows")
    baseline = float(np.median(empty_scores))
    mad = float(np.median(np.abs(empty_scores - baseline)))
    spread = max(mad * 1.4826, baseline * 0.15, 1e-6)
    return {"baseline": baseline, "spread": spread, "threshold": baseline + sigma * spread}


def _presence_counts(scores: np.ndarray, threshold: float) -> tuple[int, int]:
    detected = int(np.sum(scores > threshold))
    return detected, int(scores.size - detected)


def evaluate_presence(
    calibration: PresenceTrace,
    empty: list[PresenceTrace],
    occupied: list[PresenceTrace],
    *,
    sigma: float = 3.0,
) -> dict[str, Any]:
    """Threshold chosen on ``calibration``, scored on different sessions."""
    if calibration.condition != "empty":
        raise DatasetError("the threshold must be chosen on an empty-room session")
    if any(trace.session_id == calibration.session_id for trace in empty + occupied):
        raise DatasetError("the calibration session is also in the test set; tune and test apart")
    if not empty or not occupied:
        raise DatasetError("presence evaluation needs both empty and occupied test sessions")

    tuned = choose_presence_threshold(calibration.scores, sigma)
    threshold = tuned["threshold"]

    true_positive = false_positive = false_negative = true_negative = 0
    empty_hours = 0.0
    empty_detected = 0
    latencies: list[float] = []
    for trace in occupied:
        detected, missed = _presence_counts(trace.scores, threshold)
        true_positive += detected
        false_negative += missed
        hits = np.flatnonzero(trace.scores > threshold)
        if hits.size:
            latencies.append(float(hits[0] * trace.hop_seconds))
    for trace in empty:
        detected, missed = _presence_counts(trace.scores, threshold)
        false_positive += detected
        true_negative += missed
        empty_hours += trace.duration_seconds / 3600.0
        empty_detected += detected

    precision = (
        true_positive / (true_positive + false_positive) if true_positive + false_positive else 0.0
    )
    recall = (
        true_positive / (true_positive + false_negative) if true_positive + false_negative else 0.0
    )
    return {
        "threshold": tuned,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "false_positives": false_positive,
        "false_negatives": false_negative,
        "false_positive_rate_per_hour": round(false_positive / empty_hours, 2)
        if empty_hours > 0
        else None,
        "empty_hours": round(empty_hours, 4),
        "detection_latency_s": round(float(np.mean(latencies)), 2) if latencies else None,
        "calibration_session": calibration.session_id,
        "test_sessions": sorted(trace.session_id for trace in empty + occupied),
    }
