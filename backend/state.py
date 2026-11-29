"""Runtime state: frames in, one honest snapshot out.

Holds the rolling window the feature path needs, the link statistics the panels
show, the presence detector, the security analyzer and the Mode A heatmap. It
never invents data: a field that has no evidence is ``None``.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from datetime import UTC

import numpy as np

from backend import contracts
from backend.config import AppConfig
from backend.contracts import CsiFrame, Frame, StatsFrame
from backend.features import frame_amplitude
from backend.link_stats import LinkTracker
from backend.presence import PresenceDetector, PresenceState
from backend.security import Alert, ApObservation, SecurityAnalyzer
from backend.spatial_model import GridPrediction, SpatialModel, SurveyCell

WATERFALL_COLUMNS = 60
PPS_WINDOW_S = 2.0


def _iso_now() -> str:
    from datetime import datetime

    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class _ApSeen:
    observation: ApObservation
    first_seen: str
    last_seen: str


class RuntimeState:
    """Everything the API serves, updated from frames."""

    def __init__(self, config: AppConfig, source: str) -> None:
        self._config = config
        self.source = source
        self.mode = "B" if source != "simulated" else "A"
        self.presence = PresenceDetector(config)
        self.security = SecurityAnalyzer(
            rssi_jump_db=config.security.rssi_jump_db,
            history_len=config.security.rssi_history_len,
        )
        self.spatial = SpatialModel(config)
        self._prediction: GridPrediction | None = None

        rate = config.wifi.tx_rate_hz
        self._frames: deque[CsiFrame] = deque(maxlen=max(3 * rate, config.features.window_packets))
        self._waterfall: deque[np.ndarray] = deque(maxlen=WATERFALL_COLUMNS)
        self._rssi_history: deque[tuple[float, float, bool, int]] = deque(maxlen=600)
        self._aps: dict[str, _ApSeen] = {}
        self._alerts: list[Alert] = []
        self._last_frame_t: float | None = None
        self._last_scan_t: float | None = None
        self._started_t: float | None = None
        self._presence_state: PresenceState = self.presence.update([], 0.0)
        self._pps = 0.0
        self._loss_pct = 0.0
        # Sequence-based link tracking; the two boards' clocks are never compared.
        self.link = LinkTracker(window_s=PPS_WINDOW_S)
        self.device_stats: StatsFrame | None = None
        self._survey_samples: dict[int, list[float]] = {}
        self._survey_active = False
        # Filled by the runtime; both are "simulated" only and never measurements.
        self.scenario: str | None = None
        self.impairment: str | None = None

    # -- configuration ---------------------------------------------------- #

    def set_authorized(self, authorized: list) -> None:
        self.security.set_authorized(authorized)

    def set_mode(self, mode: str) -> str:
        if mode not in contracts.WS_MODES:
            raise ValueError(f"unknown mode {mode!r}")
        self.mode = mode
        return self.mode

    # -- ingest ----------------------------------------------------------- #

    def ingest(self, frames: list[Frame], now: float) -> None:
        if self._started_t is None:
            self._started_t = now
        for frame in frames:
            if isinstance(frame, StatsFrame):
                self.device_stats = frame
        csi_frames = [frame for frame in frames if isinstance(frame, CsiFrame)]
        if not csi_frames:
            return

        for frame in csi_frames:
            self._frames.append(frame)
            self.link.observe(frame.seq, now)
            if self._survey_active:
                self._record_survey_sample(frame)

        last = csi_frames[-1]
        self._last_frame_t = now
        self._waterfall.append(frame_amplitude(last))
        self._presence_state = self.presence.update(csi_frames, now)
        self._rssi_history.append(
            (now, float(last.rssi), self._presence_state.present, self._presence_state.motion_score)
        )

        self._pps = self.link.pps(now)
        self._loss_pct = self.link.loss_pct()

    # -- survey ----------------------------------------------------------- #

    def start_survey(self) -> int:
        self._survey_active = True
        self._survey_samples.clear()
        return self._current_cell_index()

    def stop_survey(self) -> dict[str, object]:
        self._survey_active = False
        cells: list[SurveyCell] = []
        cells_grid = contracts.grid_cells(self._config.room)
        for index, samples in sorted(self._survey_samples.items()):
            if not samples:
                continue
            cell = cells_grid[index]
            cells.append(
                SurveyCell(
                    x=float(cell["x"]),
                    y=float(cell["y"]),
                    rssi=float(np.mean(samples)),
                    samples=len(samples),
                )
            )
        if len(cells) >= 1:
            self.spatial.fit(cells)
            self._prediction = self.spatial.predict()
        return {
            "cells": len(cells),
            "samples": sum(len(samples) for samples in self._survey_samples.values()),
            "method": self.spatial.method,
        }

    def _current_cell_index(self) -> int:
        columns, rows = contracts.grid_dimensions(self._config.room)
        cell_w = self._config.room.width_m / columns
        cell_d = self._config.room.depth_m / rows
        column = min(columns - 1, max(0, int(self._config.rx.x // cell_w)))
        row = min(rows - 1, max(0, int(self._config.rx.y // cell_d)))
        return row * columns + column

    def _record_survey_sample(self, frame: CsiFrame) -> None:
        index = self._current_cell_index()
        self._survey_samples.setdefault(index, []).append(float(frame.rssi))

    def set_prediction(self, prediction: GridPrediction) -> None:
        self._prediction = prediction

    # -- periodic tick ---------------------------------------------------- #

    def tick(
        self,
        now: float,
        aps: list[ApObservation] | None = None,
        now_iso: str | None = None,
    ) -> None:
        stamp = now_iso or _iso_now()
        if self._started_t is None:
            self._started_t = now
        if aps is not None:
            self._last_scan_t = now
            for observation in aps:
                key = observation.normalised_bssid()
                existing = self._aps.get(key)
                if existing is None:
                    self._aps[key] = _ApSeen(observation, stamp, stamp)
                else:
                    existing.observation = observation
                    existing.last_seen = stamp
            self._alerts = self.security.observe(aps, now, stamp)

    # -- outputs ---------------------------------------------------------- #

    @property
    def calibrated(self) -> bool:
        return self._presence_state.calibrated

    @property
    def alerts(self) -> list[Alert]:
        return self._alerts

    @property
    def aps(self) -> list[dict[str, object]]:
        return [
            {
                "ssid": seen.observation.ssid,
                "bssid": seen.observation.bssid,
                "channel": seen.observation.channel,
                "security": seen.observation.security,
                "rssi": seen.observation.rssi,
                "first_seen": seen.first_seen,
                "last_seen": seen.last_seen,
            }
            for seen in self._aps.values()
        ]

    def history(self) -> list[dict[str, object]]:
        return [
            {"ts": round(now, 3), "rssi": rssi, "present": present, "motion_score": motion}
            for now, rssi, present, motion in self._rssi_history
        ]

    def link_age_ms(self, now: float) -> float:
        if self._last_frame_t is None:
            return float(self._config.inference.stale_after_ms * 10)
        return round(max(0.0, (now - self._last_frame_t) * 1000.0), 1)

    def acknowledge(self, alert_id: str) -> bool:
        return self.security.acknowledge(alert_id)

    def snapshot(self, now: float, now_iso: str | None = None) -> dict[str, object]:
        stamp = now_iso or _iso_now()
        last_rssi: int | None = None
        if self._frames:
            last_rssi = int(self._frames[-1].rssi)

        waterfall_values: list[list[int]] = []
        if self._waterfall:
            stacked = np.vstack(self._waterfall).T  # rows = subcarriers, cols = time
            waterfall_values = np.rint(stacked).astype(int).tolist()

        uptime = 0.0 if self._started_t is None else round(now - self._started_t, 1)
        scan_age = None if self._last_scan_t is None else round(now - self._last_scan_t, 1)

        return {
            "schema_version": contracts.WS_SCHEMA_VERSION,
            "ts": stamp,
            "mode": self.mode,
            "source": self.source,
            "link": {
                "rssi": last_rssi,
                "pps": self._pps,
                "loss_pct": self._loss_pct,
                "channel": self._config.wifi.channel,
                "age_ms": self.link_age_ms(now),
            },
            "presence": {
                "present": self._presence_state.present,
                "motion_score": self._presence_state.motion_score,
            },
            "activity": {
                "label": None,
                "status": "unavailable",
                "reason": "no activity model trained on this feature version",
            },
            "position": None,
            "heatmap": self._prediction.to_dict() if self._prediction else None,
            "waterfall": {
                "rows": contracts.CSI_SUBCARRIERS
                if not waterfall_values
                else len(waterfall_values),
                "cols": len(waterfall_values[0]) if waterfall_values else 0,
                "values": waterfall_values,
            },
            "aps": self.aps,
            "alerts": [alert.to_dict() for alert in self._alerts],
            "health": {
                "serial": {
                    "simulated": "simulated",
                    "live": "live",
                    "replay": "replay",
                }.get(self.source, "unknown"),
                "reboots": self.link.reboots,
                "device": None
                if self.device_stats is None
                else {
                    "dropped_frames": self.device_stats.dropped_frames,
                    "rejected_frames": self.device_stats.rejected_frames,
                    "unparsed_frames": self.device_stats.unparsed_frames,
                    "rx_frames": self.device_stats.rx_frames,
                    "rate_cps": self.device_stats.rx_rate_cps,
                    "uptime_ms": self.device_stats.uptime_ms,
                    "channel": self.device_stats.channel,
                    "rejected_len": self.device_stats.rejected_len_last,
                    "rejected_mac": self.device_stats.rejected_mac,
                    "rejected_lengths": [
                        [length, count] for length, count in self.device_stats.rejected_lengths
                    ],
                    "rejected_other": self.device_stats.rejected_other,
                },
                "uptime_s": uptime,
                "calibrated": self._presence_state.calibrated,
                "scan_age_s": scan_age,
                "upstream_errors": 0,
                "models": {
                    "presence": "rule_based",
                    "activity": "unavailable",
                    "localization": "no_trained_model",
                },
                "scenario": self.scenario,
                "impairment": self.impairment,
            },
        }

    # -- helpers used by tests -------------------------------------------- #

    @staticmethod
    def distance_or_none(a: tuple[float, float], b: tuple[float, float]) -> float | None:
        if not math.isfinite(a[0]) or not math.isfinite(b[0]):
            return None
        return math.hypot(a[0] - b[0], a[1] - b[1])
