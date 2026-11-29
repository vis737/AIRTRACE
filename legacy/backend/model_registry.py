"""Serving layer for the trained AirTrace AI/ML model bundle.

The artifacts live in ``AirTrace_Complete_Models_v2/models`` next to this
repository (override with ``AIRTRACE_MODELS_DIR``). Together they are ~450 MB,
so each model is loaded lazily on first use and cached for the process
lifetime.

The contracts below were verified by loading every artifact with
scikit-learn 1.6.1 (the version they were trained with). The pickles of the
two voting classifiers reference ``sklearn._loss``, which newer scikit-learn
releases removed, so requirements.txt pins ``scikit-learn==1.6.1``.

Model contracts
---------------
activity          416 CSI features -> 10 activity classes (window 30)
presence         1536 CSI features -> empty / moving / present / unlabeled (window 25)
lofi_localization  64 features     -> x, y in metres
lab3d_localization 520 WAP RSSIs   -> latitude, longitude, floor (UJIIndoorLoc)
rssi_regression     2 features     -> 3 unlabeled regression outputs
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODELS_DIR = PROJECT_ROOT.parent / "AirTrace_Complete_Models_v2" / "models"

MAX_BATCH = 1000


class ModelNotFoundError(KeyError):
    """Unknown model id."""


class ModelUnavailableError(RuntimeError):
    """Artifact missing, unreadable, or not matching its declared contract."""


class ModelInputError(ValueError):
    """Feature vector does not satisfy the model's input contract."""


@dataclass(frozen=True)
class ModelSpec:
    id: str
    name: str
    task: str  # "classification" | "regression"
    relative_path: str
    input_dim: int
    input_kind: str
    outputs: tuple[str, ...]
    classes: tuple[str, ...] = ()
    metrics: tuple[tuple[str, str], ...] = ()
    window_size: Optional[int] = None
    sample_strategy: str = "threshold"
    missing_value: Optional[float] = None
    notes: str = ""
    report: Optional[str] = None


MODEL_SPECS: dict[str, ModelSpec] = {
    "activity": ModelSpec(
        id="activity",
        name="AirTrace Activity Ensemble v2",
        task="classification",
        relative_path="rf_activity/airtrace_activity_model.joblib",
        input_dim=416,
        input_kind="CSI feature window (30 samples, flattened)",
        outputs=("activity",),
        classes=(
            "bouncing ball",
            "forward bend",
            "hand swing",
            "jogging in place",
            "jumping jack",
            "sitting down",
            "squatting",
            "standing",
            "walk from center to rx",
            "walk from center to tx",
        ),
        metrics=(("Accuracy", "0.9558"), ("Weighted F1", "0.9557"), ("Classes", "10")),
        window_size=30,
        sample_strategy="window",
        notes=(
            "Voting ensemble (ExtraTrees + HistGradientBoosting) over a RobustScaler "
            "pipeline. Recognises 10 scripted activities from a 30-sample CSI feature "
            "window. Feed it CSI-derived features, not raw RSSI."
        ),
        report="reports/activity_model_comparison.csv",
    ),
    "presence": ModelSpec(
        id="presence",
        name="AirTrace Presence Classifier",
        task="classification",
        relative_path="person_presence/airtrace_presence_model.joblib",
        input_dim=1536,
        input_kind="CSI feature window (25 samples, flattened)",
        outputs=("presence",),
        classes=("empty", "moving", "present", "unlabeled"),
        metrics=(("Classes", "4"), ("Window", "25 samples")),
        window_size=25,
        sample_strategy="window",
        notes=(
            "Voting ensemble (ExtraTrees + HistGradientBoosting) over a RobustScaler "
            "pipeline. Distinguishes empty / moving / present from a 25-sample CSI "
            "feature window. The training set also contains an 'unlabeled' bucket."
        ),
    ),
    "lofi_localization": ModelSpec(
        id="lofi_localization",
        name="AirTrace LoFi Localization",
        task="regression",
        relative_path="lofi_localization/airtrace_lofi_localization.joblib",
        input_dim=64,
        input_kind="64-value fingerprint vector",
        outputs=("x_m", "y_m"),
        metrics=(("Mean error", "0.0126 m"), ("R²", "0.997")),
        sample_strategy="threshold",
        notes=(
            "ExtraTrees regressor mapping a 64-value fingerprint to a 2-D position in "
            "metres. Trained on a small, dense survey region: outputs stay near "
            "x ≈ 3–5 m, y ≈ 10–11 m, so it is a local refinement model, not a "
            "room-wide locator."
        ),
        report="reports/lofi_evaluation.csv",
    ),
    "lab3d_localization": ModelSpec(
        id="lab3d_localization",
        name="Lab3D Localization (UJIIndoorLoc)",
        task="regression",
        relative_path="lab3d/airtrace_localization_models.joblib",
        input_dim=520,
        input_kind="520 WAP RSSI values (dBm; +100 = not detected)",
        outputs=("latitude", "longitude", "floor"),
        metrics=(("Mean error", "12.1487 m"), ("Floor accuracy", "0.7803")),
        sample_strategy="fingerprint",
        missing_value=100.0,
        notes=(
            "ExtraTrees regressor trained on UJIIndoorLoc fingerprints: 520 WAP "
            "columns, missing readings encoded as +100, outputs latitude, longitude "
            "and floor. Coordinates are the UJI campus, not this room."
        ),
        report="reports/lab3d_localization_results.csv",
    ),
    "rssi_regression": ModelSpec(
        id="rssi_regression",
        name="Lab3D RSSI Regressor",
        task="regression",
        relative_path="lab3d/airtrace_rssi_model.joblib",
        input_dim=2,
        input_kind="2 features (training thresholds span x ≈ 10–20, y ≈ -21 to -10)",
        outputs=("output_1", "output_2", "output_3"),
        metrics=(("Outputs", "3"), ("BSSIDs", "2")),
        sample_strategy="threshold",
        notes=(
            "ExtraTrees regressor stored together with two synthetic BSSIDs "
            "(AA:BB:CC:DD:EE:01/02). The artifact does not name its outputs, and in "
            "testing output_2 and output_3 are always 0 while output_1 stays between "
            "0 and ~1.9, so treat it as an inspection artifact rather than a usable "
            "coverage predictor."
        ),
    ),
}


def models_dir() -> Path:
    """Directory that holds the model bundle (env override supported)."""
    override = os.environ.get("AIRTRACE_MODELS_DIR")
    if override:
        return Path(override).expanduser()
    return DEFAULT_MODELS_DIR


def get_spec(model_id: str) -> ModelSpec:
    try:
        return MODEL_SPECS[model_id]
    except KeyError as exc:
        known = ", ".join(MODEL_SPECS)
        raise ModelNotFoundError(f"Unknown model '{model_id}'. Known models: {known}") from exc


def model_path(spec: ModelSpec) -> Path:
    return models_dir() / spec.relative_path


_lock = threading.RLock()
_cache: dict[str, dict[str, Any]] = {}


def _threshold_ranges(model: Any, dim: int) -> tuple[np.ndarray, np.ndarray]:
    """Per-feature min/max split thresholds of an ensemble (input domain)."""
    lo = np.full(dim, np.inf, dtype=float)
    hi = np.full(dim, -np.inf, dtype=float)
    for estimator in getattr(model, "estimators_", []):
        tree = getattr(estimator, "tree_", None)
        if tree is None:
            continue
        feature = np.asarray(tree.feature)
        threshold = np.asarray(tree.threshold, dtype=float)
        mask = feature >= 0
        if not np.any(mask):
            continue
        np.minimum.at(lo, feature[mask], threshold[mask])
        np.maximum.at(hi, feature[mask], threshold[mask])
    return lo, hi


def _load(model_id: str) -> dict[str, Any]:
    spec = get_spec(model_id)
    with _lock:
        cached = _cache.get(model_id)
        if cached is not None:
            return cached

        path = model_path(spec)
        if not path.is_file():
            raise ModelUnavailableError(
                f"Model file not found: {path}. Set AIRTRACE_MODELS_DIR to the folder "
                "that contains the model bundle."
            )

        try:
            import joblib
        except ImportError as exc:  # pragma: no cover - dependency error path
            raise ModelUnavailableError(
                "joblib is not installed; run pip install -r requirements.txt"
            ) from exc

        try:
            payload = joblib.load(path)
        except Exception as exc:  # noqa: BLE001 - surface the real load error
            raise ModelUnavailableError(f"Could not load {path.name}: {exc}") from exc

        labels: list[str] = []
        if isinstance(payload, dict):
            model = payload.get("model")
            encoder = payload.get("label_encoder")
            if encoder is not None and hasattr(encoder, "classes_"):
                labels = [str(c) for c in encoder.classes_]
        else:
            model = payload

        if model is None or not hasattr(model, "predict"):
            raise ModelUnavailableError(f"{path.name} does not contain a scikit-learn estimator")

        n_features = int(getattr(model, "n_features_in_", 0) or 0)
        if n_features != spec.input_dim:
            raise ModelUnavailableError(
                f"{spec.id} declares {spec.input_dim} input features but the artifact "
                f"expects {n_features}"
            )

        if spec.task == "classification" and not labels:
            labels = [str(c) for c in getattr(model, "classes_", [])]

        entry = {
            "spec": spec,
            "model": model,
            "labels": labels,
            "thresholds": None,
        }
        _cache[model_id] = entry
        return entry


def _validate(instances: Any, dim: int) -> np.ndarray:
    try:
        matrix = np.asarray(instances, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ModelInputError("Feature values must be numbers") from exc

    if matrix.ndim == 1:
        matrix = matrix.reshape(1, -1)
    if matrix.ndim != 2:
        raise ModelInputError("Provide one feature vector or a list of feature vectors")
    if matrix.shape[0] == 0:
        raise ModelInputError("No feature vectors supplied")
    if matrix.shape[0] > MAX_BATCH:
        raise ModelInputError(f"At most {MAX_BATCH} vectors per request")
    if matrix.shape[1] != dim:
        raise ModelInputError(
            f"Expected {dim} features per vector, received {matrix.shape[1]}"
        )
    if not np.all(np.isfinite(matrix)):
        raise ModelInputError("Feature values must be finite (no NaN or infinity)")
    return matrix


def predict(model_id: str, instances: Any) -> dict[str, Any]:
    """Run one or more feature vectors through a model."""
    spec = get_spec(model_id)
    entry = _load(model_id)
    matrix = _validate(instances, spec.input_dim)
    model = entry["model"]
    labels: list[str] = entry["labels"]

    started = time.perf_counter()
    try:
        raw = np.asarray(model.predict(matrix))
    except Exception as exc:  # noqa: BLE001
        raise ModelInputError(f"Model prediction failed: {exc}") from exc

    probabilities = None
    if spec.task == "classification" and hasattr(model, "predict_proba"):
        try:
            probabilities = np.asarray(model.predict_proba(matrix))
        except Exception:  # noqa: BLE001 - some estimators lack predict_proba
            probabilities = None

    predictions: list[dict[str, Any]] = []
    for row_index in range(matrix.shape[0]):
        if spec.task == "classification":
            if probabilities is not None:
                prob_row = probabilities[row_index]
                best = int(np.argmax(prob_row))
                prob_map = {
                    (labels[j] if j < len(labels) else str(j)): round(float(p), 4)
                    for j, p in enumerate(prob_row)
                }
                label = labels[best] if best < len(labels) else str(raw[row_index])
                confidence = round(float(prob_row[best]), 4)
            else:
                label = str(raw[row_index])
                prob_map = {}
                confidence = None
            predictions.append(
                {
                    "label": label,
                    "confidence": confidence,
                    "probabilities": dict(
                        sorted(prob_map.items(), key=lambda item: item[1], reverse=True)
                    ),
                }
            )
        else:
            values = np.atleast_1d(raw[row_index])
            values = [round(float(v), 4) for v in values]
            predictions.append(
                {
                    "values": values,
                    "outputs": {
                        name: value for name, value in zip(spec.outputs, values)
                    },
                }
            )

    return {
        "model": spec.id,
        "task": spec.task,
        "count": len(predictions),
        "predictions": predictions,
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }


def sample_features(model_id: str, seed: Optional[int] = None) -> dict[str, Any]:
    """Generate an in-distribution example vector for the model tester.

    - ``window``: median-centred sample from the pipeline's scaler statistics.
    - ``fingerprint``: UJIIndoorLoc-style fingerprint (mostly "not detected").
    - ``threshold``: uniform sample inside the ensemble's split thresholds.
    """
    spec = get_spec(model_id)
    entry = _load(model_id)
    model = entry["model"]
    rng = np.random.default_rng(seed)

    if spec.sample_strategy == "window":
        steps = getattr(model, "named_steps", {})
        imputer = steps.get("imp")
        scaler = steps.get("sc")
        if imputer is None or scaler is None or not hasattr(imputer, "statistics_"):
            raise ModelUnavailableError(f"{spec.id} has no scaler statistics to sample from")
        statistics = np.asarray(imputer.statistics_, dtype=float)
        center = np.asarray(scaler.center_, dtype=float)
        scale = np.asarray(scaler.scale_, dtype=float)
        values = center + rng.normal(0.0, 0.5, size=spec.input_dim) * scale
        values = np.clip(values, np.nanmin(statistics), np.nanmax(statistics))
        basis = "from the training-set median/IQR statistics (pipeline scaler)"
    elif spec.sample_strategy == "fingerprint":
        missing = spec.missing_value if spec.missing_value is not None else 100.0
        values = np.full(spec.input_dim, missing, dtype=float)
        seen = max(1, spec.input_dim // 8)
        indices = rng.choice(spec.input_dim, size=seen, replace=False)
        values[indices] = rng.uniform(-90.0, -40.0, size=seen)
        basis = "as a UJIIndoorLoc-style fingerprint (most WAPs set to +100 = not detected)"
    else:
        if entry["thresholds"] is None:
            entry["thresholds"] = _threshold_ranges(model, spec.input_dim)
        lo, hi = entry["thresholds"]
        lo = np.where(np.isfinite(lo), lo, 0.0)
        hi = np.where(np.isfinite(hi), hi, 1.0)
        values = rng.uniform(lo, hi)
        basis = "uniformly inside the model's learned split thresholds"

    return {
        "model": spec.id,
        "features": [round(float(v), 4) for v in values],
        "basis": basis,
    }


def feature_baseline(model_id: str) -> dict[str, Any]:
    """Training-domain statistics used to project live signals into the input space.

    ``window`` models expose their pipeline imputer/scaler statistics (median and
    IQR), ``fingerprint`` models the missing-value code, and ``threshold`` models
    the per-feature split range the ensemble learned.
    """
    spec = get_spec(model_id)
    entry = _load(model_id)
    model = entry["model"]

    if spec.sample_strategy == "window":
        steps = getattr(model, "named_steps", {})
        imputer = steps.get("imp")
        scaler = steps.get("sc")
        if imputer is None or scaler is None or not hasattr(imputer, "statistics_"):
            raise ModelUnavailableError(f"{spec.id} has no scaler statistics to project from")
        statistics = np.asarray(imputer.statistics_, dtype=float)
        return {
            "kind": "window",
            "dim": spec.input_dim,
            "center": np.asarray(scaler.center_, dtype=float).tolist(),
            "scale": np.asarray(scaler.scale_, dtype=float).tolist(),
            "min": float(np.nanmin(statistics)),
            "max": float(np.nanmax(statistics)),
        }

    if spec.sample_strategy == "fingerprint":
        missing = spec.missing_value if spec.missing_value is not None else 100.0
        return {"kind": "fingerprint", "dim": spec.input_dim, "missing": float(missing)}

    if entry["thresholds"] is None:
        entry["thresholds"] = _threshold_ranges(model, spec.input_dim)
    lo, hi = entry["thresholds"]
    lo = np.where(np.isfinite(lo), lo, 0.0)
    hi = np.where(np.isfinite(hi), hi, 1.0)
    return {
        "kind": "threshold",
        "dim": spec.input_dim,
        "lo": lo.tolist(),
        "hi": hi.tolist(),
    }


def describe_model(model_id: str) -> dict[str, Any]:
    spec = get_spec(model_id)
    path = model_path(spec)
    return {
        "id": spec.id,
        "name": spec.name,
        "task": spec.task,
        "input_dim": spec.input_dim,
        "input_kind": spec.input_kind,
        "outputs": list(spec.outputs),
        "classes": list(spec.classes),
        "window_size": spec.window_size,
        "metrics": [{"label": label, "value": value} for label, value in spec.metrics],
        "notes": spec.notes,
        "report": spec.report,
        "available": path.is_file(),
        "loaded": model_id in _cache,
        "path": str(path),
    }


def list_models() -> list[dict[str, Any]]:
    return [describe_model(model_id) for model_id in MODEL_SPECS]
