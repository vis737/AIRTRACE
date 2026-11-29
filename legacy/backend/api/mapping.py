"""Coverage heatmap, dead-zone detection, and spatial prediction routes."""

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query

from storage import get_db, list_measurements
from services_ml import (
    dead_zone_cells,
    get_coverage_bounds,
    idw_interpolation,
    knn_regression,
)

router = APIRouter(prefix="/mapping", tags=["mapping"])


def router_locations(measurements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Represent each observed router at the coordinate where its RSSI was strongest."""
    strongest: dict[str, dict[str, Any]] = {}
    for m in measurements:
        router_id = m.get("bssid") or m.get("ssid")
        if not router_id or m.get("rssi") is None:
            continue
        current = strongest.get(router_id)
        if current is None or m["rssi"] > current["rssi"]:
            strongest[router_id] = m
    return [
        {
            "ssid": item.get("ssid"),
            "bssid": item.get("bssid"),
            "x": item.get("x_coordinate"),
            "y": item.get("y_coordinate"),
            "rssi": item.get("rssi"),
            "channel": item.get("channel"),
        }
        for item in strongest.values()
    ]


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


@router.get("/heatmap")
def get_heatmap(
    room_id: Optional[str] = None,
    min_rssi: Optional[float] = None,
    max_rssi: Optional[float] = None,
    source: Optional[str] = None,
    grid_size: float = Query(1.0, ge=0.1, le=5.0),
    db=Depends(get_db),
) -> dict[str, Any]:
    """Get RSSI heatmap data for the 3D coverage map."""
    measurements = list_measurements(db, room_id=room_id, source=source, min_rssi=min_rssi, max_rssi=max_rssi, limit=10000)
    flat = [m.model_dump() for m in measurements]

    if not flat:
        return {
            "grid_points": [],
            "rssi_values": [],
            "bounds": {"min_x": 0, "max_x": 0, "min_y": 0, "max_y": 0},
            "grid_size": grid_size,
            "router_locations": [],
        }

    bounds = get_coverage_bounds(flat)
    grid_points = _build_grid(bounds, grid_size)
    rssi_values = idw_interpolation(flat, grid_points, power=2)

    return {
        "grid_points": _grid_for_response(grid_points),
        "rssi_values": rssi_values,
        "bounds": bounds,
        "grid_size": grid_size,
        "router_locations": router_locations(flat),
    }


@router.get("/deadzones")
def get_deadzones(
    threshold_rssi: float = Query(-80.0, ge=-100, le=0),
    room_id: Optional[str] = None,
    grid_size: float = Query(1.0, ge=0.1, le=5.0),
    db=Depends(get_db),
) -> dict[str, Any]:
    """Get dead-zone detection data."""
    measurements = list_measurements(db, room_id=room_id, limit=10000)
    flat = [m.model_dump() for m in measurements]

    if not flat:
        return {
            "dead_zone_cells": [],
            "threshold_rssi": threshold_rssi,
            "total_cells": 0,
            "dead_zone_percentage": 0,
        }

    result = dead_zone_cells(flat, threshold_rssi=threshold_rssi, grid_size=grid_size)
    result["threshold_rssi"] = threshold_rssi
    return result


@router.get("/predict")
def predict_point(
    x: float,
    y: float,
    method: str = "idw",
    room_id: Optional[str] = None,
    db=Depends(get_db),
) -> dict[str, Any]:
    """Predict RSSI at a specific coordinate."""
    measurements = list_measurements(db, room_id=room_id, limit=10000)
    flat = [m.model_dump() for m in measurements]

    if not flat:
        return {"x": x, "y": y, "predicted_rssi": None, "method": method, "error": "No measurements available"}

    if method == "idw":
        values = idw_interpolation(flat, [(x, y)], power=2)
        return {"x": x, "y": y, "predicted_rssi": values[0], "method": "IDW"}
    if method == "knn":
        values = knn_regression(flat, [(x, y)], k=3)
        return {"x": x, "y": y, "predicted_rssi": values[0], "method": "KNN (k=3)"}

    return {"x": x, "y": y, "predicted_rssi": None, "method": method, "error": f"Unknown method: {method}"}


@router.post("/predict/idw")
def predict_idw_grid(
    room_id: Optional[str] = None,
    min_rssi: Optional[float] = None,
    max_rssi: Optional[float] = None,
    grid_size: float = Query(1.0, ge=0.1, le=5.0),
    db=Depends(get_db),
) -> dict[str, Any]:
    """Predict RSSI across a grid using IDW."""
    measurements = list_measurements(db, room_id=room_id, source=None, min_rssi=min_rssi, max_rssi=max_rssi, limit=10000)
    flat = [m.model_dump() for m in measurements]

    if not flat:
        return {"predictions": [], "message": "No measurements available"}

    bounds = get_coverage_bounds(flat)
    grid_points = _build_grid(bounds, grid_size)
    rssi_values = idw_interpolation(flat, grid_points, power=2)

    return {
        "grid_points": _grid_for_response(grid_points),
        "predicted_rssi": rssi_values,
        "method": "IDW Inverse Distance Weighting",
    }


@router.post("/predict/knn")
def predict_knn_grid(
    room_id: Optional[str] = None,
    k: int = Query(3, ge=1, le=15),
    grid_size: float = Query(1.0, ge=0.1, le=5.0),
    db=Depends(get_db),
) -> dict[str, Any]:
    """Predict RSSI across a grid using K-Nearest Neighbors."""
    measurements = list_measurements(db, room_id=room_id, limit=10000)
    flat = [m.model_dump() for m in measurements]

    if not flat:
        return {"predictions": [], "message": "No measurements available"}

    bounds = get_coverage_bounds(flat)
    grid_points = _build_grid(bounds, grid_size)
    rssi_values = knn_regression(flat, grid_points, k=k)

    return {
        "grid_points": _grid_for_response(grid_points),
        "predicted_rssi": rssi_values,
        "method": f"KNN (k={k})",
    }
