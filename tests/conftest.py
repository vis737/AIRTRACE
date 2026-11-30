"""Fixtures that build session directories on disk, the way the bench will.

These sessions are *constructed for tests*, not measurements: they exercise the
plumbing (labels, capture protocols, splits, metrics). Any number they produce is a
property of the fixture, never of the hardware.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from backend.capture import CapturePoint, CaptureProtocol, SessionLabel
from backend.config import get_config
from backend.contracts import CsiFrame
from backend.recorder import Recorder

AMP_DEFAULT = 40


def make_frame(
    seq: int, amplitude: int = AMP_DEFAULT, *, rssi: int = -50, ts_us: int | None = None
):
    ts = seq * 20_000 if ts_us is None else ts_us
    raw = bytearray()
    for _ in range(64):
        raw.append(amplitude)  # imaginary part carries the amplitude
        raw.append(0)  # real part
    return CsiFrame(seq=seq, rx_ts_us=ts, rssi=rssi, noise_floor=-95, channel=6, csi=bytes(raw))


def make_frames(
    count: int,
    *,
    amplitude: int = AMP_DEFAULT,
    moving_from: int | None = None,
    moving_amplitude: int = 90,
    start_seq: int = 0,
    rssi: int = -50,
) -> list[CsiFrame]:
    """Frames with a stable amplitude, or a change at ``moving_from`` (movement)."""
    frames = []
    for index in range(count):
        amp = moving_amplitude if moving_from is not None and index >= moving_from else amplitude
        frames.append(make_frame(start_seq + index, amp, rssi=rssi))
    return frames


def make_alternating(
    count: int, *, low: int = 60, high: int = 140, start_seq: int = 0
) -> list[CsiFrame]:
    """Frames whose amplitude flips every packet: a person moving the whole time."""
    return [make_frame(start_seq + index, high if index % 2 else low) for index in range(count)]


def default_protocol(rx=(3.0, 2.5, 1.1), tx=(0.5, 0.5, 1.2)) -> CaptureProtocol:
    return CaptureProtocol(
        tx=CapturePoint(*tx, "vertical"),
        rx=CapturePoint(*rx, "vertical"),
        doors="closed",
        furniture="desk at south wall",
    )


WriteSession = Callable[..., Path]


@pytest.fixture
def raw_root(tmp_path) -> Path:
    """The session root every fixture-written session lands in."""
    return tmp_path / "raw"


@pytest.fixture
def write_session(raw_root) -> WriteSession:
    """Write one session under ``raw_root`` and return its directory."""

    def writer(
        session_id: str,
        frames: list[CsiFrame],
        *,
        source: str = "live",
        kind: str = "survey",
        cell: int | None = None,
        zone: str | None = None,
        condition: str = "unknown",
        day: str = "2026-12-01",
        protocol: CaptureProtocol | None = None,
        warnings: list[str] | None = None,
        root: Path | None = None,
    ) -> Path:
        label = SessionLabel(
            kind=kind,  # type: ignore[arg-type]
            cell=cell,
            zone=zone,
            condition=condition,  # type: ignore[arg-type]
            day=day,
        )
        recorder = Recorder(
            root or raw_root,
            session_id,
            source=source,
            config=get_config(),
            capture=default_protocol() if protocol is None else protocol,
            label=label,
            warnings=warnings,
            firmware_version="0.4.0",
        )
        with recorder:
            recorder.extend(frames)
        return recorder.directory

    return writer
