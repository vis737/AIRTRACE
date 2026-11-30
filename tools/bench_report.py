"""One 30 s measurement of the live link, printed as a single pass/fail table.

    python tasks.py bench-report --port COM5
    python tasks.py bench-report                 # serial.port, else auto-detect

The bench checklist used to need four tools and a spreadsheet for one answer:
accepted CSI length, the rejected-length histogram, pps, loss, unparsed and
rejected counters, CRC errors, and the null-subcarrier verdict. This command
captures ``--seconds`` (default 30) of the live stream and prints all of them in
one table, so "is this link ready for the survey day?" is one command.

It deliberately writes nothing. A bench capture has no capture protocol and no
label, so it is not training data and must not land in ``data/raw`` (the trainers
would skip it, loudly, every time). Record the real empty-room session with
``tools/collect_data.py`` and plot it with ``tasks.py plot-subcarriers``.

Exit status: 0 when every check passed, 1 when a check failed, 2 when the link
could not be measured at all (no port, or no CSI frames arrived).
"""

from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

from backend import contracts  # noqa: E402
from backend.config import AppConfig, get_config  # noqa: E402
from backend.contracts import (  # noqa: E402
    FRAME_MODE_BINARY,
    CsiFrame,
    HelloFrame,
    StatsFrame,
)
from backend.features import frame_amplitude  # noqa: E402
from backend.link_stats import LinkTracker  # noqa: E402
from backend.protocol import FrameParser, ParserStats  # noqa: E402
from backend.serial_reader import discover_ports, open_serial  # noqa: E402
from tools.plot_subcarriers import null_verdict  # noqa: E402

DEFAULT_SECONDS = 30.0
#: pps is judged against ``wifi.tx_rate_hz``; below this fraction the link is not
#: carrying the configured rate and every timing statistic downstream is suspect.
MIN_PPS_FRACTION = 0.80
#: The checklist's loss ceiling for a usable capture.
MAX_LOSS_PCT = 5.0


@dataclass
class Capture:
    """Everything a bench capture collected, before any judgement."""

    seconds: float
    port: str
    frames: list[CsiFrame] = field(default_factory=list)
    stats: list[StatsFrame] = field(default_factory=list)
    hellos: list[HelloFrame] = field(default_factory=list)
    parser: ParserStats = field(default_factory=ParserStats)


@dataclass(frozen=True)
class Row:
    """One line of the table; ``state`` is ``ok``, ``fail``, ``warn`` or ``info``."""

    label: str
    value: str
    state: str = "ok"


@dataclass(frozen=True)
class Report:
    rows: tuple[Row, ...]
    failures: tuple[str, ...]
    seconds: float
    port: str
    expected_hz: float

    @property
    def passed(self) -> bool:
        return not self.failures


def capture(
    port: str,
    baud: int,
    seconds: float,
    *,
    connection: Any = None,
) -> Capture:
    """Read the serial stream for ``seconds`` and keep every parsed frame.

    ``connection`` exists so tests can feed recorded bytes through the same parser
    without hardware; with no connection the real port is opened without touching
    DTR/RTS (see ``backend.serial_reader``).
    """
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    parser = FrameParser()
    run = Capture(seconds=seconds, port=port)
    handle = connection if connection is not None else open_serial(port, baud)
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            chunk = handle.read(getattr(handle, "in_waiting", 0) or 1)
            if not chunk:
                continue
            for frame in parser.feed(chunk):
                if isinstance(frame, CsiFrame):
                    run.frames.append(frame)
                elif isinstance(frame, StatsFrame):
                    run.stats.append(frame)
                elif isinstance(frame, HelloFrame):
                    run.hellos.append(frame)
    finally:
        if connection is None:
            handle.close()
    run.parser = parser.stats
    return run


def _format_histogram(stats: StatsFrame) -> str:
    if not stats.rejected_lengths:
        return "none"
    return ", ".join(f"{length} B x {count}" for length, count in stats.rejected_lengths)


def analyse(run: Capture, config: AppConfig, *, expected_hz: float | None = None) -> Report:
    """Turn a capture into the bench table, failing any check the checklist names."""
    expected = float(config.wifi.tx_rate_hz if expected_hz is None else expected_hz)
    rows: list[Row] = []
    failures: list[str] = []

    def fail(name: str) -> None:
        failures.append(name)

    ordered = sorted(run.frames, key=lambda frame: frame.rx_ts_us)
    span = (ordered[-1].rx_ts_us - ordered[0].rx_ts_us) / 1_000_000.0 if ordered else 0.0

    hello = run.hellos[-1] if run.hellos else None
    if hello is None:
        rows.append(
            Row("firmware", "no HELLO record; the reader would not trust this stream", "fail")
        )
        fail("HELLO record")
    else:
        mode = "binary" if hello.frame_mode == FRAME_MODE_BINARY else "text"
        rows.append(
            Row(
                "firmware",
                f"v{hello.fw_major}.{hello.fw_minor}.{hello.fw_patch} channel "
                f"{hello.channel} {hello.sta_mac} {mode}",
            )
        )

    rows.append(
        Row(
            "frames",
            f"{len(ordered)} CSI, {len(run.stats)} STATS, {len(run.hellos)} HELLO "
            f"over {span:.1f} s",
        )
    )

    lengths = Counter(len(frame.csi) for frame in ordered)
    if not lengths:
        rows.append(Row("accepted CSI length", "no CSI frames arrived", "fail"))
        fail("CSI frames")
    elif set(lengths) == {contracts.CSI_BYTES}:
        rows.append(
            Row(
                "accepted CSI length",
                f"{contracts.CSI_BYTES} bytes on all {len(ordered)} frames",
            )
        )
    else:
        detail = ", ".join(f"{length} B x {count}" for length, count in sorted(lengths.items()))
        rows.append(
            Row(
                "accepted CSI length",
                f"NOT {contracts.CSI_BYTES} B everywhere: {detail}",
                "fail",
            )
        )
        fail("CSI length")

    tracker = LinkTracker(window_s=5.0)
    for frame in ordered:
        tracker.observe(frame.seq, frame.rx_ts_us / 1_000_000.0)
    snapshot = tracker.snapshot(ordered[-1].rx_ts_us / 1_000_000.0) if ordered else None
    overall_pps = (len(ordered) - 1) / span if span > 0 else 0.0
    if snapshot is None:
        rows.append(Row("pps", f"expected {expected:g} Hz", "fail"))
        fail("pps")
    else:
        rows.append(
            Row(
                "pps",
                f"{snapshot.pps:.1f} in the last 5 s, {overall_pps:.1f} overall, "
                f"expected {expected:g}",
                "ok" if overall_pps >= MIN_PPS_FRACTION * expected else "fail",
            )
        )
        if overall_pps < MIN_PPS_FRACTION * expected:
            fail(f"pps {overall_pps:.1f} < {MIN_PPS_FRACTION:.0%} of {expected:g}")
        elif snapshot.pps < MIN_PPS_FRACTION * expected:
            rows[-1] = Row(
                rows[-1].label,
                rows[-1].value + " (throughput dropped at the end)",
                "warn",
            )

        missing = snapshot.expected - snapshot.received
        rows.append(
            Row(
                "loss",
                f"{snapshot.loss_pct:.2f} % ({missing} missing of {snapshot.expected} "
                f"sequence numbers), {snapshot.reboots} reboot(s)",
                "ok" if snapshot.loss_pct <= MAX_LOSS_PCT else "fail",
            )
        )
        if snapshot.loss_pct > MAX_LOSS_PCT:
            fail(f"loss {snapshot.loss_pct:.2f} %")
        if snapshot.reboots:
            rows.append(
                Row(
                    "TX reboots",
                    f"{snapshot.reboots} reboot(s) inside one capture; check power and the "
                    "TX reset pin",
                    "warn",
                )
            )

    if not run.stats:
        rows.append(Row("unparsed (RX)", "no STATS frame; cannot tell", "fail"))
        rows.append(Row("rejected (RX)", "no STATS frame; cannot tell", "fail"))
        rows.append(Row("rejected lengths", "no STATS frame; cannot tell", "fail"))
        fail("STATS frames")
    elif span > 2.0 and len(run.stats) < 0.5 * span:
        last = run.stats[-1]
        rows.append(
            Row(
                "STATS cadence",
                f"{len(run.stats)} in {span:.1f} s, expected about 1 per second",
                "fail",
            )
        )
        fail("STATS cadence")
        _stats_rows(rows, last, failures, fail)
    else:
        _stats_rows(rows, run.stats[-1], failures, fail)

    crc_state = "ok" if run.parser.crc_errors == 0 else "fail"
    rows.append(
        Row(
            "CRC errors",
            f"{run.parser.crc_errors} CRC, {run.parser.resyncs} resync(s), "
            f"{run.parser.bytes_discarded} byte(s) discarded",
            crc_state,
        )
    )
    if run.parser.crc_errors:
        fail(f"CRC errors ({run.parser.crc_errors})")
    parser_rejects = run.parser.length_errors + run.parser.version_errors + run.parser.unknown_types
    rows.append(
        Row(
            "parser rejects",
            f"{run.parser.length_errors} length, {run.parser.version_errors} version, "
            f"{run.parser.unknown_types} unknown type",
            "ok" if parser_rejects == 0 else "fail",
        )
    )
    if parser_rejects:
        fail(f"parser rejects ({parser_rejects})")

    if not ordered:
        rows.append(Row("null subcarriers", "no frames to average", "fail"))
        fail("null subcarriers")
    else:
        means = np.vstack([frame_amplitude(frame, drop_null=False) for frame in ordered]).mean(
            axis=0
        )
        verdict = null_verdict(means)
        rows.append(
            Row(
                "null subcarriers",
                verdict.message,
                "ok" if verdict.passed else "fail",
            )
        )
        if not verdict.passed:
            fail("null subcarriers")

    return Report(
        rows=tuple(rows),
        failures=tuple(failures),
        seconds=run.seconds,
        port=run.port,
        expected_hz=expected,
    )


def _stats_rows(
    rows: list[Row],
    last: StatsFrame,
    failures: list[str],
    fail,
) -> None:
    """The three RX-side counters, each with the value that makes it diagnosable."""
    rows.append(
        Row(
            "unparsed (RX)",
            f"{last.unparsed_frames} frame(s) without the ATX1 header; "
            "loss figures containing them are not meaningful",
            "ok" if last.unparsed_frames == 0 else "fail",
        )
    )
    if last.unparsed_frames:
        fail(f"unparsed frames ({last.unparsed_frames})")

    rows.append(
        Row(
            "rejected (RX)",
            f"{last.rejected_frames} CSI, {last.rejected_other} other",
            "ok" if last.rejected_frames == 0 and last.rejected_other == 0 else "fail",
        )
    )
    if last.rejected_frames or last.rejected_other:
        fail(f"rejected frames ({last.rejected_frames + last.rejected_other})")

    detail = _format_histogram(last)
    if last.rejected_frames:
        detail += f" (last {last.rejected_len_last} B from {last.rejected_mac})"
    rows.append(
        Row(
            "rejected lengths",
            detail if detail != "none" else "none (only 128 B frames were accepted)",
            "info" if last.rejected_frames == 0 else "fail",
        )
    )


def render(report: Report, *, channel: int | None = None) -> str:
    """The table itself: label, value, and a one-word judgement."""
    marker = {"ok": "ok", "fail": "FAIL", "warn": "warn", "info": ""}
    label_width = max(len(row.label) for row in report.rows)
    value_width = max(len(row.value) for row in report.rows)
    total = label_width + value_width + len("FAIL") + 4
    header = (
        f"AirTrace bench report - {report.seconds:g} s from {report.port} "
        f"at {report.expected_hz:g} Hz" + ("" if channel is None else f", channel {channel}")
    )
    lines = [header, "-" * total]
    for row in report.rows:
        lines.append(
            f"{row.label:<{label_width}}  {row.value:<{value_width}}  {marker[row.state]}".rstrip()
        )
    lines.append("-" * total)
    if report.passed:
        lines.append("overall: PASS - the link is ready for the survey day")
    else:
        lines.append(
            f"overall: FAIL - {len(report.failures)} check(s): " + "; ".join(report.failures)
        )
    lines.append("")
    lines.append(
        "Nothing was written: a bench capture is not training data. Record the real "
        "empty-room session with tasks.py collect."
    )
    return "\n".join(lines)


def _no_frames_help(run: Capture) -> str:
    return (
        f"no CSI frames from {run.port} in {run.seconds:g} s "
        f"({run.parser.bytes_discarded} byte(s) discarded by the parser).\n"
        "Check, in this order:\n"
        "  * the RX is flashed and running (HELLO in the serial monitor),\n"
        "  * the TX is powered and its MAC matches the RX filter (`rejected` in STATS),\n"
        "  * both boards are on the same channel,\n"
        "  * frame format is Binary and baud matches config.yaml,\n"
        "  * the boards are close enough for MCS0 to close the link."
    )


def main(argv: list[str] | None = None) -> int:
    config = get_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=None, help="COM5 or /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=config.serial.baud)
    parser.add_argument("--seconds", type=float, default=DEFAULT_SECONDS)
    parser.add_argument(
        "--expected-hz",
        type=float,
        default=None,
        help="configured TX rate (default: wifi.tx_rate_hz)",
    )
    args = parser.parse_args(argv)

    port = args.port or config.serial.port
    if port is None:
        ports = discover_ports()
        port = ports[0] if ports else None
    if port is None:
        print("no serial port: pass --port COM5 (or set serial.port)", file=sys.stderr)
        return 2

    print(f"recording {args.seconds:g} s from {port} at {args.baud} baud ...", flush=True)
    try:
        run = capture(port, args.baud, args.seconds)
    except OSError as error:
        print(f"could not open {port}: {error}", file=sys.stderr)
        return 2
    if not run.frames:
        print(_no_frames_help(run), file=sys.stderr)
        return 2

    report = analyse(run, config, expected_hz=args.expected_hz)
    channel = run.hellos[-1].channel if run.hellos else None
    print()
    print(render(report, channel=channel))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
