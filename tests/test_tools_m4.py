"""The M4 command-line tools, run end to end on fixture sessions.

The fixtures are constructed, so these tests prove the tools refuse bad data, split
without leaking and write their sidecars - they say nothing about accuracy.
"""

from __future__ import annotations

import json

from backend import contracts
from backend.config import get_config
from tests.conftest import make_frames
from tools import evaluate as evaluate_tool
from tools import train_localization as train_tool


def build_survey(write_session, *, days: int = 1) -> None:
    """One session per cell for 12 cells, on one or two days."""
    config = get_config()
    for day in range(days):
        date = f"2026-12-0{day + 1}"
        for cell in contracts.grid_cells(config.room)[:12]:
            index = int(cell["index"])
            distance = ((float(cell["x"]) - 0.5) ** 2 + (float(cell["y"]) - 0.5) ** 2) ** 0.5
            write_session(
                f"{date}-cell{index:02d}",
                make_frames(300, rssi=int(-40 - 3 * distance)),
                cell=index,
                zone=contracts.zone_of(config.room, float(cell["x"]), float(cell["y"])),
                day=date,
            )


def test_train_writes_both_models_with_sidecars(write_session, raw_root, tmp_path) -> None:
    build_survey(write_session, days=2)
    out = tmp_path / "trained"

    status = train_tool.main(
        ["--data", str(raw_root), "--out", str(out), "--mode", "a", "--cells-per-side", "2"]
    )
    assert status == 0
    sidecar = json.loads((out / "coverage_map.json").read_text(encoding="utf-8"))
    assert sidecar["feature_version"] == 1
    assert sidecar["metrics"]["loco"]["folds"] == 12
    assert "measured on hardware" in sidecar["provenance"]
    assert (out / "coverage_map.joblib").is_file()

    sealed = "2026-12-02"  # a whole day is the practical sealed test set
    status = train_tool.main(
        ["--data", str(raw_root), "--out", str(out), "--mode", "c", "--sealed", sealed]
    )
    assert status == 0
    zone_sidecar = json.loads((out / "zone_classifier.json").read_text(encoding="utf-8"))
    assert zone_sidecar["sealed_session"] == sealed
    assert len(zone_sidecar["sealed_sessions"]) == 12
    assert not any(session.startswith("2026-12-02") for session in zone_sidecar["sessions"])
    assert "accuracy" in zone_sidecar["metrics"]
    assert zone_sidecar["metrics"]["majority_baseline"] >= 0.0


def test_train_refuses_to_run_without_a_sealed_session(write_session, raw_root, tmp_path) -> None:
    build_survey(write_session)
    status = train_tool.main(["--data", str(raw_root), "--out", str(tmp_path / "t"), "--mode", "c"])
    assert status == 2


def test_train_refuses_simulated_data(write_session, raw_root, tmp_path, capsys) -> None:
    write_session("sim", make_frames(300), source="simulated", cell=0, zone="A1")
    status = train_tool.main(["--data", str(raw_root), "--out", str(tmp_path / "t"), "--mode", "a"])
    assert status == 2
    error = capsys.readouterr().err
    assert "no usable sessions" in error
    assert "simulated" in error
    assert not (tmp_path / "t").exists()


def test_evaluate_writes_a_report_naming_its_baselines(write_session, raw_root, tmp_path) -> None:
    build_survey(write_session, days=2)
    write_session("2026-12-02-empty", make_frames(300), kind="empty", condition="empty")
    write_session(
        "2026-12-03-empty", make_frames(300, start_seq=300), kind="empty", condition="empty"
    )
    write_session(
        "2026-12-02-occupied",
        make_frames(300, amplitude=120),
        kind="occupied",
        condition="occupied",
    )
    out = tmp_path / "report.md"
    status = evaluate_tool.main(
        [
            "--data",
            str(raw_root),
            "--sealed",
            "2026-12-02",
            "--presence-calibration",
            "2026-12-02-empty",
            "--out",
            str(out),
        ]
    )
    assert status == 0
    report = out.read_text(encoding="utf-8")
    assert "Mode A" in report
    assert "majority-class baseline" in report
    assert "leave-one-cell-out" in report
    assert "corner block" in report
    assert "false positives per hour" in report
    payload = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert payload["mode_a"]["loco"]["folds"] == 12
    assert payload["mode_c"]["sealed_session"] == "2026-12-02"


def test_evaluate_refuses_unmeasured_data(write_session, raw_root, tmp_path) -> None:
    write_session("sim", make_frames(300), source="simulated", cell=0, zone="A1")
    status = evaluate_tool.main(["--data", str(raw_root), "--out", str(tmp_path / "r.md")])
    assert status == 2
