"""BSSID registry — port of `wifi-densepose-wifiscan/src/domain/registry.rs`.

Tracks every observed access point with Welford running statistics and a
bounded RSSI history, then materialises a `MultiApFrame` for the pipeline.
Each tracked BSSID occupies one stable "subcarrier" slot (index order of first
observation), exactly like RuView's `subcarrier_map`.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from .pipeline import MultiApFrame, channel_to_phase, rssi_to_amplitude

HISTORY_LEN = 32
MAX_BSSIDS = 32


class RunningStats:
    """Welford online mean/variance (identical recurrence to the Rust type)."""

    __slots__ = ("count", "mean", "m2")

    def __init__(self) -> None:
        self.count = 0
        self.mean = 0.0
        self.m2 = 0.0

    def push(self, value: float) -> None:
        self.count += 1
        delta = value - self.mean
        self.mean += delta / self.count
        delta2 = value - self.mean
        self.m2 += delta * delta2

    def variance(self) -> float:
        if self.count < 2:
            return 0.0
        return self.m2 / self.count

    def sample_variance(self) -> float:
        if self.count < 2:
            return 0.0
        return self.m2 / (self.count - 1)


@dataclass
class BssidEntry:
    bssid: str
    ssid: str = ""
    channel: Optional[int] = None
    band: Optional[str] = None
    radio_type: Optional[str] = None
    signal_pct: Optional[int] = None
    stats: RunningStats = field(default_factory=RunningStats)
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_LEN))
    first_seen: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)

    def latest_rssi(self) -> Optional[float]:
        return self.history[-1] if self.history else None

    def variance(self) -> float:
        return self.stats.variance()


class BssidRegistry:
    """Registry of observed BSSIDs with stable subcarrier ordering."""

    def __init__(self) -> None:
        self.entries: dict[str, BssidEntry] = {}
        self.subcarrier_map: list[str] = []

    def update(self, observations: list[dict], now: Optional[float] = None) -> None:
        now = now if now is not None else time.time()
        for obs in observations:
            bssid = (obs.get("bssid") or "").strip().lower()
            if not bssid:
                continue
            rssi = obs.get("rssi")
            if rssi is None:
                continue

            entry = self.entries.get(bssid)
            if entry is None:
                entry = BssidEntry(bssid=bssid)
                self.entries[bssid] = entry
                if len(self.subcarrier_map) < MAX_BSSIDS:
                    self.subcarrier_map.append(bssid)

            entry.ssid = obs.get("ssid") or entry.ssid
            entry.channel = obs.get("channel") or entry.channel
            entry.band = obs.get("band") or entry.band
            entry.radio_type = obs.get("radio_type") or entry.radio_type
            if obs.get("signal_pct") is not None:
                entry.signal_pct = obs["signal_pct"]

            entry.stats.push(float(rssi))
            entry.history.append(float(rssi))
            entry.last_seen = now

    def to_multi_ap_frame(self) -> MultiApFrame:
        rssi_dbm: list[float] = []
        amplitudes: list[float] = []
        phases: list[float] = []
        variances: list[float] = []
        histories: list[deque] = []
        ids: list[str] = []

        for bssid in self.subcarrier_map:
            entry = self.entries.get(bssid)
            if entry is None:
                continue
            latest = entry.latest_rssi()
            if latest is None:
                continue
            rssi_dbm.append(latest)
            amplitudes.append(rssi_to_amplitude(latest))
            phases.append(channel_to_phase(entry.channel))
            variances.append(entry.variance())
            histories.append(entry.history)
            ids.append(bssid)

        return MultiApFrame(
            rssi_dbm=rssi_dbm,
            amplitudes=amplitudes,
            phases=phases,
            per_bssid_variance=variances,
            histories=histories,
            sample_rate_hz=self.estimate_sample_rate(),
            bssid_ids=ids,
            timestamp=time.time(),
        )

    def estimate_sample_rate(self) -> float:
        for entry in self.entries.values():
            if entry.stats.count >= 4:
                elapsed = entry.last_seen - entry.first_seen
                if elapsed > 0:
                    return max(0.2, min(50.0, entry.stats.count / elapsed))
        return 2.0

    def prune(self, max_age_s: float = 90.0, now: Optional[float] = None) -> None:
        """Drop APs not seen recently so the grid reflects the current room."""
        now = now if now is not None else time.time()
        stale = [b for b, e in self.entries.items() if now - e.last_seen > max_age_s]
        if not stale:
            return
        for bssid in stale:
            self.entries.pop(bssid, None)
        self.subcarrier_map = [b for b in self.subcarrier_map if b in self.entries]

    def clear(self) -> None:
        self.entries.clear()
        self.subcarrier_map.clear()

    def __len__(self) -> int:
        return len(self.subcarrier_map)
