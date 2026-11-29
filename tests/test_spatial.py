"""Spatial model tests: grid shape, measured mask, uncertainty and dead zones."""

from __future__ import annotations

import math

import pytest

from backend import contracts
from backend.config import get_config
from backend.spatial_model import DEAD_ZONE_DBM, SpatialModel, SurveyCell


def survey_with_weak_corner() -> list[SurveyCell]:
    cells: list[SurveyCell] = []
    for cell in contracts.grid_cells(get_config().room):
        distance = max(0.5, math.hypot(float(cell["x"]) - 0.5, float(cell["y"]) - 0.5))
        rssi = -40 - 22 * math.log10(distance)
        if cell["col"] == 5 and float(cell["y"]) > 3.0:
            rssi = -92.0
        cells.append(SurveyCell(x=float(cell["x"]), y=float(cell["y"]), rssi=rssi))
    return cells


def test_prediction_covers_the_grid() -> None:
    config = get_config()
    columns, rows = contracts.grid_dimensions(config.room)
    model = SpatialModel(config)
    model.fit(survey_with_weak_corner())
    prediction = model.predict()
    assert len(prediction.cells) == rows
    assert all(len(row) == columns for row in prediction.cells)
    assert len(prediction.confidence) == rows
    assert len(prediction.measured) == rows


def test_measured_mask_matches_surveyed_cells() -> None:
    config = get_config()
    cells = survey_with_weak_corner()
    model = SpatialModel(config)
    model.fit(cells)
    prediction = model.predict()
    measured = sum(1 for row in prediction.measured for flag in row if flag)
    assert measured == len(cells)


def test_confidence_is_normalised() -> None:
    model = SpatialModel(get_config())
    model.fit(survey_with_weak_corner())
    prediction = model.predict()
    for row in prediction.confidence:
        for value in row:
            assert 0.0 <= value <= 1.0


def test_dead_zones_are_reported_with_advice() -> None:
    model = SpatialModel(get_config())
    model.fit(survey_with_weak_corner())
    prediction = model.predict()
    assert prediction.dead_zones, "the weak corner should be flagged"
    assert all(float(zone["rssi"]) < DEAD_ZONE_DBM for zone in prediction.dead_zones)
    assert all(str(zone["advice"]) for zone in prediction.dead_zones)


def test_idw_needs_no_forest() -> None:
    config = get_config()
    spatial = config.spatial.model_copy(update={"model": "idw"})
    model = SpatialModel(config.model_copy(update={"spatial": spatial}))
    model.fit(survey_with_weak_corner()[:6])
    prediction = model.predict()
    assert prediction.method == "idw"
    assert prediction.cells


def test_fit_requires_cells() -> None:
    with pytest.raises(ValueError):
        SpatialModel(get_config()).fit([])
