# RuView live sensing (PC-only, real-time, no simulation)

This project now runs RuView's own Windows pipeline instead of any demo data.

## What was ported

RuView (`github.com/ruvnet/RuView`) exposes one data source that needs no ESP32:
`--source wifi`. It scans with `netsh wlan show networks mode=bssid` and treats
every observed BSSID as a pseudo-subcarrier. That is the pipeline this project
now runs, ported 1:1 from the Rust crate `wifi-densepose-wifiscan`.

| Rust source | Port |
|---|---|
| `domain/result.rs` | `backend/ruview/pipeline.py` (`MotionLevel`, `PostureClass`, `Verdict`, `EnhancedSensingResult`) |
| `domain/registry.rs` | `backend/ruview/registry.py` (Welford `RunningStats`, stable subcarrier slots) |
| `pipeline/predictive_gate.rs` | `PredictiveGate` — EMA residual gate, α 0.3, threshold 0.05 |
| `pipeline/attention_weighter.rs` | `AttentionWeighter` — softmax(q·k / √d) |
| `pipeline/correlator.rs` | `BssidCorrelator` — Pearson matrix, window 30, threshold 0.70, diversity |
| `pipeline/motion_estimator.rs` | `MultiApMotionEstimator` — weighted variance + EMA, 0.02 / 0.10 / 0.30 |
| `pipeline/breathing_extractor.rs` | `CoarseBreathingExtractor` — IIR bandpass 0.1–0.5 Hz, 30 s window, zero-crossings |
| `pipeline/quality_gate.rs` | `QualityGate` — structural / shift / evidence triple filter |
| `pipeline/fingerprint_matcher.rs` | `FingerprintMatcher` — cosine similarity posture templates |
| `pipeline/orchestrator.rs` | `WindowsWifiPipeline.process()` — stages 1‑7 in order |
| `sensing-server/src/csi.rs:340` | `generate_signal_field()` — 20 × 20 floor field |
| `ui/observatory/js/presence-cartography.js` | `generate_cartography()` — 20 × 4 × 20 voxels |
| `ui/mobile/src/utils/colorMap.ts` | `frontend/src/ruview/colorMap.js` |
| `ui/mobile/src/screens/ZonesScreen/FloorPlanSvg.tsx` | `frontend/src/ruview/OccupancyGridMap.jsx` |

## Map types exposed

* **Observatory (3D)** — RuView's `ui/observatory` scene: WiFi wave dome, 20 × 20
  signal-field floor, 20 × 4 × 20 cartography volume, HUD panels, capabilities bar
* **Occupancy grid** — 20 × 20 `SignalField`, blue → green → red (`valueToColor`)
* **Presence cartography** — 20 × 4 × 20 voxels, extruded from the field
* **Routers and devices** — device count per router, RSSI, channel, band, variance
* **Pipeline readouts** — motion level/score, breathing, posture, signal quality, verdict

## Observatory scene

`ui/observatory` was ported to `frontend/src/ruview/` and is rendered with Three.js
(already a project dependency):

| RuView source | Port |
|---|---|
| `ui/observatory/js/main.js` (palette, lights, floor, grid, router, wave shells, field point cloud, camera, orbit) | `observatoryScene.js` |
| `ui/observatory/js/presence-cartography.js` (InstancedMesh volume, room wireframe, person lights) | `observatoryScene.js` |
| `ui/observatory/js/hud-controller.js` (panels, sparkline, person dots) | `ObservatoryMap.jsx` |
| `ui/observatory.html` + `css/observatory.css` (HUD layout) | `ObservatoryMap.jsx` + `observatory.css` |

The data plumbing differs on purpose: upstream reads CSI frames over a WebSocket and
can drive DensePose skeletons, this build reads the RSSI snapshot from
`GET /ruview/stream`. Consequences:

* **No skeletons.** Pose needs 56 subcarriers with phase; `netsh` gives one RSSI
  number per BSSID. The capabilities bar shows *Human Pose Estimation* disabled
  (`CSI ONLY`) rather than drawing a moving figure that is not measured.
* **Heart rate stays `--`.** The ported `CoarseBreathingExtractor` can report a
  breathing rate, and that number is shown as RPM when the quality gate accepts it.
* **Persons** is derived from the motion score (`estimatePersons`), zero when the
  pipeline reports `NONE`. A presence beacon marks each measured disturbance
  cluster; it is never placed decoratively.
* **Occupancy is not decorated.** With one faint AP the scene legitimately shows an
  empty room — the map is a measurement, not an animation.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ruview/latest` | full snapshot (pipeline + both maps + devices) |
| GET | `/api/ruview/status` | loop health, tick, scan duration |
| GET | `/api/ruview/state` | pipeline only |
| GET | `/api/ruview/occupancy` | 20 × 20 field values |
| GET | `/api/ruview/cartography` | voxel list |
| GET | `/api/ruview/devices` | per-BSSID entries + router counts |
| GET | `/api/ruview/history` | rolling motion/quality trace |
| GET | `/api/ruview/stream` | SSE, one snapshot per scan tick |
| POST | `/api/ruview/scan` | force an immediate scan |
| POST | `/api/ruview/reset` | clear pipeline + registry |

The loop scans every 500 ms (`TICK_SECONDS`), the same rate RuView documents for
`--source wifi --tick-ms 500`.

## Deliberate, documented deviations

Three changes were required to make the published pipeline usable on a real PC.
Each is commented at its site in the code.

1. **Input scaling.** RuView's thresholds are documented as a *normalised* motion
   score, but its registry feeds absolute linear amplitudes (≈316 at −50 dBm),
   which pins the motion level to HIGH forever. RuView's own server avoids this
   by displaying a separate classifier instead of `enhanced.motion`. This port
   keeps the pipeline maths untouched and divides each frame's amplitudes by the
   frame mean, so a residual is the fractional gain change caused by motion.
2. **Minimum BSSID count.** The crate requires 3 APs to run, which would leave
   every map blank in a single-AP home. Processing now starts at one visible
   BSSID, while `QualityGate` keeps its own 3-AP structural check — so the
   verdict still reports `DENY` (`insufficient BSSIDs`) for a thin scan, but the
   maps show the measurements that do exist.
3. **Field from variance.** RuView multiplies each field lobe by the motion
   score, so a still room renders all-zero. Measured RSSI variance is nonzero
   even when nobody moves, so variance sets the lobe baseline and motion
   modulates it. A faint quality floor keeps the room's shape visible.

## Honest limits

Commodity RSSI is not CSI. With `netsh` there is no subcarrier data, no phase regeneration
and no pose estimation. Presence, motion class, coarse breathing and posture are
signal-perturbation estimates, not clinical or safety measurements. When fewer
than three access points are visible the scan is thin and the verdict says so.

## Removed

The old simulation path is gone: `POST /networks/simulate`, `POST /sense/simulate`,
the hard-coded `SIMULATION` rows and badges, and `seed_if_empty()`'s synthetic
13 × 9 survey. `purge_simulated()` deletes any existing rows whose `source` is
`simulated` / `demo` / `mock` / `synthetic` at startup.
