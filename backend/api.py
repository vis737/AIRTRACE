"""FastAPI application: one WebSocket at ~2 Hz, REST for everything else.

The dashboard is served from ``dashboard/`` as static files; there is no build
step and no external request at runtime.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import contracts, model_registry
from backend.config import PROJECT_ROOT, AppConfig, get_config
from backend.schemas import (
    AckRequest,
    ImpairmentRequest,
    ModeRequest,
    validate_snapshot,
)
from backend.serial_reader import SerialReader
from backend.simulator import SimulatedSource
from backend.state import RuntimeState

LOG = logging.getLogger("airtrace.api")
DASHBOARD_DIR = PROJECT_ROOT / "dashboard"
TICK_S = 0.02


def _utc_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Runtime:
    """Owns the source, the state and the broadcast loop."""

    def __init__(self, config: AppConfig, *, simulate: bool) -> None:
        self.config = config
        self.source = "simulated" if simulate else "live"
        self.state = RuntimeState(config, self.source)
        self.simulator: SimulatedSource | None = SimulatedSource(config) if simulate else None
        # Live mode reads the RX board; the simulator is never opened together with it.
        self.reader: SerialReader | None = SerialReader(config) if not simulate else None
        self._serial_task: asyncio.Task[None] | None = None
        self.clients: set[WebSocket] = set()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self.simulator is not None:
            self.state.set_authorized(self.simulator.authorized())
            # Demo heatmap from a simulated survey; labelled simulated everywhere.
            self.state.spatial.fit(self.simulator.survey())
            self.state.set_prediction(self.state.spatial.predict())
        if self.reader is not None:
            self._serial_task = asyncio.create_task(
                self.reader.run(self._ingest_serial), name="airtrace-serial"
            )
        self._task = asyncio.create_task(self._loop(), name="airtrace-loop")

    async def _ingest_serial(self, frames: list) -> None:
        self.state.ingest(frames, time.monotonic())

    async def stop(self) -> None:
        if self.reader is not None:
            self.reader.stop()
            if self._serial_task is not None:
                self._serial_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._serial_task
                self._serial_task = None
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        last = time.monotonic()
        next_send = last
        while True:
            await asyncio.sleep(TICK_S)
            now = time.monotonic()
            dt = min(max(now - last, 0.0), 0.25)
            last = now

            frames = self.simulator.advance(dt) if self.simulator else []
            self.state.ingest(frames, now)

            if self.simulator is not None:
                self.state.scenario = self.simulator.scenario_label
                self.state.impairment = self.simulator.impairment_label

            if now >= next_send:
                next_send = now + 1.0 / self.config.api.ws_hz
                self.state.tick(now, self.simulator.aps() if self.simulator else None)
                await self.broadcast()

    def payload(self) -> dict[str, Any]:
        now = time.monotonic()
        snapshot = self.state.snapshot(now, _utc_iso())
        # Validate what we send: a renamed key must fail here, not in the browser.
        validate_snapshot(snapshot)
        return snapshot

    async def broadcast(self) -> None:
        payload = json.dumps(self.payload())
        dead: list[WebSocket] = []
        for client in self.clients:
            try:
                await client.send_text(payload)
            except Exception:  # noqa: BLE001 - a closed socket is not an error
                dead.append(client)
        for client in dead:
            self.clients.discard(client)


def create_app(config: AppConfig | None = None, *, simulate: bool = False) -> FastAPI:
    settings = config or get_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        runtime = Runtime(settings, simulate=simulate)
        app.state.runtime = runtime
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    app = FastAPI(
        title="AirTrace",
        version="0.2.0",
        description=(
            f"Wireless environment mapping and security analysis. {contracts.POSITION_DISCLAIMER}"
        ),
        lifespan=lifespan,
    )

    def runtime_of(app: FastAPI) -> Runtime:
        runtime: Runtime | None = getattr(app.state, "runtime", None)
        if runtime is None:
            raise HTTPException(status_code=503, detail="runtime not started")
        return runtime

    @app.get("/api/config")
    def get_config_endpoint() -> dict[str, Any]:
        columns, rows = contracts.grid_dimensions(settings.room)
        zone_columns, zone_rows = contracts.zone_dimensions(settings.room)
        return {
            "room": settings.room.model_dump(),
            "tx": settings.tx.model_dump(),
            "rx": settings.rx.model_dump(),
            "grid": {
                "columns": columns,
                "rows": rows,
                "cells": contracts.cell_count(settings.room),
            },
            "zones": {
                "columns": zone_columns,
                "rows": zone_rows,
                "centres": contracts.zone_centres(settings.room),
            },
            "channel": settings.wifi.channel,
            "tx_rate_hz": settings.wifi.tx_rate_hz,
            "ws_hz": settings.api.ws_hz,
            "mode": runtime_of(app).state.mode,
            "source": runtime_of(app).source,
            "feature_version": contracts.FEATURE_VERSION,
            "schema_version": contracts.WS_SCHEMA_VERSION,
            "disclaimers": {
                "position": contracts.POSITION_DISCLAIMER,
                "security": contracts.SECURITY_DISCLAIMER,
            },
        }

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        runtime = runtime_of(app)
        now = time.monotonic()
        return runtime.state.snapshot(now, _utc_iso())["health"]

    @app.get("/api/aps")
    def aps() -> dict[str, Any]:
        runtime = runtime_of(app)
        return {"aps": runtime.state.aps, "count": len(runtime.state.aps)}

    @app.get("/api/alerts")
    def alerts() -> dict[str, Any]:
        runtime = runtime_of(app)
        return {
            "alerts": [alert.to_dict() for alert in runtime.state.alerts],
            "disclaimer": contracts.SECURITY_DISCLAIMER,
        }

    @app.post("/api/alerts/ack")
    def acknowledge(payload: AckRequest) -> dict[str, Any]:
        if not runtime_of(app).state.acknowledge(payload.id):
            raise HTTPException(status_code=404, detail="unknown alert id")
        return {"acknowledged": payload.id}

    @app.get("/api/history")
    def history() -> dict[str, Any]:
        runtime = runtime_of(app)
        return {"samples": runtime.state.history()}

    @app.get("/api/models")
    def models() -> dict[str, Any]:
        return model_registry.registry(settings)

    @app.post("/api/mode")
    def set_mode(payload: ModeRequest) -> dict[str, Any]:
        return {"mode": runtime_of(app).state.set_mode(payload.mode)}

    @app.post("/api/calibrate/empty")
    def calibrate() -> dict[str, Any]:
        runtime = runtime_of(app)
        runtime.state.presence.start_calibration(time.monotonic())
        return {
            "status": "calibrating",
            "seconds": settings.presence.baseline_seconds,
            "note": "keep the room empty until the dashboard reports calibrated",
        }

    @app.post("/api/survey/start")
    def survey_start() -> dict[str, Any]:
        runtime = runtime_of(app)
        cell = runtime.state.start_survey()
        return {"status": "recording", "cell_index": cell}

    @app.post("/api/survey/stop")
    def survey_stop() -> dict[str, Any]:
        runtime = runtime_of(app)
        result = runtime.state.stop_survey()
        if not result["cells"]:
            raise HTTPException(status_code=409, detail="no survey samples were recorded")
        return {"status": "fitted", **result}

    @app.post("/api/simulate/impairment")
    def force_impairment(payload: ImpairmentRequest) -> dict[str, Any]:
        runtime = runtime_of(app)
        if runtime.simulator is None:
            raise HTTPException(status_code=409, detail="impairment control needs --simulate")
        applied = runtime.simulator.force_impairment(payload.kind, payload.seconds)
        return {"impairment": applied, "seconds": payload.seconds}

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        runtime = runtime_of(app)
        await websocket.accept()
        runtime.clients.add(websocket)
        try:
            await websocket.send_text(json.dumps(runtime.payload()))
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            runtime.clients.discard(websocket)

    @app.get("/api/version")
    def version() -> JSONResponse:
        return JSONResponse({"name": "AirTrace", "schema_version": contracts.WS_SCHEMA_VERSION})

    if DASHBOARD_DIR.is_dir():
        app.mount("/", StaticFiles(directory=DASHBOARD_DIR, html=True), name="dashboard")
    else:  # pragma: no cover - the repository always ships a dashboard
        LOG.warning("dashboard directory missing: %s", DASHBOARD_DIR)

    return app
