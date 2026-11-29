"""Dashboard aggregation route."""

from fastapi import APIRouter, Depends
from datetime import datetime, timezone

from storage import (
    avg_rssi,
    count_authorized_active,
    count_measurements,
    list_measurements,
    list_open_alerts,
    latest_sensing,
    get_db,
)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/overview")
def overview(db=Depends(get_db)):
    measurements = list_measurements(db, limit=10000)
    latest_sense = latest_sensing(db)
    alerts = list_open_alerts(db, limit=5)
    average_rssi = avg_rssi(db) or 0.0
    coverage_score = max(0, min(100, round(100 - max(0, abs(average_rssi) - 42) * 1.6)))
    return {
        "total_measurements": count_measurements(db),
        "average_rssi": round(average_rssi, 1),
        "coverage_score": coverage_score,
        "authorized_networks_count": count_authorized_active(db),
        "recent_security_alerts": len(alerts),
        "latest_presence": latest_sense.presence if latest_sense else "EMPTY",
        "latest_movement": latest_sense.movement_level if latest_sense else "NONE",
        "latest_confidence": latest_sense.confidence if latest_sense else 0,
        "room_name": measurements[0].room_id if measurements else "No active survey",
        "data_source": "LIVE_WIFI",
        "alerts": [
            {
                "id": a.id,
                "risk_score": a.risk_score,
                "alert_type": a.alert_type,
                "reason": a.reason,
                "status": a.status,
                "timestamp": a.timestamp.isoformat() if a.timestamp else None,
            }
            for a in alerts
        ],
    }
