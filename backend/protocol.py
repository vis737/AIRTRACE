"""UART framing: encode frames for tests/replay and parse them from the RX board.

The parser never raises on bad input: it resynchronises on the magic pair, counts
what it rejected, and keeps going. That matters at 100 Hz, where one dropped byte
must not stall the stream.

Frame layout, CRC variant and the text form are documented in ``docs/CONTRACTS.md``
and derived from the constants in ``backend/contracts.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend import contracts
from backend.contracts import CsiFrame, Frame, HelloFrame, StatsFrame


class ProtocolError(Exception):
    """Raised only by the strict single-frame helpers, never by the stream parser."""


@dataclass
class ParserStats:
    frames: int = 0
    csi_frames: int = 0
    stats_frames: int = 0
    hello_frames: int = 0
    crc_errors: int = 0
    length_errors: int = 0
    version_errors: int = 0
    unknown_types: int = 0
    resyncs: int = 0
    bytes_discarded: int = 0

    @property
    def errors(self) -> int:
        return self.crc_errors + self.length_errors + self.version_errors + self.unknown_types


# --------------------------------------------------------------------------- #
# Encoding
# --------------------------------------------------------------------------- #


def encode_csi(frame: CsiFrame) -> bytes:
    if len(frame.csi) != contracts.CSI_BYTES:
        raise ProtocolError("CSI payload must be 128 bytes")
    payload = (
        contracts.CSI_HEADER_STRUCT.pack(
            frame.seq,
            frame.rx_ts_us,
            frame.rssi,
            frame.noise_floor,
            frame.channel,
            len(frame.csi),
        )
        + frame.csi
    )
    return _wrap(contracts.FrameType.CSI, payload)


def encode_stats(frame: StatsFrame) -> bytes:
    histogram: list[int] = []
    for index in range(contracts.STATS_BINS):
        if index < len(frame.rejected_lengths):
            length, count = frame.rejected_lengths[index]
        else:
            length, count = 0, 0
        histogram.extend((length & 0xFFFF, count & 0xFFFF))
    payload = contracts.STATS_STRUCT.pack(
        frame.dropped_frames,
        frame.rejected_frames,
        frame.unparsed_frames,
        frame.uptime_ms,
        frame.rx_frames,
        frame.rx_rate_cps,
        frame.channel,
        frame.frame_mode,
        frame.rejected_len_last,
        bytes.fromhex(frame.rejected_mac.replace(":", "")),
        *histogram,
        frame.rejected_other,
    )
    return _wrap(contracts.FrameType.STATS, payload)


def encode_hello(frame: HelloFrame) -> bytes:
    mac = bytes.fromhex(frame.sta_mac.replace(":", ""))
    payload = contracts.HELLO_STRUCT.pack(
        frame.fw_major,
        frame.fw_minor,
        frame.fw_patch,
        frame.channel,
        mac,
        frame.frame_mode,
        frame.target_id,
    )
    return _wrap(contracts.FrameType.HELLO, payload)


def encode_frame(frame: Frame) -> bytes:
    if isinstance(frame, CsiFrame):
        return encode_csi(frame)
    if isinstance(frame, StatsFrame):
        return encode_stats(frame)
    if isinstance(frame, HelloFrame):
        return encode_hello(frame)
    raise ProtocolError(f"unsupported frame type {type(frame).__name__}")


def _wrap(frame_type: contracts.FrameType, payload: bytes) -> bytes:
    header = contracts.HEADER_STRUCT.pack(
        contracts.FRAME_MAGIC, contracts.FRAME_VERSION, int(frame_type), len(payload)
    )
    body = header + payload
    return body + contracts.CRC_STRUCT.pack(contracts.crc16_ccitt(body))


# --------------------------------------------------------------------------- #
# Decoding
# --------------------------------------------------------------------------- #


def _decode_payload(frame_type: int, payload: bytes) -> Frame:
    if frame_type == contracts.FrameType.CSI:
        if len(payload) < contracts.CSI_HEADER_SIZE:
            raise ProtocolError("CSI payload too short")
        seq, ts, rssi, noise, channel, csi_len = contracts.CSI_HEADER_STRUCT.unpack_from(payload)
        csi = payload[contracts.CSI_HEADER_SIZE :]
        if csi_len != len(csi):
            raise ProtocolError(f"csi_len {csi_len} does not match payload {len(csi)}")
        return CsiFrame(
            seq=seq,
            rx_ts_us=ts,
            rssi=rssi,
            noise_floor=noise,
            channel=channel,
            csi=csi,
        )
    if frame_type == contracts.FrameType.STATS:
        if len(payload) != contracts.STATS_SIZE:
            raise ProtocolError(f"STATS payload must be {contracts.STATS_SIZE} bytes")
        fields = contracts.STATS_STRUCT.unpack(payload)
        dropped, rejected, unparsed, uptime, rx, rate, channel, mode = fields[:8]
        rejected_len_last, mac = fields[8], fields[9]
        histogram = fields[10 : 10 + 2 * contracts.STATS_BINS]
        rejected_other = fields[10 + 2 * contracts.STATS_BINS]
        lengths = tuple(
            (histogram[2 * index], histogram[2 * index + 1])
            for index in range(contracts.STATS_BINS)
            if histogram[2 * index + 1] > 0
        )
        return StatsFrame(
            dropped_frames=dropped,
            rejected_frames=rejected,
            unparsed_frames=unparsed,
            uptime_ms=uptime,
            rx_frames=rx,
            rx_rate_cps=rate,
            channel=channel,
            frame_mode=mode,
            rejected_len_last=rejected_len_last,
            rejected_mac=":".join(f"{byte:02x}" for byte in mac),
            rejected_lengths=lengths,
            rejected_other=rejected_other,
        )
    if frame_type == contracts.FrameType.HELLO:
        major, minor, patch, channel, mac, mode, target = contracts.HELLO_STRUCT.unpack(payload)
        return HelloFrame(
            fw_major=major,
            fw_minor=minor,
            fw_patch=patch,
            channel=channel,
            sta_mac=":".join(f"{byte:02x}" for byte in mac),
            frame_mode=mode,
            target_id=target,
        )
    raise ProtocolError(f"unknown frame type 0x{frame_type:02x}")


def decode_frame(data: bytes) -> Frame:
    """Strict single-frame decode, used by tests and the replay index."""
    if len(data) < contracts.HEADER_SIZE + contracts.CRC_SIZE:
        raise ProtocolError("frame shorter than header plus CRC")
    magic, version, frame_type, length = contracts.HEADER_STRUCT.unpack_from(data)
    if magic != contracts.FRAME_MAGIC:
        raise ProtocolError("bad magic")
    if version != contracts.FRAME_VERSION:
        raise ProtocolError(f"unsupported frame version {version}")
    body_end = contracts.HEADER_SIZE + length
    if len(data) < body_end + contracts.CRC_SIZE:
        raise ProtocolError("truncated payload")
    body = data[:body_end]
    (expected_crc,) = contracts.CRC_STRUCT.unpack_from(data, body_end)
    if contracts.crc16_ccitt(body) != expected_crc:
        raise ProtocolError("crc mismatch")
    return _decode_payload(frame_type, body[contracts.HEADER_SIZE :])


class FrameParser:
    """Incremental binary parser for the serial stream."""

    def __init__(self, max_payload: int = contracts.MAX_PAYLOAD) -> None:
        self._buffer = bytearray()
        self._max_payload = max_payload
        self.stats = ParserStats()

    def feed(self, data: bytes) -> list[Frame]:
        self._buffer.extend(data)
        frames: list[Frame] = []
        magic = contracts.FRAME_MAGIC
        while True:
            index = self._buffer.find(magic)
            if index < 0:
                # Keep the last byte: it could be the first half of a magic pair.
                if len(self._buffer) > 1:
                    self.stats.bytes_discarded += len(self._buffer) - 1
                    del self._buffer[:-1]
                return frames
            if index > 0:
                # Garbage before a magic pair: drop it and resynchronise.
                self.stats.resyncs += 1
                self.stats.bytes_discarded += index
                del self._buffer[:index]
            if len(self._buffer) < contracts.HEADER_SIZE:
                return frames
            _, version, frame_type, length = contracts.HEADER_STRUCT.unpack_from(self._buffer)
            if version != contracts.FRAME_VERSION:
                self.stats.version_errors += 1
                self._skip_one_byte()
                continue
            if length > self._max_payload:
                self.stats.length_errors += 1
                self._skip_one_byte()
                continue
            total = contracts.HEADER_SIZE + length + contracts.CRC_SIZE
            if len(self._buffer) < total:
                return frames
            body = bytes(self._buffer[: contracts.HEADER_SIZE + length])
            (expected_crc,) = contracts.CRC_STRUCT.unpack_from(self._buffer, len(body))
            if contracts.crc16_ccitt(body) != expected_crc:
                self.stats.crc_errors += 1
                self._skip_one_byte()
                continue
            payload = body[contracts.HEADER_SIZE :]
            try:
                frame = _decode_payload(frame_type, payload)
            except (ProtocolError, ValueError):
                if frame_type not in (0x01, 0x02, 0x03):
                    self.stats.unknown_types += 1
                else:
                    self.stats.length_errors += 1
                self._skip_one_byte()
                continue
            del self._buffer[:total]
            self.stats.frames += 1
            if isinstance(frame, CsiFrame):
                self.stats.csi_frames += 1
            elif isinstance(frame, StatsFrame):
                self.stats.stats_frames += 1
            else:
                self.stats.hello_frames += 1
            frames.append(frame)

    def _skip_one_byte(self) -> None:
        self.stats.bytes_discarded += 1
        del self._buffer[:1]


# --------------------------------------------------------------------------- #
# Text mode (menuconfig debug output)
# --------------------------------------------------------------------------- #


def parse_text_line(line: str) -> Frame:
    """Parse one ``AT*`` debug line. Raises ``ProtocolError`` when malformed."""
    parts = line.strip().split()
    if not parts:
        raise ProtocolError("empty line")
    kind = parts[0]
    if kind == "ATCSI":
        if len(parts) != 8:
            raise ProtocolError("ATCSI needs 7 fields")
        seq, ts, rssi, noise, channel, length = (int(value) for value in parts[1:7])
        csi = bytes.fromhex(parts[7])
        if len(csi) != length:
            raise ProtocolError("ATCSI hex length mismatch")
        return CsiFrame(
            seq=seq,
            rx_ts_us=ts,
            rssi=rssi,
            noise_floor=noise,
            channel=channel,
            csi=csi,
        )
    if kind == "ATSTATS":
        if len(parts) != 13:
            raise ProtocolError("ATSTATS needs 12 fields")
        dropped, rejected, unparsed, uptime, rx, rate, channel, mode = (
            int(value) for value in parts[1:9]
        )
        rejected_len_last = int(parts[9])
        mac = parts[10].lower()
        lengths: list[tuple[int, int]] = []
        if parts[11] != "-":
            for entry in parts[11].split(","):
                length, count = entry.split(":")
                lengths.append((int(length), int(count)))
        return StatsFrame(
            dropped_frames=dropped,
            rejected_frames=rejected,
            unparsed_frames=unparsed,
            uptime_ms=uptime,
            rx_frames=rx,
            rx_rate_cps=rate,
            channel=channel,
            frame_mode=mode,
            rejected_len_last=rejected_len_last,
            rejected_mac=":".join(mac[index : index + 2] for index in range(0, 12, 2)),
            rejected_lengths=tuple(lengths),
            rejected_other=int(parts[12]),
        )
    if kind == "ATHELLO":
        if len(parts) != 6:
            raise ProtocolError("ATHELLO needs 5 fields")
        major, minor, patch = (int(value) for value in parts[1].split("."))
        return HelloFrame(
            fw_major=major,
            fw_minor=minor,
            fw_patch=patch,
            channel=int(parts[2]),
            sta_mac=parts[3].lower(),
            frame_mode=int(parts[4]),
            target_id=int(parts[5]),
        )
    raise ProtocolError(f"unknown text record {kind!r}")


def format_text_line(frame: Frame) -> str:
    """Render a frame as its ``AT*`` debug line (used by tests and tools)."""
    if isinstance(frame, CsiFrame):
        return (
            f"ATCSI {frame.seq} {frame.rx_ts_us} {frame.rssi} {frame.noise_floor} "
            f"{frame.channel} {len(frame.csi)} {frame.csi.hex()}"
        )
    if isinstance(frame, StatsFrame):
        histogram = ",".join(f"{length}:{count}" for length, count in frame.rejected_lengths) or "-"
        return (
            f"ATSTATS {frame.dropped_frames} {frame.rejected_frames} "
            f"{frame.unparsed_frames} {frame.uptime_ms} {frame.rx_frames} "
            f"{frame.rx_rate_cps} {frame.channel} {frame.frame_mode} "
            f"{frame.rejected_len_last} {frame.rejected_mac.replace(':', '')} "
            f"{histogram} {frame.rejected_other}"
        )
    mac = frame.sta_mac.replace(":", "")[:12]
    return (
        f"ATHELLO {frame.fw_major}.{frame.fw_minor}.{frame.fw_patch} {frame.channel} "
        f"{mac} {frame.frame_mode} {frame.target_id}"
    )


class TextParser:
    """Line-buffered text-mode parser."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self.stats = ParserStats()

    def feed(self, data: bytes) -> list[Frame]:
        self._buffer.extend(data)
        frames: list[Frame] = []
        while True:
            newline = self._buffer.find(b"\n")
            if newline < 0:
                return frames
            line = bytes(self._buffer[:newline]).decode("ascii", errors="replace")
            del self._buffer[: newline + 1]
            try:
                frame = parse_text_line(line)
            except (ProtocolError, ValueError):
                self.stats.length_errors += 1
                continue
            self.stats.frames += 1
            frames.append(frame)


def csi_payload_size() -> int:
    """Wire size of one CSI frame, for the bandwidth budget."""
    return contracts.frame_overhead(contracts.CSI_HEADER_SIZE + contracts.CSI_BYTES)


__all__ = [
    "FrameParser",
    "ParserStats",
    "ProtocolError",
    "TextParser",
    "csi_payload_size",
    "decode_frame",
    "encode_csi",
    "encode_frame",
    "encode_hello",
    "encode_stats",
    "format_text_line",
    "parse_text_line",
]
