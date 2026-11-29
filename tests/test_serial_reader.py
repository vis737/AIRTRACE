"""Serial bring-up hazards: resetting the board, and boot text in the stream."""

from __future__ import annotations

import pytest

from backend import contracts
from backend.config import get_config
from backend.contracts import CsiFrame, HelloFrame
from backend.protocol import FrameParser, encode_csi
from backend.serial_reader import HelloGate, headroom_fraction, serial_kwargs

# Real ESP32 boot output at 115200 baud, including the ROM banner, the second
# stage loader and an ESP-IDF log line. Fed to the binary parser on purpose: this
# is what arrives before the first frame when the board resets on port open.
BOOT_BANNER = (
    b"\r\nrst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\r\n"
    b"configsip: 0, SPIWP:0xee\r\n"
    b"clk_drv:0x00,q_drv:0x00,d_drv:0x00,cs0_drv:0x00,hd_drv:0x00,wp_drv:0x00\r\n"
    b"mode:DIO, clock div:1\r\n"
    b"load:0x3fff0030,len:1344\r\n"
    b"load:0x40078000,len:13964\r\n"
    b"load:0x40080400,len:3600\r\n"
    b"entry 0x400805f0\r\n"
    b"I (438) boot: ESP-IDF v5.5.6 2nd stage bootloader\r\n"
    b"I (455) cpu_start: Pro cpu up.\r\n"
)


def _frame(seq: int) -> bytes:
    return encode_csi(
        CsiFrame(
            seq=seq,
            rx_ts_us=seq * 20000,
            rssi=-50,
            noise_floor=-95,
            channel=6,
            csi=bytes(range(128)),
        )
    )


def test_serial_kwargs_disable_dtr_and_rts() -> None:
    kwargs = serial_kwargs("/dev/ttyUSB0", 921600)
    assert kwargs["dtr"] is False
    assert kwargs["rts"] is False
    assert kwargs["dsrdtr"] is False
    assert kwargs["baudrate"] == 921600


def test_parser_resyncs_through_real_boot_banner() -> None:
    parser = FrameParser()
    frames = parser.feed(BOOT_BANNER + _frame(1) + _frame(2))
    assert [frame.seq for frame in frames] == [1, 2]
    assert parser.stats.resyncs >= 1
    assert parser.stats.bytes_discarded == len(BOOT_BANNER)
    assert parser.stats.crc_errors == 0


def test_boot_banner_split_across_reads_still_resyncs() -> None:
    parser = FrameParser()
    out = []
    stream = BOOT_BANNER + _frame(9)
    for cut in (7, 64, 190):
        out.extend(parser.feed(stream[:cut]))
        stream = stream[cut:]
    out.extend(parser.feed(stream))
    assert [frame.seq for frame in out] == [9]


def test_hello_gate_waits_for_hello() -> None:
    gate = HelloGate(timeout_s=15.0)
    gate.opened(now=0.0)
    csi = CsiFrame(seq=0, rx_ts_us=0, rssi=-50, noise_floor=-95, channel=6, csi=bytes(128))
    assert gate.observe([csi], now=1.0) is False
    assert gate.ready is False

    hello = HelloFrame(fw_major=0, fw_minor=3, fw_patch=0, channel=6, sta_mac="24:0a:c4:11:22:33")
    assert gate.observe([csi, hello], now=2.0) is True
    assert gate.ready is True
    assert gate.hello is hello


def test_hello_gate_times_out_after_a_reset() -> None:
    gate = HelloGate(timeout_s=15.0)
    gate.opened(now=100.0)
    assert gate.timed_out(now=110.0) is False
    assert gate.timed_out(now=116.0) is True


def test_headroom_at_50_hz_is_comfortable() -> None:
    share = headroom_fraction(50.0, baud=921600)
    assert 0.05 < share < 0.15  # ~8 % of 8N1 capacity


def test_headroom_at_100_hz_matches_the_documented_budget() -> None:
    frame_bytes = contracts.frame_overhead(contracts.CSI_HEADER_SIZE + contracts.CSI_BYTES)
    assert frame_bytes == 149
    assert headroom_fraction(100.0, baud=921600) > 0.14


def test_windows_com_port_is_accepted() -> None:
    """Bench-testing from the laptop happens on COMx, before the Pi exists."""
    from backend.config import SerialConfig

    kwargs = serial_kwargs("COM5", 921600)
    assert kwargs["port"] == "COM5"
    assert kwargs["dtr"] is False
    assert SerialConfig(baud=921600, port="COM5").port == "COM5"


def test_flash_port_validation() -> None:
    from tools.flash_firmware import validate_port

    assert validate_port("COM5") == "COM5"
    assert validate_port("/dev/ttyUSB0") == "/dev/ttyUSB0"
    with pytest.raises(SystemExit):
        validate_port("")
    with pytest.raises(SystemExit):
        validate_port("COMx")


def test_config_serial_defaults_are_usable() -> None:
    config = get_config()
    assert config.serial.frame_mode in ("binary", "text")
    assert 115200 <= config.serial.baud <= 3_000_000
