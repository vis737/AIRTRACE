"""Typed access to ``config.yaml``.

Every tunable in AirTrace lives in ``config.yaml``; this module validates it and
exposes it as plain typed objects. Unknown keys are rejected so a typo in the
YAML fails loudly instead of silently doing nothing.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RoomConfig(_Section):
    width_m: float = Field(gt=0)
    depth_m: float = Field(gt=0)
    height_m: float = Field(gt=0)
    grid_cell_m: float = Field(gt=0)
    zone_width_m: float = Field(gt=0)
    zone_depth_m: float = Field(gt=0)

    @model_validator(mode="after")
    def _zones_fit_room(self) -> RoomConfig:
        if self.zone_width_m > self.width_m or self.zone_depth_m > self.depth_m:
            raise ValueError("zone size cannot exceed the room dimensions")
        return self


class PointConfig(_Section):
    x: float
    y: float
    z: float


class WifiConfig(_Section):
    channel: int = Field(ge=1, le=14)
    bandwidth: Literal["HT20", "HT40"] = "HT20"
    espnow_phymode: str = "WIFI_PHY_MODE_HT20"
    espnow_rate: str = "WIFI_PHY_RATE_MCS0_LGI"
    tx_rate_hz: int = Field(ge=1, le=200)
    tx_power_qdbm: int = Field(ge=8, le=84)

    @model_validator(mode="after")
    def _bandwidth_matches_phymode(self) -> WifiConfig:
        expected = f"WIFI_PHY_MODE_{self.bandwidth}"
        if self.bandwidth == "HT20" and self.espnow_phymode != expected:
            raise ValueError(f"espnow_phymode must be {expected} for HT20")
        return self


class SerialConfig(_Section):
    port: str | None = None
    baud: int = Field(ge=9600, le=3_000_000)
    frame_mode: Literal["binary", "text"] = "binary"


class FeaturesConfig(_Section):
    version: int = Field(ge=1)
    window_packets: int = Field(ge=8, le=2000)
    hop_packets: int = Field(ge=1, le=2000)
    hampel_window: int = Field(ge=3, le=51)
    hampel_sigma: float = Field(gt=0)
    drop_null_subcarriers: bool = True
    phase_sanitize: bool = False

    @field_validator("hampel_window")
    @classmethod
    def _odd(cls, value: int) -> int:
        if value % 2 == 0:
            raise ValueError("hampel_window must be odd")
        return value

    @model_validator(mode="after")
    def _hop_not_larger_than_window(self) -> FeaturesConfig:
        if self.hop_packets > self.window_packets:
            raise ValueError("hop_packets must be <= window_packets")
        return self

    @model_validator(mode="after")
    def _matches_the_implemented_feature_version(self) -> FeaturesConfig:
        """Feature v1 is defined in code; config may describe it but not change it."""
        from backend import contracts
        from backend import features as feature_module

        if self.version != contracts.FEATURE_VERSION:
            raise ValueError(
                f"features.version {self.version} is not implemented; this build produces "
                f"version {contracts.FEATURE_VERSION}"
            )
        if self.hampel_window != feature_module.HAMPEL_WINDOW:
            raise ValueError(
                f"hampel_window is fixed at {feature_module.HAMPEL_WINDOW} for feature "
                f"version {self.version}; bump the feature version instead"
            )
        if abs(self.hampel_sigma - feature_module.HAMPEL_SIGMA) > 1e-9:
            raise ValueError(
                f"hampel_sigma is fixed at {feature_module.HAMPEL_SIGMA} for feature "
                f"version {self.version}; bump the feature version instead"
            )
        if self.drop_null_subcarriers != feature_module.DROP_NULL:
            raise ValueError(
                "drop_null_subcarriers is part of feature version "
                f"{self.version}; bump the feature version instead"
            )
        return self


class PresenceConfig(_Section):
    baseline_seconds: float = Field(gt=0)
    onset_sigma: float = Field(gt=0)
    release_sigma: float = Field(gt=0)
    motion_full_scale: float = Field(gt=0)

    @model_validator(mode="after")
    def _hysteresis_order(self) -> PresenceConfig:
        if self.release_sigma >= self.onset_sigma:
            raise ValueError("release_sigma must be < onset_sigma")
        return self


class SpatialConfig(_Section):
    model: Literal["extra_trees", "idw", "knn", "gaussian_process"] = "extra_trees"
    n_estimators: int = Field(ge=1)
    random_state: int
    k_neighbours: int = Field(ge=1)
    idw_power: float = Field(gt=0)


class InferenceConfig(_Section):
    ema_alpha: float = Field(gt=0, le=1)
    stale_after_ms: int = Field(gt=0)


class ApiConfig(_Section):
    host: str
    port: int = Field(ge=1, le=65535)
    ws_hz: float = Field(gt=0, le=20)


class SecurityConfig(_Section):
    scan_interval_s: float = Field(gt=0)
    scanner: Literal["auto", "nmcli", "iw", "netsh"] = "auto"
    rssi_jump_db: float = Field(gt=0)
    rssi_history_len: int = Field(ge=2)
    authorized_aps_path: str


class PathsConfig(_Section):
    models_supplied: str
    models_trained: str
    data_raw: str
    data_sessions: str
    data_streams: str
    reports: str

    def resolve(self, relative: str) -> Path:
        """Resolve a configured path against the project root."""
        path = Path(relative)
        return path if path.is_absolute() else PROJECT_ROOT / path


class ScenarioConfig(_Section):
    """Scripted demo timeline, in seconds from stream start."""

    empty_s: float = Field(gt=0)
    occupied_s: float = Field(gt=0)
    evil_twin_at_s: float = Field(gt=0)


class ImpairmentConfig(_Section):
    """Deliberate simulator faults, so the UI's degraded states are real."""

    rssi_noise_db: float = Field(ge=0)
    loss_burst_every_s: float = Field(gt=0)
    loss_burst_seconds: float = Field(ge=0)
    loss_burst_ratio: float = Field(ge=0, le=1)
    dropout_at_s: float = Field(ge=0)
    dropout_seconds: float = Field(ge=0)
    stale_at_s: float = Field(ge=0)
    stale_seconds: float = Field(ge=0)


class SimulatorConfig(_Section):
    seed: int
    evil_twin: bool
    motion_cycle_s: float = Field(gt=0)
    scenario: ScenarioConfig
    impairments: ImpairmentConfig


class AppConfig(_Section):
    room: RoomConfig
    tx: PointConfig
    rx: PointConfig
    wifi: WifiConfig
    serial: SerialConfig
    features: FeaturesConfig
    presence: PresenceConfig
    spatial: SpatialConfig
    inference: InferenceConfig
    api: ApiConfig
    security: SecurityConfig
    paths: PathsConfig
    simulator: SimulatorConfig

    @model_validator(mode="after")
    def _points_inside_room(self) -> AppConfig:
        for name, point in (("tx", self.tx), ("rx", self.rx)):
            if not (0 <= point.x <= self.room.width_m):
                raise ValueError(f"{name}.x outside room width")
            if not (0 <= point.y <= self.room.depth_m):
                raise ValueError(f"{name}.y outside room depth")
            if not (0 <= point.z <= self.room.height_m):
                raise ValueError(f"{name}.z outside room height")
        return self


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load and validate ``config.yaml``.

    Raises ``FileNotFoundError`` or ``pydantic.ValidationError``; callers must not
    fall back to silent defaults.
    """
    config_path = Path(path) if path is not None else CONFIG_PATH
    with config_path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    if not isinstance(raw, dict):
        raise ValueError(f"{config_path} must contain a YAML mapping")
    return AppConfig.model_validate(raw)


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    """Process-wide validated configuration."""
    return load_config()
