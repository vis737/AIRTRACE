"""Config tests: the shipped file validates, and bad input fails loudly."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from backend.config import CONFIG_PATH, load_config
from tools.gen_contracts import OUTPUT, render_js


def test_shipped_config_loads() -> None:
    config = load_config()
    assert config.room.width_m == 6.0
    assert config.room.depth_m == 5.0
    assert config.wifi.channel == 6
    assert config.wifi.tx_rate_hz == 100
    assert config.serial.baud == 921600
    assert config.features.version == 1


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["room"]["width_metres"] = 6.0
    broken = tmp_path / "config.yaml"
    broken.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(broken)


def test_hysteresis_must_be_ordered(tmp_path: Path) -> None:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["presence"]["release_sigma"] = 9.0
    broken = tmp_path / "config.yaml"
    broken.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(broken)


def test_transmitter_must_be_inside_room(tmp_path: Path) -> None:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    raw["tx"]["x"] = 99.0
    broken = tmp_path / "config.yaml"
    broken.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(broken)


def test_generated_dashboard_contract_is_current() -> None:
    assert OUTPUT.exists(), "run: python tasks.py contracts"
    assert OUTPUT.read_text(encoding="utf-8") == render_js(load_config())
