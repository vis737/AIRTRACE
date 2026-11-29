"""Provenance guards.

Simulated frames exist so the stack can be demonstrated and tested without
hardware. They must never become a training set or an accuracy claim by accident.
Training and evaluation tools call ``require_measured`` before producing numbers;
reports built from anything else must say so in their own heading.

The rule enforced here is deliberately blunt: metrics come from ``live`` frames
only. A replay of a live recording is still ``live`` provenance (the bytes were
measured), while anything the simulator produced is not, however realistic it looks.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from backend.contracts import SOURCE_LIVE, SOURCE_REPLAY, SOURCE_SIMULATED, CsiFrame


class ProvenanceError(RuntimeError):
    """Raised when a measurement claim is built on data that was not measured."""


@dataclass(frozen=True)
class ProvenanceSummary:
    total: int
    live: int
    simulated: int
    replay: int
    unknown: int

    @property
    def measured(self) -> int:
        return self.live

    @property
    def is_purely_measured(self) -> bool:
        return self.total > 0 and self.total == self.live

    def describe(self) -> str:
        return (
            f"{self.total} frames: {self.live} live, {self.simulated} simulated, "
            f"{self.replay} replay, {self.unknown} unknown"
        )


def summarise(frames: Iterable[CsiFrame]) -> ProvenanceSummary:
    live = simulated = replay = unknown = 0
    total = 0
    for frame in frames:
        total += 1
        if frame.source == SOURCE_LIVE:
            live += 1
        elif frame.source == SOURCE_SIMULATED:
            simulated += 1
        elif frame.source == SOURCE_REPLAY:
            replay += 1
        else:
            unknown += 1
    return ProvenanceSummary(total, live, simulated, replay, unknown)


def require_measured(frames: Iterable[CsiFrame], *, context: str = "metrics") -> ProvenanceSummary:
    """Refuse to continue unless every frame was measured on hardware.

    ``context`` names the claim being attempted so the error explains itself, e.g.
    ``train_spatial`` or ``evaluate``.
    """
    summary = summarise(frames)
    if summary.total == 0:
        raise ProvenanceError(f"{context}: no frames to work with")
    if summary.simulated or summary.replay or summary.unknown:
        raise ProvenanceError(
            f"{context}: refusing to produce results from non-measured data "
            f"({summary.describe()}); simulated data may test the pipeline, never "
            f"become a metric"
        )
    return summary


def describe_for_report(frames: Iterable[CsiFrame], *, context: str) -> str:
    """Human-readable provenance line that must accompany any report."""
    summary = summarise(frames)
    if summary.is_purely_measured:
        return f"{context}: all {summary.total} frames measured on hardware."
    return (
        f"{context}: {summary.describe()} - NOT a measurement result; "
        f"simulated/replayed data cannot support an accuracy claim."
    )
