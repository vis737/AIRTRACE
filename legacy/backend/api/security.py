"""Authorized registry and explainable alerts routes."""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from storage import (
    AuthorizedNetwork,
    SecurityAlert,
    count_authorized_active,
    insert_alert,
    insert_authorized,
    list_authorized,
    list_measurements,
    list_open_alerts,
    get_db,
)

router = APIRouter(prefix="/security", tags=["security"])


class AuthorizedNetworkIn(BaseModel):
    ssid: str = Field(..., min_length=1)
    bssid: Optional[str] = None
    security: Optional[str] = None
    expected_channel: Optional[int] = None
    expected_config: Optional[str] = None


class AlertReviewIn(BaseModel):
    status: str = Field(default="dismissed", pattern="^(open|resolved|dismissed)$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


@router.get("/registry")
def registry(active_only: bool = Query(True, alias="active"), db=Depends(get_db)):
    items = list_authorized(db, active_only=active_only)
    return [
        {
            "id": n.id,
            "ssid": n.ssid,
            "bssid": n.bssid,
            "security": n.security,
            "expected_channel": n.expected_channel,
            "expected_config": n.expected_config,
            "is_active": n.is_active,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        }
        for n in items
    ]


@router.post("/registry")
def add_to_registry(payload: AuthorizedNetworkIn, db=Depends(get_db)):
    n = AuthorizedNetwork(
        ssid=payload.ssid,
        bssid=payload.bssid,
        security=payload.security,
        expected_channel=payload.expected_channel,
        expected_config=payload.expected_config,
        is_active=True,
    )
    created = insert_authorized(db, n)
    return {
        "created": {
            "id": created.id,
            "ssid": created.ssid,
            "bssid": created.bssid,
            "security": created.security,
            "expected_channel": created.expected_channel,
            "is_active": created.is_active,
        }
    }


@router.get("/alerts")
def alerts(status_filter: Optional[str] = Query(None, alias="status"), db=Depends(get_db)):
    # Default to showing open alerts; allow explicit filtering.
    if status_filter == "open" or status_filter is None:
        items = list_open_alerts(db, limit=100)
    else:
        items = []
    return [
        {
            "id": a.id,
            "timestamp": a.timestamp.isoformat() if a.timestamp else None,
            "risk_score": a.risk_score,
            "alert_type": a.alert_type,
            "reason": a.reason,
            "status": a.status,
            "wifi_measurement_id": a.wifi_measurement_id,
        }
        for a in items
    ]


@router.post("/alerts")
def create_alert(payload: dict, db=Depends(get_db)):
    a = SecurityAlert(
        timestamp=_now(),
        risk_score=payload.get("risk_score", 50),
        alert_type=payload.get("alert_type", "unknown_network"),
        reason=payload.get("reason", "Review required."),
        status=payload.get("status", "open"),
        wifi_measurement_id=payload.get("wifi_measurement_id"),
    )
    created = insert_alert(db, a)
    return {
        "created": {
            "id": created.id,
            "risk_score": created.risk_score,
            "alert_type": created.alert_type,
            "reason": created.reason,
            "status": created.status,
        }
    }


@router.post("/alerts/{alert_id}/review")
def review_alert(alert_id: int, payload: AlertReviewIn, db=Depends(get_db)):
    # NOTE: list_open_alerts only returns open alerts; a dismissed alert
    # won't be found here. For a fuller implementation, add an all-alerts
    # query path. For the demo, open alerts are the only ones users review.
    found = None
    for a in list_open_alerts(db):
        if a.id == alert_id:
            found = a
            break
    if found is None:
        return {"error": "Alert not found"}
    found.status = payload.status
    return {"id": alert_id, "status": payload.status, "reason": found.reason}
