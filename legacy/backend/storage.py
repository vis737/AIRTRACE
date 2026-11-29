"""
Pure-sqlite3 data layer for AirTrace.

Replaces the SQLAlchemy models/base.py layer so the backend can run on
machines where the SQLAlchemy C extension is blocked by Application Control.
All existing Pydantic schemas, route shapes, and business logic are preserved.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator, Optional

from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
DB_PATH = HERE.parent / "airtrace.db"


# ------------------------------------------------------------------
# Pydantic models (kept identical in shape to the SQLAlchemy versions)
# ------------------------------------------------------------------


class WifiMeasurement(BaseModel):
    id: Optional[int] = None
    timestamp: Optional[datetime] = None
    room_id: str
    x_coordinate: float
    y_coordinate: float
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    rssi: float
    channel: Optional[int] = None
    band: Optional[str] = None
    security: Optional[str] = None
    source: Optional[str] = None


class AuthorizedNetwork(BaseModel):
    id: Optional[int] = None
    ssid: str
    bssid: Optional[str] = None
    security: Optional[str] = None
    expected_channel: Optional[int] = None
    expected_config: Optional[str] = None
    is_active: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SecurityAlert(BaseModel):
    id: Optional[int] = None
    timestamp: Optional[datetime] = None
    risk_score: int
    alert_type: str
    reason: str
    status: Optional[str] = "open"
    wifi_measurement_id: Optional[int] = None


class SensingData(BaseModel):
    id: Optional[int] = None
    timestamp: Optional[datetime] = None
    presence: Optional[str] = None
    movement_level: Optional[str] = None
    confidence: Optional[int] = None
    source: str = "SIMULATION"
    features: Optional[dict[str, Any]] = None
    wifi_measurement_id: Optional[int] = None


class SystemSession(BaseModel):
    id: Optional[int] = None
    name: Optional[str] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    description: Optional[str] = None
    created_at: Optional[datetime] = None


class ActiveRouter(BaseModel):
    """The router the operator is currently tracking for sensing.

    Stored in the active_router table so the operator can mark which
    of the observed routers is 'my connected router' for live tracking.
    """
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    channel: Optional[int] = None
    band: Optional[str] = None
    updated_at: Optional[datetime] = None


class Esp32Device(BaseModel):
    """An ESP32 collector placed at a known position in the room.

    Each device posts its own measured RSSI to /api/esp32/ingest with its
    device_key. Readings are stored as normal wifi_measurements at the
    device's coordinates, so the coverage map is built from real sensors.
    """
    id: Optional[int] = None
    name: str
    device_key: str
    x_coordinate: float
    y_coordinate: float
    room_id: Optional[str] = None
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    notes: Optional[str] = None
    created_at: Optional[datetime] = None
    last_seen: Optional[datetime] = None
    last_rssi: Optional[float] = None
    reading_count: int = 0


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _iso_to_datetime(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    s = str(value)
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _datetime_to_iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _features_to_json(features: Optional[dict[str, Any]]) -> Optional[str]:
    if features is None:
        return None
    return json.dumps(features)


def _json_to_features(value: Any) -> Optional[dict[str, Any]]:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value)
    except Exception:
        return None


def _ensure_row_factory(conn: sqlite3.Connection) -> None:
    """Set row_factory on a connection if it hasn't been set yet.

    This guards against callers (e.g. main.py lifespan) that create a
    raw sqlite3.Connection without setting row_factory, which would
    cause row_to_* helpers to receive plain tuples instead of Row objects.
    """
    if conn.row_factory is None:
        conn.row_factory = sqlite3.Row


# ------------------------------------------------------------------
# Dependency: per-request sqlite3 connection
# ------------------------------------------------------------------


def get_db() -> Generator[sqlite3.Connection, None, None]:
    """FastAPI dependency: yield a per-request sqlite3 connection.

    Uses check_same_thread=False so the connection can be used across
    the async threadpool that FastAPI runs sync endpoints in.
    """
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
    finally:
        conn.close()


def connect_readonly() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ------------------------------------------------------------------
# Schema creation
# ------------------------------------------------------------------


def create_tables(conn: sqlite3.Connection) -> None:
    _ensure_row_factory(conn)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS wifi_measurements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            room_id TEXT NOT NULL,
            x_coordinate REAL NOT NULL,
            y_coordinate REAL NOT NULL,
            ssid TEXT,
            bssid TEXT,
            rssi REAL NOT NULL,
            channel INTEGER,
            band TEXT,
            security TEXT,
            source TEXT
        );

        CREATE TABLE IF NOT EXISTS authorized_networks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ssid TEXT NOT NULL UNIQUE,
            bssid TEXT,
            security TEXT,
            expected_channel INTEGER,
            expected_config TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT,
            updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS security_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            risk_score INTEGER NOT NULL,
            alert_type TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT DEFAULT 'open',
            wifi_measurement_id INTEGER REFERENCES wifi_measurements(id)
        );

        CREATE TABLE IF NOT EXISTS sensing_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            presence TEXT,
            movement_level TEXT,
            confidence INTEGER,
            source TEXT NOT NULL DEFAULT 'SIMULATION',
            features TEXT,
            wifi_measurement_id INTEGER REFERENCES wifi_measurements(id)
        );

        CREATE TABLE IF NOT EXISTS system_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            start_time TEXT,
            end_time TEXT,
            description TEXT,
            created_at TEXT
        );

        CREATE TABLE IF NOT EXISTS active_router (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS auto_predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            reason TEXT,
            signal TEXT,
            results TEXT
        );

        CREATE TABLE IF NOT EXISTS esp32_devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            device_key TEXT NOT NULL UNIQUE,
            x_coordinate REAL NOT NULL,
            y_coordinate REAL NOT NULL,
            room_id TEXT,
            ssid TEXT,
            bssid TEXT,
            notes TEXT,
            created_at TEXT,
            last_seen TEXT,
            last_rssi REAL,
            reading_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_measurements_room ON wifi_measurements(room_id);
        CREATE INDEX IF NOT EXISTS idx_measurements_timestamp ON wifi_measurements(timestamp);
        CREATE INDEX IF NOT EXISTS idx_alerts_status ON security_alerts(status);
        CREATE INDEX IF NOT EXISTS idx_sensing_timestamp ON sensing_data(timestamp);
        CREATE INDEX IF NOT EXISTS idx_auto_predictions_timestamp ON auto_predictions(timestamp);
    """)


# ------------------------------------------------------------------
# Row -> model helpers
# ------------------------------------------------------------------


def row_to_measurement(row: sqlite3.Row) -> WifiMeasurement:
    return WifiMeasurement(
        id=row["id"],
        timestamp=_iso_to_datetime(row["timestamp"]),
        room_id=row["room_id"],
        x_coordinate=row["x_coordinate"],
        y_coordinate=row["y_coordinate"],
        ssid=row["ssid"],
        bssid=row["bssid"],
        rssi=row["rssi"],
        channel=row["channel"],
        band=row["band"],
        security=row["security"],
        source=row["source"],
    )


def row_to_authorized(row: sqlite3.Row) -> AuthorizedNetwork:
    return AuthorizedNetwork(
        id=row["id"],
        ssid=row["ssid"],
        bssid=row["bssid"],
        security=row["security"],
        expected_channel=row["expected_channel"],
        expected_config=row["expected_config"],
        is_active=bool(row["is_active"]),
        created_at=_iso_to_datetime(row["created_at"]),
        updated_at=_iso_to_datetime(row["updated_at"]),
    )


def row_to_alert(row: sqlite3.Row) -> SecurityAlert:
    return SecurityAlert(
        id=row["id"],
        timestamp=_iso_to_datetime(row["timestamp"]),
        risk_score=row["risk_score"],
        alert_type=row["alert_type"],
        reason=row["reason"],
        status=row["status"],
        wifi_measurement_id=row["wifi_measurement_id"],
    )


def row_to_sensing(row: sqlite3.Row) -> SensingData:
    return SensingData(
        id=row["id"],
        timestamp=_iso_to_datetime(row["timestamp"]),
        presence=row["presence"],
        movement_level=row["movement_level"],
        confidence=row["confidence"],
        source=row["source"],
        features=_json_to_features(row["features"]),
        wifi_measurement_id=row["wifi_measurement_id"],
    )


# ------------------------------------------------------------------
# measurement queries
# ------------------------------------------------------------------


def list_measurements(
    conn: sqlite3.Connection,
    room_id: Optional[str] = None,
    source: Optional[str] = None,
    min_rssi: Optional[float] = None,
    max_rssi: Optional[float] = None,
    limit: int = 200,
) -> list[WifiMeasurement]:
    _ensure_row_factory(conn)
    conditions: list[str] = []
    params: list[Any] = []
    if room_id:
        conditions.append("room_id = ?")
        params.append(room_id)
    if source:
        conditions.append("source = ?")
        params.append(source)
    if min_rssi is not None:
        conditions.append("rssi >= ?")
        params.append(min_rssi)
    if max_rssi is not None:
        conditions.append("rssi <= ?")
        params.append(max_rssi)
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    sql = f"SELECT * FROM wifi_measurements{where} ORDER BY id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [row_to_measurement(r) for r in rows]


def count_measurements(conn: sqlite3.Connection, room_id: Optional[str] = None) -> int:
    _ensure_row_factory(conn)
    sql = "SELECT COUNT(*) FROM wifi_measurements"
    params: list[Any] = []
    if room_id:
        sql += " WHERE room_id = ?"
        params.append(room_id)
    row = conn.execute(sql, params).fetchone()
    return int(row[0])


def avg_rssi(conn: sqlite3.Connection, room_id: Optional[str] = None) -> Optional[float]:
    _ensure_row_factory(conn)
    sql = "SELECT AVG(rssi) FROM wifi_measurements"
    params: list[Any] = []
    if room_id:
        sql += " WHERE room_id = ?"
        params.append(room_id)
    row = conn.execute(sql, params).fetchone()
    v = row[0]
    return float(v) if v is not None else None


def insert_measurement(conn: sqlite3.Connection, m: WifiMeasurement) -> WifiMeasurement:
    _ensure_row_factory(conn)
    now = _now_iso() if m.timestamp is None else _datetime_to_iso(m.timestamp)
    cur = conn.execute(
        """INSERT INTO wifi_measurements
            (timestamp, room_id, x_coordinate, y_coordinate, ssid, bssid, rssi, channel, band, security, source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            now,
            m.room_id,
            m.x_coordinate,
            m.y_coordinate,
            m.ssid,
            m.bssid,
            m.rssi,
            m.channel,
            m.band,
            m.security,
            m.source,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM wifi_measurements WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_measurement(row)


def latest_measurement(conn: sqlite3.Connection) -> Optional[WifiMeasurement]:
    _ensure_row_factory(conn)
    row = conn.execute("SELECT * FROM wifi_measurements ORDER BY id DESC LIMIT 1").fetchone()
    return row_to_measurement(row) if row else None


# ------------------------------------------------------------------
# authorized network queries
# ------------------------------------------------------------------


def list_authorized(conn: sqlite3.Connection, active_only: bool = True) -> list[AuthorizedNetwork]:
    _ensure_row_factory(conn)
    sql = "SELECT * FROM authorized_networks"
    params: list[Any] = []
    if active_only:
        sql += " WHERE is_active = 1"
    rows = conn.execute(sql, params).fetchall()
    return [row_to_authorized(r) for r in rows]


def count_authorized_active(conn: sqlite3.Connection) -> int:
    _ensure_row_factory(conn)
    row = conn.execute("SELECT COUNT(*) FROM authorized_networks WHERE is_active = 1").fetchone()
    return int(row[0])


def insert_authorized(conn: sqlite3.Connection, n: AuthorizedNetwork) -> AuthorizedNetwork:
    _ensure_row_factory(conn)
    now = _now_iso()
    cur = conn.execute(
        """INSERT INTO authorized_networks
            (ssid, bssid, security, expected_channel, expected_config, is_active, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?)""",
        (
            n.ssid,
            n.bssid,
            n.security,
            n.expected_channel,
            n.expected_config,
            int(n.is_active),
            now,
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM authorized_networks WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_authorized(row)


# ------------------------------------------------------------------
# alert queries
# ------------------------------------------------------------------


def list_open_alerts(conn: sqlite3.Connection, limit: int = 5) -> list[SecurityAlert]:
    _ensure_row_factory(conn)
    rows = conn.execute(
        "SELECT * FROM security_alerts WHERE status = 'open' ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [row_to_alert(r) for r in rows]


def insert_alert(conn: sqlite3.Connection, a: SecurityAlert) -> SecurityAlert:
    _ensure_row_factory(conn)
    ts = _now_iso() if a.timestamp is None else _datetime_to_iso(a.timestamp)
    cur = conn.execute(
        """INSERT INTO security_alerts
            (timestamp, risk_score, alert_type, reason, status, wifi_measurement_id)
            VALUES (?,?,?,?,?,?)""",
        (
            ts,
            a.risk_score,
            a.alert_type,
            a.reason,
            a.status,
            a.wifi_measurement_id,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM security_alerts WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_alert(row)


# ------------------------------------------------------------------
# sensing queries
# ------------------------------------------------------------------


def latest_sensing(conn: sqlite3.Connection) -> Optional[SensingData]:
    _ensure_row_factory(conn)
    row = conn.execute("SELECT * FROM sensing_data ORDER BY id DESC LIMIT 1").fetchone()
    return row_to_sensing(row) if row else None


def list_sensing(conn: sqlite3.Connection, limit: int = 200) -> list[SensingData]:
    _ensure_row_factory(conn)
    rows = conn.execute("SELECT * FROM sensing_data ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [row_to_sensing(r) for r in rows]


def insert_sensing(conn: sqlite3.Connection, s: SensingData) -> SensingData:
    _ensure_row_factory(conn)
    ts = _now_iso() if s.timestamp is None else _datetime_to_iso(s.timestamp)
    cur = conn.execute(
        """INSERT INTO sensing_data
            (timestamp, presence, movement_level, confidence, source, features, wifi_measurement_id)
            VALUES (?,?,?,?,?,?,?)""",
        (
            ts,
            s.presence,
            s.movement_level,
            s.confidence,
            s.source,
            _features_to_json(s.features),
            s.wifi_measurement_id,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM sensing_data WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_sensing(row)


# ------------------------------------------------------------------
# Active router (operator's connected / tracked router)
# ------------------------------------------------------------------


def set_active_router(conn: sqlite3.Connection, ar: ActiveRouter) -> ActiveRouter:
    """Store the operator's currently connected / tracked router."""
    _ensure_row_factory(conn)
    now = _now_iso()
    value = json.dumps({
        "ssid": ar.ssid,
        "bssid": ar.bssid,
        "channel": ar.channel,
        "band": ar.band,
        "updated_at": now,
    })
    conn.execute("INSERT OR REPLACE INTO active_router (key, value) VALUES (?, ?)", ("connected_router", value))
    conn.commit()
    return ar


def get_active_router(conn: sqlite3.Connection) -> Optional[ActiveRouter]:
    """Return the operator's currently tracked router, if one is set."""
    _ensure_row_factory(conn)
    row = conn.execute("SELECT value FROM active_router WHERE key = ?", ("connected_router",)).fetchone()
    if not row or not row["value"]:
        return None
    try:
        d = json.loads(row["value"])
    except Exception:
        return None
    return ActiveRouter(
        ssid=d.get("ssid"),
        bssid=d.get("bssid"),
        channel=d.get("channel"),
        band=d.get("band"),
        updated_at=_iso_to_datetime(d.get("updated_at")),
    )


def clear_active_router(conn: sqlite3.Connection) -> None:
    _ensure_row_factory(conn)
    conn.execute("DELETE FROM active_router WHERE key = ?", ("connected_router",))
    conn.commit()


def list_measurements_for_router(
    conn: sqlite3.Connection,
    ssid: Optional[str] = None,
    bssid: Optional[str] = None,
    limit: int = 1000,
) -> list[WifiMeasurement]:
    """Measurements matching a specific router (by SSID and/or BSSID)."""
    _ensure_row_factory(conn)
    conditions: list[str] = []
    params: list[Any] = []
    if ssid:
        conditions.append("(ssid = ? OR ssid IS NULL)")
        params.append(ssid)
    if bssid:
        conditions.append("(bssid = ? OR bssid IS NULL)")
        params.append(bssid)
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    sql = f"SELECT * FROM wifi_measurements{where} ORDER BY id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [row_to_measurement(r) for r in rows]


def latest_measurement_for_router(conn: sqlite3.Connection, ssid: Optional[str] = None, bssid: Optional[str] = None) -> Optional[WifiMeasurement]:
    _ensure_row_factory(conn)
    conditions: list[str] = []
    params: list[Any] = []
    if ssid:
        conditions.append("(ssid = ? OR ssid IS NULL)")
        params.append(ssid)
    if bssid:
        conditions.append("(bssid = ? OR bssid IS NULL)")
        params.append(bssid)
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    sql = f"SELECT * FROM wifi_measurements{where} ORDER BY id DESC LIMIT 1"
    row = conn.execute(sql, params).fetchone()
    return row_to_measurement(row) if row else None


# ------------------------------------------------------------------
# Automatic inference history
# ------------------------------------------------------------------


def insert_auto_prediction(
    conn: sqlite3.Connection,
    timestamp: str,
    reason: str,
    signal: str,
    results: str,
    keep: int = 500,
) -> int:
    """Store one automatic inference run and prune old rows."""
    _ensure_row_factory(conn)
    cur = conn.execute(
        "INSERT INTO auto_predictions (timestamp, reason, signal, results) VALUES (?,?,?,?)",
        (timestamp, reason, signal, results),
    )
    conn.execute(
        "DELETE FROM auto_predictions WHERE id NOT IN "
        "(SELECT id FROM auto_predictions ORDER BY id DESC LIMIT ?)",
        (keep,),
    )
    conn.commit()
    return int(cur.lastrowid or 0)


def list_auto_predictions(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    _ensure_row_factory(conn)
    rows = conn.execute(
        "SELECT * FROM auto_predictions ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            signal = json.loads(row["signal"]) if row["signal"] else None
        except Exception:
            signal = None
        try:
            results = json.loads(row["results"]) if row["results"] else None
        except Exception:
            results = None
        out.append(
            {
                "id": row["id"],
                "timestamp": row["timestamp"],
                "reason": row["reason"],
                "signal": signal,
                "models": results,
            }
        )
    return out


def recent_measurements_since(
    conn: sqlite3.Connection,
    since_iso: str,
    source_prefix: Optional[str] = None,
    limit: int = 4000,
) -> list[WifiMeasurement]:
    """Measurements newer than `since_iso`, optionally for one source prefix."""
    _ensure_row_factory(conn)
    sql = "SELECT * FROM wifi_measurements WHERE timestamp >= ?"
    params: list[Any] = [since_iso]
    if source_prefix:
        sql += " AND source LIKE ?"
        params.append(f"{source_prefix}%")
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [row_to_measurement(r) for r in rows]


# ------------------------------------------------------------------
# ESP32 collectors
# ------------------------------------------------------------------


def row_to_esp32(row: sqlite3.Row) -> Esp32Device:
    return Esp32Device(
        id=row["id"],
        name=row["name"],
        device_key=row["device_key"],
        x_coordinate=row["x_coordinate"],
        y_coordinate=row["y_coordinate"],
        room_id=row["room_id"],
        ssid=row["ssid"],
        bssid=row["bssid"],
        notes=row["notes"],
        created_at=_iso_to_datetime(row["created_at"]),
        last_seen=_iso_to_datetime(row["last_seen"]),
        last_rssi=row["last_rssi"],
        reading_count=int(row["reading_count"] or 0),
    )


def list_esp32_devices(conn: sqlite3.Connection) -> list[Esp32Device]:
    _ensure_row_factory(conn)
    rows = conn.execute("SELECT * FROM esp32_devices ORDER BY id ASC").fetchall()
    return [row_to_esp32(r) for r in rows]


def get_esp32_device(
    conn: sqlite3.Connection,
    device_id: Optional[int] = None,
    device_key: Optional[str] = None,
) -> Optional[Esp32Device]:
    _ensure_row_factory(conn)
    if device_key:
        row = conn.execute("SELECT * FROM esp32_devices WHERE device_key = ?", (device_key,)).fetchone()
    elif device_id is not None:
        row = conn.execute("SELECT * FROM esp32_devices WHERE id = ?", (device_id,)).fetchone()
    else:
        return None
    return row_to_esp32(row) if row else None


def insert_esp32_device(conn: sqlite3.Connection, d: Esp32Device) -> Esp32Device:
    _ensure_row_factory(conn)
    now = _now_iso()
    cur = conn.execute(
        """INSERT INTO esp32_devices
            (name, device_key, x_coordinate, y_coordinate, room_id, ssid, bssid, notes, created_at, last_seen, last_rssi, reading_count)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            d.name,
            d.device_key,
            d.x_coordinate,
            d.y_coordinate,
            d.room_id,
            d.ssid,
            d.bssid,
            d.notes,
            now,
            None,
            None,
            0,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM esp32_devices WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_esp32(row)


def update_esp32_reading(
    conn: sqlite3.Connection,
    device_key: str,
    rssi: float,
    seen_at: Optional[datetime] = None,
) -> None:
    _ensure_row_factory(conn)
    conn.execute(
        """UPDATE esp32_devices
            SET last_seen = ?, last_rssi = ?, reading_count = reading_count + 1
            WHERE device_key = ?""",
        (_datetime_to_iso(seen_at) or _now_iso(), rssi, device_key),
    )
    conn.commit()


def delete_esp32_device(conn: sqlite3.Connection, device_id: int) -> bool:
    _ensure_row_factory(conn)
    cur = conn.execute("DELETE FROM esp32_devices WHERE id = ?", (device_id,))
    conn.commit()
    return bool(cur.rowcount)


# ------------------------------------------------------------------
# Seed
# ------------------------------------------------------------------


def seed_if_empty(conn: sqlite3.Connection) -> None:
    """No seeding. AIRTRACE runs on real Wi-Fi data only.

    Earlier versions inserted a synthetic 13x9 survey of the two demo networks
    (AIRTRACE_LAB / CAMPUS_WIFI) plus a fake sensing row and alert. That data
    was indistinguishable from real measurements once loaded, so it is now
    removed: every measurement, sensing row and alert on the dashboard comes
    from a real `netsh` scan or a real survey import.
    """
    _ensure_row_factory(conn)
    return


_SIM_SOURCES = ("simulated", "simulation", "sim", "demo", "mock", "synthetic")


def purge_simulated(conn: sqlite3.Connection) -> int:
    """Delete every row that originated from the old simulation/demo path.

    Returns the number of rows removed. Idempotent: safe to call at startup.
    """
    _ensure_row_factory(conn)
    placeholders = ", ".join("?" for _ in _SIM_SOURCES)
    removed = 0

    cur = conn.execute(
        f"DELETE FROM wifi_measurements WHERE lower(coalesce(source, '')) IN ({placeholders})",
        _SIM_SOURCES,
    )
    removed += cur.rowcount or 0

    cur = conn.execute(
        f"DELETE FROM sensing_data WHERE lower(coalesce(source, '')) IN ({placeholders})",
        _SIM_SOURCES,
    )
    removed += cur.rowcount or 0

    cur = conn.execute(
        "DELETE FROM security_alerts WHERE wifi_measurement_id IS NOT NULL "
        "AND wifi_measurement_id NOT IN (SELECT id FROM wifi_measurements)"
    )
    removed += cur.rowcount or 0

    # The old demo pinned a fake connected router; only clear it when that
    # exact seeded BSSID is still what is stored.
    # `active_router` is a key/value table, so match on the serialised value.
    conn.execute(
        "DELETE FROM active_router WHERE value LIKE '%A4:2B:8C:10:22:01%' "
        "OR value LIKE '%A4:2B:8C:10:22:02%' "
        "OR value LIKE '%a4:2b:8c:10:22:01%' "
        "OR value LIKE '%a4:2b:8c:10:22:02%'"
    )

    conn.commit()
    return removed
