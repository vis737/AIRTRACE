"""Provenance tests: metrics require measured data, and reports must say so."""

from __future__ import annotations

import pytest

from backend.contracts import CSI_BYTES, CsiFrame
from backend.provenance import (
    ProvenanceError,
    describe_for_report,
    require_measured,
    summarise,
)


def frame(source: str, seq: int = 0) -> CsiFrame:
    return CsiFrame(
        seq=seq,
        rx_ts_us=seq,
        rssi=-50,
        noise_floor=-92,
        channel=6,
        csi=bytes(CSI_BYTES),
        source=source,
    )


def test_summary_counts_sources() -> None:
    summary = summarise([frame("live"), frame("live"), frame("simulated"), frame("replay")])
    assert (summary.live, summary.simulated, summary.replay) == (2, 1, 1)
    assert summary.is_purely_measured is False


def test_require_measured_accepts_live_frames() -> None:
    summary = require_measured([frame("live"), frame("live")], context="train_spatial")
    assert summary.measured == 2
    assert summary.is_purely_measured is True


def test_require_measured_refuses_simulated_data() -> None:
    with pytest.raises(ProvenanceError, match="non-measured"):
        require_measured([frame("live"), frame("simulated")], context="train_spatial")


def test_require_measured_refuses_replay() -> None:
    with pytest.raises(ProvenanceError):
        require_measured([frame("replay")], context="evaluate")


def test_require_measured_refuses_empty_input() -> None:
    with pytest.raises(ProvenanceError, match="no frames"):
        require_measured([], context="evaluate")


def test_report_line_is_explicit_for_simulated_data() -> None:
    text = describe_for_report([frame("simulated")], context="pipeline test")
    assert "NOT a measurement result" in text


def test_report_line_is_plain_for_measured_data() -> None:
    text = describe_for_report([frame("live")], context="survey")
    assert "measured on hardware" in text
