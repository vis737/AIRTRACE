# Known limitations

Everything in this file is a real gap, not a placeholder. Each entry says what is
missing, why, and what would close it. Hardware-dependent items stay
**NOT VERIFIED ON HARDWARE** until the bench checklist is run and signed off.

Status legend: `open` (not done), `blocked` (needs hardware / data / decision),
`unverified` (implemented but never exercised on real hardware).

## Firmware

| ID | Limitation | Status | Closes when |
|---|---|---|---|
| HW-1 | No firmware has been built or flashed. ESP-IDF is not installed on the development machine yet (M3 installs v5.5.6 and builds both projects). | unverified | `idf.py build` succeeds for `firmware/tx` and `firmware/rx` |
| HW-2 | CSI null-subcarrier **array offset** is an assumption (index `i` = subcarrier `i - 32`). Byte order (imaginary first) is confirmed from the esp-csi parser; the offset is not. | blocked | Checklist item "null subcarrier placement" on a quiet channel |
| HW-3 | Achieved packet rate, packet loss and serial headroom at 100 Hz are theoretical (16.2 % of 92,160 B/s). Real CH340/CP2102 throughput is unmeasured. | unverified | Checklist items "pps stable" and "serial headroom" |
| HW-4 | ESP-NOW HT20 + MCS0 stability over hours, and whether the OFDM rate survives peer re-addition, is unmeasured. | unverified | 1 h capture with loss < 5 % |
| HW-5 | TX and RX clock alignment is not synchronised; `tx_time_us` and `rx_ts_us` come from independent timers, so only differences within one board are meaningful. | open | Documented as accepted; no cross-board timing feature is used |

## Models

| ID | Limitation | Status | Closes when |
|---|---|---|---|
| ML-1 | The five supplied models were trained on **public datasets** (UJIIndoorLoc phone RSSI, a public CSI activity set). They are benchmark prototypes, not this room's system. No supplied model is wired into live inference. | blocked | A model trained on ESP32 data exists in `models/trained/` |
| ML-2 | The supplied lofi localization reports 1.3 cm mean error with R² 0.997, which is not physically plausible for Wi-Fi and is treated as suspected train/test leakage until the M4 audit reproduces or withdraws it. | open | `tools/evaluate.py` leakage audit is reported |
| ML-3 | Mode C (zone localization) has no model yet; it needs collected data. Until then `/api/models` reports `unavailable` and the dashboard shows no position. | blocked | `tools/train_localization.py` on real sessions |
| ML-4 | Mode A heatmaps need a survey. Without one, `heatmap` is `null` rather than a fabricated map. | blocked | A completed survey session with `tools/collect_data.py` |
| ML-5 | Activity classification is optional and unavailable by default; there is no compatible live feature path for the supplied 10-class model. | blocked | Feature adapters or a retrained model with `FEATURE_VERSION` recorded |

## Software

| ID | Limitation | Status | Closes when |
|---|---|---|---|
| SW-1 | `tasks.py` has no `run`/`run-sim` yet; those arrive with `backend/main.py` in M2. | open | M2 |
| SW-2 | The AP scanner's real path (`nmcli`/`iw`) cannot be exercised on the Windows development machine; only its parsing is unit-tested with recorded output. | unverified | Real scan on the Pi (M6) |
| SW-3 | No 3D dashboard exists yet; `dashboard/` currently contains only the generated contract module. | open | M2 |
| SW-4 | Python 3.14 cannot install scikit-learn 1.6.1; the project uses 3.12. This is a deliberate pin, not a bug. | open | Accepted; documented in `docs/SETUP.md` |
| SW-5 | `legacy/` holds the earlier prototype (FastAPI + SQLite + React). It is archived for reference only and is not part of the build, the tests or the deployment. | open | Never; delete when the report is submitted |

## Claims deliberately not made

* No angle of arrival, direction finding, bearing or radar. A single antenna
  cannot measure angle; the UI says so permanently.
* No centimetre accuracy. Mode A reports grid/interpolated quality in dBm; Mode C
  reports zone accuracy and mean error in metres, with `experimental` set.
* No accuracy number appears anywhere that was not produced by
  `tools/evaluate.py` on data described in `reports/`.
