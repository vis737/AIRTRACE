"""Coverage prediction model workbench routes."""

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query

from storage import get_db, list_measurements
from services_ml import (
    get_coverage_bounds,
    idw_interpolation,
    knn_regression,
)

router = APIRouter(prefix="/prediction", tags=["prediction"])


def _build_grid(bounds: dict[str, float], grid_size: float = 1.0):
    min_x, max_x = bounds["min_x"], bounds["max_x"]
    min_y, max_y = bounds["min_y"], bounds["max_y"]
    grid_points: list[tuple[float, float]] = []
    x = min_x
    while x <= max_x + 1e-6:
        y = min_y
        while y <= max_y + 1e-6:
            grid_points.append((round(x, 3), round(y, 3)))
            y += grid_size
        x += grid_size
    return grid_points


def _grid_for_response(grid_points: list[tuple[float, float]]) -> list[list[float]]:
    return [[p[0], p[1]] for p in grid_points]


@router.get("/results")
def get_prediction_results(
    x: float,
    y: float,
    method: str = "idw",
    room_id: Optional[str] = None,
    db=Depends(get_db),
) -> dict[str, Any]:
    measurements = list_measurements(db, room_id=room_id, limit=10000)
    flat = [m.model_dump() for m in measurements]

    if not flat:
        return {"x": x, "y": y, "predicted_rssi": None, "method": method, "error": "No measurements available"}

    if method == "idw":
        values = idw_interpolation(flat, [(x, y)], power=2)
        return {"x": x, "y": y, "predicted_rssi": values[0], "method": "IDW"}
    if method == "knn":
        values = knn_regression(flat, [(x, y)], k=3)
        return {"x": x, "y": y, "predicted_rssi": values[0], "method": "KNN"}

    return {"x": x, "y": y, "predicted_rssi": None, "method": method, "note": "Method not available in pure-python build"}


@router.post("/train")
def train_prediction_model(
    method: str = "idw",
    db=Depends(get_db),
) -> dict[str, Any]:
    measurements = list_measurements(db, limit=10000)
    flat = [m.model_dump() for m in measurements]

    valid = [m for m in flat if m.get("rssi") is not None and m.get("x_coordinate") is not None and m.get("y_coordinate") is not None]
    if len(valid) < 5:
        return {"error": f"Insufficient measurements ({len(valid)}). Minimum 5 required.", "trained": False}

    bounds = get_coverage_bounds(valid)
    grid_points = _build_grid(bounds, grid_size=1.0)
    if not grid_points:
        return {"error": "Too few grid points for evaluation.", "trained": False}

    if method == "idw":
        predicted = idw_interpolation(valid, grid_points, power=2)
        method_label = "IDW"
    elif method == "knn":
        predicted = knn_regression(valid, grid_points, k=3)
        method_label = "KNN (k=3)"
    else:
        predicted = idw_interpolation(valid, grid_points, power=2)
        method_label = f"{method} (falling back to IDW)"

    residuals: list[float] = []
    for m in valid:
        gx, gy = m["x_coordinate"], m["y_coordinate"]
        best = None
        best_dist = None
        for gp, p in zip(grid_points, predicted):
            if p is None:
                continue
            d = abs(gp[0] - gx) + abs(gp[1] - gy)
            if best_dist is None or d < best_dist:
                best_dist = d
                best = p
        if best is not None:
            residuals.append(best - m["rssi"])

    if not residuals:
        mae = 0.0
        rmse = 0.0
    else:
        import math
        mae = sum(abs(r) for r in residuals) / len(residuals)
        rmse = math.sqrt(sum(r * r for r in residuals) / len(residuals))

    return {
        "trained": True,
        "method": method_label,
        "model_path": None,
        "training_samples": len(valid),
        "testing_samples": 0,
        "metrics": {"mae": round(mae, 2), "rmse": round(rmse, 2)},
        "feature_importances": None,
        "note": "Pure-python build uses IDW/KNN interpolators; no persisted sklearn model.",
    }


@router.get("/compare")
def compare_methods(
    room_id: Optional[str] = None,
    grid_size: float = Query(1.0, ge=0.1, le=5.0),
    db=Depends(get_db),
) -> dict[str, Any]:
    measurements = list_measurements(db, room_id=room_id, limit=10000)
    flat = [m.model_dump() for m in measurements]

    if len(flat) < 5:
        return {"error": "Insufficient measurements for comparison"}

    bounds = get_coverage_bounds(flat)
    grid_points = _build_grid(bounds, grid_size)
    if len(grid_points) < 3:
        return {"error": "Too few grid points for comparison"}

    idw_values = idw_interpolation(flat, grid_points, power=2)
    knn_values = knn_regression(flat, grid_points, k=3)

    comparison: list[dict[str, Any]] = []
    mae_idw = 0.0
    mae_knn = 0.0
    valid_count = 0
    for gp, idw_val, knn_val in zip(grid_points, idw_values, knn_values):
        if idw_val is not None:
            comparison.append({"position": [gp[0], gp[1]], "idw_rssi": idw_val, "knn_rssi": knn_val})
            mae_idw += abs(idw_val)
            mae_knn += abs(knn_val) if knn_val is not None else 0.0
            valid_count += 1

    if valid_count == 0:
        return {"error": "No valid comparison points"}

    return {
        "comparison": comparison[:20],
        "methods": {
            "idw": {"mae": round(mae_idw / valid_count, 2), "description": "Inverse Distance Weighting"},
            "knn": {"mae": round(mae_knn / valid_count, 2), "description": "K-Nearest Neighbors (k=3)"},
        },
        "total_grid_points": len(grid_points),
        "valid_comparison_points": valid_count,
    }
