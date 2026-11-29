"""AirTrace application entry point."""

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pathlib import Path

from api.router import api_router
from api.sense import set_realtime
from realtime import RealtimePoller
from storage import create_tables, purge_simulated, seed_if_empty

# Use the project-root airtrace.db (same as storage.py) so the server and
# the storage layer always read/write the same file.
DB_PATH = Path(__file__).resolve().parent.parent / "airtrace.db"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize SQLite schema + demo data once at startup
    import sqlite3
    conn = sqlite3.connect(str(DB_PATH))
    try:
        create_tables(conn)
        seed_if_empty(conn)
        removed = purge_simulated(conn)
        if removed:
            import logging as _l
            _l.getLogger('airtrace').info('purged %s simulated rows', removed)
    finally:
        conn.close()

    # Start the real-time Wi-Fi RSSI poller if the operator asked for it.
    # This is a PC-only feature: it polls the local Wi-Fi adapter via netsh.
    enable_realtime = os.environ.get("AIRTRACE_REALTIME", "0") == "1" or os.environ.get("AIRTRACE_REALTIME", "").lower() in ("1", "true", "yes")
    if enable_realtime:
        poller = RealtimePoller(
            db_path=DB_PATH,
            room_id="This PC",
            interval_seconds=1.0,
        )
        poller.start()
        set_realtime(poller)
        app.state.realtime_poller = poller
        import logging
        logging.getLogger("airtrace").info("Realtime poller running: AIRTRACE_REALTIME=1")
    else:
        app.state.realtime_poller = None

    # RuView live sensing: real netsh multi-BSSID scan loop (2 Hz).
    from ruview.service import start_service
    try:
        app.state.ruview = start_service()
        import logging
        logging.getLogger("airtrace").info("RuView live sensing started (netsh, no simulation)")
    except Exception:  # noqa: BLE001
        app.state.ruview = None
        import logging
        logging.getLogger("airtrace").exception("RuView sensing failed to start")

    # Automatic inference: all models run from live ESP32 + Wi-Fi link data.
    from auto_inference import get_service as get_inference_service
    app.state.inference = get_inference_service()
    app.state.inference.start()

    yield

    inference = getattr(app.state, "inference", None)
    if inference is not None:
        inference.stop()

    ruview = getattr(app.state, "ruview", None)
    if ruview is not None:
        ruview.stop()

    poller = getattr(app.state, "realtime_poller", None)
    if poller is not None:
        poller.stop()
        set_realtime(None)


app = FastAPI(
    title="AirTrace API",
    description="Wireless coverage mapping, defensive security review, and Wi-Fi sensing.",
    version="1.0.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:5174", "http://127.0.0.1:5174"],
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(api_router, prefix="/api")


@app.get("/")
async def root():
    return {"message": "AirTrace API is running", "docs": "/docs"}


@app.get("/api/health")
async def health_check():
    return {"status": "healthy", "service": "airtrace", "realtime": app.state.realtime_poller is not None}
