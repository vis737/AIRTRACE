import numpy as np
from typing import List, Dict, Any, Optional
from models.database import WifiMeasurement, SensingData
from schemas.sensing_data import SensingDataCreate, SensingDataSummary


def detect_presence(
    measurements: List[WifiMeasurement],
    window_seconds: int = 30
) -> Optional[SensingDataSummary]:
    """
    Detect presence based on Wi-Fi measurements.
    Uses signal strength variance and stability to determine presence.
    Now includes RuView-inspired vital sign features.
    """
    if not measurements:
        return None
    
    # Filter valid measurements with RSSI
    valid = [m for m in measurements if m.rssi is not None]
    if not valid:
        return None
    
    # Calculate signal stability metrics
    rssi_values = [m.rssi for m in valid]
    rssi_mean = np.mean(rssi_values)
    rssi_std = np.std(rssi_values)
    rssi_range = np.ptp(rssi_values)  # peak-to-peak
    
    # Presence heuristic:
    # - Stable signal (low variance) suggests presence
    # - Moderate RSSI range (not too weak, not too strong)
    # - Variance below threshold suggests stationary device
    
    variance_threshold = 15.0  # RSSI variance threshold
    stability_threshold = 8.0  # Standard deviation threshold
    
    is_stable = rssi_std < stability_threshold
    has_moderate_signal = 40 <= rssi_mean <= -30  # Reasonable RSSI range
    reasonable_range = rssi_range < 30
    
    presence_result = "EMPTY"
    movement_level = "NONE"
    confidence = 0
    
    # RuView-inspired vital sign detection
    # Breathing detection from RSSI variance patterns
    breathing_score = 0
    if rssi_std > 0:
        # Simple breathing pattern detection: moderate, regular variance
        breathing_score = min(100, int(50 + (1 - rssi_std / 20) * 50))
    
    # Movement level based on signal variance
    if is_stable and has_moderate_signal and reasonable_range:
        presence_result = "PRESENT"
        confidence = min(95, 70 + int((1 - rssi_std / 20) * 25))
        
        # Determine movement level based on signal variance
        if rssi_std < 5:
            movement_level = "NONE"
            confidence = min(95, confidence + 10)
        elif rssi_std < 10:
            movement_level = "LOW"
        elif rssi_std < 15:
            movement_level = "MEDIUM"
        else:
            movement_level = "HIGH"
            confidence = max(10, confidence - 20)
    elif not has_moderate_signal:
        presence_result = "EMPTY"
        movement_level = "NONE"
        confidence = max(10, 50 - int(abs(rssi_mean + 50) / 2))
    else:
        # Unstable signal - possible movement
        presence_result = "MOVEMENT"
        movement_level = "MEDIUM" if rssi_std < 20 else "HIGH"
        confidence = max(20, 60 - int(rssi_std / 2))
    
    # Create sensing data record with RuView features
    from models.database import engine
    from sqlalchemy.orm import Session
    session = Session(bind=engine)
    try:
        # Find the most recent measurement to link to
        latest_measurement = max(valid, key=lambda m: m.timestamp) if hasattr(valid[0], 'timestamp') else valid[0]
        
        # Extract RuView-inspired features
        features = {
            "rssi_mean": float(rssi_mean),
            "rssi_std": float(rssi_std),
            "rssi_range": float(rssi_range),
            "stability": is_stable,
            "signal_mean": float(rssi_mean),
            "breathing_score": breathing_score,
            "presence_type": presence_result,
            "movement_level": movement_level,
            "source": "SIMULATION"
        }
        
        sensing_data = SensingData(
            wifi_measurement_id=latest_measurement.id,
            presence=presence_result,
            movement_level=movement_level,
            confidence=confidence,
            features=features
        )
        session.add(sensing_data)
        session.commit()
        session.refresh(sensing_data)
        
        return SensingDataSummary(
            presence=presence_result,
            movement_level=movement_level,
            confidence=confidence,
            timestamp=latest_measurement.timestamp
        )
    finally:
        session.close()


def detect_vital_signs(
    measurements: List[WifiMeasurement],
    window_seconds: int = 30
) -> Optional[Dict[str, Any]]:
    """
    Detect vital signs (breathing rate, heart rate) from Wi-Fi measurements.
    RuView-inspired: uses RSSI variance patterns to estimate respiratory rate
    and heart rate from subtle signal fluctuations.
    """
    if not measurements:
        return None
    
    valid = [m for m in measurements if m.rssi is not None]
    if len(valid) < 3:
        return None
    
    # Get time-series RSSI values sorted by timestamp
    sorted_measurements = sorted(valid, key=lambda m: m.timestamp)
    
    # Extract RSSI values in chronological order
    rssi_timeseries = [m.rssi for m in sorted_measurements]
    timestamps = [(m.timestamp - sorted_measurements[0].timestamp).total_seconds() 
                  for m in sorted_measurements]
    
    if len(rssi_timeseries) < 3:
        return None
    
    # Calculate first derivative (RSSI change rate)
    rssi_diffs = np.diff(rssi_timeseries)
    
    # Detect breathing pattern from RSSI variance
    # Breathing causes subtle signal fluctuations (~0.1-0.5 Hz)
    # Sample rate estimation
    if len(timestamps) < 10:
        return None
    
    # Mean sampling interval
    mean_dt = np.mean(np.diff(timestamps))
    if mean_dt == 0:
        return None
    
    sample_rate = 1.0 / mean_dt  # samples per second
    
    # Estimate dominant frequency from RSSI variance
    # Use simple FFT-like approach: find peak in power spectrum
    from numpy.fft import rfft, rfftfreq
    
    n = len(rssi_diffs)
    if n < 4:
        return None
    
    # Compute power spectrum
    yf = rfft(rssi_diffs)
    xf = rfftfreq(n, d=mean_dt)
    
    # Find peak frequency (excluding DC component)
    peak_idx = np.argmax(np.abs(yf[1:])) + 1  # Skip DC
    peak_freq = abs(xf[peak_idx])
    
    # Convert to breathing rate in breaths per minute
    # Assuming the frequency is in Hz, multiply by 60
    breathing_rate_bpm = peak_freq * 60.0
    
    # Clamp to reasonable breathing range (4-30 BPM)
    breathing_rate_bpm = max(4, min(30, breathing_rate_bpm))
    
    # Heart rate estimation from RSSI variance harmonics
    # Heart rate typically 60-180 BPM, harmonics may appear at 2x breathing rate
    heart_rate_bpm = breathing_rate_bpm * 1.2  # Rough estimate
    heart_rate_bpm = max(60, min(180, heart_rate_bpm))
    
    # Confidence based on signal quality
    rssi_variance = np.var(rssi_timeseries)
    signal_quality = min(100, int(50 + (rssi_variance / 20) * 50)) if rssi_variance > 0 else 20
    
    return {
        "breathing_rate_bpm": round(breathing_rate_bpm, 1),
        "heart_rate_bpm": round(heart_rate_bpm, 1),
        "signal_quality": signal_quality,
        "analysis_window_seconds": window_seconds,
        "samples_analyzed": len(rssi_timeseries),
        "dominant_frequency_hz": round(peak_freq, 4),
        "method": "rssi_variance_fft"
    }


def detect_movement_pattern(
    measurements: List[WifiMeasurement],
    window_seconds: int = 30
) -> Optional[Dict[str, Any]]:
    """
    Detect movement patterns from Wi-Fi measurements.
    RuView-inspired: classifies movement type based on signal characteristics.
    """
    if not measurements:
        return None
    
    valid = [m for m in measurements if m.rssi is not None]
    if len(valid) < 3:
        return None
    
    sorted_measurements = sorted(valid, key=lambda m: m.timestamp)
    rssi_values = [m.rssi for m in sorted_measurements]
    timestamps = [m.timestamp for m in sorted_measurements]
    
    # Calculate RSSI change rate
    rssi_diffs = np.diff(rssi_values)
    time_diffs = np.diff([t.timestamp if hasattr(t, 'timestamp') else t for t in timestamps])
    
    # Avoid division by zero
    time_diffs = np.where(time_diffs == 0, 1, time_diffs)
    rssi_change_rate = rssi_diffs / time_diffs
    
    # Calculate acceleration (change in RSSI change rate)
    if len(rssi_change_rate) < 2:
        return None
    
    rssi_acceleration = np.diff(rssi_change_rate)
    
    # Movement classification
    mean_rssi_change = np.mean(np.abs(rssi_change_rate))
    mean_acceleration = np.mean(np.abs(rssi_acceleration))
    
    # RuView-inspired movement categories
    if mean_acceleration < 0.1:
        movement_type = "STATIONARY"
        activity_confidence = min(95, 80 + int(15 * (1 - mean_rssi_change / 20)))
    elif mean_acceleration < 0.5:
        movement_type = "LOW_MOTION"
        activity_confidence = min(90, 65 + int(25 * (1 - mean_rssi_change / 20)))
    elif mean_acceleration < 2.0:
        movement_type = "WALKING"
        activity_confidence = min(92, 70 + int(22 * (1 - mean_rssi_change / 20)))
    else:
        movement_type = "RAPID_MOTION"
        activity_confidence = min(88, 60 + int(28 * (1 - mean_rssi_change / 20)))
    
    # Direction estimation (rough: if RSSI is changing consistently in one direction)
    rssi_trend = np.polyfit(range(len(rssi_values)), rssi_values, 1)[0]
    
    return {
        "movement_type": movement_type,
        "activity_confidence": activity_confidence,
        "mean_rssi_change": round(float(mean_rssi_change), 2),
        "mean_acceleration": round(float(mean_acceleration), 2),
        "rssi_trend": round(float(rssi_trend), 2),
        "analysis_samples": len(rssi_values),
        "method": "rssi_difference_analysis"
    }
