"""Capture protocol: the physical facts a session must record about itself.

A CSI fingerprint is a measurement of a *configuration*, not only of a room. If the
receiver sat at a different height, pointed the other way, or was recorded with the
door open, the model learns that difference as if it were geometry. So every
session records where both boards were, how they were oriented, and what the room
was doing, and a cell whose capture cannot be described is not usable as training
data.

The same module holds the static-capture check: a cell is only a valid fingerprint
if nobody moved while it was recorded.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Literal

import numpy as np

from backend.config import RoomConfig
from backend.contracts import CsiFrame
from backend.features import temporal_variability

Orientation = Literal["vertical", "horizontal"]
Doors = Literal["open", "closed", "mixed"]
Occupancy = Literal["absent", "present"]

ORIENTATIONS: tuple[str, ...] = ("vertical", "horizontal")
DOOR_STATES: tuple[str, ...] = ("open", "closed", "mixed")

#: Fields that must not change inside one survey day. The room is the measurement,
#: so a door or a sofa moving halfway through a survey is a different room.
ROOM_STATE_FIELDS: tuple[str, ...] = ("doors", "furniture")

#: A window whose variability is this many times the session's own median is not
#: a static capture; the person (or a door, or a fan) moved during it.
MOTION_RATIO_LIMIT = 2.5
#: Motion score above this is also treated as movement.
MOTION_SCORE_LIMIT = 60


class CaptureError(ValueError):
    """A capture description that cannot be trusted."""


@dataclass(frozen=True)
class CapturePoint:
    """Where one board stood, in room coordinates."""

    x: float
    y: float
    z: float
    orientation: Orientation = "vertical"

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> CapturePoint:
        try:
            return cls(
                x=float(raw["x"]),
                y=float(raw["y"]),
                z=float(raw["z"]),
                orientation=str(raw.get("orientation", "vertical")),  # type: ignore[arg-type]
            )
        except (KeyError, TypeError, ValueError) as error:
            raise CaptureError(f"capture point needs numeric x, y, z: {error}") from error

    def errors(self, room: RoomConfig, name: str) -> list[str]:
        problems: list[str] = []
        if not 0.0 <= self.x <= room.width_m:
            problems.append(f"{name}.x={self.x} outside 0..{room.width_m}")
        if not 0.0 <= self.y <= room.depth_m:
            problems.append(f"{name}.y={self.y} outside 0..{room.depth_m}")
        if not 0.0 <= self.z <= room.height_m:
            problems.append(f"{name}.z={self.z} outside 0..{room.height_m}")
        if self.orientation not in ORIENTATIONS:
            problems.append(f"{name}.orientation={self.orientation!r} is not {ORIENTATIONS}")
        return problems


@dataclass(frozen=True)
class CaptureProtocol:
    """Everything a session must say about how it was taken."""

    tx: CapturePoint
    rx: CapturePoint
    doors: Doors = "closed"
    furniture: str = ""
    person: Occupancy = "absent"
    notes: str = ""

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> CaptureProtocol:
        if not isinstance(raw, dict):
            raise CaptureError("capture must be a mapping")
        return cls(
            tx=CapturePoint.from_dict(raw.get("tx", {})),  # type: ignore[arg-type]
            rx=CapturePoint.from_dict(raw.get("rx", {})),  # type: ignore[arg-type]
            doors=str(raw.get("doors", "closed")),  # type: ignore[arg-type]
            furniture=str(raw.get("furniture", "")),
            person=str(raw.get("person", "absent")),  # type: ignore[arg-type]
            notes=str(raw.get("notes", "")),
        )

    def errors(self, room: RoomConfig) -> list[str]:
        problems = self.tx.errors(room, "tx") + self.rx.errors(room, "rx")
        if self.doors not in DOOR_STATES:
            problems.append(f"doors={self.doors!r} is not {DOOR_STATES}")
        if self.person not in ("absent", "present"):
            problems.append(f"person={self.person!r} is not absent/present")
        return problems

    def validate(self, room: RoomConfig) -> None:
        problems = self.errors(room)
        if problems:
            raise CaptureError("; ".join(problems))


def _normalise_state(value: str) -> str:
    """Compare furniture text by meaning, not by spacing or capitalisation."""
    return " ".join(value.split()).casefold()


def _display_state(value: str) -> str:
    return value.strip() if value.strip() else "(empty)"


@dataclass(frozen=True)
class StateEntry:
    """One session's room state, for the same-day consistency check."""

    session_id: str
    day: str
    capture: CaptureProtocol


@dataclass(frozen=True)
class RoomStateConflict:
    """A field that differed between sessions recorded on the same day."""

    day: str
    field: str
    groups: tuple[tuple[str, tuple[str, ...]], ...]

    def message(self) -> str:
        detail = " vs ".join(
            f"{value} in {', '.join(session_ids)}" for value, session_ids in self.groups
        )
        return f"{self.day}: {self.field} changed within the survey ({detail})"


def compare_room_state(reference: CaptureProtocol, other: CaptureProtocol) -> list[str]:
    """Door and furniture differences between two sessions, phrased for an operator."""
    problems: list[str] = []
    if reference.doors != other.doors:
        problems.append(f"doors {reference.doors!r} vs {other.doors!r}")
    if _normalise_state(reference.furniture) != _normalise_state(other.furniture):
        problems.append(
            f"furniture {_display_state(reference.furniture)!r} vs "
            f"{_display_state(other.furniture)!r}"
        )
    return problems


def room_state_conflicts(entries: Sequence[StateEntry]) -> list[RoomStateConflict]:
    """Conflicts inside one day, never between days.

    Day-to-day change is expected - that is exactly what the sealed day measures. A
    change *inside* one survey is not: the model would learn the change as if it
    were geometry, and no later analysis can separate the two again.
    """
    by_day: dict[str, list[StateEntry]] = {}
    for entry in entries:
        by_day.setdefault(entry.day or "(no day)", []).append(entry)

    conflicts: list[RoomStateConflict] = []
    for day, group in by_day.items():
        for field in ROOM_STATE_FIELDS:
            buckets: dict[str, tuple[str, list[str]]] = {}
            for entry in group:
                raw = str(getattr(entry.capture, field))
                display, session_ids = buckets.setdefault(
                    _normalise_state(raw), (_display_state(raw), [])
                )
                session_ids.append(entry.session_id)
            if len(buckets) > 1:
                conflicts.append(
                    RoomStateConflict(
                        day=day,
                        field=field,
                        groups=tuple(
                            (display, tuple(session_ids))
                            for display, session_ids in buckets.values()
                        ),
                    )
                )
    return conflicts


#: Labels a session can carry. ``survey`` cells feed Mode A, ``empty``/``occupied``
#: feed the presence evaluation; anything else is excluded by the trainers.
SessionKind = Literal["survey", "empty", "occupied", "other"]


@dataclass(frozen=True)
class SessionLabel:
    """What this session measured, and where."""

    kind: SessionKind
    cell: int | None = None
    zone: str | None = None
    condition: Literal["empty", "occupied", "unknown"] = "unknown"
    day: str = ""
    person: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> SessionLabel:
        try:
            return cls(
                kind=str(raw["kind"]),  # type: ignore[arg-type]
                cell=None if raw.get("cell") is None else int(raw["cell"]),  # type: ignore[arg-type]
                zone=None if raw.get("zone") is None else str(raw["zone"]),
                condition=str(raw.get("condition", "unknown")),  # type: ignore[arg-type]
                day=str(raw.get("day", "")),
                person=str(raw.get("person", "")),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise CaptureError(f"session label needs a kind: {error}") from error


@dataclass(frozen=True)
class StaticCheck:
    """Verdict for a capture that claims to be static."""

    window_seconds: float
    windows: int
    baseline: float
    peak: float
    ratio: float
    motion_score: int
    animated: bool
    reason: str

    def summary(self) -> str:
        state = "MOVEMENT DETECTED" if self.animated else "static"
        return (
            f"{state}: {self.windows} x {self.window_seconds:g}s windows, "
            f"variability median {self.baseline:.3f}, peak {self.peak:.3f}, "
            f"ratio {self.ratio:.2f} (limit {MOTION_RATIO_LIMIT}), "
            f"motion score {self.motion_score}"
        )


def window_variability_series(
    frames: list[CsiFrame], window_seconds: float
) -> tuple[list[float], float]:
    """Variability per non-overlapping time window, plus the window length in seconds.

    Windows are cut on the receive clock. A window with fewer than three frames is
    skipped rather than padded: padding would fabricate a flat window and hide the
    movement this check exists to find.
    """
    if window_seconds <= 0:
        raise ValueError("window_seconds must be positive")
    if len(frames) < 6:
        raise ValueError("static check needs at least 6 frames")

    ordered = sorted(frames, key=lambda frame: frame.rx_ts_us)
    start = ordered[0].rx_ts_us
    end = ordered[-1].rx_ts_us
    span_us = int(window_seconds * 1_000_000)
    step_us = max(1, span_us // 2)

    # Windows overlap by half so a change at any instant falls inside a window
    # rather than between two of them; a step at a window boundary would otherwise
    # look like two perfectly steady captures.
    windows: list[list[CsiFrame]] = []
    offsets = range(start, max(start + 1, end - span_us + 1), step_us)
    for offset in offsets:
        bucket = [frame for frame in ordered if offset <= frame.rx_ts_us < offset + span_us]
        if len(bucket) >= 3:
            windows.append(bucket)

    scores = [temporal_variability(bucket) for bucket in windows]
    if len(scores) < 2:
        raise ValueError(
            f"need at least two windows of 3+ frames to judge movement, got {len(scores)}"
        )
    return scores, float(window_seconds)


def static_check(frames: list[CsiFrame], window_seconds: float = 1.0) -> StaticCheck:
    """Judge whether a recording was really static.

    The room's own noise floor is the reference, not an absolute number: a window is
    movement if it varies this many times more than the quietest window of the same
    capture. An empty room with a noisy link therefore does not make every capture
    look animated, and a person walking in a quiet room cannot slip through.
    """
    scores, seconds = window_variability_series(frames, window_seconds)
    array = np.asarray(scores, dtype=float)
    baseline = float(np.median(array))
    peak = float(array.max())
    # A completely frozen capture has no scale, so any variation is movement.
    ratio = (float("inf") if peak > 0 else 1.0) if baseline <= 0 else peak / baseline

    # Same shape as the live detector's score, against the quietest window.
    full_scale = 4.0
    motion_score = int(round(100 * min(1.0, max(0.0, (ratio - 1.0) / (full_scale - 1.0)))))
    animated = ratio > MOTION_RATIO_LIMIT or motion_score > MOTION_SCORE_LIMIT
    reason = (
        f"peak variability is {ratio:.2f}x the quietest window "
        f"(limit {MOTION_RATIO_LIMIT}x); someone moved during the capture"
        if animated
        else "variability stays within the room's own noise floor"
    )
    return StaticCheck(
        window_seconds=seconds,
        windows=len(scores),
        baseline=baseline,
        peak=peak,
        ratio=ratio,
        motion_score=motion_score,
        animated=animated,
        reason=reason,
    )
