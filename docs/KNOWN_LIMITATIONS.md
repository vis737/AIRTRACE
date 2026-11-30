# Known limitations

Everything in this file is a real gap, not a placeholder. Each entry says what is
missing, why, and what would close it. Hardware-dependent items stay
**NOT VERIFIED ON HARDWARE** until the bench checklist is run and signed off.

Status legend: `open` (not done), `blocked` (needs hardware / data / decision),
`unverified` (implemented but never exercised on real hardware).

## Firmware

| ID | Limitation | Status | Closes when |
|---|---|---|---|
| HW-1 | Firmware is written and **both projects build** with ESP-IDF v5.5.6 (TX image 740,493 B, RX image 757,017 B, zero compiler warnings; full logs in `reports/build_tx.log` and `reports/build_rx.log`). Nothing has been flashed: no board has ever run this code, so every runtime behaviour below is unverified. | unverified | `docs/HARDWARE_CHECKLIST.md` steps 1-3 |
| HW-2 | CSI null-subcarrier **array offset** is an assumption (index `i` = subcarrier `i - 32`). Byte order (imaginary first) is confirmed from the esp-csi parser; the offset is not. | blocked | Checklist item "null subcarrier placement" on a quiet channel |
| HW-3 | Achieved packet rate, packet loss and serial headroom at 100 Hz are theoretical (16.2 % of 92,160 B/s). Real CH340/CP2102 throughput is unmeasured. | unverified | Checklist items "pps stable" and "serial headroom" |
| HW-4 | ESP-NOW HT20 + MCS0 stability over hours, and whether the OFDM rate survives peer re-addition, is unmeasured. | unverified | 1 h capture with loss < 5 % |
| HW-5 | TX and RX clock alignment is not synchronised; `tx_time_us` and `rx_ts_us` come from independent timers, so only differences within one board are meaningful. | open | Documented as accepted; no cross-board timing feature is used |

## Models

| ID | Limitation | Status | Closes when |
|---|---|---|---|
| ML-1 | The five supplied models were trained on **public datasets** (UJIIndoorLoc phone RSSI, a public CSI activity set). They are benchmark prototypes, not this room's system. No supplied model is wired into live inference. | blocked | A model trained on ESP32 data exists in `models/trained/` |
| ML-2 | The supplied lofi localization reports 1.3 cm mean error with R² 0.997, which is not physically plausible for Wi-Fi and is treated as suspected train/test leakage until the M4 audit reproduces or withdraws it. | open | `tools/evaluate.py` leakage audit is reported |
| ML-3 | Mode C training and evaluation exist (`tools/train_localization.py`, `tools/evaluate.py`) but have never been run on measured data: no model is in `models/trained/`, so `/api/models` reports `unavailable` and the dashboard shows no position. | blocked | An empty room on the bench and two days of survey sessions |
| ML-4 | Mode A heatmaps need a survey. Without one, `heatmap` is `null` rather than a fabricated map. | blocked | A completed survey session with `tools/collect_data.py` |
| ML-5 | Activity classification is optional and unavailable by default; there is no compatible live feature path for the supplied 10-class model. | blocked | Feature adapters or a retrained model with `FEATURE_VERSION` recorded |
| ML-6 | Mode C's `min_samples_leaf` is selected by session-grouped cross-validation inside the training sessions only (the sealed day is never an input), but that selection has never run on measured data: with one training day it has 12 sessions and 5 folds to choose from. The chosen value and scores are recorded in `models/trained/zone_classifier.json`. | blocked | Day-1 data, then `python tasks.py train --mode c` |

## Software

| ID | Limitation | Status | Closes when |
|---|---|---|---|
| SW-1 | `python tasks.py run` now opens the RX board through `backend/serial_reader.py` (DTR/RTS held low, HELLO-gated, auto-reconnect). It has never been run against a real board, so the live path is unverified end to end. | unverified | Bench: text mode then binary mode |
| SW-2 | The AP scanner's real path (`nmcli`/`iw`) does not exist yet; M2 feeds AP observations from the simulator into the security rules. | unverified | Real scan on the Pi (M6) |
| SW-3 | There is no estimated-position marker to look at: `position` is `null` until a model trained on this room exists (M4/M5). The marker, trail and confidence ring are implemented but have never been exercised with a real payload. | blocked | M5 |
| SW-4 | The heatmap needs a survey. `run-sim` fits one from the simulator's own survey (labelled simulated); the collector CLI now exists (`tools/collect_data.py`), but live mode's `POST /api/survey/start` still records only the cell the RX is currently in, so the running dashboard does not yet consume a survey directory. | open | Wire a survey directory into `/api/survey/start` or the heatmap endpoint (M5) |
| SW-5 | The dashboard was verified at 1440×900 in headless Chromium only. The responsive layout below 980 px and the WebGL-failure panel have not been seen on a real projector or the Pi's browser. | unverified | Bench/demo check |
| SW-6 | `tools/browser_check.py` needs Playwright and its Chromium (about 150 MB) plus the `--enable-unsafe-swiftshader` flag for headless WebGL. The Pi demo does not need either. | open | Accepted |
| SW-7 | Python 3.14 cannot install scikit-learn 1.6.1; the project uses 3.12. This is a deliberate pin, not a bug. | open | Accepted; documented in `docs/SETUP.md` |
| SW-8 | `legacy/` holds the earlier prototype (FastAPI + SQLite + React). It is archived for reference only and is not part of the build, the tests or the deployment. | open | Never; delete when the report is submitted |
| SW-9 | Replay exists (`tools/replay.py`) and relabels frames `replay` for demos, but it is not yet wired into the API as a source, so the dashboard cannot be driven from a recording without code changes. | open | M5 (`run --replay <session>`) |
| SW-10 | If the RX cannot find the TX header (`ATX1`) inside a frame's 802.11 payload it still forwards the CSI, using its own sequence counter, and counts the frame in `unparsed_frames`. Loss figures that include such frames are not meaningful; the counter is exposed precisely so this is visible. | unverified | Bench: `unparsed_frames` stays 0 in binary mode |
| SW-14 | Rejected-frame diagnostics (last rejected length, 8-slot length histogram, last rejected sender MAC) are implemented in the RX and parsed by the backend, but the histogram holds at most 8 distinct lengths and counts anything beyond that in `rejected_other`. | unverified | Bench: wrong-MAC and wrong-length cases produce the expected values |
| SW-15 | `tasks.py flash-tx` / `flash-rx` resolve ESP-IDF from `IDF_PATH` or common install locations and run `idf.py` with `MSYSTEM` removed. Never executed against a board yet. | unverified | First successful flash |
| SW-16 | The M4 tools (`collect_data`, `train_localization`, `evaluate`) are exercised only on constructed sessions in tests. `collect_data` has never opened a serial port in this configuration; the training and evaluation code has never seen measured frames. | unverified | Bench: checklist step 5, then one survey day |
| SW-17 | The collector compares doors and furniture with every session already recorded on the same day, warns before the next cell, and records the conflict in the new session's warnings so the trainers skip it. A change that leaves no later session to compare against (the door moved after the last cell) cannot be detected, and the comparison trusts the text typed into `--furniture`. | unverified | A survey day where the warning fires |
| SW-18 | `tasks.py data-manifest` writes `data/raw/MANIFEST.sha256` and `data-backup <dest>` copies then re-hashes the copy. Nothing schedules either of them, and nothing verifies that the destination really is another device. | open | Accepted; the day plan in `docs/DATA_DAYS.md` makes the backup a numbered step |
| SW-11 | A recording is one session directory, written once, with no rotation, compression or deletion. A long capture is one large `frames.bin` plus `meta.json`; there is no retention policy. | open | Accepted for the project's data volumes (~1.5 KB/s) |
| SW-12 | `tools/plot_subcarriers.py` needs matplotlib (pinned in `requirements.txt`) and produces one PNG per recording; it does not compare sessions or track a null-table change over time. | open | Accepted; the verdict line is the check |
| SW-13 | Feature v1 pins its Hampel settings in code and `config.yaml` is validated against them, so the tunables cannot silently change a model's input. Changing them requires a `FEATURE_VERSION` bump. | open | Deliberate design, documented |

## Claims deliberately not made

* No angle of arrival, direction finding, bearing or radar. A single antenna
  cannot measure angle; the UI says so permanently.
* No centimetre accuracy. Mode A reports grid/interpolated quality in dBm; Mode C
  reports zone accuracy and mean error in metres, with `experimental` set.
* No accuracy number appears anywhere that was not produced by
  `tools/evaluate.py` on data described in `reports/`.
