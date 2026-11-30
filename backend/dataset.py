"""Turn sessions into samples, and samples into honest splits.

Two views of the data, matching the two localization modes:

* **cell samples** — one mean RSSI per surveyed cell, used by Mode A (coverage map);
* **window samples** — one feature v1 vector per window, used by Mode C (zone).

Splits are the part that decides whether a number means anything. Leave-one-cell-out
and a spatial block hold-out remove whole places, never just rows of a shuffled
table, because neighbouring windows share almost everything and a random split
would measure memorisation.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from backend import contracts
from backend.capture import SessionLabel
from backend.config import AppConfig
from backend.sessions import Session, session_windows

#: Cells along each edge of the block removed by the spatial block hold-out.
BLOCK_CELLS = 2


@dataclass(frozen=True)
class CellSample:
    """Mean RSSI measured while the receiver stood at one grid cell."""

    session_id: str
    cell: int
    row: int
    col: int
    x: float
    y: float
    zone: str
    rssi: float
    frames: int


@dataclass(frozen=True)
class WindowSample:
    """One feature window, with the place and condition it was recorded in."""

    session_id: str
    features: np.ndarray
    cell: int | None
    zone: str | None
    condition: str
    kind: str
    day: str


class DatasetError(ValueError):
    """Raised when the data on disk cannot support the requested evaluation."""


def _grid_lookup(config: AppConfig) -> dict[int, dict[str, float | int]]:
    return {int(cell["index"]): cell for cell in contracts.grid_cells(config.room)}


def _label_for(session: Session) -> SessionLabel:
    if session.label is None:
        raise DatasetError(f"session {session.id} has no label; re-record it with a --label")
    return session.label


def cell_samples(sessions: list[Session], config: AppConfig) -> list[CellSample]:
    """One sample per surveyed cell, from sessions labelled ``kind: survey``."""
    grid = _grid_lookup(config)
    samples: list[CellSample] = []
    for session in sessions:
        if session.label is None or session.label.kind != "survey":
            continue
        cell_index = session.label.cell
        if cell_index is None or cell_index not in grid:
            raise DatasetError(f"session {session.id} is a survey label without a valid cell index")
        if not session.frames:
            continue
        cell = grid[cell_index]
        rssi = float(np.mean([frame.rssi for frame in session.frames]))
        samples.append(
            CellSample(
                session_id=session.id,
                cell=cell_index,
                row=int(cell["row"]),
                col=int(cell["col"]),
                x=float(cell["x"]),
                y=float(cell["y"]),
                zone=contracts.zone_of(config.room, float(cell["x"]), float(cell["y"])),
                rssi=rssi,
                frames=len(session.frames),
            )
        )
    return samples


def window_samples(sessions: list[Session], config: AppConfig) -> list[WindowSample]:
    """Feature windows for zone training and presence evaluation."""
    samples: list[WindowSample] = []
    for session in sessions:
        if session.label is None:
            continue
        vectors = session_windows(session, config)
        if not vectors:
            continue
        label = session.label
        zone = label.zone
        if zone is None and label.cell is not None:
            cell = _grid_lookup(config).get(label.cell)
            if cell is not None:
                zone = contracts.zone_of(config.room, float(cell["x"]), float(cell["y"]))
        for vector in vectors:
            samples.append(
                WindowSample(
                    session_id=session.id,
                    features=vector,
                    cell=label.cell,
                    zone=zone,
                    condition=label.condition if label.condition != "unknown" else label.kind,
                    kind=label.kind,
                    day=label.day,
                )
            )
    return samples


def leave_one_cell_out(
    samples: list[CellSample],
) -> list[tuple[int, list[CellSample], list[CellSample]]]:
    """``(held_out_cell, train, test)`` for every cell, one at a time."""
    cells = sorted({sample.cell for sample in samples})
    folds: list[tuple[int, list[CellSample], list[CellSample]]] = []
    for cell in cells:
        train = [sample for sample in samples if sample.cell != cell]
        test = [sample for sample in samples if sample.cell == cell]
        folds.append((cell, train, test))
    return folds


def corner_cells(config: AppConfig, cells_per_side: int = BLOCK_CELLS) -> set[int]:
    """The cell indices of one whole corner, the block hold-out's removed region."""
    columns, rows = contracts.grid_dimensions(config.room)
    if cells_per_side < 1 or cells_per_side >= min(columns, rows):
        raise DatasetError(
            f"a {cells_per_side}x{cells_per_side} block does not fit a {columns}x{rows} grid"
        )
    selected = {
        cell["index"]
        for cell in contracts.grid_cells(config.room)
        if int(cell["row"]) < cells_per_side and int(cell["col"]) < cells_per_side
    }
    return {int(index) for index in selected}


def spatial_block_holdout(
    samples: list[CellSample], config: AppConfig, cells_per_side: int = BLOCK_CELLS
) -> tuple[list[CellSample], list[CellSample]]:
    """Hold out an entire corner: ``(train, held_out)``.

    Nothing adjacent to the removed block may remain in the training set either,
    which is what makes this harder than leave-one-cell-out: the model has to
    extrapolate into a region it has no neighbour for.
    """
    block = corner_cells(config, cells_per_side)
    train = [sample for sample in samples if sample.cell not in block]
    held = [sample for sample in samples if sample.cell in block]
    if not held:
        raise DatasetError("no samples fall inside the corner block; nothing to hold out")
    if not train:
        raise DatasetError("holding out the corner block leaves no training cells")
    return train, held


def sealed_split(sessions: list[Session], sealed_id: str) -> tuple[list[Session], list[Session]]:
    """Split off the session that is never used for tuning: ``(train, sealed)``."""
    sealed = [session for session in sessions if session.id == sealed_id]
    if not sealed:
        raise DatasetError(f"sealed session {sealed_id!r} is not among the recordings")
    train = [session for session in sessions if session.id != sealed_id]
    if not train:
        raise DatasetError("nothing is left to train on once the sealed session is removed")
    return train, sealed
