"""Deterministic Wi-Fi/CSI simulator: the whole stack runs with zero hardware.

It produces the same ``CsiFrame`` objects the RX board will produce, so the
parser, feature path, presence detector, security rules and dashboard are
exercised by the real code path rather than a parallel mock.

Deliberate misbehaviour is part of the design: loss bursts, RSSI noise, a full
dropout and a stale stream, so the UI's degraded states are tested instead of
assumed. Everything is seeded, so a demo replays identically.

Every frame carries ``source="simulated"`` and the spatial survey it offers is
labelled simulated; ``backend.provenance`` refuses to turn any of it into a metric.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from backend import contracts
from backend.config import AppConfig
from backend.contracts import SOURCE_SIMULATED, CsiFrame
from backend.security import ApObservation, AuthorizedAp
from backend.spatial_model import SurveyCell

TX_MAC = "aa:bb:cc:00:00:01"
GUEST_BSSID = "aa:bb:cc:00:00:02"
EVIL_TWIN_BSSID = "aa:bb:cc:66:66:66"
OPEN_BSSID = "aa:bb:cc:11:11:11"
HIDDEN_BSSID = "aa:bb:cc:22:22:22"
SSID = "LabNet"


@dataclass(frozen=True)
class ScenarioPhase:
    name: str
    occupied: bool
    evil_twin: bool


class SimulatedSource:
    """Time-stepped source of CSI frames, AP scans and a survey."""

    def __init__(self, config: AppConfig, seed: int | None = None) -> None:
        self._config = config
        self._rng = np.random.default_rng(config.simulator.seed if seed is None else seed)
        self._rate = float(config.wifi.tx_rate_hz)
        self._elapsed = 0.0
        self._packet_time = 0.0
        self._accumulator = 0.0
        self._seq = 0
        self._rx_ts_us = 0
        self.frames_emitted = 0
        self.frames_dropped = 0
        self._last_impairment: str | None = None
        self._forced: tuple[str, float] | None = None

        dx = config.rx.x - config.tx.x
        dy = config.rx.y - config.tx.y
        dz = config.rx.z - config.tx.z
        self._distance = max(0.5, math.sqrt(dx * dx + dy * dy + dz * dz))

        self._authorized = [
            AuthorizedAp(ssid=SSID, bssid=TX_MAC, channel=config.wifi.channel, security="wpa2"),
            AuthorizedAp(ssid="GuestNet", bssid=GUEST_BSSID, channel=11, security="wpa2"),
        ]

    # -- time ------------------------------------------------------------- #

    @property
    def elapsed_s(self) -> float:
        return self._elapsed

    def advance(self, dt: float) -> list[CsiFrame]:
        """Advance by ``dt`` seconds and return the frames produced."""
        if dt < 0:
            raise ValueError("dt must be non-negative")
        self._elapsed += dt
        self._accumulator += dt * self._rate
        count = int(self._accumulator)
        self._accumulator -= count

        frames: list[CsiFrame] = []
        for _ in range(count):
            frame = self._next_frame()
            if frame is not None:
                frames.append(frame)
        return frames

    def _next_frame(self) -> CsiFrame | None:
        seq = self._seq
        ts = self._rx_ts_us
        packet_time = self._packet_time
        self._seq += 1
        self._rx_ts_us += int(round(1_000_000 / self._rate))
        self._packet_time += 1.0 / self._rate

        impairment = self._impairment_at(packet_time)
        if impairment is not None and not impairment.endswith(":burst"):
            self.frames_dropped += 1
            self._last_impairment = impairment.split(":")[0]
            return None
        if (
            impairment == "loss:burst"
            and self._rng.random() < self._config.simulator.impairments.loss_burst_ratio
        ):
            self.frames_dropped += 1
            self._last_impairment = "loss_burst"
            return None
        self._last_impairment = None

        frame = self._make_frame(seq, ts, packet_time)
        self.frames_emitted += 1
        return frame

    def force_impairment(self, kind: str, seconds: float) -> str:
        """Trigger an impairment now, so a degraded UI state can be checked on demand."""
        mapping = {"dropout", "stale", "loss_burst", "none"}
        if kind not in mapping:
            raise ValueError(f"unknown impairment {kind!r}")
        self._forced = (kind, self._packet_time + max(0.0, seconds))
        return kind

    def _impairment_at(self, t: float) -> str | None:
        if self._forced is not None:
            kind, until = self._forced
            if t < until:
                return {
                    "dropout": "dropout:all",
                    "stale": "stale:all",
                    "loss_burst": "loss:burst",
                    "none": None,
                }[kind]
            self._forced = None
        impairments = self._config.simulator.impairments
        if impairments.dropout_seconds > 0 and (
            impairments.dropout_at_s <= t < impairments.dropout_at_s + impairments.dropout_seconds
        ):
            return "dropout:all"
        if impairments.stale_seconds > 0 and (
            impairments.stale_at_s <= t < impairments.stale_at_s + impairments.stale_seconds
        ):
            return "stale:all"
        if impairments.loss_burst_seconds > 0:
            # Offset the phase so a stream does not start inside a burst: the first
            # one lands halfway through the period.
            phase = (t + impairments.loss_burst_every_s / 2.0) % impairments.loss_burst_every_s
            if phase < impairments.loss_burst_seconds:
                return "loss:burst"
        return None

    # -- scenario --------------------------------------------------------- #

    def phase_at(self, t: float | None = None) -> ScenarioPhase:
        scenario = self._config.simulator.scenario
        time = self._elapsed if t is None else t
        cycle = scenario.empty_s + scenario.occupied_s
        local = time % cycle
        occupied = local >= scenario.empty_s
        evil = bool(self._config.simulator.evil_twin) and time >= scenario.evil_twin_at_s
        if occupied and evil:
            name = "occupied+evil_twin"
        elif occupied:
            name = "occupied"
        elif evil:
            name = "empty+evil_twin"
        else:
            name = "empty"
        return ScenarioPhase(name=name, occupied=occupied, evil_twin=evil)

    @property
    def scenario_label(self) -> str:
        return self.phase_at().name

    @property
    def impairment_label(self) -> str | None:
        return self._last_impairment

    # -- radio ------------------------------------------------------------ #

    def _make_frame(self, seq: int, ts: int, t: float) -> CsiFrame:
        phase = self.phase_at(t)
        impairments = self._config.simulator.impairments

        path_loss = 40.0 + 22.0 * math.log10(self._distance)
        rssi_float = -path_loss
        if phase.occupied:
            rssi_float += 1.8 * math.sin(2 * math.pi * t / self._config.simulator.motion_cycle_s)
        rssi_float += float(self._rng.normal(0.0, impairments.rssi_noise_db))
        rssi = int(np.clip(round(rssi_float), -110, -10))

        subcarrier = np.arange(contracts.CSI_SUBCARRIERS, dtype=float)
        amplitude = 30.0 + 6.0 * np.sin(2 * math.pi * subcarrier / 64.0 + 0.4)
        amplitude += 1.5 * np.sin(2 * math.pi * t / 9.0 + subcarrier * 0.05)
        for notch in (13.0, 28.0, 42.0):
            amplitude -= 9.0 * np.exp(-0.5 * ((subcarrier - notch) / 1.4) ** 2)
        amplitude += self._rng.normal(0.0, 0.8, contracts.CSI_SUBCARRIERS)

        if phase.occupied:
            motion = 4.5 * np.sin(2 * math.pi * t / 3.0 + subcarrier * 0.35)
            motion += self._rng.normal(0.0, 1.6, contracts.CSI_SUBCARRIERS)
            amplitude += motion

        amplitude = np.clip(amplitude, 1.0, 127.0)
        angles = self._rng.uniform(-math.pi, math.pi, contracts.CSI_SUBCARRIERS)
        real = np.rint(amplitude * np.cos(angles)).astype(np.int8)
        imag = np.rint(amplitude * np.sin(angles)).astype(np.int8)
        interleaved = np.empty(contracts.CSI_BYTES, dtype=np.int8)
        interleaved[0::2] = imag  # imaginary first, then real
        interleaved[1::2] = real
        noise_floor = int(round(float(self._rng.normal(-92.0, 1.0))))

        return CsiFrame(
            seq=seq,
            rx_ts_us=ts,
            rssi=rssi,
            noise_floor=noise_floor,
            channel=self._config.wifi.channel,
            csi=interleaved.tobytes(),
            source=SOURCE_SIMULATED,
        )

    # -- environment ------------------------------------------------------ #

    def authorized(self) -> list[AuthorizedAp]:
        return list(self._authorized)

    def aps(self) -> list[ApObservation]:
        phase = self.phase_at()
        observations = [
            ApObservation(
                bssid=TX_MAC,
                ssid=SSID,
                channel=self._config.wifi.channel,
                security="wpa2",
                rssi=-52,
            ),
            ApObservation(
                bssid=GUEST_BSSID, ssid="GuestNet", channel=11, security="wpa2", rssi=-71
            ),
            ApObservation(bssid=OPEN_BSSID, ssid="FREE_WIFI", channel=1, security="open", rssi=-64),
            ApObservation(bssid=HIDDEN_BSSID, ssid=None, channel=6, security="wpa2", rssi=-78),
        ]
        if phase.evil_twin:
            observations.append(
                ApObservation(
                    bssid=EVIL_TWIN_BSSID,
                    ssid=SSID,
                    channel=self._config.wifi.channel,
                    security="wpa2",
                    rssi=-38,
                )
            )
        return observations

    def survey(self, samples_per_cell: int = 6) -> list[SurveyCell]:
        """Simulated survey of every grid cell, from the same path-loss field."""
        cells: list[SurveyCell] = []
        for cell in contracts.grid_cells(self._config.room):
            dx = float(cell["x"]) - self._config.tx.x
            dy = float(cell["y"]) - self._config.tx.y
            dz = self._config.rx.z - self._config.tx.z
            distance = max(0.5, math.sqrt(dx * dx + dy * dy + dz * dz))
            centre = 40.0 + 22.0 * math.log10(distance)
            samples = self._rng.normal(-centre, 1.6, samples_per_cell)
            cells.append(
                SurveyCell(
                    x=float(cell["x"]),
                    y=float(cell["y"]),
                    rssi=float(np.mean(samples)),
                    samples=samples_per_cell,
                )
            )
        return cells
