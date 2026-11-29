"""Defensive AP analysis: compare observations against the authorized set.

Every rule produces evidence a human can check. AirTrace flags potentially
suspicious access points; it does not prove an attack, and the UI says so.
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3}

#: Lower is weaker. Unknown strings rank at "wpa" so they are not silently trusted.
SECURITY_STRENGTH = {
    "open": 0,
    "none": 0,
    "wep": 1,
    "wpa": 2,
    "wpa/wpa2": 3,
    "wpa2": 3,
    "wpa2/wpa3": 4,
    "wpa3": 4,
    "enterprise": 5,
}

ALERT_NAMESPACE = uuid.UUID("6f1c2f9a-6a0e-4b46-9a63-6f7f3a1d0c11")


@dataclass(frozen=True)
class ApObservation:
    """One AP as seen by a single scan."""

    bssid: str
    ssid: str | None
    channel: int
    security: str
    rssi: int

    def normalised_bssid(self) -> str:
        return self.bssid.lower()


@dataclass(frozen=True)
class AuthorizedAp:
    ssid: str
    bssid: str
    channel: int
    security: str


@dataclass
class Alert:
    rule: str
    severity: str
    evidence: str
    bssid: str
    first_seen: str
    last_seen: str
    acknowledged: bool = False
    alert_id: str = field(default="")

    def __post_init__(self) -> None:
        if not self.alert_id:
            self.alert_id = str(uuid.uuid5(ALERT_NAMESPACE, f"{self.rule}:{self.bssid}"))

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.alert_id,
            "severity": self.severity,
            "rule": self.rule,
            "evidence": self.evidence,
            "bssid": self.bssid,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "acknowledged": self.acknowledged,
        }


def _strength(security: str) -> int:
    return SECURITY_STRENGTH.get(security.lower(), 2)


class SecurityAnalyzer:
    """Stateful rule engine; one instance per runtime."""

    EXPIRY_SECONDS = 120.0

    def __init__(
        self,
        authorized: Iterable[AuthorizedAp] = (),
        *,
        rssi_jump_db: float = 15.0,
        history_len: int = 20,
    ) -> None:
        self._authorized = {ap.bssid.lower(): ap for ap in authorized}
        self._authorized_ssids = {ap.ssid for ap in self._authorized.values()}
        self._rssi_jump_db = rssi_jump_db
        self._history_len = history_len
        self._rssi_history: dict[str, deque[int]] = {}
        self._alerts: dict[tuple[str, str], Alert] = {}
        self._last_seen: dict[tuple[str, str], float] = {}

    def set_authorized(self, authorized: Iterable[AuthorizedAp]) -> None:
        self._authorized = {ap.bssid.lower(): ap for ap in authorized}
        self._authorized_ssids = {ap.ssid for ap in self._authorized.values()}

    # -- rules ------------------------------------------------------------ #

    def observe(self, aps: Iterable[ApObservation], now_s: float, now_iso: str) -> list[Alert]:
        seen: dict[tuple[str, str], str] = {}

        for ap in aps:
            bssid = ap.normalised_bssid()
            known = self._authorized.get(bssid)

            if not ap.ssid and known is None:
                seen[("hidden_ssid", bssid)] = (
                    f"{bssid} broadcasts no SSID on channel {ap.channel} (RSSI {ap.rssi} dBm)"
                )
                continue

            if known is None:
                if ap.ssid in self._authorized_ssids:
                    seen[("evil_twin", bssid)] = (
                        f"'{ap.ssid}' is broadcast from {bssid}, which is not the authorized "
                        f"BSSID on that SSID (channel {ap.channel}, RSSI {ap.rssi} dBm)"
                    )
                else:
                    security_label = "open" if _strength(ap.security) == 0 else ap.security
                    seen[("unknown_ssid", bssid)] = (
                        f"'{ap.ssid}' at {bssid} is not in the authorized list "
                        f"(channel {ap.channel}, {security_label})"
                    )
                if _strength(ap.security) == 0:
                    seen[("open_network", bssid)] = (
                        f"'{ap.ssid}' at {bssid} has no encryption (channel {ap.channel})"
                    )
            else:
                if ap.channel != known.channel:
                    seen[("unexpected_channel", bssid)] = (
                        f"authorized {bssid} moved from channel {known.channel} to {ap.channel}"
                    )
                if _strength(ap.security) < _strength(known.security):
                    seen[("weaker_security", bssid)] = (
                        f"authorized {bssid} offers {ap.security} instead of {known.security}"
                    )
                history = self._rssi_history.setdefault(bssid, deque(maxlen=self._history_len))
                if history:
                    jump = abs(ap.rssi - sorted(history)[len(history) // 2])
                    if jump > self._rssi_jump_db:
                        seen[("rssi_jump", bssid)] = (
                            f"{bssid} jumped {jump:.0f} dB from its recent median "
                            f"(now {ap.rssi} dBm) - possible relay or spoof"
                        )

            history = self._rssi_history.setdefault(bssid, deque(maxlen=self._history_len))
            history.append(ap.rssi)

        severity_by_rule = {
            "evil_twin": "high",
            "unexpected_channel": "medium",
            "weaker_security": "medium",
            "open_network": "medium",
            "unknown_ssid": "info",
            "hidden_ssid": "info",
            "rssi_jump": "low",
        }

        for (rule, bssid), evidence in seen.items():
            key = (rule, bssid)
            existing = self._alerts.get(key)
            if existing is None:
                self._alerts[key] = Alert(
                    rule=rule,
                    severity=severity_by_rule[rule],
                    evidence=evidence,
                    bssid=bssid,
                    first_seen=now_iso,
                    last_seen=now_iso,
                )
            else:
                existing.evidence = evidence
                existing.last_seen = now_iso
            self._last_seen[key] = now_s

        for key in list(self._alerts):
            last = self._last_seen.get(key, now_s)
            if now_s - last > self.EXPIRY_SECONDS:
                self._alerts.pop(key, None)
                self._last_seen.pop(key, None)

        ordered = sorted(
            self._alerts.values(),
            key=lambda alert: (-SEVERITY_RANK[alert.severity], alert.rule, alert.bssid),
        )
        return ordered

    def acknowledge(self, alert_id: str) -> bool:
        for alert in self._alerts.values():
            if alert.alert_id == alert_id:
                alert.acknowledged = True
                return True
        return False

    @property
    def alerts(self) -> list[Alert]:
        return sorted(
            self._alerts.values(),
            key=lambda alert: (-SEVERITY_RANK[alert.severity], alert.rule, alert.bssid),
        )
