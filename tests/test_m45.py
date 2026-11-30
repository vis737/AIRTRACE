"""M4.5: the bench table, the survey-state warning, leaf selection, raw-data hashes.

The bench frames here are constructed bytes, fed through the real parser: they prove
the tool's accounting and its pass/fail rules, not that any board works.
"""

from __future__ import annotations

import json

import pytest

from backend import contracts
from backend.capture import (
    CapturePoint,
    CaptureProtocol,
    StateEntry,
    compare_room_state,
    room_state_conflicts,
)
from backend.config import get_config
from backend.contracts import CsiFrame, HelloFrame, StatsFrame
from backend.dataset import window_samples
from backend.evaluate import CLASSIFIER_MIN_LEAF, select_min_samples_leaf
from backend.protocol import encode_frame
from backend.sessions import load_session
from tests.conftest import make_frames
from tests.test_tools_m4 import build_survey
from tools import bench_report, collect_data, data_manifest, train_localization


class FakePort:
    """A port that hands back recorded bytes once, then nothing until the deadline."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._position = 0
        self.closed = False

    @property
    def in_waiting(self) -> int:
        return max(1, len(self._data) - self._position)

    def read(self, size: int) -> bytes:
        chunk = self._data[self._position : self._position + max(1, size)]
        self._position += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


def bench_frame(seq: int, *, amplitude: int = 40, null_amplitude: int = 1) -> CsiFrame:
    raw = bytearray()
    for index in range(contracts.CSI_SUBCARRIERS):
        value = null_amplitude if index in contracts.NULL_SUBCARRIER_INDICES else amplitude
        raw.append(value)
        raw.append(0)
    return CsiFrame(
        seq=seq,
        rx_ts_us=seq * 10_000,  # 100 Hz
        rssi=-45,
        noise_floor=-95,
        channel=6,
        csi=bytes(raw),
    )


def bench_payload(
    frames: int = 300,
    *,
    rejected: int = 0,
    unparsed: int = 0,
    null_amplitude: int = 1,
) -> bytes:
    parts = [encode_frame(HelloFrame(0, 4, 0, 6, "aa:bb:cc:dd:ee:01"))]
    parts.extend(
        encode_frame(bench_frame(seq, null_amplitude=null_amplitude)) for seq in range(frames)
    )
    stats = StatsFrame(
        dropped_frames=0,
        rejected_frames=rejected,
        unparsed_frames=unparsed,
        uptime_ms=30_000,
        rx_frames=frames,
        rx_rate_cps=100,
        channel=6,
        rejected_len_last=64 if rejected else 0,
        rejected_mac="aa:bb:cc:dd:ee:01" if rejected else "00:00:00:00:00:00",
        rejected_lengths=((64, rejected),) if rejected else (),
    )
    parts.extend(encode_frame(stats) for _ in range(3))
    return b"".join(parts)


def bench_run(payload: bytes) -> bench_report.Capture:
    return bench_report.capture("FAKE", 921600, 0.05, connection=FakePort(payload))


def test_bench_report_passes_a_healthy_link() -> None:
    run = bench_run(bench_payload())
    report = bench_report.analyse(run, get_config(), expected_hz=100.0)
    table = bench_report.render(report, channel=6)

    assert report.passed, table
    for label in (
        "accepted CSI length",
        "pps",
        "loss",
        "unparsed",
        "rejected",
        "CRC errors",
        "null subcarriers",
    ):
        assert label in table
    assert "128 bytes on all 300 frames" in table
    assert "overall: PASS" in table


def test_bench_report_fails_a_rejecting_link() -> None:
    run = bench_run(bench_payload(rejected=7, unparsed=3, null_amplitude=40))
    report = bench_report.analyse(run, get_config(), expected_hz=100.0)
    table = bench_report.render(report)

    assert not report.passed
    assert "64 B x 7" in table
    assert "NOT flat" in table
    assert "overall: FAIL" in table
    assert any("rejected" in failure for failure in report.failures)
    assert any("unparsed" in failure for failure in report.failures)
    assert any("null subcarriers" in failure for failure in report.failures)


def room(doors: str = "closed", furniture: str = "desk at south wall") -> CaptureProtocol:
    return CaptureProtocol(
        tx=CapturePoint(0.5, 0.5, 1.2),
        rx=CapturePoint(3.0, 2.5, 1.1),
        doors=doors,  # type: ignore[arg-type]
        furniture=furniture,
    )


def test_room_state_change_inside_a_survey_is_a_conflict() -> None:
    conflicts = room_state_conflicts(
        [
            StateEntry("a", "2026-12-01", room(doors="closed")),
            StateEntry("b", "2026-12-01", room(doors="open")),
        ]
    )
    assert len(conflicts) == 1
    assert conflicts[0].field == "doors"
    assert "closed in a" in conflicts[0].message()
    assert "open in b" in conflicts[0].message()


def test_room_state_is_compared_within_a_day_only() -> None:
    conflicts = room_state_conflicts(
        [
            StateEntry("day1", "2026-12-01", room(doors="closed")),
            StateEntry("day2", "2026-12-02", room(doors="open")),
        ]
    )
    assert conflicts == []


def test_furniture_is_compared_by_meaning() -> None:
    assert (
        compare_room_state(
            room(furniture="Desk  at South Wall"), room(furniture="desk at south wall")
        )
        == []
    )
    assert compare_room_state(room(furniture=""), room(furniture="desk at south wall"))


def test_collector_warns_about_the_session_it_would_mix(write_session, raw_root) -> None:
    write_session("d1-cell00", make_frames(50), cell=0, zone="A1", day="2026-12-01")

    warnings = collect_data.earlier_state_conflicts(raw_root, "2026-12-01", room(doors="open"))
    assert warnings
    assert "d1-cell00" in warnings[0]
    assert "doors" in warnings[0]

    # A new day may legitimately be recorded with the door open.
    assert collect_data.earlier_state_conflicts(raw_root, "2026-12-02", room(doors="open")) == []


def test_leaf_size_is_chosen_on_training_sessions_only(write_session, raw_root, tmp_path) -> None:
    build_survey(write_session, days=2)
    out = tmp_path / "trained"
    status = train_localization.main(
        ["--data", str(raw_root), "--out", str(out), "--mode", "c", "--sealed", "2026-12-02"]
    )
    assert status == 0

    sidecar = json.loads((out / "zone_classifier.json").read_text(encoding="utf-8"))
    selection = sidecar["metrics"]["min_leaf_selection"]
    assert selection["chosen"] in selection["candidates"]
    assert sidecar["metrics"]["min_leaf"] == selection["chosen"]
    assert selection["folds"] == 5
    assert selection["training_sessions"]
    assert all(not session.startswith("2026-12-02") for session in selection["training_sessions"])
    assert set(selection["scores"]) == {str(leaf) for leaf in selection["candidates"]}


def test_leaf_selection_falls_back_with_one_session(write_session, raw_root) -> None:
    write_session("only", make_frames(400), cell=0, zone="A1", day="2026-12-01")
    samples = window_samples([load_session(raw_root / "only")], get_config())
    assert samples

    selection = select_min_samples_leaf(samples, get_config())
    assert selection["chosen"] == CLASSIFIER_MIN_LEAF
    assert selection["reason"]
    assert selection["scores"] == {}


def test_manifest_verifies_and_detects_a_change(write_session, raw_root) -> None:
    write_session("s1", make_frames(50), cell=0, zone="A1")

    manifest, count = data_manifest.write_manifest(raw_root)
    assert manifest.is_file()
    assert count == 2  # frames.bin + meta.json
    assert data_manifest.verify(raw_root)["ok"]

    (raw_root / "s1" / "frames.bin").write_bytes(b"\xa5\x5a")
    result = data_manifest.verify(raw_root)
    assert not result["ok"]
    assert result["changed"] == ["s1/frames.bin"]


def test_manifest_reports_a_missing_file(write_session, raw_root) -> None:
    write_session("s1", make_frames(50), cell=0, zone="A1")
    data_manifest.write_manifest(raw_root)
    (raw_root / "s1" / "meta.json").unlink()

    result = data_manifest.verify(raw_root)
    assert not result["ok"]
    assert result["missing"] == ["s1/meta.json"]


def test_manifest_copy_is_verified(write_session, raw_root, tmp_path) -> None:
    write_session("s1", make_frames(50), cell=0, zone="A1")
    data_manifest.write_manifest(raw_root)
    destination = tmp_path / "usb"

    result = data_manifest.copy_verified(raw_root, destination)
    assert result["ok"]
    assert (destination / "s1" / "meta.json").is_file()
    assert (destination / "MANIFEST.sha256").is_file()

    with pytest.raises(ValueError, match="not empty"):
        data_manifest.copy_verified(raw_root, destination)
