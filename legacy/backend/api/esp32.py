"""ESP32 collector mapping API.

An ESP32 board placed at a known position posts its measured RSSI here. Each
reading is stored as a normal AirTrace measurement at the sensor's coordinates,
so the coverage map is built from real ESP32 observations instead of manual
survey entry.

Routes (mounted under /api/esp32):

  GET    /devices              list sensors + live status
  POST   /devices              add a sensor (returns its device_key)
  DELETE /devices/{id}         remove a sensor
  POST   /ingest               ESP32 reading: {device_key, rssi, ...}
"""

from __future__ import annotations

import secrets
import socket
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from storage import (
    Esp32Device,
    WifiMeasurement,
    delete_esp32_device,
    get_db,
    get_esp32_device,
    insert_esp32_device,
    insert_measurement,
    list_esp32_devices,
    update_esp32_reading,
)

router = APIRouter(prefix="/esp32", tags=["esp32"])

ONLINE_WINDOW_SECONDS = 45


class Esp32DeviceIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    x_coordinate: float = Field(..., ge=-1000, le=1000)
    y_coordinate: float = Field(..., ge=-1000, le=1000)
    room_id: Optional[str] = Field("My room", max_length=80)
    ssid: Optional[str] = Field(None, max_length=64)
    bssid: Optional[str] = Field(None, max_length=32)
    notes: Optional[str] = Field(None, max_length=200)


class Esp32ReadingIn(BaseModel):
    device_key: str = Field(..., min_length=4, max_length=80)
    rssi: float = Field(..., ge=-120, le=0)
    ssid: Optional[str] = Field(None, max_length=64)
    bssid: Optional[str] = Field(None, max_length=32)
    channel: Optional[int] = None
    band: Optional[str] = Field(None, max_length=16)
    security: Optional[str] = Field(None, max_length=40)
    x_coordinate: Optional[float] = None
    y_coordinate: Optional[float] = None


def _device_payload(device: Esp32Device, ingest_url: str) -> dict[str, Any]:
    last_seen = device.last_seen
    age = None
    online = False
    if last_seen is not None:
        now = datetime.now(timezone.utc)
        seen = last_seen if last_seen.tzinfo else last_seen.replace(tzinfo=timezone.utc)
        age = max(0.0, (now - seen).total_seconds())
        online = age <= ONLINE_WINDOW_SECONDS
    return {
        "id": device.id,
        "name": device.name,
        "device_key": device.device_key,
        "x_coordinate": device.x_coordinate,
        "y_coordinate": device.y_coordinate,
        "room_id": device.room_id,
        "ssid": device.ssid,
        "bssid": device.bssid,
        "notes": device.notes,
        "created_at": device.created_at.isoformat() if device.created_at else None,
        "last_seen": last_seen.isoformat() if last_seen else None,
        "last_rssi": device.last_rssi,
        "reading_count": device.reading_count,
        "online": online,
        "age_seconds": round(age, 1) if age is not None else None,
        "ingest_url": ingest_url,
    }


def _lan_ip() -> str:
    """This PC's LAN IPv4 address (no packets are sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except Exception:  # noqa: BLE001
        return "127.0.0.1"


def _ingest_url(request: Request) -> str:
    """Ingest URL an ESP32 can actually reach.

    The dashboard is usually opened on 127.0.0.1, which an ESP32 cannot reach,
    so a loopback host is replaced with this PC's LAN address.
    """
    host = request.url.hostname or "127.0.0.1"
    if host in ("127.0.0.1", "localhost", "::1"):
        host = _lan_ip()
    port = request.url.port or 8085
    return f"http://{host}:{port}/api/esp32/ingest"


@router.get("/devices")
def devices(request: Request, db=Depends(get_db)) -> dict[str, Any]:
    """Every registered ESP32 sensor with its live status."""
    url = _ingest_url(request)
    rows = list_esp32_devices(db)
    payload = [_device_payload(d, url) for d in rows]
    return {
        "devices": payload,
        "count": len(payload),
        "online": sum(1 for d in payload if d["online"]),
        "ingest_url": url,
        "online_window_seconds": ONLINE_WINDOW_SECONDS,
    }


@router.post("/devices", status_code=201)
def add_device(payload: Esp32DeviceIn, request: Request, db=Depends(get_db)) -> dict[str, Any]:
    """Place a new ESP32 sensor at a position in the room."""
    device = Esp32Device(
        name=payload.name.strip(),
        device_key="at_" + secrets.token_hex(8),
        x_coordinate=payload.x_coordinate,
        y_coordinate=payload.y_coordinate,
        room_id=(payload.room_id or "My room").strip(),
        ssid=payload.ssid or None,
        bssid=payload.bssid or None,
        notes=payload.notes or None,
    )
    created = insert_esp32_device(db, device)
    return {"device": _device_payload(created, _ingest_url(request))}


@router.delete("/devices/{device_id}")
def remove_device(device_id: int, db=Depends(get_db)) -> dict[str, Any]:
    if not delete_esp32_device(db, device_id):
        raise HTTPException(status_code=404, detail="Sensor not found")
    return {"deleted": device_id}


@router.post("/ingest")
def ingest_reading(payload: Esp32ReadingIn, db=Depends(get_db)) -> dict[str, Any]:
    """Store one RSSI reading from an ESP32 sensor.

    The reading is written at the sensor's registered coordinates, so it lands
    on the coverage map. `x_coordinate` / `y_coordinate` are optional overrides
    for a sensor that is moved between readings.
    """
    device = get_esp32_device(db, device_key=payload.device_key)
    if device is None:
        raise HTTPException(status_code=404, detail="Unknown device_key. Add the sensor in AirTrace first.")

    x = payload.x_coordinate if payload.x_coordinate is not None else device.x_coordinate
    y = payload.y_coordinate if payload.y_coordinate is not None else device.y_coordinate
    ssid = payload.ssid or device.ssid
    bssid = payload.bssid or device.bssid

    created = insert_measurement(
        db,
        WifiMeasurement(
            room_id=device.room_id or "ESP32",
            x_coordinate=x,
            y_coordinate=y,
            ssid=ssid,
            bssid=bssid,
            rssi=payload.rssi,
            channel=payload.channel,
            band=payload.band,
            security=payload.security,
            source=f"esp32:{device.name}",
        ),
    )
    update_esp32_reading(db, payload.device_key, payload.rssi)

    # New sensor data: run every model immediately in the background.
    try:
        from auto_inference import get_service as get_inference_service
        get_inference_service().notify("esp32")
    except Exception:  # noqa: BLE001 - inference must never break ingestion
        pass

    return {
        "ok": True,
        "device": device.name,
        "measurement_id": created.id,
        "rssi": payload.rssi,
        "x_coordinate": x,
        "y_coordinate": y,
        "stored_at": created.timestamp.isoformat() if created.timestamp else None,
    }
