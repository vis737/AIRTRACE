"""Routes that serve the trained AirTrace AI/ML models."""

from __future__ import annotations

import csv
import io
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, UploadFile
from pydantic import BaseModel

from model_registry import (
    MAX_BATCH,
    ModelInputError,
    ModelNotFoundError,
    ModelUnavailableError,
    describe_model,
    list_models,
    models_dir,
    predict as run_prediction,
    sample_features,
)

router = APIRouter(prefix="/models", tags=["models"])


class PredictIn(BaseModel):
    features: Optional[list[float]] = None
    instances: Optional[list[list[float]]] = None


def _instances(payload: PredictIn) -> list[list[float]]:
    if payload.instances:
        return payload.instances
    if payload.features:
        return [payload.features]
    raise HTTPException(
        status_code=400,
        detail="Provide 'features' (one vector) or 'instances' (a list of vectors)",
    )


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, ModelNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ModelUnavailableError):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, ModelInputError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


@router.get("")
def models_index() -> dict[str, Any]:
    """List every bundled model with its feature contract and reported metrics."""
    return {
        "models_dir": str(models_dir()),
        "models": list_models(),
    }


@router.get("/{model_id}")
def model_detail(model_id: str) -> dict[str, Any]:
    try:
        return describe_model(model_id)
    except ModelNotFoundError as exc:
        raise _error(exc) from exc


@router.get("/{model_id}/sample")
def model_sample(
    model_id: str,
    seed: Optional[int] = Query(None, description="Seed for reproducible samples"),
) -> dict[str, Any]:
    """Return an example feature vector in the model's training distribution."""
    try:
        return sample_features(model_id, seed=seed)
    except (ModelNotFoundError, ModelUnavailableError) as exc:
        raise _error(exc) from exc


@router.post("/{model_id}/predict")
def model_predict(model_id: str, payload: PredictIn) -> dict[str, Any]:
    """Score one feature vector (``features``) or many (``instances``)."""
    try:
        return run_prediction(model_id, _instances(payload))
    except (ModelNotFoundError, ModelUnavailableError, ModelInputError) as exc:
        raise _error(exc) from exc


def _is_number(value: str) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


@router.post("/{model_id}/predict/csv")
def model_predict_csv(model_id: str, file: UploadFile) -> dict[str, Any]:
    """Score a CSV where each row is one feature vector.

    A header row is optional. Every data row must contain exactly the model's
    declared number of numeric columns.
    """
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a .csv file")

    try:
        spec = describe_model(model_id)
    except ModelNotFoundError as exc:
        raise _error(exc) from exc

    try:
        text = file.file.read().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="CSV must be UTF-8 encoded") from exc

    rows = [row for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row)]
    if not rows:
        raise HTTPException(status_code=400, detail="CSV is empty")

    if not all(_is_number(cell) for cell in rows[0]):
        rows = rows[1:]  # header row
    if not rows:
        raise HTTPException(status_code=400, detail="CSV has a header but no data rows")

    dim = spec["input_dim"]
    instances: list[list[float]] = []
    errors: list[dict[str, Any]] = []

    for line_number, row in enumerate(rows, start=1):
        if len(row) != dim:
            errors.append(
                {"row": line_number, "error": f"expected {dim} columns, found {len(row)}"}
            )
            continue
        if not all(_is_number(cell) for cell in row):
            errors.append({"row": line_number, "error": "row contains non-numeric values"})
            continue
        if len(instances) >= MAX_BATCH:
            errors.append({"row": line_number, "error": f"batch limit is {MAX_BATCH} rows"})
            continue
        instances.append([float(cell) for cell in row])

    if not instances:
        raise HTTPException(
            status_code=400,
            detail={"message": "No valid rows in CSV", "errors": errors[:50]},
        )

    try:
        result = run_prediction(model_id, instances)
    except (ModelUnavailableError, ModelInputError) as exc:
        raise _error(exc) from exc

    result["source_rows"] = len(rows)
    result["errors"] = errors[:50]
    result["error_count"] = len(errors)
    return result
