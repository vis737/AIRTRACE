# AirTrace

Intelligent wireless environment mapping and security analysis for an indoor room,
built on two ESP32 DevKit V1 boards, a Raspberry Pi 4B and a static three.js
dashboard. It runs entirely offline on a local network.

AirTrace measures a Wi-Fi link with ESP-NOW plus Channel State Information (CSI),
then:

* **Mode A - coverage mapping (primary):** move the receiver over a grid, fit a
  spatial model of signal and link quality, predict a full-room heatmap including
  unmeasured cells, with an uncertainty map and a dead-zone list.
* **Mode B - live sensing:** with the link fixed, detect presence and motion from
  temporal CSI variation using an empty-room baseline (no training required).
* **Mode C - zone localization (experimental):** fingerprint CSI+RSSI to a coarse
  zone, evaluated with a session-grouped split and reported honestly.

What AirTrace does **not** do: direction or angle of arrival. A single antenna
cannot measure angle, so position comes from fingerprinting, never from bearing.

## Layout

| Path | Contents |
|---|---|
| `backend/` | parser, features, models, inference, security, API |
| `dashboard/` | static three.js dashboard, vendored and pinned, no build step |
| `firmware/tx`, `firmware/rx` | ESP-IDF v5.5.6 projects, target `esp32` |
| `tools/` | model inspection, collection, training, evaluation, replay |
| `models/supplied/` | benchmark prototypes (public datasets), pinned by checksum |
| `models/trained/` | models trained on this room's data, each with a JSON sidecar |
| `docs/` | contracts, model contracts, setup, architecture, demo, limitations |
| `reports/` | generated metrics and dashboard screenshots |
| `legacy/` | the earlier prototype, archived and excluded from the build |

## Quickstart

```bash
py -3.12 -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
python tasks.py test
python tasks.py inspect-models
python tasks.py run-sim          # then open http://127.0.0.1:8000
```

![AirTrace dashboard running on simulated data](reports/dashboard_m2.png)

The screenshot is the M2 dashboard on simulated CSI: to-scale room, floor
heatmap with measured-cell dots, link and presence panels, CSI waterfall, AP
table and security alerts, with the SIMULATED badge visible at all times.

On the Pi, use `.venv/bin/python` and `python3.12`. Full instructions, including
the ESP-IDF pin, serial permissions and the offline dashboard policy, are in
`docs/SETUP.md`.

## Documents

* `docs/CONTRACTS.md` - serial framing, CSI layout, feature version, WebSocket
  and REST contracts, coordinates, config keys.
* `docs/MODEL_CONTRACTS.md` - what each supplied artifact expects and whether an
  ESP32 can produce it.
* `docs/SETUP.md` - environment, toolchain, permissions, offline policy.
* `docs/DATA_DAYS.md` - the two-day capture plan, the sealed-day rule and what each
  result may claim.
* `docs/ARCHITECTURE.md` - data flow, module boundaries, design decisions.
* `docs/KNOWN_LIMITATIONS.md` - every gap and every unverified item.

## Honesty policy

Supplied models are benchmark prototypes trained on public datasets; they are
reference material, not this room's system. Anything needing hardware is marked
**NOT VERIFIED ON HARDWARE** until it is run on the bench. No accuracy figure,
packet rate or loss percentage in this repository is estimated: they come from
`reports/` or they are absent.
