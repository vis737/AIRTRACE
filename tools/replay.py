"""Replay a recorded session through the same parser the serial reader uses.

A recording keeps the source it was captured with. Replaying it for a demo
returns frames labelled ``replay`` so the dashboard cannot present a replay as
live; replaying it for training keeps the recorded provenance (``live`` if the
bytes were measured), and the training report must still name the session.
``backend.provenance`` refuses anything that was simulated.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import get_config  # noqa: E402
from backend.contracts import SOURCE_REPLAY, CsiFrame  # noqa: E402
from backend.features import extract_features  # noqa: E402
from backend.protocol import FrameParser  # noqa: E402
from backend.recorder import read_meta  # noqa: E402


def load_frames(
    directory: Path,
    *,
    as_source: str | None = None,
) -> tuple[list[CsiFrame], dict, dict]:
    """Parse a recording into frames, optionally relabelling their source."""
    directory = Path(directory)
    meta = read_meta(directory)
    binary_name = meta.get("files", {}).get("binary", "frames.bin")
    payload = (directory / binary_name).read_bytes()

    parser = FrameParser()
    parsed = parser.feed(payload)
    source = as_source or meta.get("source", SOURCE_REPLAY)
    frames = [
        dataclasses.replace(frame, source=source) for frame in parsed if isinstance(frame, CsiFrame)
    ]
    stats = {
        "bytes": len(payload),
        "frames": parser.stats.frames,
        "csi_frames": parser.stats.csi_frames,
        "crc_errors": parser.stats.crc_errors,
        "resyncs": parser.stats.resyncs,
        "discarded_bytes": parser.stats.bytes_discarded,
    }
    return frames, meta, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="session directory under data/raw")
    parser.add_argument("--as-source", default=SOURCE_REPLAY, choices=["live", "replay"])
    parser.add_argument("--features", action="store_true", help="also extract one feature vector")
    args = parser.parse_args(argv)

    frames, meta, stats = load_frames(args.directory, as_source=args.as_source)
    print(f"session: {meta['session_id']} recorded as {meta['source']}")
    print(f"frames: {stats['csi_frames']} CSI of {stats['frames']} total")
    print(
        f"parser: crc_errors={stats['crc_errors']} resyncs={stats['resyncs']} "
        f"discarded={stats['discarded_bytes']} bytes"
    )
    if not frames:
        print("no CSI frames to replay", file=sys.stderr)
        return 1

    window = get_config().features.window_packets
    if args.features:
        if len(frames) < window:
            print(
                f"need {window} frames for one feature vector, have {len(frames)}", file=sys.stderr
            )
            return 1
        vector = extract_features(frames[:window])
        digest = hashlib.sha256(vector.tobytes()).hexdigest()[:16]
        print(f"feature vector: {vector.size} values, sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
