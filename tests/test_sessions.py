"""Sessions on disk: labels, warnings, cell samples and leakage-free splits."""

from __future__ import annotations

import pytest

from backend import contracts
from backend.config import get_config
from backend.dataset import (
    DatasetError,
    cell_samples,
    corner_cells,
    leave_one_cell_out,
    sealed_split,
    spatial_block_holdout,
    window_samples,
)
from backend.sessions import discover_sessions, load_session
from tests.conftest import make_frames


def test_recorder_persists_capture_and_label(write_session) -> None:
    directory = write_session("2026-12-01-cell00", make_frames(120), cell=0, zone="A1")
    session = load_session(directory)
    assert session.capture is not None
    assert session.capture.rx.orientation == "vertical"
    assert session.label is not None
    assert session.label.cell == 0
    assert session.label.day == "2026-12-01"
    assert session.usable is True


def test_discover_warns_instead_of_guessing(write_session, raw_root) -> None:
    write_session("labelled", make_frames(120, start_seq=0), cell=0, zone="A1")
    write_session("sim", make_frames(120), source="simulated", cell=1, zone="A1")

    sessions = {session.id: session for session in discover_sessions(raw_root)}
    assert sessions["labelled"].usable is True
    assert sessions["sim"].usable is False
    assert "source is simulated" in " ".join(sessions["sim"].warnings)


def test_cell_samples_carry_coordinates_and_zone(write_session, raw_root) -> None:
    config = get_config()
    for cell in contracts.grid_cells(config.room)[:8]:
        zone = contracts.zone_of(config.room, float(cell["x"]), float(cell["y"]))
        write_session(
            f"cell{int(cell['index']):02d}",
            make_frames(60, rssi=-40 - int(cell["index"])),
            cell=int(cell["index"]),
            zone=zone,
        )

    samples = cell_samples(discover_sessions(raw_root), config)
    assert len(samples) == 8
    first = samples[0]
    assert first.x == pytest.approx(0.5)
    assert first.zone == contracts.zone_of(config.room, first.x, first.y)
    assert first.frames == 60


def test_leave_one_cell_out_never_leaks_the_held_out_cell(write_session, raw_root) -> None:
    config = get_config()
    for cell in contracts.grid_cells(config.room)[:8]:
        write_session(
            f"c{int(cell['index'])}",
            make_frames(30, rssi=-50),
            cell=int(cell["index"]),
            zone=contracts.zone_of(config.room, float(cell["x"]), float(cell["y"])),
        )
    samples = cell_samples(discover_sessions(raw_root), config)

    folds = leave_one_cell_out(samples)
    assert len(folds) == len({sample.cell for sample in samples})
    for cell, train, test in folds:
        assert {sample.cell for sample in test} == {cell}
        assert cell not in {sample.cell for sample in train}
        assert len(train) + len(test) == len(samples)


def test_corner_block_holds_out_a_whole_corner(write_session, raw_root) -> None:
    config = get_config()
    for cell in contracts.grid_cells(config.room)[:12]:
        write_session(
            f"b{int(cell['index'])}",
            make_frames(30),
            cell=int(cell["index"]),
            zone=contracts.zone_of(config.room, float(cell["x"]), float(cell["y"])),
        )
    samples = cell_samples(discover_sessions(raw_root), config)

    train, held = spatial_block_holdout(samples, config, cells_per_side=2)
    assert {sample.cell for sample in held} == corner_cells(config, 2)
    assert len(held) == 4
    assert not {sample.cell for sample in train} & corner_cells(config, 2)


def test_window_samples_need_enough_frames(write_session, raw_root) -> None:
    config = get_config()
    window = config.features.window_packets
    write_session("short", make_frames(window - 1), cell=0, zone="A1")
    write_session("long", make_frames(window * 3), cell=1, zone="A1")
    samples = window_samples(discover_sessions(raw_root), config)
    assert len(samples) == 1 + (window * 3 - window) // config.features.hop_packets
    assert all(sample.features.size == 221 for sample in samples)


def test_sealed_split_refuses_an_unknown_session(write_session, raw_root) -> None:
    write_session("only", make_frames(120), cell=0, zone="A1")
    sessions = discover_sessions(raw_root)
    with pytest.raises(DatasetError, match="not among the recordings"):
        sealed_split(sessions, "typo")
    with pytest.raises(DatasetError, match="nothing is left"):
        sealed_split(sessions, "only")
