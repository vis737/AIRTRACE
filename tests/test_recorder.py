"""Recordings must never overwrite, and replay must reproduce features exactly."""

from __future__ import annotations

import json

import numpy as np
import pytest

from backend.config import get_config
from backend.contracts import CsiFrame
from backend.features import extract_features
from backend.recorder import Recorder, read_meta


def make_frames(count: int = 30) -> list[CsiFrame]:
    frames = []
    for seq in range(count):
        raw = bytearray()
        for subcarrier in range(64):
            raw.append((seq * 7 + subcarrier) % 256)
            raw.append((seq * 13 + subcarrier * 3) % 256)
        frames.append(
            CsiFrame(
                seq=seq,
                rx_ts_us=seq * 20_000,
                rssi=-55 - (seq % 5),
                noise_floor=-95,
                channel=6,
                csi=bytes(raw),
            )
        )
    return frames


def test_recorder_writes_binary_and_metadata(tmp_path) -> None:
    config = get_config()
    frames = make_frames(10)
    recorder = Recorder(
        tmp_path,
        "bench-empty-room",
        source="live",
        config=config,
        firmware_version="0.3.0",
        notes="first bench session",
    )
    with recorder:
        recorder.extend(frames)

    assert recorder.bin_path.exists()
    assert recorder.bin_path.stat().st_size == 10 * 149

    meta = read_meta(recorder.directory)
    assert meta["session_id"] == "bench-empty-room"
    assert meta["source"] == "live"
    assert meta["firmware_version"] == "0.3.0"
    assert meta["csi_frames"] == 10
    assert meta["first_seq"] == 0
    assert meta["last_seq"] == 9
    assert meta["room"]["width_m"] == config.room.width_m
    assert meta["wifi"]["channel"] == config.wifi.channel
    assert meta["feature_version"] == 1


def test_recorder_never_overwrites(tmp_path) -> None:
    config = get_config()
    first = Recorder(tmp_path, "session", source="live", config=config)
    with first:
        first.extend(make_frames(3))

    second = Recorder(tmp_path, "session", source="live", config=config)
    with pytest.raises(FileExistsError):
        second.open()


def test_recorder_rejects_unknown_source(tmp_path) -> None:
    with pytest.raises(ValueError, match="unknown source"):
        Recorder(tmp_path, "bad", source="guessed", config=get_config())


def test_replay_is_bit_identical(tmp_path) -> None:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.replay import load_frames

    config = get_config()
    frames = make_frames(120)
    recorder = Recorder(tmp_path, "replay-check", source="live", config=config)
    with recorder:
        recorder.extend(frames)

    live_frames, meta, stats = load_frames(recorder.directory)
    assert meta["source"] == "live"
    assert stats["crc_errors"] == 0
    assert len(live_frames) == len(frames)

    # Recorded provenance survives a replay used for training.
    for original, replayed in zip(frames, live_frames, strict=True):
        assert replayed.csi == original.csi
        assert replayed.seq == original.seq
        assert replayed.source == "live"

    window = config.features.window_packets
    assert window <= len(frames)
    direct = extract_features(frames[:window])
    replayed = extract_features(live_frames[:window])
    assert np.array_equal(direct, replayed)

    # Relabelled replay (for demos) says so instead of pretending to be live.
    demo_frames, _, _ = load_frames(recorder.directory, as_source="replay")
    assert demo_frames[0].source == "replay"


def test_meta_json_is_valid_utf8_json(tmp_path) -> None:
    recorder = Recorder(tmp_path, "meta-check", source="simulated", config=get_config())
    with recorder:
        recorder.extend(make_frames(1))
    payload = json.loads((recorder.directory / "meta.json").read_text(encoding="utf-8"))
    assert payload["source"] == "simulated"
