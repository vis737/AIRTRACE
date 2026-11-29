"""Deterministic simulated survey data for the software-only demo."""

from datetime import datetime, timedelta, timezone
import math
import random

from models.base import SessionLocal
from models.database import AuthorizedNetwork, SecurityAlert, SensingData, WifiMeasurement


def seed_demo_data() -> None:
    """Create an indoor survey once, keeping all demo values visibly simulated."""
    db = SessionLocal()
    try:
        if db.query(WifiMeasurement).first():
            return
        randomizer = random.Random(42)
        now = datetime.now(timezone.utc)
        networks = [
            ("AIRTRACE_LAB", "A4:2B:8C:10:22:01", "WPA3", 36, 1.2, 2.2),
            ("CAMPUS_WIFI", "A4:2B:8C:10:22:02", "WPA2", 6, 7.6, 5.8),
        ]
        db.add_all([AuthorizedNetwork(ssid=name, bssid=bssid, security=security, expected_channel=channel, is_active=True) for name, bssid, security, channel, _, _ in networks])
        for y in range(9):
            for x in range(13):
                for name, bssid, security, channel, ap_x, ap_y in networks:
                    distance = math.hypot(x - ap_x, y - ap_y)
                    rssi = max(-91, min(-35, -34 - distance * 5.8 + randomizer.uniform(-3.5, 3.5)))
                    db.add(WifiMeasurement(timestamp=now - timedelta(seconds=(y * 13 + x) * 8), room_id="Engineering Lab · A-204", x_coordinate=float(x), y_coordinate=float(y), ssid=name, bssid=bssid, rssi=round(rssi, 1), channel=channel, band="5 GHz" if channel > 14 else "2.4 GHz", security=security, source="simulated"))
        db.flush()
        reference = db.query(WifiMeasurement).order_by(WifiMeasurement.id.desc()).first()
        db.add(SensingData(wifi_measurement_id=reference.id, presence="PRESENT", movement_level="LOW", confidence=92, source="SIMULATION", features={"rssi_mean": -58.4, "rssi_std": 3.1, "signal_quality": 91}))
        db.add(SecurityAlert(wifi_measurement_id=reference.id, alert_type="unknown_network", risk_score=74, reason="Unrecognized BSSID broadcasting an unregistered SSID; review before classifying.", status="open"))
        db.commit()
    finally:
        db.close()
