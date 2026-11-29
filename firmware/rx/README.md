# AirTrace RX firmware

Receives the transmitter's ESP-NOW frames, captures CSI for each one, and streams
framed records over UART0. Mirrors `backend/contracts.py` exactly.

Target: plain ESP32 (DevKit V1 / ESP-WROOM-32), ESP-IDF **v5.5.6**.

## Build and flash

```bash
cd firmware/rx
idf.py set-target esp32
idf.py menuconfig     # AirTrace RX -> channel, baud, frame mode, TX MAC
idf.py build
idf.py -p <PORT> flash monitor
```

Save the full `idf.py build` output when you do this for a milestone: the size
report and any warnings are part of the evidence, not a formality.

On Windows from Git Bash, `idf.py` refuses to run with `MSYSTEM` set. Either use
the ESP-IDF PowerShell/cmd prompt, or run it through the venv interpreter with the
variable removed.

## What it emits

| Record | Type | Payload |
|---|---|---|
| CSI | `0x01` | `seq u32`, `tx_time_us u32`, `rssi i8`, `noise_floor i8`, `channel u8`, `len u16`, 128 raw bytes |
| STATS | `0x02` | `dropped u32`, `rejected u32`, `unparsed u32`, `uptime_ms u32`, `rx_frames u32`, `rate u16`, `channel u8`, `mode u8`, `rejected_len_last u16`, `rejected_mac 6s`, 8 × (`len u16`, `count u16`), `rejected_other u16` — 66 bytes at 1 Hz |
| HELLO | `0x03` | fw `major.minor.patch`, channel, MAC, frame mode, target — at boot and every 5 s |

Frame wrapper: `A5 5A | version | type | len (LE16) | payload | CRC-16/CCITT-FALSE (LE16)`.
Details, including the text-mode forms, are in `docs/CONTRACTS.md` §1.

## Design rules in this firmware

* **The CSI callback copies and returns.** Formatting, UART writes and logging all
  happen in the writer task. The callback runs in the Wi-Fi task.
* **Bad frames are rejected, counted and explained.** A callback whose `len` is not
  128 bytes, or whose sender MAC is not `ATRACE_TX_MAC`, increments `rejected` and
  is dropped — and STATS carries *why*: the last rejected length, a small histogram
  of rejected lengths, and the last rejected sender MAC. If the CSI length for the
  configured HT/MCS rate is not 128, every frame is rejected, and without those
  fields the only symptom would be an empty stream. Set `ATRACE_TX_MAC` to the TX
  board's MAC after bring-up; `00:00:00:00:00:00` accepts any sender and is only for
  the first flash.
* **Sequence numbers come from the TX.** The RX searches the 802.11 payload for
  `ATX1` instead of trusting a header offset. If it is not found, the frame is still
  forwarded with the RX's own counter and counted in `unparsed`; those frames must
  not be used for loss figures.
* **No clocks are compared.** `tx_time_us` is forwarded verbatim for the record.
  The backend computes loss from `seq` and never subtracts the two timestamps.
* **Binary mode silences logging.** UART0 is the console on a DevKit V1, so
  `esp_log_level_set("*", ESP_LOG_NONE)` runs after setup in binary mode. The boot
  banner still appears (the ROM prints it before `app_main`), so the reader
  resynchronises and counts the discarded bytes.
* **CSI configuration** is L-LTF only, HT20, 64 subcarriers, int8, imaginary first,
  `htltf_en = 0`, `channel_filter_en = 0` (no smoothing applied to the data).
  Field names verified against the installed ESP-IDF headers and the esp-csi
  `csi_recv` example, not from memory.

## Bench sequence

See `docs/HARDWARE_CHECKLIST.md`. Short version: TX rate first, then text mode,
then binary counters, then a 60 s empty-room capture, then the subcarrier plot,
and only then 100 Hz.

## Not verified

Everything above about behaviour on real hardware is **NOT VERIFIED ON HARDWARE**.
In particular, the 128-byte CSI length for this exact configuration, the achieved
50 Hz rate, the sustained UART throughput at 921600 baud and the position of the
null subcarriers are all assumptions until `docs/HARDWARE_CHECKLIST.md` is run.
