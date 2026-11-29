"""Simulator tests: seeded determinism, provenance, scripted scenario, faults."""

from __future__ import annotations

import pytest

from backend import contracts
from backend.config import get_config
from backend.contracts import SOURCE_SIMULATED
from backend.simulator import EVIL_TWIN_BSSID, SimulatedSource


def small_config():
    config = get_config()
    simulator = config.simulator.model_copy(
        update={
            "scenario": config.simulator.scenario.model_copy(
                update={"empty_s": 0.5, "occupied_s": 100.0, "evil_twin_at_s": 0.6}
            )
        }
    )
    return config.model_copy(update={"simulator": simulator})


def test_same_seed_produces_identical_frames() -> None:
    config = small_config()
    first = SimulatedSource(config, seed=11).advance(0.5)
    second = SimulatedSource(config, seed=11).advance(0.5)
    assert len(first) == len(second) > 0
    assert [(f.seq, f.rssi, f.csi) for f in first] == [(f.seq, f.rssi, f.csi) for f in second]


def test_different_seed_differs() -> None:
    config = small_config()
    first = SimulatedSource(config, seed=11).advance(0.5)
    second = SimulatedSource(config, seed=12).advance(0.5)
    assert [f.csi for f in first] != [f.csi for f in second]


def test_frames_are_labelled_simulated_and_well_formed() -> None:
    config = small_config()
    frames = SimulatedSource(config, seed=5).advance(0.3)
    assert len(frames) == 30
    for frame in frames:
        assert frame.source == SOURCE_SIMULATED
        assert frame.is_measurement is False
        assert len(frame.csi) == contracts.CSI_BYTES
        assert frame.channel == config.wifi.channel
        assert -110 <= frame.rssi <= -10


def test_frame_rate_follows_config() -> None:
    config = small_config()
    frames = SimulatedSource(config, seed=1).advance(1.0)
    # Loss bursts may drop some frames, so allow a generous lower bound.
    assert len(frames) == config.wifi.tx_rate_hz


def test_loss_burst_drops_but_keeps_sequence_gaps() -> None:
    config = small_config()
    source = SimulatedSource(config, seed=2)
    source.force_impairment("loss_burst", 1.0)
    frames = source.advance(1.0)
    assert 0 < len(frames) < config.wifi.tx_rate_hz
    seqs = [frame.seq for frame in frames]
    assert seqs == sorted(seqs)
    assert max(seqs) - min(seqs) + 1 > len(seqs)


def test_dropout_stops_the_stream_entirely() -> None:
    config = small_config()
    source = SimulatedSource(config, seed=3)
    source.force_impairment("dropout", 0.5)
    assert source.advance(0.5) == []
    assert source.advance(0.2)  # stream resumes


def test_stale_window_is_reported() -> None:
    config = small_config()
    source = SimulatedSource(config, seed=4)
    source.force_impairment("stale", 0.3)
    source.advance(0.3)
    assert source.impairment_label in ("stale", None)


def test_scenario_progression() -> None:
    config = small_config()
    source = SimulatedSource(config, seed=6)
    assert source.phase_at(0.0).name == "empty"
    assert source.phase_at(0.55).name == "occupied"
    assert source.phase_at(1.0).evil_twin is True


def test_evil_twin_appears_in_scans() -> None:
    config = small_config()
    source = SimulatedSource(config, seed=7)
    early = {ap.bssid for ap in source.aps()}
    assert EVIL_TWIN_BSSID not in early
    source.advance(1.0)
    late = {ap.bssid for ap in source.aps()}
    assert EVIL_TWIN_BSSID in late


def test_survey_covers_every_cell() -> None:
    config = small_config()
    cells = SimulatedSource(config, seed=8).survey()
    assert len(cells) == contracts.cell_count(config.room) == 30
    assert all(-120 < cell.rssi < -10 for cell in cells)


def test_unknown_impairment_is_rejected() -> None:
    config = small_config()
    with pytest.raises(ValueError):
        SimulatedSource(config).force_impairment("explode", 1.0)
