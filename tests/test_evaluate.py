"""Evaluation: baselines, no leakage, intervals that admit when they cannot be given.

All data here is constructed for the test. Nothing in this file is an accuracy
claim about hardware.
"""

from __future__ import annotations

import numpy as np
import pytest

from backend import contracts
from backend.config import get_config
from backend.dataset import (
    CellSample,
    DatasetError,
    WindowSample,
)
from backend.evaluate import (
    bootstrap_accuracy_ci,
    evaluate_mode_a,
    evaluate_mode_c,
    evaluate_presence,
    idw_predict,
    presence_trace,
    regression_scores,
)
from backend.sessions import discover_sessions
from tests.conftest import make_alternating, make_frames


def cell_from_grid(index: int) -> dict[str, float | int]:
    return next(cell for cell in contracts.grid_cells(get_config().room) if cell["index"] == index)


def sample(index: int, rssi: float) -> CellSample:
    cell = cell_from_grid(index)
    config = get_config()
    return CellSample(
        session_id=f"s{index}",
        cell=index,
        row=int(cell["row"]),
        col=int(cell["col"]),
        x=float(cell["x"]),
        y=float(cell["y"]),
        zone=contracts.zone_of(config.room, float(cell["x"]), float(cell["y"])),
        rssi=rssi,
        frames=50,
    )


def test_regression_scores_are_plain_arithmetic() -> None:
    scores = regression_scores(np.array([1.0, 2.0]), np.array([2.0, 2.0]))
    assert scores["mae_db"] == 0.5
    assert scores["bias_db"] == -0.5
    assert scores["rmse_db"] == pytest.approx(0.7071, abs=1e-3)
    assert scores["n"] == 2


def test_idw_reproduces_a_training_point() -> None:
    train = [sample(0, -40.0), sample(1, -60.0)]
    target = np.asarray([[float(cell_from_grid(0)["x"]), float(cell_from_grid(0)["y"])]])
    assert idw_predict(train, target)[0] == pytest.approx(-40.0)


def test_mode_a_reports_when_a_baseline_is_better() -> None:
    # A constant field: no model can beat the training mean, and the report must say so.
    samples = [sample(index, -55.0) for index in range(12)]
    result = evaluate_mode_a(samples, get_config())
    assert result["loco"]["folds"] == 12
    assert result["loco"]["cells_beaten_by_baseline"] == list(range(12))
    assert result["loco"]["model"]["mae_db"] == pytest.approx(0.0)
    assert result["loco"]["mean_baseline"]["mae_db"] == pytest.approx(0.0)


def test_mode_a_two_splits_are_structural() -> None:
    def field(index: int) -> float:
        cell = cell_from_grid(index)
        distance = np.hypot(float(cell["x"]) - 0.5, float(cell["y"]) - 0.5)
        return -40.0 - 3.0 * distance

    samples = [sample(index, field(index)) for index in range(12)]
    result = evaluate_mode_a(samples, get_config(), cells_per_side=2)
    assert result["block"]["folds"] == 1
    assert len(result["block"]["held_out_cells"]) == 4
    assert 0.0 <= result["loco"]["model"]["mae_db"] < 50.0


def test_bootstrap_needs_more_than_one_session() -> None:
    single = [{"session_id": "a", "correct": 8, "total": 10}]
    assert bootstrap_accuracy_ci(single)["reported"] is False
    many = [
        {"session_id": "a", "correct": 8, "total": 10},
        {"session_id": "b", "correct": 6, "total": 10},
    ]
    first = bootstrap_accuracy_ci(many, iterations=200, seed=1)
    second = bootstrap_accuracy_ci(many, iterations=200, seed=1)
    assert first == second  # deterministic for a seed
    assert first["reported"] is True
    assert first["low"] <= 0.7 <= first["high"]


def window(features_value: float, session_id: str, zone: str) -> WindowSample:
    return WindowSample(
        session_id=session_id,
        features=np.full(221, features_value),
        cell=None,
        zone=zone,
        condition="occupied",
        kind="survey",
        day="2026-12-01",
    )


def test_mode_c_reports_accuracy_next_to_the_majority_class() -> None:
    train = [window(40.0, f"train-{index}", "A1") for index in range(6)] + [
        window(120.0, f"train-{index}", "B2") for index in range(6)
    ]
    test = [window(41.0, "sealed", "A1") for _ in range(3)] + [
        window(119.0, "sealed", "B2") for _ in range(3)
    ]
    result = evaluate_mode_c(train, test, get_config(), sealed_id="sealed")
    assert result["sealed_session"] == "sealed"
    assert result["accuracy"] == pytest.approx(1.0)
    assert result["majority_baseline"] == pytest.approx(0.5)
    assert result["confusion"]["labels"] == ["A1", "B2"]
    # One held-out session cannot give an interval, and the result says why.
    assert result["bootstrap_ci"]["reported"] is False


def test_mode_c_refuses_a_single_zone() -> None:
    train = [window(40.0, "t", "A1")]
    test = [window(40.0, "s", "A1")]
    with pytest.raises(DatasetError, match="fewer than two zones"):
        evaluate_mode_c(train, test, get_config())


def test_presence_threshold_is_chosen_apart_from_the_test_set(write_session, raw_root) -> None:
    config = get_config()
    write_session(
        "empty-cal",
        make_frames(300),
        kind="empty",
        condition="empty",
        day="2026-12-01",
    )
    write_session(
        "empty-test",
        make_frames(300, start_seq=300),
        kind="empty",
        condition="empty",
        day="2026-12-02",
    )
    occupied_frames = make_alternating(300, start_seq=600)
    write_session(
        "occupied",
        occupied_frames,
        kind="occupied",
        condition="occupied",
        day="2026-12-02",
    )

    sessions = {session.id: session for session in discover_sessions(raw_root)}
    calibration = presence_trace(sessions["empty-cal"], config)
    result = evaluate_presence(
        calibration,
        [presence_trace(sessions["empty-test"], config)],
        [presence_trace(sessions["occupied"], config)],
    )
    assert result["calibration_session"] == "empty-cal"
    assert result["recall"] == pytest.approx(1.0)
    assert result["false_positive_rate_per_hour"] == 0.0
    assert result["detection_latency_s"] is not None

    with pytest.raises(DatasetError, match="tune and test apart"):
        evaluate_presence(
            calibration,
            [calibration],
            [presence_trace(sessions["occupied"], config)],
        )
