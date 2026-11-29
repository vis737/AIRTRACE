"""RuView real-time mapping API — the RuView map types, live from netsh.

Mounted at /api/ruview. Every response is derived from the running
`RuViewService` scan loop; nothing here is simulated.

Map types exposed (the same set RuView's own UI renders):

  * `signal_field`  — 20x20 floor grid (`generate_signal_field`)
  * `cartography`   — 20x4x20 voxel volume (`presence-cartography.js`)
  * `pipeline`      — motion / breathing / posture / quality / verdict
  * `devices`       — per-BSSID registry entries
  * `routers`       — device count per router (SSID)
"""

from __future__ import annotations

import asyncio
import json
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from lan_devices import discover_devices, sweep_network
from ruview.service import get_service, start_service

router = APIRouter(prefix="/ruview", tags=["ruview"])


def _service():
    return start_service()


@router.get("/status")
def status():
    svc = get_service()
    snap = svc.snapshot()
    return {
        "running": svc.running,
        "source": "netsh wlan (WiFi RSSI, no ESP32)",
        "tick": snap.get("tick", 0),
        "timestamp": snap.get("timestamp"),
        "scan_ms": snap.get("scan_ms"),
        "bssid_count": snap.get("bssid_count", 0),
        "pipeline_frames": svc.pipeline.frame_count,
        "error": snap.get("error"),
    }


@router.get("/latest")
def latest():
    """Full live snapshot: pipeline result + both maps + devices + routers."""
    return _service().snapshot()


@router.get("/state")
def state():
    """Pipeline result only (motion, breathing, posture, quality, verdict)."""
    return _service().snapshot().get("pipeline")


@router.get("/occupancy")
def occupancy():
    """20x20 signal field — the RuView occupancy grid map."""
    snap = _service().snapshot()
    field = snap.get("signal_field") or {}
    return {
        "grid_size": field.get("grid_size", [20, 1, 20]),
        "values": field.get("values", []),
        "timestamp": snap.get("timestamp"),
        "source": "WIFI_SCAN",
    }


@router.get("/cartography")
def cartography():
    """20x4x20 presence cartography voxels (presence-cartography.js)."""
    snap = _service().snapshot()
    return snap.get("cartography") or {}


@router.get("/devices")
def devices():
    """Per-BSSID registry entries plus device counts per router."""
    snap = _service().snapshot()
    return {
        "devices": snap.get("devices", []),
        "routers": snap.get("routers", []),
        "connected": snap.get("connected"),
        "bssid_count": snap.get("bssid_count", 0),
        "timestamp": snap.get("timestamp"),
    }


@router.get("/lan-devices")
def lan_devices(refresh: bool = Query(False, description="Bypass the 15 s cache")):
    """Devices on this PC's Wi-Fi network, with names where advertised."""
    return discover_devices(force=refresh)


@router.post("/lan-scan")
def lan_scan():
    """Ping the /24 to refresh the neighbour table, then list devices."""
    return sweep_network()


@router.get("/people")
def people():
    """Moving people derived from measured Wi-Fi perturbation.

    Each tracked BSSID with motion contributes one person track. Positions are
    illustrative floor coordinates that move only while motion is measured.
    """
    snap = _service().snapshot()
    return {
        "people": snap.get("people", []),
        "summary": snap.get("people_summary", {"count": 0, "moving": 0, "present": 0}),
        "motion": (snap.get("pipeline") or {}).get("motion"),
        "timestamp": snap.get("timestamp"),
    }


@router.get("/history")
def history(limit: int = Query(120, ge=1, le=240)):
    """Rolling motion/quality trace for the live sparkline."""
    svc = get_service()
    with svc._lock:  # noqa: SLF001 - intentional read of the trace buffer
        return {"points": list(svc.history)[-limit:]}


@router.post("/scan")
def force_scan():
    """Force one immediate scan tick (RuView runs the loop anyway)."""
    svc = start_service()
    try:
        snap = svc.tick()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"scan failed: {exc}") from exc
    return {
        "ok": True,
        "tick": snap.get("tick"),
        "bssid_count": snap.get("bssid_count"),
        "pipeline": snap.get("pipeline"),
    }


@router.post("/reset")
def reset():
    """Reset pipeline + registry state (e.g. after moving the PC)."""
    svc = get_service()
    svc.pipeline.reset()
    svc.registry.clear()
    svc.people.reset()
    with svc._lock:
        svc.history.clear()
    return {"ok": True, "reset": True}


@router.get("/stream")
async def stream():
    """Server-sent events: one `snapshot` message per scan tick (2 Hz)."""
    svc = start_service()

    async def event_source():
        queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        loop = asyncio.get_running_loop()

        def on_snapshot(snapshot: dict) -> None:
            def push() -> None:
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                queue.put_nowait(snapshot)

            loop.call_soon_threadsafe(push)

        unsubscribe = svc.subscribe(on_snapshot)
        try:
            # Immediate first frame so the client paints without waiting.
            yield f"event: snapshot\ndata: {json.dumps(svc.snapshot())}\n\n"
            while True:
                try:
                    snapshot = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: snapshot\ndata: {json.dumps(snapshot)}\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            unsubscribe()

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
