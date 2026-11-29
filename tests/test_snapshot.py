"""End-to-end snapshot test: simulator -> state -> schema-validated payload."""

from __future__ import annotations

from backend import contracts
from backend.config import get_config
from backend.schemas import validate_snapshot
from backend.simulator import SimulatedSource
from backend.state import RuntimeState


def build_state():
    config = get_config()
    presence = config.presence.model_copy(update={"baseline_seconds": 0.5})
    config = config.model_copy(update={"presence": presence})
    simulator_config = config.simulator.model_copy(
        update={
            "scenario": config.simulator.scenario.model_copy(
                update={"empty_s": 1.2, "occupied_s": 100.0, "evil_twin_at_s": 0.5}
            ),
            "impairments": config.simulator.impairments.model_copy(
                update={
                    "dropout_seconds": 0.0,
                    "stale_seconds": 0.0,
                    "loss_burst_ratio": 0.0,
                    "loss_burst_seconds": 0.0,
                }
            ),
        }
    )
    config = config.model_copy(update={"simulator": simulator_config})
    simulator = SimulatedSource(config, seed=21)
    state = RuntimeState(config, "simulated")
    state.set_authorized(simulator.authorized())
    state.spatial.fit(simulator.survey())
    state.set_prediction(state.spatial.predict())
    return config, simulator, state


def run_for(state, simulator, seconds: float, step: float = 0.1) -> float:
    now = 0.0
    while now < seconds:
        now += step
        state.ingest(simulator.advance(step), now)
        state.tick(now, simulator.aps(), f"2026-01-01T00:00:{now:06.3f}Z")
    return now


def test_snapshot_matches_schema() -> None:
    _, simulator, state = build_state()
    now = run_for(state, simulator, 1.0)
    snapshot = state.snapshot(now, "2026-01-01T00:00:01.000Z")
    validate_snapshot(snapshot)
    assert set(snapshot) == set(contracts.WS_TOP_LEVEL_KEYS)
    assert snapshot["schema_version"] == contracts.WS_SCHEMA_VERSION
    assert snapshot["source"] == "simulated"
    assert snapshot["mode"] in contracts.WS_MODES


def test_heatmap_has_room_dimensions() -> None:
    config, simulator, state = build_state()
    now = run_for(state, simulator, 0.5)
    snapshot = state.snapshot(now)
    heatmap = snapshot["heatmap"]
    assert heatmap is not None
    columns, rows = contracts.grid_dimensions(config.room)
    assert len(heatmap["cells"]) == rows
    assert len(heatmap["cells"][0]) == columns
    assert len(heatmap["measured"]) == rows


def test_waterfall_is_subcarrier_by_time() -> None:
    _, simulator, state = build_state()
    now = run_for(state, simulator, 0.4)
    waterfall = state.snapshot(now)["waterfall"]
    assert waterfall["rows"] == len(contracts.USED_SUBCARRIER_INDICES)
    assert waterfall["cols"] > 0
    assert len(waterfall["values"]) == waterfall["rows"]
    assert all(0 <= value <= 127 for row in waterfall["values"] for value in row)


def test_presence_becomes_calibrated_and_detects_occupancy() -> None:
    _, simulator, state = build_state()
    now = run_for(state, simulator, 0.6)
    assert state.calibrated is False
    now = run_for(state, simulator, 2.4)
    snapshot = state.snapshot(now)
    assert snapshot["health"]["calibrated"] is True
    assert snapshot["presence"]["present"] is True


def test_evil_twin_alert_appears() -> None:
    _, simulator, state = build_state()
    now = run_for(state, simulator, 1.0)
    snapshot = state.snapshot(now)
    severities = {(alert["rule"], alert["severity"]) for alert in snapshot["alerts"]}
    assert ("evil_twin", "high") in severities


def test_position_is_absent_without_a_model() -> None:
    _, simulator, state = build_state()
    now = run_for(state, simulator, 0.5)
    snapshot = state.snapshot(now)
    assert snapshot["position"] is None
    assert snapshot["activity"]["status"] == "unavailable"


def test_provenance_is_carried_into_the_payload() -> None:
    _, simulator, state = build_state()
    now = run_for(state, simulator, 0.3)
    snapshot = state.snapshot(now)
    assert snapshot["source"] == "simulated"
    assert snapshot["health"]["serial"] == "simulated"
