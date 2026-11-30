"""Guided capture: one session per surveyed cell, with its protocol recorded.

The point of this tool is that the session cannot be recorded without saying where
the boards were, how they were oriented and what the room was doing. A fingerprint
that does not know its own geometry is not training data.

    python tools/collect_data.py --port COM5 --plan grid --seconds 30 \\
        --day 2026-11-30 --rx-x 3.0 --rx-y 2.5 --rx-z 1.1 \\
        --tx-x 0.5 --tx-y 0.5 --tx-z 1.2 --doors closed \\
        --furniture "desk at the south wall" --yes

The RX stays where it is for the whole survey; only the transmitter is carried from
cell to cell. The capture check refuses to pass silently if someone moved during a
cell, and the warning is written into ``meta.json`` so training can exclude it.

    python tools/collect_data.py --port COM5 --plan presence --kind empty \\
        --seconds 120 --day 2026-11-30 --rx-x 3.0 --rx-y 2.5 --rx-z 1.1 ...

Presence sessions are labelled ``empty`` or ``occupied`` and carry no cell.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import contracts  # noqa: E402
from backend.capture import CapturePoint, CaptureProtocol, SessionLabel, static_check  # noqa: E402
from backend.config import get_config  # noqa: E402
from backend.contracts import CsiFrame  # noqa: E402
from backend.protocol import FrameParser  # noqa: E402
from backend.recorder import Recorder  # noqa: E402
from backend.serial_reader import open_serial  # noqa: E402


def capture_seconds(port: str, baud: int, seconds: float, *, stats: bool = True) -> list[CsiFrame]:
    """Read the serial stream for a fixed time and return the CSI frames."""
    connection = open_serial(port, baud)
    parser = FrameParser()
    frames: list[CsiFrame] = []
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            chunk = connection.read(connection.in_waiting or 1)
            for frame in parser.feed(chunk):
                if isinstance(frame, CsiFrame):
                    frames.append(frame)
    finally:
        connection.close()
    if stats:
        print(
            f"  parser: {len(frames)} CSI frames, crc_errors={parser.stats.crc_errors}, "
            f"resyncs={parser.stats.resyncs}",
            flush=True,
        )
    return frames


def build_protocol(args: argparse.Namespace, room) -> CaptureProtocol:
    protocol = CaptureProtocol(
        tx=CapturePoint(args.tx_x, args.tx_y, args.tx_z, args.tx_orientation),
        rx=CapturePoint(args.rx_x, args.rx_y, args.rx_z, args.rx_orientation),
        doors=args.doors,
        furniture=args.furniture,
        person="absent" if args.kind != "occupied" else "present",
        notes=args.notes,
    )
    protocol.validate(room)
    return protocol


def record_session(
    root: Path,
    session_id: str,
    frames: list[CsiFrame],
    *,
    label: SessionLabel,
    protocol: CaptureProtocol,
    firmware_version: str | None,
    check_seconds: float,
) -> Path:
    """Write one session, flagging it when the capture was not actually static."""
    warnings: list[str] = []
    if label.kind in ("survey", "empty"):
        try:
            check = static_check(frames, window_seconds=check_seconds)
            print(f"  {check.summary()}", flush=True)
            if check.animated and label.kind == "survey":
                warnings.append(f"motion during static capture: {check.reason}")
            elif check.animated:
                warnings.append(f"motion during empty capture: {check.reason}")
        except ValueError as error:
            warnings.append(f"static check could not run: {error}")
            print(f"  static check skipped: {error}", flush=True)

    recorder = Recorder(
        root,
        session_id,
        source="live",
        config=get_config(),
        firmware_version=firmware_version,
        notes=protocol.notes,
        capture=protocol,
        label=label,
        warnings=warnings,
    )
    with recorder:
        recorder.extend(frames)
    if warnings:
        print(f"  WARNING: {warnings[-1]}", flush=True)
    return recorder.directory


def cell_sequence(arguments: str, cells: list[dict]) -> list[dict]:
    """Parse ``0-5,9`` into grid cells, keeping the grid order."""
    wanted: set[int] = set()
    for part in arguments.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            low, high = part.split("-", 1)
            wanted.update(range(int(low), int(high) + 1))
        else:
            wanted.add(int(part))
    known = {int(cell["index"]) for cell in cells}
    unknown = sorted(wanted - known)
    if unknown:
        raise SystemExit(f"cells {unknown} are outside this grid of {len(known)} cells")
    return [cell for cell in cells if int(cell["index"]) in wanted]


def main(argv: list[str] | None = None) -> int:
    config = get_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, help="COM5 or /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=config.serial.baud)
    parser.add_argument("--plan", choices=("grid", "presence"), default="grid")
    parser.add_argument("--kind", choices=("survey", "empty", "occupied"), default="survey")
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--day", default=time.strftime("%Y-%m-%d"))
    parser.add_argument("--cells", default=None, help="e.g. 0-9,12 (default: every cell)")
    parser.add_argument("--tx-x", type=float, required=True)
    parser.add_argument("--tx-y", type=float, required=True)
    parser.add_argument("--tx-z", type=float, required=True)
    parser.add_argument("--rx-x", type=float, required=True)
    parser.add_argument("--rx-y", type=float, required=True)
    parser.add_argument("--rx-z", type=float, required=True)
    parser.add_argument("--tx-orientation", choices=("vertical", "horizontal"), default="vertical")
    parser.add_argument("--rx-orientation", choices=("vertical", "horizontal"), default="vertical")
    parser.add_argument("--doors", choices=("open", "closed", "mixed"), default="closed")
    parser.add_argument("--furniture", default="", help="short description, fixed for the survey")
    parser.add_argument("--notes", default="")
    parser.add_argument("--check-window", type=float, default=1.0, help="static-check window in s")
    parser.add_argument("--yes", action="store_true", help="do not prompt between cells")
    parser.add_argument("--firmware", default=None, help="firmware version from the RX HELLO")
    args = parser.parse_args(argv)

    if args.plan == "presence" and args.kind == "survey":
        raise SystemExit("--plan presence needs --kind empty or --kind occupied")
    protocol = build_protocol(args, config.room)
    root = config.paths.resolve(config.paths.data_raw)

    cells = []
    if args.plan == "grid":
        cells = contracts.grid_cells(config.room)
        if args.cells:
            cells = cell_sequence(args.cells, cells)

    print(
        f"capture protocol: RX ({args.rx_x}, {args.rx_y}, {args.rx_z}) "
        f"{args.rx_orientation}, TX ({args.tx_x}, {args.tx_y}, {args.tx_z}) "
        f"{args.tx_orientation}, doors {args.doors}",
        flush=True,
    )
    if args.plan == "grid":
        print(
            f"{len(cells)} cells x {args.seconds:g}s; leave the receiver untouched for the "
            f"whole run, only move the transmitter",
            flush=True,
        )

    sessions: list[Path] = []
    if args.plan == "presence":
        if not args.yes:
            input(f"Ready for {args.seconds:g}s of a {args.kind} room? Press Enter. ")
        frames = capture_seconds(args.port, args.baud, args.seconds)
        label = SessionLabel(
            kind=args.kind,  # type: ignore[arg-type]
            condition=args.kind,
            day=args.day,
            person="present" if args.kind == "occupied" else "absent",
        )
        session_id = f"{args.day}-{args.kind}-{time.strftime('%H%M%S')}"
        sessions.append(
            record_session(
                root,
                session_id,
                frames,
                label=label,
                protocol=protocol,
                firmware_version=args.firmware,
                check_seconds=args.check_window,
            )
        )
    else:
        for position, cell in enumerate(cells, start=1):
            index = int(cell["index"])
            zone = contracts.zone_of(config.room, float(cell["x"]), float(cell["y"]))
            print(
                f"[{position}/{len(cells)}] cell {index} at ({cell['x']}, {cell['y']}) zone {zone}",
                flush=True,
            )
            if not args.yes:
                input("  put the transmitter there, keep the room still, press Enter. ")
            frames = capture_seconds(args.port, args.baud, args.seconds)
            label = SessionLabel(kind="survey", cell=index, zone=zone, day=args.day)
            session_id = f"{args.day}-cell{index:02d}"
            sessions.append(
                record_session(
                    root,
                    session_id,
                    frames,
                    label=label,
                    protocol=protocol,
                    firmware_version=args.firmware,
                    check_seconds=args.check_window,
                )
            )

    print(f"\n{len(sessions)} session(s) under {root}:", flush=True)
    for directory in sessions:
        print(f"  {directory.name}", flush=True)
    print(
        "next: python tools/train_localization.py --data data/raw --mode all "
        "--sealed <one session you will not touch again>",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
