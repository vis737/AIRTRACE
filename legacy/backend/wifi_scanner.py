"""Scan all visible Wi-Fi networks on the PC via netsh.

Returns every BSSID the adapter can see, not just the one the PC is
connected to. This is the data source behind the "Live devices" tab's
device list.

Windows-only (netsh). Falls back to an empty list if netsh isn't
available or the adapter has nothing visible.
"""

from __future__ import annotations

import logging
import re
import subprocess
from typing import Optional

logger = logging.getLogger("airtrace.scanner")

# Individual BSSID block regexes (netsh wlan show networks mode=bssid)
SSID_LINE = re.compile(r"^\s*SSID\s+\d+\s*:\s*(.+)$", re.MULTILINE)
BSSID_LINE = re.compile(r"^\s*BSSID\s+\d+\s*:\s*([0-9a-fA-F:]{14,})$", re.MULTILINE)
SIG_LINE = re.compile(r"^\s*Signal\s*:\s*([0-9]+)\s*%\s*$", re.MULTILINE)
NETTYPE_LINE = re.compile(r"^\s*Network type\s*:\s*(.+)$", re.MULTILINE)
AUTH_LINE = re.compile(r"^\s*Authentication\s*:\s*(.+)$", re.MULTILINE)
ENC_LINE = re.compile(r"^\s*Encryption\s*:\s*(.+)$", re.MULTILINE)
RADIO_LINE = re.compile(r"^\s*Radio type\s*:\s*(.+)$", re.MULTILINE)
BAND_LINE = re.compile(r"^\s*Band\s*:\s*(.+)$", re.MULTILINE)
CHAN_LINE = re.compile(r"^\s*Channel\s*:\s*(.+)$", re.MULTILINE)


def parse_netsh_networks(text: str) -> list[dict]:
    """Parse netsh 'show networks mode=bssid' output into per-BSSID records."""
    records: list[dict] = []
    current_ssid: Optional[str] = None

    for line in text.splitlines():
        s = SSID_LINE.match(line)
        if s:
            current_ssid = s.group(1).strip()
            continue

        b = BSSID_LINE.match(line)
        if b and current_ssid is not None:
            records.append({
                "ssid": current_ssid,
                "bssid": b.group(1).strip().lower(),
                "signal_pct": None,
                "network_type": None,
                "authentication": None,
                "encryption": None,
                "radio_type": None,
                "band": None,
                "channel": None,
            })
            current_bssid = records[-1]["bssid"]
            continue

        # attach attributes to the most recent BSSID record
        rec = records[-1] if records else None
        if rec is None:
            continue
        if b and rec["bssid"] != b.group(1).strip().lower():
            continue  # attribute belongs to a prior block; skip
        if SIG_LINE.match(line):
            m = SIG_LINE.match(line)
            rec["signal_pct"] = int(m.group(1)) if m else None
        elif NETTYPE_LINE.match(line):
            m = NETTYPE_LINE.match(line)
            rec["network_type"] = m.group(1).strip() if m else None
        elif AUTH_LINE.match(line):
            m = AUTH_LINE.match(line)
            rec["authentication"] = m.group(1).strip() if m else None
        elif ENC_LINE.match(line):
            m = ENC_LINE.match(line)
            rec["encryption"] = m.group(1).strip() if m else None
        elif RADIO_LINE.match(line):
            m = RADIO_LINE.match(line)
            rec["radio_type"] = m.group(1).strip() if m else None
        elif BAND_LINE.match(line):
            m = BAND_LINE.match(line)
            rec["band"] = m.group(1).strip() if m else None
        elif CHAN_LINE.match(line):
            m = CHAN_LINE.match(line)
            try:
                rec["channel"] = int(m.group(1).strip())
            except ValueError:
                rec["channel"] = None

    return records


def scan_visible_networks() -> list[dict]:
    """Return every Wi-Fi network currently visible to the PC's adapter."""
    try:
        completed = subprocess.run(
            ["netsh", "wlan", "show", "networks", "mode=bssid"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if completed.returncode != 0:
            logger.debug("netsh networks scan returned %d: %s",
                         completed.returncode, completed.stderr.strip())
            return []
        text = completed.stdout or ""
    except Exception as exc:  # noqa: BLE001
        logger.debug("netsh networks scan error: %s", exc)
        return []

    recs = parse_netsh_networks(text)
    if not recs:
        return []

    # Deduplicate by BSSID (keep the first/strongest)
    seen = {}
    for r in recs:
        bssid = r["bssid"]
        if bssid in seen:
            prev = seen[bssid]
            if r["signal_pct"] is not None and (
                    prev["signal_pct"] is None or r["signal_pct"] > prev["signal_pct"]
            ):
                seen[bssid] = r
            continue
        seen[bssid] = r
    return list(seen.values())


def rssi_from_signal_pct(signal_pct: Optional[int]) -> Optional[float]:
    """Rough RSSI estimate from Windows % signal bars (same mapping as realtime.py)."""
    if signal_pct is None:
        return None
    clamped = max(0, min(100, signal_pct))
    return round(-95 + (clamped / 100.0) * 60, 1)
