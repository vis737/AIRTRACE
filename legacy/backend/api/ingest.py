"""
AirTrace router-data ingestion routes.

Covers three input paths:
1. Structured POST of a single Wi-Fi measurement (the primary "take router data" path).
2. CSV upload for bulk import of existing survey/scan exports.
3. Bulk JSON import for programmatic feeds.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, Query
from pydantic import BaseModel, Field

from storage import (
    SensingData,
    WifiMeasurement,
    insert_measurement,
    insert_sensing,
    latest_measurement,
    list_measurements,
    avg_rssi,
    count_measurements,
    get_db,
)

router = APIRouter(prefix="/ingest", tags=["ingest"])


# ------------------------------------------------------------------
# Pydantic schemas for ingestion
# ------------------------------------------------------------------


class MeasurementIn(BaseModel):
    room_id: str = Field(..., min_length=1)
    x_coordinate: float = Field(..., ge=-180, le=180)
    y_coordinate: float = Field(..., ge=-90, le=90)
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    rssi: float = Field(..., ge=-100, le=0)
    channel: Optional[int] = None
    band: Optional[str] = None
    security: Optional[str] = None
    source: Optional[str] = "router"


def _parse_ts(value: Optional[str]) -> datetime:
    if value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _float_val(v: Any) -> Optional[float]:
    if v is None:
        return None
    v = str(v).strip()
    if v == "":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _int_val(v: Any) -> Optional[int]:
    if v is None:
        return None
    v = str(v).strip()
    if v == "":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------


@router.post("/measurement")
def ingest_measurement(payload: MeasurementIn, db=Depends(get_db)) -> dict[str, Any]:
    """Store a single router observation. This is the main 'take router data' endpoint."""
    m = WifiMeasurement(
        timestamp=_parse_ts(None),
        room_id=payload.room_id,
        x_coordinate=payload.x_coordinate,
        y_coordinate=payload.y_coordinate,
        ssid=payload.ssid,
        bssid=payload.bssid,
        rssi=payload.rssi,
        channel=payload.channel,
        band=payload.band,
        security=payload.security,
        source=payload.source or "router",
    )
    created = insert_measurement(db, m)
    return {"created": created.model_dump()}


@router.post("/measurements")
def ingest_bulk(payload: list[MeasurementIn], db=Depends(get_db)) -> dict[str, Any]:
    """Store a batch of router observations in one request."""
    created: list[dict[str, Any]] = []
    for item in payload:
        m = WifiMeasurement(
            timestamp=_parse_ts(None),
            room_id=item.room_id,
            x_coordinate=item.x_coordinate,
            y_coordinate=item.y_coordinate,
            ssid=item.ssid,
            bssid=item.bssid,
            rssi=item.rssi,
            channel=item.channel,
            band=item.band,
            security=item.security,
            source=item.source or "router",
        )
        created.append(insert_measurement(db, m).model_dump())
    return {"received": len(payload), "stored": len(created), "items": created}


@router.post("/csv")
def ingest_csv(
    file: UploadFile,
    room_id: Optional[str] = Query(None, description="Override room_id for every row when set"),
    default_source: str = Query("csv", description="Source label written to rows that omit one"),
    db=Depends(get_db),
) -> dict[str, Any]:
    """Upload a CSV export of Wi-Fi measurements.

    Accepted columns (case-insensitive, a subset is fine):
      timestamp, room_id, x_coordinate, y_coordinate, ssid, bssid, rssi, channel, band, security, source

    Required per row: at least x_coordinate, y_coordinate, rssi.
    """
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Please upload a .csv file")

    raw = file.file.read()
    text = raw.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV has no header row")

    # normalize header names: strip + lowercase -> original column name
    norm: dict[str, str] = {n.strip().lower(): n for n in reader.fieldnames}

    stored: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for lno, raw_row in enumerate(reader, start=2):
        x = _float_val(raw_row.get(norm.get("x_coordinate", "x_coordinate")))
        y = _float_val(raw_row.get(norm.get("y_coordinate", "y_coordinate")))
        rssi = _float_val(raw_row.get(norm.get("rssi", "rssi")))
        if x is None or y is None or rssi is None:
            errors.append({"row": lno, "error": "missing required x_coordinate/y_coordinate/rssi"})
            continue

        ts_raw = raw_row.get(norm.get("timestamp", "timestamp"))
        r_id_raw = raw_row.get(norm.get("room_id", "room_id"))
        m = WifiMeasurement(
            timestamp=_parse_ts(ts_raw),
            room_id=room_id or (r_id_raw or "Imported · room"),
            x_coordinate=x,
            y_coordinate=y,
            ssid=raw_row.get(norm.get("ssid", "ssid")),
            bssid=raw_row.get(norm.get("bssid", "bssid")),
            rssi=rssi,
            channel=_int_val(raw_row.get(norm.get("channel", "channel"))),
            band=raw_row.get(norm.get("band", "band")),
            security=raw_row.get(norm.get("security", "security")),
            source=raw_row.get(norm.get("source", "source")) or default_source,
        )
        stored.append(insert_measurement(db, m).model_dump())

    return {
        "stored": len(stored),
        "errors": errors,
        "total_rows": len(stored) + len(errors),
        "room_id": room_id,
    }


@router.post("/sensing")
def ingest_sensing(payload: dict[str, Any], db=Depends(get_db)) -> dict[str, Any]:
    """Store an AirTrace Sense observation row (presence / movement / vitals)."""
    s = SensingData(
        timestamp=_parse_ts(payload.get("timestamp")),
        presence=payload.get("presence"),
        movement_level=payload.get("movement_level"),
        confidence=payload.get("confidence"),
        source=payload.get("source") or "sensor",
        features=payload.get("features"),
        wifi_measurement_id=payload.get("wifi_measurement_id"),
    )
    created = insert_sensing(db, s)
    return {"created": created.model_dump()}
