"""Automatic inference routes.

Every run is produced by `auto_inference` from live ESP32 readings and the
PC's Wi-Fi link; these routes only expose the latest run and its history.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from auto_inference import get_service
from storage import get_db, list_auto_predictions

router = APIRouter(prefix="/inference", tags=["inference"])


@router.get("/latest")
def latest() -> dict[str, Any]:
    """Latest automatic prediction for every model, with the signals behind it."""
    payload = get_service().latest()
    if payload is None:
        return {
            "ready": False,
            "status": "warming",
            "message": "Loading the model artifacts — the first run takes a few seconds.",
        }
    return payload


@router.post("/run")
def run_now() -> dict[str, Any]:
    """Force an immediate inference run."""
    return get_service().run("manual")


@router.get("/history")
def history(
    limit: int = Query(20, ge=1, le=200),
    db=Depends(get_db),
) -> dict[str, Any]:
    """Recent automatic runs, newest first."""
    return {"runs": list_auto_predictions(db, limit)}
