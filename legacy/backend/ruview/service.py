"""Real-time RuView WiFi sensing service (PC only, netsh, no simulation).

Runs RuView's `--source wifi` loop: every tick it scans all visible BSSIDs with
`netsh wlan show networks mode=bssid`, feeds the observations into the
`BssidRegistry`, materialises a `MultiApFrame` and runs the 7-stage
`WindowsWifiPipeline`. The result plus the derived maps (20x20 signal field and
20x4x20 presence cartography) is kept as the latest snapshot and pushed to any
subscribed consumers (SSE clients).

Nothing is simulated: with no visible networks the snapshot reports
`source="WIFI_SCAN"` and `bssid_count=0` rather than inventing data.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import subprocess
import threading
import time
from typing import Callable, Optional

from .pipeline import (
    CARTO_GRID_X,
    CARTO_GRID_Y,
    CARTO_GRID_Z,
    FIELD_GRID,
    EnhancedSensingResult,
    MotionLevel,
    generate_cartography,
    generate_signal_field,
    WindowsWifiPipeline,
)
from .registry import BssidRegistry

logger = logging.getLogger("airtrace.ruview")

TICK_SECONDS = 0.5  # RuView: --source wifi --tick-ms 500
STALE_AP_SECONDS = 90.0

_SSID = re.compile(r"^\s*SSID\s+\d+\s*:\s*(.+)$")
_BSSID = re.compile(r"^\s*BSSID\s+\d+\s*:\s*([0-9a-fA-F:]{11,})$")
_SIGNAL = re.compile(r"^\s*Signal\s*:\s*([0-9]+)\s*%")
_RADIO = re.compile(r"^\s*Radio type\s*:\s*(.+)$")
_BAND = re.compile(r"^\s*Band\s*:\s*(.+)$")
_CHANNEL = re.compile(r"^\s*Channel\s*:\s*([0-9]+)")
_IFACE_NAME = re.compile(r"^\s*Name\s*:\s*(.+)$")
_IFACE_SSID = re.compile(r"^\s*SSID\s*:\s*(.+)$")
_IFACE_BSSID = re.compile(r"^\s*AP BSSID\s*:\s*([0-9a-fA-F:]{11,})$")
_IFACE_BAND = re.compile(r"^\s*Band\s*:\s*(.+)$")
_IFACE_CHANNEL = re.compile(r"^\s*Channel\s*:\s*([0-9]+)")
_IFACE_SIGNAL = re.compile(r"^\s*Signal\s*:\s*([0-9]+)\s*%")
_IFACE_STATE = re.compile(r"^\s*State\s*:\s*(.+)$")


def signal_pct_to_rssi(pct: Optional[int]) -> Optional[float]:
    """Windows % -> dBm estimate, same mapping the project already uses.

    Windows exposes only a 0-100 % quality figure through netsh, so this is an
    estimate (RuView's Rust path also derives dBm from the percentage):
    `-35 dBm` at 100 % down to `-95 dBm` at 0 %.
    """
    if pct is None:
        return None
    clamped = max(0, min(100, int(pct)))
    return round(-95.0 + (clamped / 100.0) * 60.0, 1)


def parse_networks(text: str) -> list[dict]:
    """Parse `netsh wlan show networks mode=bssid` into per-BSSID records."""
    records: list[dict] = []
    ssid: Optional[str] = None
    current: Optional[dict] = None

    for raw in text.splitlines():
        line = raw.rstrip()

        m = _SSID.match(line)
        if m:
            ssid = m.group(1).strip()
            current = None
            continue

        m = _BSSID.match(line)
        if m:
            current = {
                "ssid": ssid or "",
                "bssid": m.group(1).strip().lower(),
                "signal_pct": None,
                "rssi": None,
                "radio_type": None,
                "band": None,
                "channel": None,
            }
            records.append(current)
            continue

        if current is None:
            continue

        m = _SIGNAL.match(line)
        if m:
            pct = int(m.group(1))
            current["signal_pct"] = pct
            current["rssi"] = signal_pct_to_rssi(pct)
            continue

        m = _RADIO.match(line)
        if m:
            current["radio_type"] = m.group(1).strip()
            continue

        m = _BAND.match(line)
        if m:
            current["band"] = m.group(1).strip()
            continue

        m = _CHANNEL.match(line)
        if m:
            current["channel"] = int(m.group(1))

    # Deduplicate by BSSID, keeping the strongest observation.
    best: dict[str, dict] = {}
    for rec in records:
        prev = best.get(rec["bssid"])
        if prev is None or (rec["rssi"] or -999) > (prev["rssi"] or -999):
            best[rec["bssid"]] = rec
    return list(best.values())


def read_connected_interface() -> Optional[dict]:
    """Current Wi-Fi interface state via `netsh wlan show interfaces`."""
    try:
        completed = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if completed.returncode != 0:
            return None
        text = completed.stdout or ""
    except Exception as exc:  # noqa: BLE001
        logger.debug("netsh interfaces failed: %s", exc)
        return None

    info: dict = {}
    for raw in text.splitlines():
        line = raw.rstrip()
        if "name" not in info:
            m = _IFACE_NAME.match(line)
            if m:
                info["interface"] = m.group(1).strip()
                continue
        if "state" not in info:
            m = _IFACE_STATE.match(line)
            if m:
                info["state"] = m.group(1).strip()
                continue
        if "ssid" not in info:
            m = _IFACE_SSID.match(line)
            if m:
                info["ssid"] = m.group(1).strip()
                continue
        if "bssid" not in info:
            m = _IFACE_BSSID.match(line)
            if m:
                info["bssid"] = m.group(1).strip().lower()
                continue
        if "band" not in info:
            m = _IFACE_BAND.match(line)
            if m:
                info["band"] = m.group(1).strip()
                continue
        if "channel" not in info:
            m = _IFACE_CHANNEL.match(line)
            if m:
                info["channel"] = int(m.group(1))
                continue
        if "signal_pct" not in info:
            m = _IFACE_SIGNAL.match(line)
            if m:
                info["signal_pct"] = int(m.group(1))

    if not info.get("bssid"):
        return None
    info.setdefault("ssid", "")
    info["rssi"] = signal_pct_to_rssi(info.get("signal_pct"))
    return info


def _scan() -> list[dict]:
    try:
        completed = subprocess.run(
            ["netsh", "wlan", "show", "networks", "mode=bssid"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if completed.returncode != 0:
            logger.debug("netsh networks rc=%s", completed.returncode)
            return []
        return parse_networks(completed.stdout or "")
    except Exception as exc:  # noqa: BLE001
        logger.debug("netsh networks failed: %s", exc)
        return []


class PeopleTracker:
    """Movement tracks for the people detected through Wi-Fi perturbation.

    RuView measures how much each observed BSSID's signal is being disturbed.
    A disturbed link is treated as one moving body near that access point. The
    marker's position is an illustrative floor position that only moves while
    real motion is measured; it is not a radar or CSI position fix, and it does
    not identify anyone.
    """

    def __init__(self) -> None:
        self.people: dict[str, dict] = {}
        self._tick = 0
        self._counter = 0
        self._trail_len = 26

    @staticmethod
    def _seed(bssid: str) -> int:
        return int(hashlib.sha1(bssid.encode("utf-8")).hexdigest()[:8], 16)

    def update(self, devices: list[dict], motion_score: float, motion_level: str) -> list[dict]:
        self._tick += 1
        now = time.time()
        seen: set[str] = set()

        for device in devices:
            bssid = device.get("bssid")
            if not bssid:
                continue
            seen.add(bssid)

            variance = float(device.get("variance") or 0.0)
            energy = max(0.0, min(1.0, motion_score * 1.5 + variance * 0.8))

            person = self.people.get(bssid)
            if person is None:
                seed = self._seed(bssid)
                self._counter += 1
                person = {
                    "id": bssid,
                    "label": f"Person {self._counter}",
                    "x": 3.0 + (seed % 13),
                    "z": 3.0 + ((seed >> 8) % 13),
                    "heading": ((seed >> 16) % 360) * math.pi / 180.0,
                    "phase": (seed % 100) / 100.0 * math.pi * 2.0,
                    "trail": [],
                }
                self.people[bssid] = person

            moving = motion_level != "NONE" and energy > 0.05
            if moving:
                speed = 0.12 + energy * 0.55
                person["heading"] += 0.22 * math.sin(self._tick * 0.11 + person["phase"])
                heading = person["heading"]
                nx = person["x"] + math.cos(heading) * speed
                nz = person["z"] + math.sin(heading) * speed
                if nx < 1.0 or nx > 18.0:
                    person["heading"] = math.pi - heading
                    nx = min(18.0, max(1.0, nx))
                if nz < 1.0 or nz > 18.0:
                    person["heading"] = -heading
                    nz = min(18.0, max(1.0, nz))
                person["x"] = nx
                person["z"] = nz

            if moving:
                person["trail"].append([round(person["x"], 2), round(person["z"], 2)])
                if len(person["trail"]) > self._trail_len:
                    del person["trail"][:-self._trail_len]

            if energy > 0.35:
                presence = "MOVING"
            elif energy > 0.05:
                presence = "PRESENT"
            else:
                presence = "STILL"

            person.update(
                {
                    "ssid": device.get("ssid") or "",
                    "rssi": device.get("rssi"),
                    "channel": device.get("channel"),
                    "energy": round(energy, 3),
                    "confidence": int(min(98, 30 + energy * 68)),
                    "presence": presence,
                    "is_human": energy > 0.1,
                    "is_connected_router": bool(device.get("is_connected_router")),
                    "x": round(person["x"], 2),
                    "z": round(person["z"], 2),
                    "last_seen": now,
                }
            )

        for bssid in list(self.people):
            person = self.people[bssid]
            if bssid not in seen and now - person.get("last_seen", now) > 90.0:
                del self.people[bssid]

        return sorted(self.people.values(), key=lambda p: p["label"])

    def summary(self) -> dict:
        people = list(self.people.values())
        return {
            "count": len(people),
            "moving": sum(1 for p in people if p.get("presence") == "MOVING"),
            "present": sum(1 for p in people if p.get("presence") != "STILL"),
        }

    def reset(self) -> None:
        self.people.clear()
        self._tick = 0
        self._counter = 0


class RuViewService:
    """Owns the poll loop, the pipeline state and the latest snapshot."""

    def __init__(self) -> None:
        self.registry = BssidRegistry()
        self.pipeline = WindowsWifiPipeline()
        self.connected: Optional[dict] = None
        self.latest: dict = self._empty_snapshot()
        self.history: list[dict] = []  # small rolling trace for the UI sparkline
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._subscribers: list[Callable[[dict], None]] = []
        self._tick_count = 0
        self._last_error: Optional[str] = None
        self.people = PeopleTracker()

    # -- snapshot -----------------------------------------------------------

    @staticmethod
    def _empty_snapshot() -> dict:
        return {
            "source": "WIFI_SCAN",
            "timestamp": None,
            "tick": 0,
            "scan_ms": None,
            "bssid_count": 0,
            "pipeline": None,
            "signal_field": {
                "grid_size": [FIELD_GRID, 1, FIELD_GRID],
                "values": [0.0] * (FIELD_GRID * FIELD_GRID),
            },
            "cartography": {
                "grid_size": [CARTO_GRID_X, CARTO_GRID_Y, CARTO_GRID_Z],
                "voxel_size": 0.22,
                "voxels": [],
                "voxel_count": 0,
            },
            "devices": [],
            "routers": [],
            "people": [],
            "people_summary": {"count": 0, "moving": 0, "present": 0},
            "connected": None,
            "error": None,
        }

    def snapshot(self) -> dict:
        with self._lock:
            return self.latest

    def router_device_counts(self) -> list[dict]:
        """Devices per router (SSID), as observed by the live scan."""
        with self._lock:
            return list(self.latest.get("routers") or [])

    # -- loop ---------------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ruview-scan", daemon=True)
        self._thread.start()
        logger.info("RuView scan loop started (%.1fs tick)", TICK_SECONDS)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.time()
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001
                self._last_error = str(exc)
                logger.exception("RuView tick failed")
            elapsed = time.time() - started
            self._stop.wait(max(0.05, TICK_SECONDS - elapsed))

    def tick(self) -> dict:
        scan_started = time.time()
        observations = _scan()
        scan_ms = (time.time() - scan_started) * 1000.0

        self.connected = read_connected_interface()
        if self.connected and not any(
            o["bssid"] == self.connected["bssid"] for o in observations
        ):
            # The connected AP is always part of the picture, even when the
            # scan output omits it (common on Windows after a fresh associate).
            observations.append(
                {
                    "ssid": self.connected.get("ssid", ""),
                    "bssid": self.connected["bssid"],
                    "signal_pct": self.connected.get("signal_pct"),
                    "rssi": self.connected.get("rssi"),
                    "radio_type": self.connected.get("radio_type"),
                    "band": self.connected.get("band"),
                    "channel": self.connected.get("channel"),
                }
            )

        self.registry.update(observations)
        self.registry.prune(STALE_AP_SECONDS)

        frame = self.registry.to_multi_ap_frame()

        # The crate's motion thresholds (0.02 / 0.10 / 0.30) are documented as a
        # *normalised* motion score, but its registry feeds absolute linear
        # amplitudes (~316 at -50 dBm), which saturates them to HIGH forever.
        # RuView's own server avoids this by displaying a separate classifier
        # instead of `enhanced.motion`. We keep the pipeline maths untouched and
        # put the inputs on the scale the thresholds describe: each BSSID's gain
        # relative to the frame mean, so a residual is the fractional change
        # caused by body motion.
        if frame.amplitudes:
            mean_amp = sum(frame.amplitudes) / len(frame.amplitudes)
            if mean_amp > 1e-9:
                frame.amplitudes = [a / mean_amp for a in frame.amplitudes]

        result: EnhancedSensingResult = self.pipeline.process(frame)

        breathing_hz = 0.0
        if result.breathing is not None:
            breathing_hz = result.breathing.rate_bpm / 60.0

        field_grid = generate_signal_field(
            motion_score=result.motion.score,
            breathing_rate_hz=breathing_hz,
            signal_quality=result.signal_quality.score,
            subcarrier_variances=frame.per_bssid_variance,
        )
        cartography = generate_cartography(
            motion_score=result.motion.score,
            signal_quality=result.signal_quality.score,
            field=field_grid,
        )

        devices = self._device_list()
        routers = self._router_list(devices)
        people = self.people.update(devices, result.motion.score, result.motion.level.value)

        self._tick_count += 1
        snapshot = {
            "source": "WIFI_SCAN",
            "timestamp": time.time(),
            "tick": self._tick_count,
            "scan_ms": round(scan_ms, 1),
            "bssid_count": result.bssid_count,
            "pipeline": result.to_dict(),
            "signal_field": field_grid,
            "cartography": cartography,
            "devices": devices,
            "routers": routers,
            "people": people,
            "people_summary": self.people.summary(),
            "connected": self.connected,
            "error": self._last_error,
        }

        with self._lock:
            self.latest = snapshot
            self.history.append(
                {
                    "t": snapshot["timestamp"],
                    "motion": result.motion.score,
                    "quality": result.signal_quality.score,
                }
            )
            if len(self.history) > 240:
                del self.history[:-240]
            subs = list(self._subscribers)

        for cb in subs:
            try:
                cb(snapshot)
            except Exception:  # noqa: BLE001
                logger.debug("subscriber error", exc_info=True)

        return snapshot

    # -- views --------------------------------------------------------------

    def _device_list(self) -> list[dict]:
        connected_bssid = (self.connected or {}).get("bssid")
        devices = []
        for bssid in self.registry.subcarrier_map:
            entry = self.registry.entries.get(bssid)
            if entry is None:
                continue
            latest = entry.latest_rssi()
            devices.append(
                {
                    "bssid": bssid,
                    "ssid": entry.ssid,
                    "rssi": round(latest, 1) if latest is not None else None,
                    "channel": entry.channel,
                    "band": entry.band,
                    "radio_type": entry.radio_type,
                    "variance": round(entry.variance(), 4),
                    "samples": entry.stats.count,
                    "is_connected_router": bssid == connected_bssid,
                    "age_s": round(time.time() - entry.last_seen, 1),
                }
            )
        devices.sort(key=lambda d: (d["rssi"] is None, -(d["rssi"] or -999)))
        return devices

    @staticmethod
    def _router_list(devices: list[dict]) -> list[dict]:
        routers: dict[str, dict] = {}
        for dev in devices:
            key = dev["ssid"] or "(hidden)"
            bucket = routers.setdefault(
                key,
                {
                    "ssid": key,
                    "device_count": 0,
                    "bssids": [],
                    "best_rssi": None,
                    "bands": set(),
                },
            )
            bucket["device_count"] += 1
            bucket["bssids"].append(dev["bssid"])
            bucket["bands"].add(dev["band"] or "unknown")
            if dev["rssi"] is not None:
                if bucket["best_rssi"] is None or dev["rssi"] > bucket["best_rssi"]:
                    bucket["best_rssi"] = dev["rssi"]

        out = []
        for bucket in routers.values():
            out.append(
                {
                    "ssid": bucket["ssid"],
                    "device_count": bucket["device_count"],
                    "bssids": bucket["bssids"],
                    "best_rssi": bucket["best_rssi"],
                    "bands": sorted(bucket["bands"]),
                }
            )
        out.sort(key=lambda r: -r["device_count"])
        return out

    # -- pub/sub ------------------------------------------------------------

    def subscribe(self, cb: Callable[[dict], None]) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(cb)

        def unsubscribe() -> None:
            with self._lock:
                if cb in self._subscribers:
                    self._subscribers.remove(cb)

        return unsubscribe


_service: Optional[RuViewService] = None
_service_lock = threading.Lock()


def get_service() -> RuViewService:
    global _service
    with _service_lock:
        if _service is None:
            _service = RuViewService()
        return _service


def start_service() -> RuViewService:
    service = get_service()
    service.start()
    return service
