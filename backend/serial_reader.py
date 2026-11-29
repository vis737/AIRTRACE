"""Serial reader for the RX board.

Three hardware facts drive this module:

1. Opening the port can reset a DevKit V1 (DTR/RTS toggling). The port is opened
   with ``dtr = False`` and ``rts = False`` and the stream is not trusted until a
   HELLO record arrives, so a reset is tolerated instead of producing garbage.
2. UART0 is the console, so the bootloader banner arrives as bytes that are not
   frames. The parser resynchronises, and the discarded bytes are counted.
3. The cable can be unplugged. Reconnection is automatic with backoff.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

import serial

from backend import contracts
from backend.config import AppConfig
from backend.contracts import HelloFrame
from backend.protocol import FrameParser, TextParser

LOG = logging.getLogger("airtrace.serial")

#: Byte counts used to identify a CP210x/CH340 bridge when auto-detecting.
KNOWN_USB_IDS = ("cp210", "ch340", "ch910", "silicon_labs")


@dataclass
class ReaderStats:
    bytes_read: int = 0
    frames: int = 0
    csi_frames: int = 0
    hellos: int = 0
    connects: int = 0
    reconnects: int = 0
    queue_overflows: int = 0
    parser_errors: int = 0
    boot_bytes_discarded: int = 0
    last_hello: HelloFrame | None = None
    errors: list[str] = field(default_factory=list)


def serial_kwargs(port: str, baud: int) -> dict:
    """Parameters that must be used when opening the RX board.

    ``dtr`` and ``rts`` are set false *before* ``open()`` because the default
    toggling resets most DevKit V1 boards, which would restart the firmware on
    every connect attempt.
    """
    return {
        "port": port,
        "baudrate": baud,
        "timeout": 0.05,
        "write_timeout": 0.2,
        "dsrdtr": False,
        "rtscts": False,
        "dtr": False,
        "rts": False,
    }


def open_serial(port: str, baud: int) -> serial.Serial:
    """Open the port without asserting DTR/RTS."""
    handle = serial.Serial()
    for key, value in serial_kwargs(port, baud).items():
        setattr(handle, key, value)
    handle.open()
    return handle


def discover_ports() -> list[str]:
    """Stable device paths first, then plain ports as a fallback."""
    by_id = Path("/dev/serial/by-id")
    found: list[str] = []
    if by_id.is_dir():
        for entry in sorted(by_id.iterdir()):
            if any(token in entry.name.lower() for token in KNOWN_USB_IDS):
                found.append(str(entry))
    if found:
        return found

    try:
        from serial.tools import list_ports

        for info in list_ports.comports():
            haystack = f"{info.device} {info.description} {info.hwid}".lower()
            if any(token in haystack for token in KNOWN_USB_IDS):
                found.append(info.device)
    except Exception as error:  # noqa: BLE001 - enumeration must not crash startup
        LOG.warning("serial enumeration failed: %s", error)
    return found


class HelloGate:
    """Trust the stream only after a HELLO record has been parsed."""

    def __init__(self, timeout_s: float = 15.0) -> None:
        self.timeout_s = timeout_s
        self.ready = False
        self.hello: HelloFrame | None = None
        self.opened_at: float | None = None

    def opened(self, now: float) -> None:
        self.ready = False
        self.hello = None
        self.opened_at = now

    def observe(self, frames: list, now: float | None = None) -> bool:
        for frame in frames:
            if isinstance(frame, HelloFrame):
                self.ready = True
                self.hello = frame
        return self.ready

    def timed_out(self, now: float) -> bool:
        if self.ready or self.opened_at is None:
            return False
        return now - self.opened_at > self.timeout_s


class SerialReader:
    """Threaded reader that hands parsed frames back on the asyncio loop."""

    def __init__(self, config: AppConfig, port: str | None = None) -> None:
        self._config = config
        self._port = port or config.serial.port
        self._baud = config.serial.baud
        self._binary = config.serial.frame_mode == "binary"
        self.stats = ReaderStats()
        self._stop = threading.Event()
        self._queue: asyncio.Queue[bytes] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def _make_parser(self):
        return FrameParser() if self._binary else TextParser()

    def _reader_thread(self) -> None:
        assert self._loop is not None and self._queue is not None
        backoff = 1.0
        while not self._stop.is_set():
            port = self._port
            if port is None:
                candidates = discover_ports()
                if not candidates:
                    LOG.warning("no CP210x/CH340 serial port found; retrying in %.0fs", backoff)
                    self._stop.wait(backoff)
                    backoff = min(backoff * 2, 15.0)
                    continue
                port = candidates[0]
            handle = None
            try:
                handle = open_serial(port, self._baud)
                self.stats.connects += 1
                if self.stats.connects > 1:
                    self.stats.reconnects += 1
                LOG.info("opened %s at %d baud", port, self._baud)
                backoff = 1.0
                while not self._stop.is_set():
                    data = handle.read(4096)
                    if not data:
                        continue
                    self.stats.bytes_read += len(data)
                    self._loop.call_soon_threadsafe(self._push, data)
            except (serial.SerialException, OSError) as error:
                self.stats.errors.append(str(error))
                LOG.warning("serial error on %s: %s", port, error)
            finally:
                if handle is not None:
                    with suppress(Exception):
                        handle.close()
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 15.0)

    def _push(self, data: bytes) -> None:
        assert self._queue is not None
        try:
            self._queue.put_nowait(data)
        except asyncio.QueueFull:
            self.stats.queue_overflows += 1

    async def run(self, on_frames) -> None:
        """Read until stopped, calling ``on_frames(list[Frame])`` per chunk."""
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=512)
        self._thread = threading.Thread(target=self._reader_thread, name="serial", daemon=True)
        self._thread.start()

        parser = self._make_parser()
        gate = HelloGate()
        gate.opened(time.monotonic())

        try:
            while not self._stop.is_set():
                try:
                    data = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except TimeoutError:
                    if gate.timed_out(time.monotonic()):
                        LOG.warning("no HELLO record yet; is the RX board running?")
                        gate.opened(time.monotonic())
                    continue

                frames = parser.feed(data)
                self.stats.parser_errors = parser.stats.errors
                if not self._binary:
                    self.stats.boot_bytes_discarded += parser.stats.bytes_discarded
                if frames:
                    self.stats.frames = parser.stats.frames
                    self.stats.csi_frames = parser.stats.csi_frames
                    if gate.observe(frames):
                        self.stats.last_hello = gate.hello
                        self.stats.hellos += 1
                    await on_frames(frames)
        finally:
            self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)


def expected_frame_bytes(rate_hz: float) -> int:
    """Wire bytes per second for the configured rate, for the headroom check."""
    return int(
        round(rate_hz * contracts.frame_overhead(contracts.CSI_HEADER_SIZE + contracts.CSI_BYTES))
    )


def headroom_fraction(rate_hz: float, baud: int = 921600) -> float:
    """Share of the theoretical 8N1 capacity the CSI stream occupies."""
    capacity = baud / 10.0
    return expected_frame_bytes(rate_hz) / capacity if capacity else 0.0


__all__ = [
    "HelloGate",
    "ReaderStats",
    "SerialReader",
    "discover_ports",
    "expected_frame_bytes",
    "headroom_fraction",
    "open_serial",
    "serial_kwargs",
]
