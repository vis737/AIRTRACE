"""Contract tests: CRC, frame geometry, CSI subcarrier table, coordinates, grid."""

from __future__ import annotations

import pytest

from backend import contracts
from backend.config import get_config


def test_crc16_ccitt_check_value() -> None:
    # Standard check value for CRC-16/CCITT-FALSE.
    assert contracts.crc16_ccitt(b"123456789") == 0x29B1


def test_crc16_ccitt_detects_single_bit_flip() -> None:
    original = bytes(range(32))
    flipped = bytearray(original)
    flipped[7] ^= 0x01
    assert contracts.crc16_ccitt(original) != contracts.crc16_ccitt(bytes(flipped))


def test_frame_struct_sizes() -> None:
    assert contracts.HEADER_SIZE == 6
    assert contracts.CSI_HEADER_SIZE == 13
    assert contracts.STATS_SIZE == 24
    assert contracts.HELLO_SIZE == 12
    assert contracts.frame_overhead(contracts.CSI_HEADER_SIZE + contracts.CSI_BYTES) == 149


def test_frame_magic_is_two_distinct_bytes() -> None:
    assert contracts.FRAME_MAGIC == b"\xa5\x5a"
    assert contracts.FRAME_MAGIC[0] != contracts.FRAME_MAGIC[1]


def test_csi_geometry() -> None:
    assert contracts.CSI_SUBCARRIERS == 64
    assert contracts.CSI_BYTES == 128
    assert len(contracts.LLTF_BINS) == 64
    assert contracts.LLTF_BINS[0] == -32
    assert contracts.LLTF_BINS[-1] == 31


def test_subcarrier_tables_partition_the_array() -> None:
    used = set(contracts.USED_SUBCARRIER_INDICES)
    nulls = set(contracts.NULL_SUBCARRIER_INDICES)
    assert used.isdisjoint(nulls)
    assert used | nulls == set(range(contracts.CSI_SUBCARRIERS))
    assert len(used) == 52
    assert len(nulls) == 12
    assert list(contracts.NULL_SUBCARRIER_INDICES) == [0, 1, 2, 3, 4, 5, 32, 59, 60, 61, 62, 63]


def test_subcarrier_tables_match_bin_layout() -> None:
    for index in contracts.USED_SUBCARRIER_INDICES:
        bin_index = index - contracts.LLTF_BIN_OFFSET
        assert bin_index != 0
        assert -26 <= bin_index <= 26
    for index in contracts.NULL_SUBCARRIER_INDICES:
        bin_index = index - contracts.LLTF_BIN_OFFSET
        assert bin_index == 0 or abs(bin_index) > 26


def test_room_to_three_maps_centre_to_origin() -> None:
    room = get_config().room
    x, y, z = contracts.room_to_three(room.width_m / 2, room.depth_m / 2, 0.0, room)
    assert (x, y, z) == (0.0, 0.0, 0.0)


def test_room_to_three_maps_height_to_three_y() -> None:
    room = get_config().room
    _, three_y, three_z = contracts.room_to_three(0.0, 0.0, room.height_m, room)
    assert three_y == pytest.approx(room.height_m)
    assert three_z == pytest.approx(-room.depth_m / 2)


def test_grid_covers_every_cell_centre_inside_room() -> None:
    room = get_config().room
    cells = contracts.grid_cells(room)
    assert len(cells) == contracts.cell_count(room) == 30
    for cell in cells:
        assert 0 < float(cell["x"]) < room.width_m
        assert 0 < float(cell["y"]) < room.depth_m
    assert [cell["index"] for cell in cells] == list(range(30))
    assert (cells[0]["x"], cells[0]["y"]) == (0.5, 0.5)


def test_ws_contract_is_complete() -> None:
    assert contracts.WS_SCHEMA_VERSION == 1
    assert set(contracts.WS_TOP_LEVEL_KEYS) == {
        "schema_version",
        "ts",
        "mode",
        "source",
        "link",
        "presence",
        "activity",
        "position",
        "heatmap",
        "waterfall",
        "aps",
        "alerts",
        "health",
    }
    assert contracts.WS_SOURCES == ("live", "simulated", "replay")
    assert contracts.WS_MODES == ("A", "B", "C")


def test_disclaimers_are_present() -> None:
    assert "cannot sense direction" in contracts.POSITION_DISCLAIMER
    assert "not proof of attack" in contracts.SECURITY_DISCLAIMER
