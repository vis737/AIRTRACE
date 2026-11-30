"""Read recorded sessions back as labelled, provenance-carrying data.

Training and evaluation must see exactly what the recording said about itself, so a
missing or contradicted capture description is an error or a warning here, never a
silent default. A session directory that the loader cannot attribute is skipped
loudly rather than quietly counted.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from backend.capture import CaptureProtocol, SessionLabel
from backend.config import AppConfig
from backend.contracts import SOURCE_LIVE, CsiFrame
from backend.features import extract_features
from backend.protocol import FrameParser
from backend.recorder import read_meta


@dataclass(frozen=True)
class Session:
    """One recording directory, fully parsed and labelled."""

    id: str
    directory: Path
    source: str
    frames: tuple[CsiFrame, ...]
    capture: CaptureProtocol | None
    label: SessionLabel | None
    warnings: tuple[str, ...]
    meta: dict

    @property
    def is_measured(self) -> bool:
        """True when the bytes in this session were measured on hardware."""
        return self.source == SOURCE_LIVE and all(
            frame.source == SOURCE_LIVE for frame in self.frames
        )

    @property
    def duration_s(self) -> float:
        if len(self.frames) < 2:
            return 0.0
        return (self.frames[-1].rx_ts_us - self.frames[0].rx_ts_us) / 1_000_000.0

    @property
    def usable(self) -> bool:
        """A session is training-usable only if it was measured and not flagged."""
        return self.is_measured and not self.warnings


def load_session(directory: Path) -> Session:
    """Parse one session directory; raise for a directory that is not a session."""
    directory = Path(directory)
    meta = read_meta(directory)
    binary_name = meta.get("files", {}).get("binary", "frames.bin")
    payload = (directory / binary_name).read_bytes()

    parser = FrameParser()
    parsed = parser.feed(payload)
    source = str(meta.get("source", "unknown"))
    frames = tuple(
        CsiFrame(
            seq=frame.seq,
            rx_ts_us=frame.rx_ts_us,
            rssi=frame.rssi,
            noise_floor=frame.noise_floor,
            channel=frame.channel,
            csi=frame.csi,
            source=source,
        )
        for frame in parsed
        if isinstance(frame, CsiFrame)
    )

    capture = CaptureProtocol.from_dict(meta["capture"]) if meta.get("capture") else None
    label = SessionLabel.from_dict(meta["label"]) if meta.get("label") else None
    warnings = list(meta.get("warnings") or [])
    if capture is None:
        warnings.append("no capture protocol recorded")
    if label is None:
        warnings.append("no label recorded")
    if source != SOURCE_LIVE:
        warnings.append(f"session source is {source}")

    return Session(
        id=str(meta.get("session_id", directory.name)),
        directory=directory,
        source=source,
        frames=frames,
        capture=capture,
        label=label,
        warnings=tuple(warnings),
        meta=meta,
    )


def discover_sessions(root: Path) -> list[Session]:
    """Load every session under ``root``; directories without meta.json are ignored."""
    root = Path(root)
    if not root.is_dir():
        return []
    sessions: list[Session] = []
    for directory in sorted(path for path in root.iterdir() if path.is_dir()):
        if not (directory / "meta.json").is_file():
            continue
        sessions.append(load_session(directory))
    return sessions


def session_windows(session: Session, config: AppConfig) -> list[np.ndarray]:
    """Feature vectors over sliding windows, one per hop, in time order."""
    window = config.features.window_packets
    hop = config.features.hop_packets
    frames = list(session.frames)
    if len(frames) < window:
        return []
    vectors: list[np.ndarray] = []
    for start in range(0, len(frames) - window + 1, hop):
        vectors.append(extract_features(frames[start : start + window]))
    return vectors


def raw_dir(config: AppConfig) -> Path:
    return config.paths.resolve(config.paths.data_raw)
