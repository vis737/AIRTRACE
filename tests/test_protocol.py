"""Protocol tests: encode/decode, resync, corruption, truncation, text mode."""

from __future__ import annotations

import random

import pytest

from backend import contracts
from backend.contracts import CsiFrame, HelloFrame, StatsFrame
from backend.protocol import (
    FrameParser,
    ProtocolError,
    TextParser,
    decode_frame,
    encode_frame,
    format_text_line,
    parse_text_line,
)


def csi_frame(seq: int = 1) -> CsiFrame:
    return CsiFrame(
        seq=seq,
        rx_ts_us=1_000_000 + seq,
        rssi=-47,
        noise_floor=-92,
        channel=6,
        csi=bytes((index * 2) % 128 for index in range(contracts.CSI_BYTES)),
    )


def test_csi_roundtrip_is_identical() -> None:
    frame = csi_frame(7)
    assert decode_frame(encode_frame(frame)) == frame


def test_stats_and_hello_roundtrip() -> None:
    stats = StatsFrame(
        dropped_frames=3,
        rejected_frames=5,
        unparsed_frames=1,
        uptime_ms=1234,
        rx_frames=99,
        rx_rate_cps=97,
        channel=6,
    )
    assert decode_frame(encode_frame(stats)) == stats

    hello = HelloFrame(
        fw_major=1,
        fw_minor=2,
        fw_patch=3,
        channel=6,
        sta_mac="24:0a:c4:11:22:33",
        frame_mode=0,
        target_id=0,
    )
    assert decode_frame(encode_frame(hello)) == hello


def test_encoded_frame_matches_documented_size() -> None:
    encoded = encode_frame(csi_frame())
    assert len(encoded) == 149
    assert encoded[:2] == contracts.FRAME_MAGIC
    assert encoded[2] == contracts.FRAME_VERSION
    assert encoded[3] == contracts.FrameType.CSI


def test_truncated_frame_is_rejected() -> None:
    encoded = encode_frame(csi_frame())
    for cut in (1, 5, 10, len(encoded) - 1):
        with pytest.raises(ProtocolError):
            decode_frame(encoded[:cut])


def test_bad_crc_is_rejected() -> None:
    encoded = bytearray(encode_frame(csi_frame()))
    encoded[-1] ^= 0xFF
    with pytest.raises(ProtocolError, match="crc"):
        decode_frame(bytes(encoded))


def test_bad_magic_is_rejected() -> None:
    encoded = bytearray(encode_frame(csi_frame()))
    encoded[0] = 0x00
    with pytest.raises(ProtocolError, match="magic"):
        decode_frame(bytes(encoded))


def test_parser_resynchronises_after_garbage() -> None:
    parser = FrameParser()
    stream = (
        b"\x00\x11garbage" + encode_frame(csi_frame(1)) + b"\xff\xfe" + encode_frame(csi_frame(2))
    )
    frames = parser.feed(stream)
    assert [frame.seq for frame in frames] == [1, 2]
    assert all(isinstance(frame, CsiFrame) for frame in frames)
    assert parser.stats.resyncs >= 1
    assert parser.stats.crc_errors == 0


def test_parser_handles_split_reads() -> None:
    parser = FrameParser()
    encoded = encode_frame(csi_frame(9))
    assert parser.feed(encoded[:60]) == []
    assert parser.feed(encoded[60:100]) == []
    frames = parser.feed(encoded[100:])
    assert [frame.seq for frame in frames] == [9]
    assert parser.stats.frames == 1


def test_parser_counts_crc_errors_and_recovers() -> None:
    broken = bytearray(encode_frame(csi_frame(1)))
    broken[-2] ^= 0x55
    parser = FrameParser()
    frames = parser.feed(bytes(broken) + encode_frame(csi_frame(2)))
    assert [frame.seq for frame in frames] == [2]
    assert parser.stats.crc_errors == 1


def test_parser_ignores_unknown_frame_type() -> None:
    payload = b"\x00\x01\x02"
    body = contracts.HEADER_STRUCT.pack(
        contracts.FRAME_MAGIC, contracts.FRAME_VERSION, 0x42, len(payload)
    )
    body += payload
    stream = body + contracts.CRC_STRUCT.pack(contracts.crc16_ccitt(body))
    parser = FrameParser()
    frames = parser.feed(stream + encode_frame(csi_frame(3)))
    assert [frame.seq for frame in frames] == [3]
    assert parser.stats.unknown_types >= 1


def test_parser_survives_random_garbage() -> None:
    rng = random.Random(1234)
    parser = FrameParser()
    for _ in range(50):
        blob = bytes(rng.randrange(256) for _ in range(97))
        parser.feed(blob)  # must not raise
    assert parser.stats.frames == 0


def test_stats_reject_diagnostics_roundtrip() -> None:
    """The reject diagnostics must survive both encodings: they are the only clue
    when every CSI frame is being rejected."""
    stats = StatsFrame(
        dropped_frames=0,
        rejected_frames=12,
        unparsed_frames=0,
        uptime_ms=5000,
        rx_frames=0,
        rx_rate_cps=0,
        channel=6,
        rejected_len_last=64,
        rejected_mac="24:0a:c4:11:22:33",
        rejected_lengths=((64, 9), (192, 3)),
    )
    decoded = decode_frame(encode_frame(stats))
    assert decoded == stats
    assert decoded.rejected_len_last == 64
    assert decoded.rejected_mac == "24:0a:c4:11:22:33"
    assert decoded.rejected_lengths == ((64, 9), (192, 3))
    assert parse_text_line(format_text_line(stats)) == stats


def test_text_mode_roundtrip() -> None:
    frame = csi_frame(4)
    line = format_text_line(frame)
    assert parse_text_line(line) == frame

    stats = StatsFrame(
        dropped_frames=0,
        rejected_frames=0,
        unparsed_frames=0,
        uptime_ms=10,
        rx_frames=2,
        rx_rate_cps=99,
        channel=6,
    )
    parsed_stats = parse_text_line(format_text_line(stats))
    assert parsed_stats.rx_rate_cps == 99
    assert parsed_stats == stats

    hello = HelloFrame(fw_major=1, fw_minor=0, fw_patch=0, channel=6, sta_mac="24:0a:c4:11:22:33")
    parsed = parse_text_line(format_text_line(hello))
    assert parsed.channel == 6


def test_text_parser_buffers_partial_lines() -> None:
    parser = TextParser()
    line = (format_text_line(csi_frame(1)) + "\n" + format_text_line(csi_frame(2)) + "\n").encode()
    assert parser.feed(line[:50]) == []
    frames = parser.feed(line[50:])
    assert [frame.seq for frame in frames] == [1, 2]


def test_malformed_text_is_counted_not_raised() -> None:
    parser = TextParser()
    assert parser.feed(b"not a record\n") == []
    assert parser.stats.length_errors == 1
