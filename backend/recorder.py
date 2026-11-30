"""Append-only recording of raw frames, with the provenance needed to trust it.

A recording never overwrites anything: the session directory is created
exclusively and the binary file is opened in ``"xb"`` mode, so an accidental
second run fails instead of destroying a measurement session. The sidecar records
the original ``source``, the session id, firmware version and the room config, so
a file on disk can always be traced back to how it was produced.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from backend.capture import CaptureProtocol, SessionLabel
from backend.contracts import SOURCES, CsiFrame, Frame
from backend.protocol import encode_frame


@dataclass
class RecordingMeta:
    session_id: str
    source: str
    created_at: str
    room: dict
    wifi: dict
    feature_version: int
    frame_version: int
    firmware_version: str | None = None
    notes: str = ""
    capture: dict | None = None
    label: dict | None = None
    warnings: list[str] = field(default_factory=list)
    frame_count: int = 0
    csi_frames: int = 0
    first_seq: int | None = None
    last_seq: int | None = None
    files: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _slug(value: str) -> str:
    safe = [character if character.isalnum() or character in "-_." else "-" for character in value]
    return "".join(safe).strip("-") or "session"


class Recorder:
    """Write frames to ``raw/<session_id>/frames.bin`` plus ``meta.json``."""

    def __init__(
        self,
        root: Path,
        session_id: str,
        *,
        source: str,
        config,
        firmware_version: str | None = None,
        notes: str = "",
        capture: CaptureProtocol | None = None,
        label: SessionLabel | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        if source not in SOURCES:
            raise ValueError(f"unknown source {source!r}")
        if capture is not None:
            capture.validate(config.room)
        self.root = Path(root)
        self.session_id = _slug(session_id)
        self.source = source
        self._config = config
        self._firmware_version = firmware_version
        self._notes = notes
        self.directory = self.root / self.session_id
        self.bin_path = self.directory / "frames.bin"
        self.meta_path = self.directory / "meta.json"
        self.meta = RecordingMeta(
            session_id=self.session_id,
            source=source,
            created_at=utc_now(),
            room=config.room.model_dump(),
            wifi=config.wifi.model_dump(),
            feature_version=int(config.features.version),
            frame_version=1,
            firmware_version=firmware_version,
            notes=notes,
            capture=None if capture is None else capture.to_dict(),
            label=None if label is None else label.to_dict(),
            warnings=list(warnings or []),
        )
        self._handle = None

    def __enter__(self) -> Recorder:
        self.open()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def open(self) -> None:
        """Create the session exclusively; raise if anything already exists."""
        self.directory.mkdir(parents=True, exist_ok=False)
        self._handle = self.bin_path.open("xb")  # exclusive: never overwrite
        self._write_meta()

    def add(self, frame: Frame) -> None:
        if self._handle is None:
            raise RuntimeError("recorder is not open")
        self._handle.write(encode_frame(frame))
        self.meta.frame_count += 1
        if isinstance(frame, CsiFrame):
            self.meta.csi_frames += 1
            if self.meta.first_seq is None:
                self.meta.first_seq = frame.seq
            self.meta.last_seq = frame.seq

    def extend(self, frames: list[Frame]) -> None:
        for frame in frames:
            self.add(frame)

    def close(self) -> Path:
        if self._handle is not None:
            self._handle.flush()
            self._handle.close()
            self._handle = None
        self.meta.files = {
            "binary": self.bin_path.name,
            "meta": self.meta_path.name,
        }
        self._write_meta()
        return self.directory

    def _write_meta(self) -> None:
        self.meta_path.write_text(json.dumps(self.meta.to_dict(), indent=2), encoding="utf-8")


def read_meta(directory: Path) -> dict:
    return json.loads((Path(directory) / "meta.json").read_text(encoding="utf-8"))
