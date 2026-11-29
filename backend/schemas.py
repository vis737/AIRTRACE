"""The WebSocket payload, as a validated model.

The dashboard and the backend share one shape; tests validate every snapshot the
simulator emits against it, so a renamed key breaks the suite instead of the UI.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LinkPayload(_Strict):
    rssi: float | None
    pps: float
    loss_pct: float
    channel: int
    age_ms: float


class PresencePayload(_Strict):
    present: bool
    motion_score: int = Field(ge=0, le=100)


class ActivityPayload(_Strict):
    label: str | None
    status: Literal["ok", "unavailable", "low_confidence"]
    reason: str | None = None


class PositionPayload(_Strict):
    x: float
    y: float
    zone: str
    confidence: float = Field(ge=0, le=1)
    experimental: bool


class HeatmapPayload(_Strict):
    cells: list[list[float]]
    confidence: list[list[float]]
    measured: list[list[bool]]
    dead_zones: list[dict]
    method: str
    cell_size_m: float


class ApPayload(_Strict):
    ssid: str | None
    bssid: str
    channel: int
    security: str
    rssi: int
    first_seen: str
    last_seen: str


class AlertPayload(_Strict):
    id: str
    severity: Literal["info", "low", "medium", "high"]
    rule: str
    evidence: str
    bssid: str
    first_seen: str
    last_seen: str
    acknowledged: bool


class WaterfallPayload(_Strict):
    rows: int
    cols: int
    values: list[list[int]]


class DeviceStatsPayload(_Strict):
    """Counters the RX board reports about its own stream (STATS frame)."""

    dropped_frames: int
    rejected_frames: int
    unparsed_frames: int
    rx_frames: int
    rate_cps: int
    uptime_ms: int
    channel: int
    rejected_len: int = 0
    rejected_mac: str = "00:00:00:00:00:00"
    rejected_lengths: list[list[int]] = []
    rejected_other: int = 0


class HealthPayload(_Strict):
    serial: str
    uptime_s: float
    calibrated: bool
    scan_age_s: float | None
    upstream_errors: int
    models: dict[str, str]
    scenario: str | None = None
    impairment: str | None = None
    reboots: int = 0
    device: DeviceStatsPayload | None = None


class Snapshot(_Strict):
    schema_version: int
    ts: str
    mode: Literal["A", "B", "C"]
    source: Literal["live", "simulated", "replay"]
    link: LinkPayload
    presence: PresencePayload
    activity: ActivityPayload
    position: PositionPayload | None
    heatmap: HeatmapPayload | None
    waterfall: WaterfallPayload
    aps: list[ApPayload]
    alerts: list[AlertPayload]
    health: HealthPayload


def validate_snapshot(payload: dict) -> Snapshot:
    """Parse and validate; raises ``pydantic.ValidationError`` on drift."""
    return Snapshot.model_validate(payload)


# --------------------------------------------------------------------------- #
# Request bodies
# --------------------------------------------------------------------------- #


class AckRequest(_Strict):
    id: str


class ModeRequest(_Strict):
    mode: Literal["A", "B", "C"]


class ImpairmentRequest(_Strict):
    kind: Literal["dropout", "stale", "loss_burst", "none"] = "dropout"
    seconds: float = Field(default=4.0, ge=0.0, le=120.0)
