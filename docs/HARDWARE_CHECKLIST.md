# Hardware checklist

Everything in this file is **NOT VERIFIED ON HARDWARE**. Nothing here has been run
on the bench yet, because the project has not been flashed. Do not copy any number
from this file into a report, README or slide as a measurement.

The order below is deliberate: each step either passes and unlocks the next, or
tells you which assumption is wrong before you spend an hour capturing data on top
of it.

## 0. Before flashing

| Check | Command | Pass condition |
|---|---|---|
| ESP-IDF tag exists | `git -C /path/esp-idf ls-remote --tags origin 'v5.5.6'` | prints `refs/tags/v5.5.6` (+ `^{}`) |
| Toolchain installed | `idf.py --version` | prints `ESP-IDF v5.5.6` |
| Both projects build | `idf.py build` in `firmware/tx` and `firmware/rx` | exit 0, logs kept |
| Python side | `python tasks.py test` | all tests pass (no hardware needed) |

## 1. TX alone: does it actually send at 50 Hz?

1. Flash only the TX board: `cd firmware/tx && idf.py -p <PORT> flash monitor`.
2. Watch the 10-second achieved-rate log line.
3. Pass: the reported rate is within ~5 % of `CONFIG_ATRACE_TX_RATE_HZ` (50).
4. If it is far below 50, do not continue: the link budget or the rate config is
   wrong, and CSI timing statistics would be meaningless.

Record in the bench log: board model, MAC, IDF version, channel, measured rate.

## 2. RX alone, text mode: can the Pi see frames?

1. In `firmware/rx`: `idf.py menuconfig` -> *AirTrace RX* -> frame format = **Text**.
2. `idf.py -p <PORT> flash monitor`, confirm the boot banner and the HELLO line.
3. On the Pi: `source .venv/bin/activate && python tasks.py run --no-simulate`
   with `serial.frame_mode: text` in `config.yaml`.
4. Pass: `ATCSI` lines appear and the dashboard's pps/loss are plausible.

Text mode exists because it is readable by eye. If text mode works but binary does
not, the problem is the frame format, not the radio.

## 3. Binary mode: frame integrity

1. `menuconfig` -> frame format = **Binary**, set `ATRACE_TX_MAC` to the TX MAC.
2. Flash, and check `health.device` in the WebSocket stream (or `STATS` at 1 Hz).
3. Pass:
   * `rejected_frames` stays 0 (any nonzero means wrong length or wrong sender),
   * `unparsed_frames` stays 0 (nonzero means the RX could not find `ATX1`),
   * `dropped_frames` stays 0 (nonzero means the UART cannot keep up),
   * the backend's `crc_errors` stays near zero,
   * `loss_pct` stays low and consistent with the TX rate.

`loss_pct` uses sequence numbers, never the two boards' clocks.

## 4. CSI geometry: 60 s of an empty room

1. Empty the room, close the door, keep both boards powered and still.
2. Capture 60 s:
   `python tools/replay.py data/raw/<session>` afterwards to sanity-check parsing,
   and record with `source=live` (see `backend/recorder.py`).
3. Plot: `python tools/plot_subcarriers.py data/raw/<session>`.
4. Pass: the 12 indices in `NULL_SUBCARRIER_INDICES` (0–5, 32, 59–63) sit near zero
   and the 52 used ones carry real amplitude.
5. **If the flat bins are somewhere else, the array ordering assumption in
   `docs/CONTRACTS.md` is wrong.** The recorded bytes are still valid because raw
   CSI is recorded in full; correct `LLTF_BIN_OFFSET`/`NULL_SUBCARRIER_INDICES`,
   re-run `python tasks.py contracts`, and re-plot. Do not retrain a model before
   this is settled.

## 5. Only then: 100 Hz

The bandwidth budget in `docs/CONTRACTS.md` says 100 Hz needs ~16 % of the
theoretical 921600 baud capacity. Real adapters are slower than theoretical:

1. Set `CONFIG_ATRACE_TX_RATE_HZ=100` and `wifi.tx_rate_hz: 100`.
2. Watch `dropped_frames`, `crc_errors` and `loss_pct` for 5 minutes.
3. Pass: all three stay near zero. If not, go back to 50 Hz and record the
   measured ceiling rather than quoting the theoretical one.

## 6. Direction, once and for all

A single receive antenna measures **no angle of arrival**. The dashboard shows a
zone, never a bearing, and `docs/KNOWN_LIMITATIONS.md` (HW-2) records why. Do not
"fix" this by adding an arrow to the UI.

## Bench log template

```
date:
board TX (model, MAC, firmware):
board RX (model, MAC, firmware):
IDF version:
channel / bandwidth / rate config:
TX measured rate (step 1):
text-mode result (step 2):
binary counters after 5 min (step 3): dropped= rejected= unparsed= crc= loss=
subcarrier plot verdict (step 4):
null indices look flat? yes/no; corrected table if no:
100 Hz result (step 5), if attempted:
anything unexpected:
```
