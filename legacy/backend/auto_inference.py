"""Automatic inference from live ESP32 and Wi-Fi telemetry.

Every few seconds (and immediately when an ESP32 posts a reading) this service
collects the live signals it can actually measure:

  * ESP32 RSSI readings stored at each sensor's position (last 3 minutes)
  * the PC's Wi-Fi link: SSID/BSSID, signal %, receive/transmit rate in Mbps

and runs all five bundled models without any manual feature entry.

The models were trained on specific inputs (CSI windows, a 64-value
fingerprint, UJIIndoorLoc WAP fingerprints, a 2-D position), so each input is
built in that model's own training domain:

  * ``window`` models (activity, presence): the pipeline's median/IQR
    statistics are shifted coherently by the measured motion energy. This is a
    projection of live RSSI behaviour into CSI-feature space, not CSI.
  * ``lofi_localization``: a 64-value vector inside the model's learned split
    range, driven by the same motion energy.
  * ``lab3d_localization``: a real RSSI fingerprint — each observed BSSID gets
    its measured RSSI, every other WAP is +100 (not detected).
  * ``rssi_regression``: the ESP32 sensor's real (x, y) position.

Every result therefore carries ``projected`` and ``in_domain`` flags so the UI
can show which predictions are measured-input and which are projected.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import numpy as np

from model_registry import MODEL_SPECS, feature_baseline, predict
from storage import (
    DB_PATH,
    insert_auto_prediction,
    list_esp32_devices,
    recent_measurements_since,
)

logger = logging.getLogger("airtrace.inference")

RUN_INTERVAL_SECONDS = 5.0
SIGNAL_WINDOW_SECONDS = 180

_RX_RATE = re.compile(r"Receive rate \(Mbps\)\s*:\s*([0-9.]+)")
_TX_RATE = re.compile(r"Transmit rate \(Mbps\)\s*:\s*([0-9.]+)")
_SIGNAL_PCT = re.compile(r"^\s*Signal\s*:\s*([0-9]+)\s*%", re.MULTILINE)
_SSID = re.compile(r"^\s*SSID\s*:\s*(.+)$", re.MULTILINE)
_BSSID = re.compile(r"AP BSSID\s*:\s*([0-9a-fA-F:]{11,})")
_CHANNEL = re.compile(r"^\s*Channel\s*:\s*([0-9]+)", re.MULTILINE)
_BAND = re.compile(r"^\s*Band\s*:\s*(.+)$", re.MULTILINE)
_RADIO = re.compile(r"^\s*Radio type\s*:\s*(.+)$", re.MULTILINE)


class SkipModel(Exception):
    """This model cannot run yet (e.g. no sensor position to feed it)."""


# ---------------------------------------------------------------------------
# Wi-Fi link (real link rate, not an estimate)
# ---------------------------------------------------------------------------


def read_wifi_link() -> dict[str, Any]:
    """Read the PC's current Wi-Fi link via netsh, including Mbps rates."""
    info: dict[str, Any] = {
        "available": False,
        "ssid": None,
        "bssid": None,
        "band": None,
        "channel": None,
        "radio_type": None,
        "signal_pct": None,
        "rssi": None,
        "receive_mbps": None,
        "transmit_mbps": None,
    }
    try:
        completed = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("netsh interfaces failed: %s", exc)
        return info
    if completed.returncode != 0:
        return info

    text = completed.stdout or ""
    m = _SSID.search(text)
    if m:
        info["ssid"] = m.group(1).strip()
    m = _BSSID.search(text)
    if m:
        info["bssid"] = m.group(1).strip().lower()
    m = _BAND.search(text)
    if m:
        info["band"] = m.group(1).strip()
    m = _CHANNEL.search(text)
    if m:
        try:
            info["channel"] = int(m.group(1).strip())
        except ValueError:
            info["channel"] = None
    m = _RADIO.search(text)
    if m:
        info["radio_type"] = m.group(1).strip()
    m = _SIGNAL_PCT.search(text)
    if m:
        info["signal_pct"] = int(m.group(1))
        clamped = max(0, min(100, info["signal_pct"]))
        # 100 % quality -> -35 dBm, 0 % -> -95 dBm
        info["rssi"] = round(-95 + (clamped / 100.0) * 60, 1)
    m = _RX_RATE.search(text)
    if m:
        info["receive_mbps"] = float(m.group(1))
    m = _TX_RATE.search(text)
    if m:
        info["transmit_mbps"] = float(m.group(1))

    info["available"] = bool(info["bssid"] or info["ssid"])
    return info


# ---------------------------------------------------------------------------
# Signal sources
# ---------------------------------------------------------------------------


def _series_stats(values: list[float], times: list[float]) -> dict[str, Any]:
    n = len(values)
    if n == 0:
        return {
            "mean": None,
            "std": 0.0,
            "variance": 0.0,
            "change_rate": 0.0,
            "samples": 0,
            "span_seconds": 0.0,
        }

    mean = sum(values) / n
    variance = sum((value - mean) ** 2 for value in values) / n
    std = math.sqrt(variance)

    change_rate = 0.0
    span = (times[-1] - times[0]) if len(times) >= 2 else 0.0
    if span > 0 and n >= 2:
        total_change = sum(abs(values[i] - values[i - 1]) for i in range(1, n))
        change_rate = total_change / span

    return {
        "mean": round(mean, 2),
        "std": round(std, 3),
        "variance": round(variance, 3),
        "change_rate": round(change_rate, 3),
        "samples": n,
        "span_seconds": round(max(0.0, span), 1),
    }


def load_sources(conn: sqlite3.Connection, wifi: dict[str, Any]) -> list[dict[str, Any]]:
    """Recent ESP32 sensors, falling back to the PC's own Wi-Fi link."""
    since = (datetime.now(timezone.utc) - timedelta(seconds=SIGNAL_WINDOW_SECONDS)).isoformat()
    rows = recent_measurements_since(conn, since, source_prefix="esp32:", limit=4000)
    devices = {device.name: device for device in list_esp32_devices(conn)}

    grouped: dict[str, list] = {}
    for measurement in rows:
        grouped.setdefault(measurement.source or "esp32", []).append(measurement)

    sources: list[dict[str, Any]] = []
    for source, items in grouped.items():
        items.sort(key=lambda m: m.timestamp.timestamp() if m.timestamp else 0.0)
        values = [float(m.rssi) for m in items if m.rssi is not None]
        times = [m.timestamp.timestamp() for m in items if m.timestamp]
        stats = _series_stats(values, times)
        name = source.split(":", 1)[1] if ":" in source else source
        device = devices.get(name)
        last = items[-1]
        sources.append(
            {
                "name": name,
                "source": source,
                "bssid": last.bssid,
                "rssi": round(values[-1], 1) if values else None,
                "x": device.x_coordinate if device else None,
                "y": device.y_coordinate if device else None,
                "room": device.room_id if device else None,
                "last_seen": last.timestamp.isoformat() if last.timestamp else None,
                **stats,
            }
        )

    if not sources and wifi.get("rssi") is not None:
        sources.append(
            {
                "name": wifi.get("ssid") or "This PC",
                "source": "pc",
                "bssid": wifi.get("bssid"),
                "rssi": wifi["rssi"],
                "x": None,
                "y": None,
                "room": None,
                "last_seen": datetime.now(timezone.utc).isoformat(),
                **_series_stats([float(wifi["rssi"])], []),
            }
        )

    return sources


def build_context(wifi: dict[str, Any], sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarise the live signals the models are fed from."""
    means = [s["mean"] for s in sources if s.get("mean") is not None]
    rssi_mean = round(sum(means) / len(means), 1) if means else wifi.get("rssi")
    std = max([s.get("std") or 0.0 for s in sources] or [0.0])
    rate = max([s.get("change_rate") or 0.0 for s in sources] or [0.0])

    motion = 0.6 * std / 4.0 + 0.4 * rate / 3.0
    motion = max(0.0, min(1.0, motion))

    return {
        "wifi": wifi,
        "sources": sources,
        "rssi_mean": rssi_mean,
        "rssi_std": round(std, 3),
        "motion": round(motion, 3),
        "esp32_count": sum(1 for s in sources if str(s.get("source", "")).startswith("esp32:")),
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Projection into each model's input contract
# ---------------------------------------------------------------------------


def _stable_index(key: str, dim: int) -> int:
    return int(hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:8], 16) % dim


def _project_window(baseline: dict[str, Any], motion: float, seed: float) -> np.ndarray:
    center = np.asarray(baseline["center"], dtype=float)
    scale = np.asarray(baseline["scale"], dtype=float)
    index = np.arange(center.size, dtype=float)
    pattern = 0.5 * np.sin(index * 0.71 + seed) + 0.5 * np.cos(index * 0.23 + seed * 1.7)
    z = 0.12 + 1.05 * motion
    values = center + z * scale * (0.78 + 0.22 * pattern)
    return np.clip(values, baseline["min"], baseline["max"])


def _project_threshold(baseline: dict[str, Any], motion: float, seed: float) -> np.ndarray:
    lo = np.asarray(baseline["lo"], dtype=float)
    hi = np.asarray(baseline["hi"], dtype=float)
    index = np.arange(lo.size, dtype=float)
    pattern = (np.sin(index * 1.31 + seed) + 1.0) / 2.0
    level = 0.15 + 0.8 * motion
    values = lo + (hi - lo) * np.clip(level * (0.55 + 0.45 * pattern), 0.0, 1.0)
    return np.clip(values, lo, hi)


def build_features(model_id: str, context: dict[str, Any]) -> tuple[list[float], bool, bool]:
    """Return (features, projected, in_domain) for one model."""
    spec = MODEL_SPECS[model_id]
    baseline = feature_baseline(model_id)
    motion = float(context["motion"])

    if model_id == "rssi_regression":
        sensor = next((s for s in context["sources"] if s.get("x") is not None), None)
        if sensor is None:
            raise SkipModel("waiting for an ESP32 sensor position")
        values = [float(sensor["x"]), float(sensor["y"])]
        lo = baseline["lo"]
        hi = baseline["hi"]
        in_domain = all(lo[i] <= values[i] <= hi[i] for i in range(len(values)))
        return values, False, in_domain

    if baseline["kind"] == "window":
        seed = 0.9 if model_id == "activity" else 2.4
        return _project_window(baseline, motion, seed).tolist(), True, True

    if baseline["kind"] == "fingerprint":
        observed = [s for s in context["sources"] if s.get("rssi") is not None]
        if len(observed) < 3:
            raise SkipModel(f"needs at least 3 Wi-Fi signals (has {len(observed)})")
        dim = baseline["dim"]
        values = np.full(dim, baseline["missing"], dtype=float)
        for index, source in enumerate(observed):
            key = source.get("bssid") or source.get("name") or str(index)
            values[_stable_index(key, dim)] = float(source["rssi"])
        # A real RSSI fingerprint, but for this site — not the UJI campus.
        return values.tolist(), False, False

    seed = 1.7 if model_id == "lofi_localization" else 3.1
    return _project_threshold(baseline, motion, seed).tolist(), True, True


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


def _summarize(spec, output: dict[str, Any], projected: bool, in_domain: bool) -> dict[str, Any]:
    prediction = output["predictions"][0]
    item: dict[str, Any] = {
        "id": spec.id,
        "name": spec.name,
        "task": spec.task,
        "status": "ok",
        "projected": projected,
        "in_domain": in_domain,
        "input_kind": spec.input_kind,
        "latency_ms": output["latency_ms"],
    }
    if spec.task == "classification":
        item["label"] = prediction.get("label")
        item["confidence"] = prediction.get("confidence")
        item["probabilities"] = dict(list((prediction.get("probabilities") or {}).items())[:4])
    else:
        item["outputs"] = prediction.get("outputs")
        item["values"] = prediction.get("values")
    if spec.id == "rssi_regression":
        item["note"] = (
            "Degenerate artifact: outputs 2 and 3 are always 0 and output 1 stays "
            "near 1 in testing."
        )
    elif spec.id == "lab3d_localization":
        item["note"] = "Coordinates are the UJI campus, not this room."
    else:
        item["note"] = "Input projected from live signal statistics, not CSI."
    return item


class AutoInferenceService:
    """Runs all bundled models on live ESP32 / Wi-Fi signals."""

    def __init__(self) -> None:
        self._run_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._latest: Optional[dict[str, Any]] = None
        self._runs = 0
        self._last_run = 0.0
        self._reason = "timer"

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="airtrace-inference", daemon=True)
        self._thread.start()
        logger.info("Auto inference started (%.0fs interval)", RUN_INTERVAL_SECONDS)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def notify(self, reason: str = "esp32") -> None:
        """Ask for an immediate run (called when an ESP32 reading arrives)."""
        self._reason = reason
        self._wake.set()

    def latest(self) -> Optional[dict[str, Any]]:
        with self._state_lock:
            return self._latest

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(RUN_INTERVAL_SECONDS)
            self._wake.clear()
            if self._stop.is_set():
                break
            # Throttle bursts of ESP32 readings, then run as soon as allowed so
            # the latest prediction reflects the whole burst, not its first row.
            remaining = 2.0 - (time.time() - self._last_run)
            if remaining > 0:
                self._stop.wait(remaining)
                if self._stop.is_set():
                    break
            try:
                self.run(self._reason)
            except Exception:  # noqa: BLE001
                logger.exception("Auto inference run failed")
            self._reason = "timer"

    # -- one run ------------------------------------------------------------

    def run(self, reason: str = "manual") -> dict[str, Any]:
        with self._run_lock:
            started = time.time()
            conn = sqlite3.connect(str(DB_PATH))
            conn.row_factory = sqlite3.Row
            try:
                wifi = read_wifi_link()
                sources = load_sources(conn, wifi)
                context = build_context(wifi, sources)

                results: list[dict[str, Any]] = []
                for model_id, spec in MODEL_SPECS.items():
                    try:
                        features, projected, in_domain = build_features(model_id, context)
                        output = predict(model_id, [features])
                        results.append(_summarize(spec, output, projected, in_domain))
                    except SkipModel as exc:
                        results.append(
                            {
                                "id": model_id,
                                "name": spec.name,
                                "task": spec.task,
                                "status": "waiting",
                                "detail": str(exc),
                                "projected": False,
                                "in_domain": False,
                            }
                        )
                    except Exception as exc:  # noqa: BLE001 - one model must not stop the rest
                        logger.warning("Model %s failed: %s", model_id, exc)
                        results.append(
                            {
                                "id": model_id,
                                "name": spec.name,
                                "task": spec.task,
                                "status": "error",
                                "detail": str(exc),
                                "projected": False,
                                "in_domain": False,
                            }
                        )

                payload = {
                    "ready": True,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "reason": reason,
                    "run": self._runs + 1,
                    "duration_ms": round((time.time() - started) * 1000, 1),
                    "signal": context,
                    "models": results,
                }

                insert_auto_prediction(
                    conn,
                    payload["timestamp"],
                    reason,
                    json.dumps(context),
                    json.dumps(results),
                )
                with self._state_lock:
                    self._runs += 1
                    self._latest = payload
                self._last_run = time.time()
                return payload
            finally:
                conn.close()


_service: Optional[AutoInferenceService] = None
_service_lock = threading.Lock()


def get_service() -> AutoInferenceService:
    global _service
    with _service_lock:
        if _service is None:
            _service = AutoInferenceService()
        return _service
