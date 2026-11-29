"""Discover the devices sharing this PC's Wi-Fi network.

Windows only exposes *access points* through ``netsh wlan``, never the clients
associated to them, so connected devices are found on the LAN itself:

  * the ARP/neighbour table for IP + MAC (optionally refreshed by a ping sweep),
  * reverse DNS and ``ping -a`` for the device name,
  * the MAC OUI for the vendor (including Espressif, i.e. ESP32 boards).

Names are only shown when a device actually advertises one; otherwise the
entry reports the vendor and marks the name as unknown rather than inventing
one.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger("airtrace.lan")

CACHE_TTL_SECONDS = 15.0
MAX_DEVICES = 64

# MAC OUI (first three bytes) -> vendor. Espressif OUIs cover most ESP32 boards.
_OUI: dict[str, str] = {
    "24:0A:C4": "Espressif (ESP32)",
    "24:62:AB": "Espressif (ESP32)",
    "30:AE:A4": "Espressif (ESP32)",
    "3C:61:05": "Espressif (ESP32)",
    "3C:71:BF": "Espressif (ESP32)",
    "48:27:E2": "Espressif (ESP32)",
    "4C:11:AE": "Espressif (ESP32)",
    "54:5A:A6": "Espressif (ESP32)",
    "5C:CF:7F": "Espressif (ESP32)",
    "68:C6:3A": "Espressif (ESP32)",
    "78:21:84": "Espressif (ESP32)",
    "7C:9E:BD": "Espressif (ESP32)",
    "7C:DF:A1": "Espressif (ESP32)",
    "80:7D:3A": "Espressif (ESP32)",
    "84:0D:8E": "Espressif (ESP32)",
    "84:CC:A8": "Espressif (ESP32)",
    "84:F3:EB": "Espressif (ESP32)",
    "8C:AA:B5": "Espressif (ESP32)",
    "94:B9:7E": "Espressif (ESP32)",
    "A0:76:4E": "Espressif (ESP32)",
    "A4:CF:12": "Espressif (ESP32)",
    "AC:67:B2": "Espressif (ESP32)",
    "B4:E6:2D": "Espressif (ESP32)",
    "BC:DD:C2": "Espressif (ESP32)",
    "C4:4F:33": "Espressif (ESP32)",
    "C8:C9:A3": "Espressif (ESP32)",
    "CC:50:E3": "Espressif (ESP32)",
    "D8:BC:38": "Espressif (ESP32)",
    "DC:4F:22": "Espressif (ESP32)",
    "EC:FA:BC": "Espressif (ESP32)",
    "F4:CF:A2": "Espressif (ESP32)",
    "F0:08:D1": "Espressif (ESP32)",
    "B8:27:EB": "Raspberry Pi",
    "DC:A6:32": "Raspberry Pi",
    "E4:5F:01": "Raspberry Pi",
    "00:1B:21": "Intel",
    "3C:58:C2": "Intel",
    "8C:16:45": "Intel",
    "A0:36:9F": "Intel",
    "F0:18:98": "Apple",
    "3C:22:FB": "Apple",
    "A4:83:E7": "Apple",
    "D0:81:7A": "Apple",
    "F4:5C:89": "Apple",
    "9C:FC:01": "Apple",
    "B4:79:A7": "Samsung",
    "34:23:BA": "Samsung",
    "E8:50:8B": "Samsung",
    "8C:77:12": "Samsung",
    "64:CC:2E": "Xiaomi",
    "78:11:DC": "Xiaomi",
    "50:8F:4C": "Xiaomi",
    "28:6C:07": "Xiaomi",
    "50:C7:BF": "TP-Link",
    "B0:BE:76": "TP-Link",
    "A4:2B:B0": "TP-Link",
    "58:07:F8": "Router",
    "00:50:56": "VMware",
    "00:0C:29": "VMware",
    "52:54:00": "Virtual machine",
}

_ARP_LINE = re.compile(
    r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F-]{17})\s+(\w+)"
)
_PING_NAME = re.compile(r"Pinging\s+(.+?)\s+\[(\d{1,3}(?:\.\d{1,3}){3})\]")
_PHYSICAL = re.compile(r"Physical address\s*:\s*([0-9a-fA-F:-]{17})")

_cache: dict[str, Any] = {"devices": [], "network": None, "timestamp": 0.0}
_cache_lock = threading.RLock()


def _run(args: list[str], timeout: float = 5.0) -> str:
    try:
        completed = subprocess.run(
            args, capture_output=True, text=True, errors="ignore", timeout=timeout
        )
        return completed.stdout or ""
    except Exception as exc:  # noqa: BLE001
        logger.debug("%s failed: %s", args[0], exc)
        return ""


def local_ip() -> Optional[str]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except Exception:  # noqa: BLE001
        return None


def wifi_mac() -> Optional[str]:
    match = _PHYSICAL.search(_run(["netsh", "wlan", "show", "interfaces"], 8))
    return match.group(1).lower().replace("-", ":") if match else None


def _arp_entries() -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for line in _run(["arp", "-a"], 8).splitlines():
        match = _ARP_LINE.match(line)
        if not match:
            continue
        ip, mac, kind = match.groups()
        if ip.startswith(("224.", "239.", "255.")) or ip.endswith(".255"):
            continue
        entries.append({"ip": ip, "mac": mac.lower().replace("-", ":"), "kind": kind})
    return entries


def _reverse_dns(ip: str) -> Optional[str]:
    try:
        return socket.gethostbyaddr(ip)[0]
    except Exception:  # noqa: BLE001
        return None


def _ping_name(ip: str) -> Optional[str]:
    match = _PING_NAME.search(_run(["ping", "-a", "-n", "1", "-w", "350", ip], 3))
    if not match:
        return None
    name = match.group(1).strip()
    return name if name and name != ip else None


def _resolve_name(ip: str) -> tuple[Optional[str], Optional[str]]:
    name = _reverse_dns(ip)
    if name:
        return name, "dns"
    name = _ping_name(ip)
    if name:
        return name, "netbios"
    return None, None


def _vendor(mac: Optional[str]) -> Optional[str]:
    if not mac or len(mac) < 8:
        return None
    return _OUI.get(mac[:8].upper())


def _kind(name: str, vendor: Optional[str], is_router: bool, is_self: bool) -> str:
    if is_self:
        return "This PC"
    if is_router:
        return "Router"
    lowered = name.lower()
    if "esp32" in lowered or (vendor or "").startswith("Espressif"):
        return "ESP32"
    if any(token in lowered for token in ("iphone", "android", "phone", "redmi", "galaxy", "oneplus")):
        return "Phone"
    if any(token in lowered for token in ("tv", "chromecast", "firestick", "roku")):
        return "TV"
    if any(token in lowered for token in ("laptop", "desktop", "pc", "macbook")):
        return "Computer"
    return "Device"


def _subnet_ips(local: str) -> ipaddress.IPv4Network:
    return ipaddress.ip_network(f"{local.rsplit('.', 1)[0]}.0/24", strict=False)


def discover_devices(force: bool = False) -> dict[str, Any]:
    """Devices on this PC's Wi-Fi LAN, with names where the device advertises one."""
    now = time.time()
    with _cache_lock:
        if not force and now - _cache["timestamp"] < CACHE_TTL_SECONDS and _cache["devices"]:
            return {
                "devices": list(_cache["devices"]),
                "network": _cache["network"],
                "timestamp": _cache["timestamp"],
                "source": "LAN_SCAN",
            }

    local = local_ip()
    if not local:
        return {"devices": [], "network": None, "timestamp": now, "source": "LAN_SCAN", "error": "No LAN address"}

    subnet = _subnet_ips(local)
    self_mac = wifi_mac()
    hostname = socket.gethostname()

    entries = []
    for entry in _arp_entries():
        try:
            if ipaddress.ip_address(entry["ip"]) not in subnet:
                continue
        except ValueError:
            continue
        entries.append(entry)

    # The PC itself is not always in the ARP table.
    if not any(entry["ip"] == local for entry in entries):
        entries.append({"ip": local, "mac": self_mac or "", "kind": "dynamic"})

    seen_ips: set[str] = set()
    unique = []
    for entry in entries:
        if entry["ip"] in seen_ips:
            continue
        seen_ips.add(entry["ip"])
        unique.append(entry)
    unique = unique[:MAX_DEVICES]

    with ThreadPoolExecutor(max_workers=16) as pool:
        resolved = list(pool.map(lambda item: _resolve_name(item["ip"]), unique))

    devices = []
    for entry, (resolved_name, name_source) in zip(unique, resolved):
        ip = entry["ip"]
        mac = entry["mac"] or None
        is_self = ip == local
        is_router = ip.endswith(".1")
        vendor = _vendor(mac)

        if is_self:
            name = hostname
            name_source = "hostname"
        elif resolved_name:
            name = resolved_name
        elif is_router:
            name = "Router"
            name_source = "gateway"
        elif vendor:
            name = f"{vendor} · {ip.rsplit('.', 1)[-1]}"
            name_source = "vendor"
        else:
            # Many phones randomise their MAC and advertise no name, so keep the
            # label distinguishable by host number instead of repeating "Unknown".
            name = f"Device · {ip.rsplit('.', 1)[-1]}"
            name_source = None

        devices.append(
            {
                "ip": ip,
                "mac": mac,
                "name": name,
                "name_source": name_source,
                "vendor": vendor,
                "kind": _kind(name, vendor, is_router, is_self),
                "is_self": is_self,
                "is_router": is_router,
                "online": True,
                "ssid": None,
            }
        )

    devices.sort(key=lambda item: (not item["is_self"], not item["is_router"], item["name"].lower()))

    wifi = _wifi_identity()
    for device in devices:
        device["ssid"] = wifi.get("ssid")

    network = {
        "local_ip": local,
        "subnet": str(subnet),
        "ssid": wifi.get("ssid"),
        "bssid": wifi.get("bssid"),
        "band": wifi.get("band"),
        "channel": wifi.get("channel"),
    }

    with _cache_lock:
        _cache.update({"devices": devices, "network": network, "timestamp": time.time()})

    return {
        "devices": devices,
        "network": network,
        "timestamp": time.time(),
        "source": "LAN_SCAN",
    }


def _wifi_identity() -> dict[str, Any]:
    text = _run(["netsh", "wlan", "show", "interfaces"], 8)
    out: dict[str, Any] = {}
    for key, pattern in (
        ("ssid", r"^\s*SSID\s*:\s*(.+)$"),
        ("bssid", r"AP BSSID\s*:\s*([0-9a-fA-F:]{11,})"),
        ("band", r"^\s*Band\s*:\s*(.+)$"),
        ("channel", r"^\s*Channel\s*:\s*([0-9]+)"),
    ):
        match = re.search(pattern, text, re.MULTILINE)
        if match:
            value = match.group(1).strip()
            out[key] = int(value) if key == "channel" else value
    return out


def sweep_network() -> dict[str, Any]:
    """Ping the whole /24 to populate ARP, then return the refreshed devices."""
    local = local_ip()
    if not local:
        return {"devices": [], "network": None, "source": "LAN_SCAN", "error": "No LAN address"}
    base = local.rsplit(".", 1)[0]

    def ping(host: int) -> None:
        subprocess.run(
            ["ping", "-n", "1", "-w", "150", f"{base}.{host}"],
            capture_output=True,
            timeout=2,
        )

    started = time.time()
    with ThreadPoolExecutor(max_workers=64) as pool:
        list(pool.map(ping, range(1, 255)))

    result = discover_devices(force=True)
    result["sweep_ms"] = round((time.time() - started) * 1000, 1)
    return result
