"""The capture protocol and the static-capture check.

Constructed fixtures: these tests prove the accounting and the movement check, not
anything about a real room.
"""

from __future__ import annotations

import pytest

from backend.capture import (
    CaptureError,
    CapturePoint,
    CaptureProtocol,
    SessionLabel,
    static_check,
    window_variability_series,
)
from backend.config import get_config
from tests.conftest import make_frames


def test_protocol_roundtrips_through_metadata() -> None:
    protocol = CaptureProtocol(
        tx=CapturePoint(0.5, 0.5, 1.2, "vertical"),
        rx=CapturePoint(3.0, 2.5, 1.1, "horizontal"),
        doors="open",
        furniture="two chairs",
        person="absent",
        notes="first day",
    )
    restored = CaptureProtocol.from_dict(protocol.to_dict())
    assert restored == protocol
    assert restored.rx.orientation == "horizontal"
    assert restored.doors == "open"


def test_protocol_rejects_a_receiver_outside_the_room() -> None:
    room = get_config().room
    protocol = CaptureProtocol(
        tx=CapturePoint(0.5, 0.5, 1.2),
        rx=CapturePoint(99.0, 2.5, 1.1),
    )
    with pytest.raises(CaptureError, match="rx.x"):
        protocol.validate(room)


def test_protocol_rejects_an_unknown_orientation() -> None:
    room = get_config().room
    protocol = CaptureProtocol(
        tx=CapturePoint(0.5, 0.5, 1.2, "sideways"),  # type: ignore[arg-type]
        rx=CapturePoint(3.0, 2.5, 1.1),
    )
    with pytest.raises(CaptureError, match="orientation"):
        protocol.validate(room)


def test_label_roundtrip() -> None:
    label = SessionLabel(kind="survey", cell=7, zone="B2", day="2026-12-01")
    assert SessionLabel.from_dict(label.to_dict()) == label


def test_static_check_passes_a_steady_capture() -> None:
    frames = make_frames(250)  # 5 s at 50 Hz, no variation at all
    check = static_check(frames, window_seconds=1.0)
    assert check.animated is False
    assert check.ratio == pytest.approx(1.0)
    assert check.motion_score == 0
    assert "noise floor" in check.reason


def test_static_check_flags_a_person_walking_in() -> None:
    frames = make_frames(400, moving_from=200, moving_amplitude=120)
    check = static_check(frames, window_seconds=1.0)
    assert check.animated is True
    assert check.peak > check.baseline
    assert "moved during the capture" in check.reason


def test_static_check_needs_enough_windows() -> None:
    with pytest.raises(ValueError, match="at least two windows"):
        window_variability_series(make_frames(40), window_seconds=1.0)
