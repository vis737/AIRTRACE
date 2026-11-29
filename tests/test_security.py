"""Security rule tests: one assertion per rule, plus dedupe and acknowledgement."""

from __future__ import annotations

from backend.security import ApObservation, AuthorizedAp, SecurityAnalyzer

AUTHORIZED = [
    AuthorizedAp(ssid="LabNet", bssid="aa:bb:cc:00:00:01", channel=6, security="wpa2"),
    AuthorizedAp(ssid="GuestNet", bssid="aa:bb:cc:00:00:02", channel=11, security="wpa2"),
]


def analyzer() -> SecurityAnalyzer:
    return SecurityAnalyzer(AUTHORIZED, rssi_jump_db=15.0, history_len=5)


def rules(alerts) -> set[str]:
    return {alert.rule for alert in alerts}


def test_clean_network_has_no_alerts() -> None:
    seen = analyzer().observe(
        [
            ApObservation("aa:bb:cc:00:00:01", "LabNet", 6, "wpa2", -52),
            ApObservation("aa:bb:cc:00:00:02", "GuestNet", 11, "wpa2", -70),
        ],
        now_s=0.0,
        now_iso="2026-01-01T00:00:00Z",
    )
    assert seen == []


def test_unknown_ssid_is_informational() -> None:
    seen = analyzer().observe(
        [ApObservation("aa:bb:cc:99:99:99", "Neighbour", 1, "wpa2", -80)],
        now_s=0.0,
        now_iso="t",
    )
    assert rules(seen) == {"unknown_ssid"}
    assert seen[0].severity == "info"


def test_evil_twin_is_high_severity() -> None:
    seen = analyzer().observe(
        [
            ApObservation("aa:bb:cc:00:00:01", "LabNet", 6, "wpa2", -52),
            ApObservation("aa:bb:cc:66:66:66", "LabNet", 6, "wpa2", -38),
        ],
        now_s=0.0,
        now_iso="t",
    )
    twin = [alert for alert in seen if alert.rule == "evil_twin"]
    assert twin and twin[0].severity == "high"
    assert "aa:bb:cc:66:66:66" in twin[0].evidence


def test_unexpected_channel_on_authorized_bssid() -> None:
    seen = analyzer().observe(
        [ApObservation("aa:bb:cc:00:00:01", "LabNet", 11, "wpa2", -52)],
        now_s=0.0,
        now_iso="t",
    )
    assert "unexpected_channel" in rules(seen)


def test_weaker_security_on_authorized_bssid() -> None:
    seen = analyzer().observe(
        [ApObservation("aa:bb:cc:00:00:01", "LabNet", 6, "wep", -52)],
        now_s=0.0,
        now_iso="t",
    )
    assert "weaker_security" in rules(seen)


def test_open_network_is_medium() -> None:
    seen = analyzer().observe(
        [ApObservation("aa:bb:cc:11:11:11", "FREE_WIFI", 1, "open", -60)],
        now_s=0.0,
        now_iso="t",
    )
    assert "open_network" in rules(seen)
    assert all(alert.severity == "medium" for alert in seen if alert.rule == "open_network")


def test_hidden_ssid_is_informational() -> None:
    seen = analyzer().observe(
        [ApObservation("aa:bb:cc:22:22:22", None, 6, "wpa2", -78)],
        now_s=0.0,
        now_iso="t",
    )
    assert rules(seen) == {"hidden_ssid"}
    assert seen[0].severity == "info"


def test_rssi_jump_detects_relay_behaviour() -> None:
    subject = analyzer()
    for rssi in (-70, -70, -71, -70):
        subject.observe(
            [ApObservation("aa:bb:cc:00:00:01", "LabNet", 6, "wpa2", rssi)], now_s=0.0, now_iso="t"
        )
    seen = subject.observe(
        [ApObservation("aa:bb:cc:00:00:01", "LabNet", 6, "wpa2", -30)], now_s=0.1, now_iso="t"
    )
    assert "rssi_jump" in rules(seen)
    assert next(alert for alert in seen if alert.rule == "rssi_jump").severity == "low"


def test_alerts_are_deduplicated_and_keep_first_seen() -> None:
    subject = analyzer()
    first = subject.observe(
        [ApObservation("aa:bb:cc:66:66:66", "LabNet", 6, "wpa2", -38)], now_s=1.0, now_iso="t1"
    )
    second = subject.observe(
        [ApObservation("aa:bb:cc:66:66:66", "LabNet", 6, "wpa2", -39)], now_s=2.0, now_iso="t2"
    )
    assert len(first) == len(second) == 1
    assert second[0].first_seen == "t1"
    assert second[0].last_seen == "t2"
    assert second[0].alert_id == first[0].alert_id


def test_acknowledge_marks_alert() -> None:
    subject = analyzer()
    alerts = subject.observe(
        [ApObservation("aa:bb:cc:66:66:66", "LabNet", 6, "wpa2", -38)], now_s=1.0, now_iso="t"
    )
    assert subject.acknowledge(alerts[0].alert_id) is True
    assert subject.alerts[0].acknowledged is True
    assert subject.acknowledge("nope") is False


def test_alerts_expire_when_the_ap_disappears() -> None:
    subject = analyzer()
    subject.observe(
        [ApObservation("aa:bb:cc:66:66:66", "LabNet", 6, "wpa2", -38)], now_s=1.0, now_iso="t1"
    )
    assert subject.alerts
    subject.observe([], now_s=1.0 + subject.EXPIRY_SECONDS + 1, now_iso="t2")
    assert subject.alerts == []
