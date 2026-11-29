"""Network inventory routes. Real survey data only — no simulation."""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query

from storage import (
    WifiMeasurement,
    insert_measurement,
    latest_measurement,
    list_measurements,
    get_db,
)

router = APIRouter(prefix="/networks", tags=["networks"])


def as_dict(m: WifiMeasurement) -> dict:
    return {
        "id": m.id,
        "timestamp": m.timestamp.isoformat() if m.timestamp else None,
        "room_id": m.room_id,
        "x": m.x_coordinate,
        "y": m.y_coordinate,
        "ssid": m.ssid,
        "bssid": m.bssid,
        "rssi": m.rssi,
        "channel": m.channel,
        "band": m.band,
        "security": m.security,
        "source": m.source,
    }


@router.get("")
def list_networks(
    limit: int = Query(50, ge=1, le=200),
    room_id: Optional[str] = None,
    source: Optional[str] = None,
    db=Depends(get_db),
):
    items = list_measurements(db, room_id=room_id, source=source, limit=limit)
    return [as_dict(m) for m in items]
