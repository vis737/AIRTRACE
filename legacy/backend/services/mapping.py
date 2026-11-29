import numpy as np
from typing import List, Dict, Any, Optional
from models.database import WifiMeasurement
from schemas.wifi_measurement import WifiMeasurementFilter


def idw_interpolation(
    measurements: List[WifiMeasurement],
    grid_points: List[tuple],
    power: int = 2
) -> List[float]:
    """
    Inverse Distance Weighting interpolation for RSSI.
    
    Given measurements at known coordinates, predict RSSI at grid points.
    Uses inverse distance weighting with configurable power parameter.
    """
    if not measurements:
        return [None] * len(grid_points)
    
    results = []
    for gx, gy in grid_points:
        weighted_sum = 0.0
        weight_total = 0.0
        
        for m in measurements:
            if m.rssi is None:
                continue
            distance = np.sqrt((gx - m.x_coordinate)**2 + (gy - m.y_coordinate)**2)
            if distance == 0:
                weighted_sum = m.rssi
                weight_total = 1.0
                break
            weight = 1.0 / (distance ** power)
            weighted_sum += m.rssi * weight
            weight_total += weight
        
        if weight_total > 0:
            results.append(weighted_sum / weight_total)
        else:
            results.append(None)
    
    return results


def knn_regression(
    measurements: List[WifiMeasurement],
    grid_points: List[tuple],
    k: int = 3
) -> List[Optional[float]]:
    """
    K-Nearest Neighbors regression for RSSI prediction.
    Predicts RSSI at grid points based on k nearest measurements.
    """
    if not measurements:
        return [None] * len(grid_points)
    
    results = []
    for gx, gy in grid_points:
        # Calculate distances to all measurements
        distances = []
        for m in measurements:
            distance = np.sqrt((gx - m.x_coordinate)**2 + (gy - m.y_coordinate)**2)
            distances.append((distance, m.rssi))
        
        # Sort by distance and take k nearest
        distances.sort(key=lambda x: x[0])
        k_nearest = distances[:k]
        
        # Average the RSSI of k nearest neighbors
        if k_nearest:
            avg_rssi = np.mean([rssi for _, rssi in k_nearest])
            results.append(float(avg_rssi))
        else:
            results.append(None)
    
    return results


def get_coverage_bounds(measurements: List[WifiMeasurement]) -> Dict[str, float]:
    """Get the spatial bounds of measurements."""
    if not measurements:
        return {"min_x": 0, "max_x": 0, "min_y": 0, "max_y": 0}
    
    xs = [m.x_coordinate for m in measurements if m.x_coordinate is not None]
    ys = [m.y_coordinate for m in measurements if m.y_coordinate is not None]
    
    if not xs or not ys:
        return {"min_x": 0, "max_x": 0, "min_y": 0, "max_y": 0}
    
    return {
        "min_x": min(xs),
        "max_x": max(xs),
        "min_y": min(ys),
        "max_y": max(ys),
    }


def filter_measurements(
    measurements: List[WifiMeasurement],
    room_id: Optional[str] = None,
    min_rssi: Optional[float] = None,
    max_rssi: Optional[float] = None,
    source: Optional[str] = None
) -> List[WifiMeasurement]:
    """Filter measurements based on criteria."""
    filtered = measurements
    
    if room_id:
        filtered = [m for m in filtered if m.room_id == room_id]
    
    if min_rssi is not None:
        filtered = [m for m in filtered if m.rssi is not None and m.rssi >= min_rssi]
    
    if max_rssi is not None:
        filtered = [m for m in filtered if m.rssi is not None and m.rssi <= max_rssi]
    
    if source:
        filtered = [m for m in filtered if m.source == source]
    
    return filtered
