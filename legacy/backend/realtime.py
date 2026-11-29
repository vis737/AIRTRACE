"""Real-time Wi-Fi RSSI polling for the operator's connected router.

On Windows this reads the live signal from the PC's Wi-Fi interface via
`netsh wlan show interfaces` and inserts a real RSSI measurement every
poll interval into the database under the PC's currently connected router.
This is what drives the "My Connected Router" panel on the frontend.

A PC-only adaptation of the RuView sensing loop: the real-time RSSI
stream is accumulated, then RuView's feature_extractor.py + classifier.py
pipeline (in services_ml.py) is run on the last 30 s of readings to
produce presence / motion / spectral features shown in the panel.

This is intentionally single-PC: it polls the local adapter. It does not
support ESP32 / Raspberry Pi collectors.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
from datetime import datetime, timezone
from typing import Optional

from storage import (
    ActiveRouter,
    WifiMeasurement,
    clear_active_router,
    get_active_router,
    insert_measurement,
    latest_measurement,
    latest_measurement_for_router,
    set_active_router,
)

logger = logging.getLogger("airtrace.realtime")


# ---------------------------------------------------------------------------
# Read live Wi-Fi interface state with netsh
# ---------------------------------------------------------------------------

WIFI_INTERFACE_RE = re.compile(
    r"^\s*Name\s*:\s*(.+)$", re.MULTILINE
)
SSID_RE = re.compile(
    r"^\s*SSID\s*:\s*(.+)$", re.MULTILINE
)
BSSID_RE = re.compile(
    r"^\s*AP BSSID\s*:\s*([0-9a-fA-F:]{14,})$", re.MULTILINE
)
BAND_RE = re.compile(
    r"^\s*Band\s*:\s*(.+)$", re.MULTILINE
)
CHANNEL_RE = re.compile(
    r"^\s*Channel\s*:\s*(.+)$", re.MULTILINE
)
SIGNAL_PCT_RE = re.compile(
    r"^\s*Signal\s*:\s*([0-9]+)\s*%\s*$", re.MULTILINE
)


def parse_netsh_wlan() -> Optional[dict]:
    """Return the PC's currently connected Wi-Fi interface info, or None.

    Output shape:
        {"interface": ..., "ssid": ..., "bssid": ..., "band": ...,
         "channel": ..., "signal_pct": ...}
    """
    try:
        completed = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if completed.returncode != 0:
            logger.debug("netsh wlan failed: %s", completed.stderr.strip())
            return None
        text = completed.stdout or ""
    except Exception as exc:  # noqa: BLE001
        logger.debug("netsh wlan error: %s", exc)
        return None

    m = WIFI_INTERFACE_RE.search(text)
    if not m:
        return None

    interface = m.group(1).strip()
    ssid_m = SSID_RE.search(text)
    ssid = ssid_m.group(1).strip() if ssid_m else None
    bssid_m = BSSID_RE.search(text)
    bssid = bssid_m.group(1).strip().lower() if bssid_m else None
    band_m = BAND_RE.search(text)
    band = band_m.group(1).strip() if band_m else None
    channel_m = CHANNEL_RE.search(text)
    channel = None
    if channel_m:
        try:
            channel = int(channel_m.group(1).strip())
        except ValueError:
            channel = None
    signal_m = SIGNAL_PCT_RE.search(text)
    signal_pct = int(signal_m.group(1)) if signal_m else None

    if not ssid and not bssid:
        return None

    return {
        "interface": interface,
        "ssid": ssid,
        "bssid": bssid,
        "band": band,
        "channel": channel,
        "signal_pct": signal_pct,
    }


def rssi_from_signal_pct(signal_pct: Optional[int]) -> Optional[float]:
    """Rough RSSI estimate from Windows % signal bars.

    Windows reports 0-100%. Convert to an approximate dBm range.
    This is a guess, not a calibrated value: commodity Windows doesn't
    expose the raw RSSI dBm from netsh. Treat it as a relative indicator
    consistent with the RuView pipeline's variance-based presence logic.
    """
    if signal_pct is None:
        return None
    clamped = max(0, min(100, signal_pct))
    # 100% -> ~-35 dBm, 0% -> ~-95 dBm, linear in between
    return round(-95 + (clamped / 100.0) * 60, 1)


# ---------------------------------------------------------------------------
# Insert a real-time reading for the PC's connected router
# ---------------------------------------------------------------------------

def poll_and_insert(conn, room_id: str = "This PC", source: str = "real_time") -> Optional[dict]:
    """Read the PC's Wi-Fi state, insert a measurement, return the reading.

    If no router is tracked yet, this also auto-sets the PC's connected
    router as the active_router so the frontend panel picks it up.
    """
    info = parse_netsh_wlan()
    if not info:
        return None

    rssi = rssi_from_signal_pct(info["signal_pct"])
    ssid = info["ssid"]
    bssid = info["bssid"]
    channel = info["channel"]
    band = info["band"]

    # Auto-set the tracked router from the PC's actual connection.
    old = get_active_router(conn)
    if (not old
            or old.ssid != ssid
            or old.bssid != bssid
            or old.channel != channel
            or old.band != band):
        ar = ActiveRouter(
            ssid=ssid,
            bssid=bssid,
            channel=channel,
            band=band,
        )
        set_active_router(conn, ar)
        logger.info("Auto-tracked PC router: %s / %s", ssid, bssid)

    m = WifiMeasurement(
        room_id=room_id,
        x_coordinate=0.0,
        y_coordinate=0.0,
        ssid=ssid,
        bssid=bssid,
        rssi=rssi if rssi is not None else -70.0,
        channel=channel,
        band=band,
        security=None,
        source=source,
    )
    created = insert_measurement(conn, m)
    return {
        "ssid": ssid,
        "bssid": bssid,
        "rssi": rssi,
        "channel": channel,
        "band": band,
        "signal_pct": info["signal_pct"],
        "inserted_at": created.timestamp.isoformat() if created and created.timestamp else None,
        "interface": info["interface"],
    }


def latest_reading_for_device(conn, ssid: Optional[str] = None, bssid: Optional[str] = None) -> Optional[dict]:
    """Return the latest measurement for a specific device (by SSID/BSSID).

    Shape: {"ssid": ..., "bssid": ..., "rssi": ..., "channel": ..., "band": ...,
            "signal_pct": ..., "inserted_at": ..., "source": ...}
    """
    row = latest_measurement_for_router(conn, ssid=ssid, bssid=bssid)
    if not row:
        return None
    return {
        "ssid": row.ssid,
        "bssid": row.bssid,
        "rssi": row.rssi,
        "channel": row.channel,
        "band": row.band,
        "signal_pct": None,
        "inserted_at": row.timestamp.isoformat() if row.timestamp else None,
        "source": row.source,
    }


# ---------------------------------------------------------------------------
# Background polling loop
# ---------------------------------------------------------------------------

class RealtimePoller:
    """Single background thread that polls the PC's Wi-Fi and writes to DB.

    Used as a module-level singleton by main.py's lifespan so the poller
    stays alive for the server's lifetime and is torn down cleanly on
    shutdown.
    """

    def __init__(self, db_path, room_id: str = "This PC",
                 interval_seconds: float = 1.0):
        self._db_path = db_path
        self._room_id = room_id
        self._interval = interval_seconds
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._last_reading: Optional[dict] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="airtrace-realtime",
            daemon=True,
        )
        self._thread.start()
        logger.info("Realtime Wi-Fi poller started (%.1fs interval)", self._interval)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5.0)
            self._thread = None
        logger.info("Realtime Wi-Fi poller stopped")

    @property
    def last_reading(self) -> Optional[dict]:
        return self._last_reading

    def _run(self) -> None:
        # Import here so the lifespan import of storage does not pull this
        # module in before sqlite3 is ready.
        import sqlite3

        while not self._stop.is_set():
            conn = sqlite3.connect(str(self._db_path))
            try:
                reading = poll_and_insert(
                    conn,
                    room_id=self._room_id,
                    source="real_time",
                )
                if reading is not None:
                    self._last_reading = reading
                    logger.debug(
                        "Realtime poll: %s rssi=%.1f pct=%s",
                        reading.get("ssid"),
                        reading.get("rssi"),
                        reading.get("signal_pct"),
                    )
            except Exception as exc:  # noqa: BLE001
                logger.exception("Realtime poll error")
            finally:
                conn.close()

            self._stop.wait(self._interval)
