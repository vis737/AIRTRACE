"""Mode A: fit signal over surveyed cells and predict the whole grid.

The prediction is a signal-strength map in dBm, not a position estimate. An
unmeasured cell is interpolated and its confidence reflects how far it is from
real measurements, so the dashboard can shade predicted-only cells honestly.

Methods: ExtraTrees (default, per-tree spread as uncertainty), IDW (inverse
distance weighting, spread from neighbour disagreement) and kNN with a distance
weighted average. Baselines and cross-validation live in ``tools/train_spatial.py``;
this module only fits and predicts.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import ExtraTreesRegressor
from sklearn.neighbors import KNeighborsRegressor

from backend import contracts
from backend.config import AppConfig

#: Below this the cell is reported as a dead zone.
DEAD_ZONE_DBM = -75.0


@dataclass(frozen=True)
class SurveyCell:
    """One surveyed grid cell: mean RSSI measured at its centre."""

    x: float
    y: float
    rssi: float
    samples: int = 1


@dataclass(frozen=True)
class GridPrediction:
    cells: list[list[float]]
    confidence: list[list[float]]
    measured: list[list[bool]]
    dead_zones: list[dict[str, object]]
    method: str
    cell_size_m: float

    def to_dict(self) -> dict[str, object]:
        return {
            "cells": self.cells,
            "confidence": self.confidence,
            "measured": self.measured,
            "dead_zones": self.dead_zones,
            "method": self.method,
            "cell_size_m": self.cell_size_m,
        }


def dead_zone_advice(rssi: float) -> str:
    """Plain-language next step for a weak cell."""
    if rssi < -85:
        return "Very weak: no usable link here. Move the AP or add a second one."
    if rssi < DEAD_ZONE_DBM:
        return "Weak: expect retries and drops. Reposition the AP or the sensor."
    return "Marginal: usable but close to the threshold."


class SpatialModel:
    """Grid regressor producing a heatmap, a confidence map and a measured mask."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._method = config.spatial.model
        self._cells: list[SurveyCell] = []
        self._model: object | None = None

    @property
    def method(self) -> str:
        return self._method

    @property
    def surveyed_cells(self) -> int:
        return len(self._cells)

    def fit(self, cells: list[SurveyCell]) -> None:
        if not cells:
            raise ValueError("cannot fit a spatial model without surveyed cells")
        self._cells = list(cells)
        features = np.asarray([[cell.x, cell.y] for cell in cells], dtype=float)
        targets = np.asarray([cell.rssi for cell in cells], dtype=float)

        if len(cells) < 4:
            # Too few points for a forest to mean anything; IDW is the honest choice.
            self._model = None
            return

        if self._method == "extra_trees":
            self._model = ExtraTreesRegressor(
                n_estimators=self._config.spatial.n_estimators,
                random_state=self._config.spatial.random_state,
                min_samples_leaf=1,
                n_jobs=1,
            ).fit(features, targets)
        elif self._method == "knn":
            self._model = KNeighborsRegressor(
                n_neighbors=min(self._config.spatial.k_neighbours, len(cells)),
                weights="distance",
            ).fit(features, targets)
        else:  # idw and gaussian_process fall back to IDW until M4 adds the GP baseline
            self._model = None

    def predict(self) -> GridPrediction:
        columns, rows = contracts.grid_dimensions(self._config.room)
        cell_w = self._config.room.width_m / columns
        cell_d = self._config.room.depth_m / rows

        measured: list[list[bool]] = [[False] * columns for _ in range(rows)]
        for cell in self._cells:
            column = min(columns - 1, max(0, int(cell.x // cell_w)))
            row = min(rows - 1, max(0, int(cell.y // cell_d)))
            measured[row][column] = True

        cells_out: list[list[float]] = []
        confidence: list[list[float]] = []
        for row in range(rows):
            row_values: list[float] = []
            row_conf: list[float] = []
            for column in range(columns):
                x = (column + 0.5) * cell_w
                y = (row + 0.5) * cell_d
                value, spread = self._predict_point(x, y)
                row_values.append(round(value, 2))
                row_conf.append(round(float(np.clip(spread, 0.0, 1.0)), 3))
            cells_out.append(row_values)
            confidence.append(row_conf)

        dead_zones = self._dead_zones(cells_out, cell_w, cell_d)
        return GridPrediction(
            cells=cells_out,
            confidence=confidence,
            measured=measured,
            dead_zones=dead_zones,
            method=self._method if self._model is not None or len(self._cells) >= 4 else "idw",
            cell_size_m=cell_w,
        )

    # -- internals -------------------------------------------------------- #

    def _predict_point(self, x: float, y: float) -> tuple[float, float]:
        if not self._cells:
            raise ValueError("fit() must be called before predict()")

        features = np.asarray([[x, y]], dtype=float)
        if isinstance(self._model, ExtraTreesRegressor):
            mean = float(self._model.predict(features)[0])
            tree_predictions = np.asarray(
                [tree.predict(features)[0] for tree in self._model.estimators_], dtype=float
            )
            std = float(np.std(tree_predictions))
            # 3 dB of tree disagreement is already a lot; map it to ~0.5 confidence.
            return mean, 1.0 / (1.0 + std / 3.0)
        if isinstance(self._model, KNeighborsRegressor):
            mean = float(self._model.predict(features)[0])
            distances, indices = self._model.kneighbors(features)
            neighbours = np.asarray(self._cell_rssi(), dtype=float)[indices[0]]
            spread_db = float(np.std(neighbours)) if len(neighbours) > 1 else 0.0
            near = float(np.mean(distances[0]))
            return mean, 1.0 / (1.0 + spread_db / 6.0 + near / 4.0)
        return self._idw(x, y)

    def _cell_rssi(self) -> list[float]:
        return [cell.rssi for cell in self._cells]

    def _idw(self, x: float, y: float) -> tuple[float, float]:
        power = self._config.spatial.idw_power
        weights: list[float] = []
        values: list[float] = []
        distances: list[float] = []
        for cell in self._cells:
            distance = float(np.hypot(cell.x - x, cell.y - y))
            distances.append(distance)
            weight = 1.0 / max(distance, 1e-3) ** power
            weights.append(weight)
            values.append(cell.rssi)
        weight_array = np.asarray(weights, dtype=float)
        value_array = np.asarray(values, dtype=float)
        mean = float(np.sum(weight_array * value_array) / np.sum(weight_array))
        # Confidence falls with distance to the nearest real measurement.
        nearest = min(distances)
        return mean, 1.0 / (1.0 + nearest / 2.0)

    def _dead_zones(
        self, cells: list[list[float]], cell_w: float, cell_d: float
    ) -> list[dict[str, object]]:
        zones: list[dict[str, object]] = []
        for row, row_values in enumerate(cells):
            for column, value in enumerate(row_values):
                if value < DEAD_ZONE_DBM:
                    zones.append(
                        {
                            "row": row,
                            "col": column,
                            "x": round((column + 0.5) * cell_w, 2),
                            "y": round((row + 0.5) * cell_d, 2),
                            "rssi": value,
                            "advice": dead_zone_advice(value),
                        }
                    )
        zones.sort(key=lambda zone: float(zone["rssi"]))
        return zones
