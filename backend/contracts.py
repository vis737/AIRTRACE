"""The single source of truth for every AirTrace contract.

Nothing in this file is guessed from memory: each constant carries the authority
it comes from. Firmware mirrors these values, the dashboard gets them generated
by ``tools/gen_contracts.py``, and ``docs/CONTRACTS.md`` documents them.

Authorities used:
  * esp-csi ``examples/get-started/csi_send/main/app_main.c`` - ESP-NOW per-peer
    rate config (``esp_now_set_peer_rate_config`` + ``esp_now_rate_config_t``).
  * esp-csi ``examples/get-started/tools/csi_data_read_parse.py`` - CSI buffer is
    a flat int8 array, ``complex(raw[2*i+1], raw[2*i])`` per subcarrier, i.e.
    **imaginary part first, then real**, 128 values for the 64-subcarrier L-LTF.
  * IEEE 802.11 OFDM 20 MHz numerology - 52 used subcarriers (-26..-1, 1..26),
    DC at 0 and the guard bands null. See ``NULL_SUBCARRIER_INDICES`` for the
    documented assumption about array ordering and how it is verified.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from enum import IntEnum

from backend.config import RoomConfig

# --------------------------------------------------------------------------- #
# Frame transport
# --------------------------------------------------------------------------- #

FRAME_MAGIC = b"\xa5\x5a"
FRAME_VERSION = 1

#: [magic 2][version 1][type 1][payload length 2 LE] followed by payload and crc.
HEADER_STRUCT = struct.Struct("<2sBBH")
CRC_STRUCT = struct.Struct("<H")
HEADER_SIZE = HEADER_STRUCT.size  # 6
CRC_SIZE = CRC_STRUCT.size  # 2
MAX_PAYLOAD = 1024


class FrameType(IntEnum):
    """UART frame types sent by the RX board."""

    CSI = 0x01
    STATS = 0x02
    HELLO = 0x03


#: seq u32, rx timestamp us u32, rssi i8, noise floor i8, channel u8, csi len u16
CSI_HEADER_STRUCT = struct.Struct("<IIbbBH")
CSI_HEADER_SIZE = CSI_HEADER_STRUCT.size  # 13

#: dropped u32, rejected u32, unparsed u32, uptime_ms u32, rx_frames u32,
#: rx_rate_cps u16, channel u8, mode u8, rejected_len_last u16, rejected_mac 6s,
#: then ``STATS_BINS * (len u16, count u16)`` and rejected_other u16.
#:
#: ``rejected`` counts CSI callbacks the RX refused because the length was not
#: 128 bytes or the sender MAC was not the configured TX; ``unparsed`` counts
#: frames whose payload did not carry the TX header, so their sequence number is
#: the receiver's own and must not be used for loss figures.
#:
#: The last rejected length, its sender MAC and a small length histogram exist so
#: that "every frame rejected" is diagnosable without a debugger: a wrong CSI
#: length shows up as ``rejected_len_last`` being something other than 128.
STATS_BINS = 8
STATS_STRUCT = struct.Struct("<IIIIIHBBH6s17H")
STATS_SIZE = STATS_STRUCT.size  # 66

#: fw major/minor/patch u8 x3, channel u8, mac 6s, frame mode u8, target u8
HELLO_STRUCT = struct.Struct("<BBBB6sBB")
HELLO_SIZE = HELLO_STRUCT.size  # 12

#: Mode field values inside STATS.
FRAME_MODE_BINARY = 0
FRAME_MODE_TEXT = 1


def crc16_ccitt(payload: bytes, initial: int = 0xFFFF) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no xorout).

    Both firmware and Python must produce identical values; the check value for
    ``b"123456789"`` is ``0x29B1`` and is asserted in the test suite.
    """
    crc = initial & 0xFFFF
    for byte in payload:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def frame_overhead(payload_length: int) -> int:
    """Total wire bytes for a payload of this length."""
    return HEADER_SIZE + payload_length + CRC_SIZE


# --------------------------------------------------------------------------- #
# CSI geometry
# --------------------------------------------------------------------------- #

#: LTF subcarriers reported by the ESP32 for a 20 MHz L-LTF frame.
CSI_SUBCARRIERS = 64
#: int8 two's complement, two values (imag, real) per subcarrier.
CSI_BYTES = CSI_SUBCARRIERS * 2  # 128

#: Array index i is assumed to carry subcarrier ``i - CSI_SUBCARRIERS // 2``.
#: The raw array is always transmitted and recorded in full; only Python drops
#: nulls, so a corrected offset never costs a re-record.
LLTF_BIN_OFFSET = CSI_SUBCARRIERS // 2  # 32
LLTF_BINS: tuple[int, ...] = tuple(range(-LLTF_BIN_OFFSET, LLTF_BIN_OFFSET))

_USED_BAND = range(-26, 27)  # -26..26 inclusive, DC excluded below


def _is_used_subcarrier(bin_index: int) -> bool:
    return bin_index != 0 and bin_index in _USED_BAND


#: 52 indices that carry data/pilots.
USED_SUBCARRIER_INDICES: tuple[int, ...] = tuple(
    i for i, bin_index in enumerate(LLTF_BINS) if _is_used_subcarrier(bin_index)
)  # (6..31, 33..58)
#: 12 indices that are DC or guard bands: 0..5 (-32..-27), 32 (DC), 59..63 (27..31).
NULL_SUBCARRIER_INDICES: tuple[int, ...] = tuple(
    i for i, bin_index in enumerate(LLTF_BINS) if not _is_used_subcarrier(bin_index)
)  # (0,1,2,3,4,5,32,59,60,61,62,63)

#: Bits in the rssi field are 1 dB; CSI amplitude is unitless int8 magnitude.
RSSI_MIN_DBM = -110
RSSI_MAX_DBM = 0

# --------------------------------------------------------------------------- #
# Feature contract
# --------------------------------------------------------------------------- #

#: Bump whenever ``backend/features.py`` changes its output in any way. Models
#: record this value in their sidecar; inference refuses a mismatch.
FEATURE_VERSION = 1

FEATURE_BLOCK_NAMES: tuple[str, ...] = (
    "subcarrier_mean",
    "subcarrier_std",
    "subcarrier_min",
    "subcarrier_max",
    "variance_energy",
    "rssi_stats",
    "packet_rate_stats",
)

# --------------------------------------------------------------------------- #
# WebSocket / REST contract
# --------------------------------------------------------------------------- #

WS_SCHEMA_VERSION = 1

WS_TOP_LEVEL_KEYS: tuple[str, ...] = (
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
)

WS_MODES: tuple[str, ...] = ("A", "B", "C")
WS_SOURCES: tuple[str, ...] = ("live", "simulated", "replay")

REST_ENDPOINTS: tuple[str, ...] = (
    "/api/config",
    "/api/aps",
    "/api/alerts",
    "/api/history",
    "/api/health",
    "/api/models",
    "/api/calibrate/empty",
    "/api/mode",
    "/api/survey/start",
    "/api/survey/stop",
)

#: Wording that must appear verbatim wherever a position is shown, because a
#: single antenna pair cannot measure direction.
POSITION_DISCLAIMER = "Position estimated by fingerprinting. ESP32 cannot sense direction."
SECURITY_DISCLAIMER = "Flags potentially suspicious APs; not proof of attack."

# --------------------------------------------------------------------------- #
# Coordinates
# --------------------------------------------------------------------------- #


def room_to_three(x: float, y: float, z: float, room: RoomConfig) -> tuple[float, float, float]:
    """Map room coordinates to three.js Y-up coordinates.

    ``three.x = x - W/2``, ``three.y = z``, ``three.z = y - D/2``; the room centre
    on the floor is the origin. The dashboard uses the generated JavaScript copy
    of this function.
    """
    return (x - room.width_m / 2.0, z, y - room.depth_m / 2.0)


def grid_dimensions(room: RoomConfig) -> tuple[int, int]:
    """Survey grid size as ``(columns along x, rows along y)``."""
    columns = max(1, int(round(room.width_m / room.grid_cell_m)))
    rows = max(1, int(round(room.depth_m / room.grid_cell_m)))
    return columns, rows


def grid_cells(room: RoomConfig) -> list[dict[str, float | int]]:
    """Every survey cell centre, row-major, with a stable integer index."""
    columns, rows = grid_dimensions(room)
    cell_w = room.width_m / columns
    cell_d = room.depth_m / rows
    cells: list[dict[str, float | int]] = []
    for row in range(rows):
        for column in range(columns):
            cells.append(
                {
                    "index": row * columns + column,
                    "row": row,
                    "col": column,
                    "x": (column + 0.5) * cell_w,
                    "y": (row + 0.5) * cell_d,
                }
            )
    return cells


def cell_count(room: RoomConfig) -> int:
    columns, rows = grid_dimensions(room)
    return columns * rows


# --------------------------------------------------------------------------- #
# Zones (Mode C predicts a zone, never a point)
# --------------------------------------------------------------------------- #

#: Rows are lettered from y = 0, columns numbered from x = 0, e.g. "B2".
ZONE_ROW_LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def zone_dimensions(room: RoomConfig) -> tuple[int, int]:
    """Zone grid size as ``(columns, rows)``; edge zones may be narrower."""
    columns = max(1, math.ceil(room.width_m / room.zone_width_m))
    rows = max(1, math.ceil(room.depth_m / room.zone_depth_m))
    return columns, rows


def zone_of(room: RoomConfig, x: float, y: float) -> str:
    """Stable zone name for a room coordinate."""
    columns, rows = zone_dimensions(room)
    column = min(columns - 1, max(0, int(x // room.zone_width_m)))
    row = min(rows - 1, max(0, int(y // room.zone_depth_m)))
    return f"{ZONE_ROW_LABELS[row]}{column + 1}"


def zone_centres(room: RoomConfig) -> list[dict[str, str | float]]:
    columns, rows = zone_dimensions(room)
    centres: list[dict[str, str | float]] = []
    for row in range(rows):
        for column in range(columns):
            width = min(room.zone_width_m, room.width_m - column * room.zone_width_m)
            depth = min(room.zone_depth_m, room.depth_m - row * room.zone_depth_m)
            centres.append(
                {
                    "zone": f"{ZONE_ROW_LABELS[row]}{column + 1}",
                    "x": column * room.zone_width_m + width / 2,
                    "y": row * room.zone_depth_m + depth / 2,
                }
            )
    return centres


# --------------------------------------------------------------------------- #
# Frames: one shared dataclass set, imported by the simulator and the parser
# --------------------------------------------------------------------------- #

SOURCE_LIVE = "live"
SOURCE_SIMULATED = "simulated"
SOURCE_REPLAY = "replay"
SOURCES: tuple[str, ...] = (SOURCE_LIVE, SOURCE_SIMULATED, SOURCE_REPLAY)


@dataclass(frozen=True, slots=True)
class CsiFrame:
    """One CSI packet, exactly as the RX board sends it.

    ``source`` travels with the data so a simulated or replayed frame can never be
    mistaken for a measurement further down the pipeline.
    """

    seq: int
    rx_ts_us: int
    rssi: int
    noise_floor: int
    channel: int
    csi: bytes
    source: str = SOURCE_LIVE

    def __post_init__(self) -> None:
        if len(self.csi) != CSI_BYTES:
            raise ValueError(f"CSI buffer must be {CSI_BYTES} bytes, got {len(self.csi)}")
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}")
        if not -128 <= self.rssi <= 127:
            raise ValueError("rssi out of int8 range")

    @property
    def is_measurement(self) -> bool:
        return self.source == SOURCE_LIVE

    def iq(self) -> tuple[complex, ...]:
        """Per-subcarrier complex values, imaginary first as the wire sends them."""
        data = self.csi
        return tuple(complex(data[2 * i + 1], data[2 * i]) for i in range(CSI_SUBCARRIERS))


@dataclass(frozen=True, slots=True)
class StatsFrame:
    dropped_frames: int
    rejected_frames: int
    unparsed_frames: int
    uptime_ms: int
    rx_frames: int
    rx_rate_cps: int
    channel: int
    frame_mode: int = FRAME_MODE_BINARY
    rejected_len_last: int = 0
    rejected_mac: str = "00:00:00:00:00:00"
    rejected_lengths: tuple[tuple[int, int], ...] = ()
    rejected_other: int = 0
    source: str = SOURCE_LIVE

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}")
        if len(self.rejected_lengths) > STATS_BINS:
            raise ValueError(f"rejected_lengths holds at most {STATS_BINS} entries")
        if len(bytes.fromhex(self.rejected_mac.replace(":", ""))) != 6:
            raise ValueError("rejected_mac must be a 6-byte MAC address")


@dataclass(frozen=True, slots=True)
class HelloFrame:
    fw_major: int
    fw_minor: int
    fw_patch: int
    channel: int
    sta_mac: str
    frame_mode: int = FRAME_MODE_BINARY
    target_id: int = 0
    source: str = SOURCE_LIVE

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}")
        if len(bytes.fromhex(self.sta_mac.replace(":", ""))) != 6:
            raise ValueError("sta_mac must be a 6-byte MAC address")


Frame = CsiFrame | StatsFrame | HelloFrame
