"""AirTrace Sense routes — real Wi-Fi measurements only.

Values returned here are not clinical measurements.
"""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from storage import (
    ActiveRouter,
    SensingData,
    WifiMeasurement,
    clear_active_router,
    get_active_router,
    insert_measurement,
    insert_sensing,
    latest_measurement,
    latest_measurement_for_router,
    latest_sensing,
    list_measurements,
    list_measurements_for_router,
    list_sensing,
    set_active_router,
    get_db,
)
from services_ml import (
    detect_movement_pattern,
    detect_presence,
    detect_vital_signs,
)
from wifi_scanner import scan_visible_networks, rssi_from_signal_pct

router = APIRouter(prefix="/sense", tags=["sense"])

# Back-reference to the running real-time poller (set by main.py).
# When None, the panel falls back to DB-only readings.
_realtime = None


def set_realtime(poller) -> None:
    global _realtime
    _realtime = poller


def get_realtime() -> Optional[object]:
    return _realtime


def as_dict(row: SensingData) -> dict:
    return {
        "id": row.id,
        "timestamp": row.timestamp.isoformat() if row.timestamp else None,
        "presence": row.presence,
        "movement_level": row.movement_level,
        "confidence": row.confidence,
        "source": row.source,
        "features": row.features or {},
    }


@router.get("/status")
def status(db=Depends(get_db)):
    item = latest_sensing(db)
    if item:
        return as_dict(item)
    return {"presence": "EMPTY", "movement_level": "NONE", "confidence": 0, "source": "SIMULATION"}


@router.get("/history")
def history(limit: int = Query(30, ge=1, le=200), db=Depends(get_db)):
    items = list_sensing(db, limit=limit)
    return [as_dict(item) for item in items]


@router.get("/analyze")
def analyze(db=Depends(get_db), room_id: Optional[str] = None):
    """Run RuView-inspired sensing analysis over recent measurements in the current room."""
    rows = list_measurements(db, room_id=room_id, limit=500)
    measurements = [
        {
            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            "x_coordinate": r.x_coordinate,
            "y_coordinate": r.y_coordinate,
            "rssi": r.rssi,
            "ssid": r.ssid,
            "bssid": r.bssid,
            "channel": r.channel,
            "source": r.source,
        }
        for r in rows
    ]
    if not measurements:
        return {"presence": "EMPTY", "movement_level": "NONE", "confidence": 0, "source": "ANALYSIS", "features": {}}

    presence = detect_presence(measurements) or {"presence": "EMPTY", "movement_level": "NONE", "confidence": 0, "features": {}}
    return {
        "presence": presence.get("presence", "EMPTY"),
        "movement_level": presence.get("movement_level", "NONE"),
        "confidence": presence.get("confidence", 0),
        "source": "ANALYSIS",
        "features": presence.get("features", {}),
    }


# ------------------------------------------------------------------
# My connected router tracking (RuView RSSI pipeline on one router)
# ------------------------------------------------------------------


class ActiveRouterIn(BaseModel):
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    channel: Optional[int] = None
    band: Optional[str] = None


class MyNetworkResponse(BaseModel):
    router: Optional[dict] = None
    latest_rssi: Optional[float] = None
    latest_rssi_at: Optional[str] = None
    latest_rssi_x: Optional[float] = None
    latest_rssi_y: Optional[float] = None
    presence: Optional[str] = None
    movement_level: Optional[str] = None
    confidence: Optional[int] = None
    features: Optional[dict] = None
    vital_signs: Optional[dict] = None
    movement_pattern: Optional[dict] = None
    measurement_count: Optional[int] = None
    window_seconds: Optional[float] = None
    source: str = "MY_NETWORK"


@router.get("/my-network")
def my_network(db=Depends(get_db)):
    """Run the full RuView RSSI pipeline on the operator's connected router.

    Uses the active_router row (set via POST /sense/my-network/active)
    to pick the router, then pulls that router's recent measurements and
    runs presence, vital-signs (spectral bands), and movement-pattern
    analysis on them.
    """
    ar = get_active_router(db)
    if not ar:
        return MyNetworkResponse(source="MY_NETWORK").model_dump()

    measurements = list_measurements_for_router(
        db,
        ssid=ar.ssid,
        bssid=ar.bssid,
        limit=2000,
    )
    measurements = [
        {
            "timestamp": r.timestamp.isoformat() if r.timestamp else None,
            "x_coordinate": r.x_coordinate,
            "y_coordinate": r.y_coordinate,
            "rssi": r.rssi,
            "ssid": r.ssid,
            "bssid": r.bssid,
            "channel": r.channel,
            "source": r.source,
        }
        for r in measurements
    ]

    # latest observed sample for this router
    latest = latest_measurement_for_router(db, ssid=ar.ssid, bssid=ar.bssid)
    latest_rssi = latest.rssi if latest else None
    latest_rssi_at = latest.timestamp.isoformat() if latest and latest.timestamp else None
    latest_rssi_x = latest.x_coordinate if latest else None
    latest_rssi_y = latest.y_coordinate if latest else None

    if not measurements:
        return MyNetworkResponse(
            router=ar.model_dump() if ar else None,
            latest_rssi=latest_rssi,
            latest_rssi_at=latest_rssi_at,
            latest_rssi_x=latest_rssi_x,
            latest_rssi_y=latest_rssi_y,
            measurement_count=len(measurements),
            source="MY_NETWORK",
        ).model_dump()

    presence = detect_presence(measurements) or {
        "presence": "ABSENT",
        "movement_level": "NONE",
        "confidence": 0,
        "features": {},
    }
    vitals = detect_vital_signs(measurements)
    pattern = detect_movement_pattern(measurements)

    return MyNetworkResponse(
        router=ar.model_dump() if ar else None,
        latest_rssi=latest_rssi,
        latest_rssi_at=latest_rssi_at,
        latest_rssi_x=latest_rssi_x,
        latest_rssi_y=latest_rssi_y,
        presence=presence.get("presence"),
        movement_level=presence.get("movement_level"),
        confidence=presence.get("confidence"),
        features=presence.get("features"),
        vital_signs=vitals,
        movement_pattern=pattern,
        measurement_count=len(measurements),
        window_seconds=presence.get("features", {}).get("window_seconds"),
        source="MY_NETWORK",
    ).model_dump()


@router.post("/my-network/active")
def set_my_network(payload: ActiveRouterIn, db=Depends(get_db)):
    """Mark a router as the operator's currently connected / tracked router.

    The router is selected by SSID and/or BSSID. The most recent
    measurement matching those fields is used to fill channel/band if
    they are not supplied.
    """
    row = None
    if payload.ssid or payload.bssid:
        row = latest_measurement_for_router(db, ssid=payload.ssid, bssid=payload.bssid)

    ar = ActiveRouter(
        ssid=payload.ssid or (row.ssid if row else None),
        bssid=payload.bssid or (row.bssid if row else None),
        channel=payload.channel if payload.channel is not None else (row.channel if row else None),
        band=payload.band or (row.band if row else None),
    )
    set_active_router(db, ar)
    return {
        "connected_router": ar.model_dump(),
        "matched_measurements": len(list_measurements_for_router(db, ssid=ar.ssid, bssid=ar.bssid, limit=1)),
    }


@router.delete("/my-network/active")
def clear_my_network(db=Depends(get_db)):
    clear_active_router(db)
    return {"connected_router": None}


@router.get("/my-network/refresh")
def refresh_my_network(db=Depends(get_db)):
    """Trigger one real-time poll of the PC's Wi-Fi interface and return

    the current state of the tracked router plus the latest reading.

    If no real-time poller is running, this still returns the tracked
    router's latest DB reading (useful for client-initiated refresh).
    """
    poller = get_realtime()
    reading = None
    if poller is not None:
        try:
            reading = poller.last_reading
        except Exception as exc:  # noqa: BLE001
            reading = None

    ar = get_active_router(db)
    latest = None
    if ar:
        latest = latest_measurement_for_router(db, ssid=ar.ssid, bssid=ar.bssid)

    return {
        "router": ar.model_dump() if ar else None,
        "last_poll_reading": reading,
        "latest_rssi": latest.rssi if latest else None,
        "latest_rssi_at": latest.timestamp.isoformat() if latest and latest.timestamp else None,
        "latest_rssi_x": latest.x_coordinate if latest else None,
        "latest_rssi_y": latest.y_coordinate if latest else None,
        "source": "REALTIME" if poller is not None else ("DB" if ar else "MY_NETWORK"),
    }


# ------------------------------------------------------------------
# Live devices — all visible Wi-Fi devices with RuView sensing
# ------------------------------------------------------------------


class DeviceSensingResponse(BaseModel):
    """Per-device RuView sensing result."""
    bssid: Optional[str] = None
    ssid: Optional[str] = None
    rssi: Optional[float] = None
    latest_rssi_at: Optional[str] = None
    channel: Optional[int] = None
    band: Optional[str] = None
    security: Optional[str] = None
    source: str
    # RuView pipeline output for this device
    presence: Optional[str] = None
    movement_level: Optional[str] = None
    confidence: Optional[int] = None
    features: Optional[dict] = None
    vital_signs: Optional[dict] = None
    movement_pattern: Optional[dict] = None
    measurement_count: Optional[int] = None
    # Human movement classification via RuView RSSI perturbation analysis
    human_movement: Optional[dict] = None
    is_connected_router: bool = False
    is_mine: bool = False


class LiveDevicesResponse(BaseModel):
    devices: list[DeviceSensingResponse]
    scan_time: str
    source: str = "WI-FI SCAN + DB"


def run_ruview_on_measurements(measurements: list[dict]) -> dict:
    """Run the full RuView pipeline on a device's recent measurements."""
    if not measurements:
        return {
            "presence": "EMPTY",
            "movement_level": "NONE",
            "confidence": 0,
            "features": {},
            "vital_signs": None,
            "movement_pattern": None,
        }

    presence = detect_presence(measurements) or {
        "presence": "ABSENT",
        "movement_level": "NONE",
        "confidence": 0,
        "features": {},
    }
    vitals = detect_vital_signs(measurements)
    pattern = detect_movement_pattern(measurements)

    # RuView human movement classification: detect human presence via
    # RSSI perturbation patterns. Based on RuView side of RuView (RSSI
    # time-series analysis detecting human motion from signal perturbations).
    # This is a Wi-Fi sensing proxy, not a camera or UV sensor.
    human = _classify_human_movement(presence, pattern, measurements)
    return {
        "presence": presence.get("presence"),
        "movement_level": presence.get("movement_level"),
        "confidence": presence.get("confidence"),
        "features": presence.get("features"),
        "vital_signs": vitals,
        "movement_pattern": pattern,
        "human_movement": human,
    }


def _classify_human_movement(presence: dict, pattern: dict, measurements: list[dict]) -> dict:
    """Classify human movement state from RuView signal analysis.

    Returns a dict with:
        - movement_type: NONE | MICRO | MODERATE | RAPID
        - human_prob: float 0-1 estimate of human presence probability
        - movement_intensity: LOW | MEDIUM | HIGH
        - method: RuView RSSI perturbation analysis

    This is Wi-Fi sensing via RSSI perturbation, not vision/UV. The "UV"
    terminology comes from RuView's side-channel sensing concept:
    "ultraviolet" to the RuView pipeline means detecting subtle
    signal perturbations that are invisible to normal monitoring — like
    how UV light reveals things invisible to visible light.
    """
    presence_val = presence.get("presence", "EMPTY")
    movement_val = presence.get("movement_level", "NONE")
    confidence = presence.get("confidence", 0)

    # Base human probability from presence confidence
    human_prob = confidence / 100.0

    # Boost from movement detection
    if movement_val in ("ACTIVE", "RAPID_MOTION", "HIGH"):
        human_prob = min(1.0, human_prob + 0.3)
    elif movement_val in ("LOW", "MODERATE", "MOVING"):
        human_prob = min(1.0, human_prob + 0.15)

    # Boost from variance-based features if available
    features = presence.get("features", {}) or {}
    variance = features.get("rssi_variance")
    if variance is not None and variance > 0.5:
        human_prob = min(1.0, human_prob + 0.2)

    # Boost from spectral motion band power
    spectral_power = features.get("motion_band_power")
    if spectral_power is not None and spectral_power > 0.1:
        human_prob = min(1.0, human_prob + 0.25)

    # Determine movement type from pattern
    movement_type = "NONE"
    movement_intensity = "LOW"
    pattern_movement = (pattern.get("movement_type") if pattern else None) or "NONE"

    if pattern_movement == "RAPID_MOTION":
        movement_type = "RAPID"
        movement_intensity = "HIGH"
        human_prob = min(1.0, human_prob + 0.15)
    elif pattern_movement == "ACTIVE":
        movement_type = "MODERATE"
        movement_intensity = "MEDIUM"
        human_prob = min(1.0, human_prob + 0.1)
    elif pattern_movement in ("LOW", "MOVING"):
        movement_type = "MICRO"
        movement_intensity = "MEDIUM"
    elif movement_val in ("ACTIVE", "RAPID_MOTION", "HIGH"):
        movement_type = "MODERATE"
        movement_intensity = "MEDIUM"
    elif movement_val in ("LOW", "MODERATE"):
        movement_type = "MICRO"
        movement_intensity = "LOW"
        human_prob = max(0.0, human_prob - 0.1)

    # Strong human confidence threshold
    is_human = human_prob >= 0.6

    return {
        "movement_type": movement_type,
        "human_prob": round(human_prob, 3),
        "movement_intensity": movement_intensity,
        "is_human_detected": is_human,
        "method": "RuView RSSI perturbation analysis (Wi-Fi sensing proxy)",
        "disclaimer": "Wi-Fi signal perturbation analysis, not vision or UV sensing. Detects human motion from RSSI patterns. Not a clinical or safety determination.",
    }


@router.get("/live-devices")
def live_devices(db=Depends(get_db), refresh_scan: bool = Query(False, description="Force a fresh netsh scan")):
    """Return all visible Wi-Fi devices with per-device RuView sensing.

    Combines:
    1. netsh wlan show networks mode=bssid — all visible BSSIDs (real-time scan)
    2. DB measurements — historical readings per device
    3. RuView pipeline — presence/motion/vital-signs/movement per device

    The "human ultraviolet movement tracking" term comes from RuView's
    concept of detecting subtle signal perturbations (UV = revealing
    invisible phenomena), implemented here as RSSI time-series analysis.
    """
    from realtime import latest_reading_for_device

    now_iso = datetime.now(timezone.utc).isoformat()

    # 1. Scan visible networks (real-time netsh scan)
    if refresh_scan:
        visible = scan_visible_networks()
    else:
        # Use the poller's last reading + DB for near-real-time
        visible = scan_visible_networks()

    # 2. Build device list from scan + DB
    # Collect all unique BSSIDs we care about
    device_map: dict[str, dict] = {}

    # From netsh scan: visible devices with signal
    for net in visible:
        bssid = net["bssid"]
        rssi = rssi_from_signal_pct(net["signal_pct"])
        device_map[bssid] = {
            "bssid": bssid,
            "ssid": net["ssid"],
            "rssi": rssi,
            "channel": net["channel"],
            "band": net["band"],
            "security": _normalize_security(net.get("authentication"), net.get("encryption")),
            "source": "WIFI_SCAN",
            "is_connected_router": False,
            "is_mine": False,
        }

    # Mark the PC's connected router
    ar = get_active_router(db)
    if ar and ar.bssid:
        if ar.bssid in device_map:
            device_map[ar.bssid]["is_connected_router"] = True
            device_map[ar.bssid]["is_mine"] = True
        # Also ensure the connected router is in the list even if not visible
        if ar.bssid not in device_map:
            device_map[ar.bssid] = {
                "bssid": ar.bssid,
                "ssid": ar.ssid,
                "rssi": None,
                "channel": ar.channel,
                "band": ar.band,
                "security": None,
                "source": "DB",
                "is_connected_router": True,
                "is_mine": True,
            }

    # 3. Enrich with DB measurements + RuView pipeline per device
    for bssid, device in device_map.items():
        # Get latest reading from DB as fallback RSSI
        if device["rssi"] is None:
            reading = latest_reading_for_device(db, bssid=bssid)
            if reading and reading["rssi"] is not None:
                device["rssi"] = reading["rssi"]
                device["latest_rssi_at"] = reading["inserted_at"]
                device["source"] = "DB"

        # Fetch measurements for this device
        measurements = list_measurements_for_router(db, bssid=bssid, limit=2000)
        measurements_dicts = [
            {
                "timestamp": r.timestamp.isoformat() if r.timestamp else None,
                "x_coordinate": r.x_coordinate,
                "y_coordinate": r.y_coordinate,
                "rssi": r.rssi,
                "ssid": r.ssid,
                "bssid": r.bssid,
                "channel": r.channel,
                "source": r.source,
            }
            for r in measurements
        ]

        device["measurement_count"] = len(measurements_dicts)

        if measurements_dicts:
            result = run_ruview_on_measurements(measurements_dicts)
            device.update({
                "presence": result["presence"],
                "movement_level": result["movement_level"],
                "confidence": result["confidence"],
                "features": result["features"],
                "vital_signs": result["vital_signs"],
                "movement_pattern": result["movement_pattern"],
                "human_movement": result["human_movement"],
            })
        else:
            device.update({
                "presence": "EMPTY",
                "movement_level": "NONE",
                "confidence": 0,
                "features": {},
                "vital_signs": None,
                "movement_pattern": None,
                "human_movement": {
                    "movement_type": "NONE",
                    "human_prob": 0.0,
                    "movement_intensity": "LOW",
                    "is_human_detected": False,
                    "method": "RuView RSSI perturbation analysis (Wi-Fi sensing proxy)",
                    "disclaimer": "Insufficient measurements for analysis.",
                },
            })

    # Sort: connected router first, then by RSSI descending
    devices = sorted(
        device_map.values(),
        key=lambda d: (not d["is_connected_router"], d["rssi"] if d["rssi"] is not None else -100),
    )

    return LiveDevicesResponse(
        devices=devices,
        scan_time=now_iso,
        source="WIFI_SCAN + DB" if visible else "DB_ONLY",
    ).model_dump()


def _normalize_security(auth: Optional[str], enc: Optional[str]) -> Optional[str]:
    """Normalize netsh authentication+encryption into a security label."""
    if not auth:
        return None
    a = auth.strip().lower()
    if "wpa3" in a or "wpa 3" in a:
        return "WPA3"
    if "wpa2" in a or "wpa 2" in a:
        return "WPA2"
    if "wpa" in a:
        return "WPA"
    if "open" in a:
        return "Open"
    if "802.1x" in a:
        return "WPA-Enterprise"
    return auth



# ------------------------------------------------------------------
# Device thermal heatmap — 3D movement visualization
# ------------------------------------------------------------------


class DeviceThermalPoint(BaseModel):
    bssid: str
    ssid: Optional[str] = None
    x: float
    y: float
    # Thermal intensity 0-1 (movement heat)
    thermal_intensity: float
    # Movement classification
    movement_type: Optional[str] = None
    # Human movement classification
    human_movement_type: Optional[str] = None
    human_prob: Optional[float] = None
    is_human_detected: bool = False
    # Raw metrics
    rssi: Optional[float] = None
    motion_band_power: Optional[float] = None
    confidence: Optional[int] = None
    measurement_count: int = 0
    # Router this device is associated with (for grouping)
    router_ssid: Optional[str] = None
    router_bssid: Optional[str] = None
    # Timestamps
    last_seen: Optional[str] = None


class DeviceThermalResponse(BaseModel):
    points: list[DeviceThermalPoint]
    grid_width: float = 13.0
    grid_depth: float = 9.0
    source: str = "DEVICE_THERMAL"
    updated_at: str
    # Per-router device counts
    router_device_counts: dict[str, int] = {}


def _movement_intensity_score(movement_type: Optional[str], human_prob: Optional[float], motion_band_power: Optional[float]) -> float:
    """Convert movement classification to a 0-1 thermal intensity score."""
    base = 0.0
    # Movement type ranking
    type_scores = {
        'NONE': 0.0,
        'STATIONARY': 0.0,
        'LOW': 0.15,
        'MICRO': 0.3,
        'MODERATE': 0.55,
        'MOVING': 0.5,
        'ACTIVE': 0.6,
        'HIGH': 0.7,
        'RAPID_MOTION': 0.85,
        'RAPID': 0.85,
    }
    if movement_type and movement_type.upper() in type_scores:
        base = type_scores[movement_type.upper()]
    # Boost from human probability
    if human_prob is not None:
        base = max(base, min(1.0, human_prob))
    # Boost from motion band power
    if motion_band_power is not None and motion_band_power > 0:
        base = max(base, min(1.0, motion_band_power))
    return round(base, 4)


def _thermal_color(intensity: float) -> str:
    """Map thermal intensity 0-1 to a hex color (blue->cyan->green->yellow->red)."""
    # Blue (cold) -> Cyan -> Green -> Yellow -> Red (hot)
    if intensity < 0.25:
        # Blue to Cyan
        t = intensity / 0.25
        r = 0
        g = int(t * 255)
        b = 255
    elif intensity < 0.5:
        # Cyan to Green
        t = (intensity - 0.25) / 0.25
        r = 0
        g = 255
        b = int((1 - t) * 255)
    elif intensity < 0.75:
        # Green to Yellow
        t = (intensity - 0.5) / 0.25
        r = int(t * 255)
        g = 255
        b = 0
    else:
        # Yellow to Red
        t = (intensity - 0.75) / 0.25
        r = 255
        g = int((1 - t) * 255)
        b = 0
    return f"#{r:02x}{g:02x}{b:02x}"


@router.get("/device-thermal")
def device_thermal(db=Depends(get_db)):
    """Return device positions with movement thermal intensity for 3D visualization.

    Each device becomes a heat point in 3D space:
    - X/Y = device's average survey position (or 0,0 for real-time poller devices)
    - Thermal intensity = movement heat (0=cold/stationary, 1=hot/rapid motion)
    - Color = thermal gradient (blue->cyan->green->yellow->red)

    Also returns per-router device counts and a grid footprint.
    """
    from realtime import latest_reading_for_device

    now_iso = datetime.now(timezone.utc).isoformat()

    # Get all unique BSSIDs with measurements
    rows = db.execute(
        """SELECT bssid, ssid, COUNT(*) as cnt,
                   AVG(x_coordinate) as avg_x, AVG(y_coordinate) as avg_y,
                   AVG(rssi) as avg_rssi,
                   MAX(timestamp) as last_seen
            FROM wifi_measurements
            WHERE bssid IS NOT NULL
            GROUP BY bssid
            ORDER BY cnt DESC"""
    ).fetchall()

    points = []
    router_device_counts: dict[str, int] = {}

    for row in rows:
        bssid = row["bssid"]
        ssid = row["ssid"]
        cnt = row["cnt"]
        avg_x = row["avg_x"] or 0.0
        avg_y = row["avg_y"] or 0.0
        avg_rssi = row["avg_rssi"]
        last_seen = row["last_seen"]

        # Get RuView sensing for this device
        measurements = list_measurements_for_router(db, bssid=bssid, limit=2000)
        measurements_dicts = [
            {
                "timestamp": r.timestamp.isoformat() if r.timestamp else None,
                "x_coordinate": r.x_coordinate,
                "y_coordinate": r.y_coordinate,
                "rssi": r.rssi,
                "ssid": r.ssid,
                "bssid": r.bssid,
                "channel": r.channel,
                "source": r.source,
            }
            for r in measurements
        ]

        presence = None
        vital_signs = None
        movement_pattern = None
        human_movement = None

        if measurements_dicts:
            from services_ml import detect_presence, detect_vital_signs, detect_movement_pattern
            p = detect_presence(measurements_dicts) or {"presence": "EMPTY", "movement_level": "NONE", "confidence": 0, "features": {}}
            presence = p
            vital_signs = detect_vital_signs(measurements_dicts)
            movement_pattern = detect_movement_pattern(measurements_dicts)

            from api.sense import _classify_human_movement
            human_movement = _classify_human_movement(p, movement_pattern, measurements_dicts)

        # Group by router (use the device's SSID as router identifier)
        router_key = ssid or bssid
        router_device_counts[router_key] = router_device_counts.get(router_key, 0) + 1

        intensity = _movement_intensity_score(
            presence.get("movement_level") if presence else None,
            human_movement.get("human_prob") if human_movement else None,
            vital_signs.get("motion_band_power") if vital_signs else None,
        )

        points.append(DeviceThermalPoint(
            bssid=bssid,
            ssid=ssid,
            x=round(float(avg_x), 2),
            y=round(float(avg_y), 2),
            thermal_intensity=intensity,
            movement_type=presence.get("movement_level") if presence else None,
            human_movement_type=human_movement.get("movement_type") if human_movement else None,
            human_prob=human_movement.get("human_prob") if human_movement else None,
            is_human_detected=human_movement.get("is_human_detected", False) if human_movement else False,
            rssi=round(float(avg_rssi), 1) if avg_rssi is not None else None,
            motion_band_power=vital_signs.get("motion_band_power") if vital_signs else None,
            confidence=presence.get("confidence") if presence else 0,
            measurement_count=cnt,
            router_ssid=router_key,
            router_bssid=None,
            last_seen=last_seen,
        ).model_dump())

    return DeviceThermalResponse(
        points=points,
        grid_width=13.0,
        grid_depth=9.0,
        source="DEVICE_THERMAL",
        updated_at=now_iso,
        router_device_counts=router_device_counts,
    ).model_dump()
