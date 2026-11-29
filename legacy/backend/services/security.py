from typing import List, Optional, Dict, Any
from models.database import WifiMeasurement, AuthorizedNetwork, SecurityAlert
from schemas.security_alert import SecurityAlertCreate, SecurityAlertUpdate


def get_authorized_networks() -> List[AuthorizedNetwork]:
    """Get all authorized networks from the database."""
    from models.database import engine
    from sqlalchemy.orm import Session
    session = Session(bind=engine)
    try:
        return session.query(AuthorizedNetwork).all()
    finally:
        session.close()


def is_authorized_network(
    ssid: str,
    bssid: Optional[str] = None,
    channel: Optional[int] = None,
    security: Optional[str] = None
) -> Optional[AuthorizedNetwork]:
    """
    Check if a network is in the authorized registry.
    Returns the authorized network if found, None otherwise.
    """
    from models.database import engine
    from sqlalchemy.orm import Session
    session = Session(bind=engine)
    try:
        query = session.query(AuthorizedNetwork)
        if ssid:
            query = query.filter(AuthorizedNetwork.ssid.ilike(ssid))
        if bssid:
            query = query.filter(AuthorizedNetwork.bssid == bssid)
        if channel is not None:
            query = query.filter(AuthorizedNetwork.expected_channel == channel)
        if security:
            query = query.filter(AuthorizedNetwork.security == security)
        return query.first()
    finally:
        session.close()


def calculate_risk_score(
    detected_ssid: str,
    detected_bssid: Optional[str],
    detected_security: Optional[str],
    detected_channel: Optional[int],
    authorized_network: AuthorizedNetwork
) -> int:
    """
    Calculate a risk score (0-100) for a detected network
    compared to the authorized registry entry.
    """
    score = 0
    
    # SSID mismatch
    if detected_ssid.lower() != authorized_network.ssid.lower():
        score += 30
    
    # BSSID mismatch or unknown
    if detected_bssid != authorized_network.bssid:
        score += 25
    
    # Security configuration mismatch
    if detected_security != authorized_network.security:
        score += 25
    
    # Channel mismatch
    if detected_channel is not None and detected_channel != authorized_network.expected_channel:
        score += 15
    
    # Cap at 100
    return min(score, 100)


def check_network_security(
    ssid: str,
    bssid: Optional[str],
    channel: Optional[int],
    security: Optional[str]
) -> Dict[str, Any]:
    """
    Check a detected network against the authorized registry
    and return analysis results.
    """
    authorized = is_authorized_network(ssid, bssid, channel, security)
    
    if not authorized:
        # Unknown network - high risk
        risk_score = 80 + min(20, hash(ssid + str(channel or "")) % 20)
        return {
            "is_authorized": False,
            "risk_score": min(risk_score, 100),
            "alert_type": "unknown_network",
            "reason": f"Network SSID '{ssid}' not in authorized registry",
            "authorized_network": None
        }
    
    # Compare details
    risk_score = calculate_risk_score(ssid, bssid, security, channel, authorized)
    
    # Determine alert level
    if risk_score >= 70:
        alert_level = "HIGH"
        alert_type = "suspicious_configuration"
    elif risk_score >= 40:
        alert_level = "MEDIUM"
        alert_type = "configuration_deviation"
    else:
        alert_level = "LOW"
        alert_type = "minor_deviation"
    
    reason_parts = []
    if detected_ssid.lower() != authorized.ssid.lower():
        reason_parts.append(f"SSID '{ssid}' differs from authorized '{authorized.ssid}'")
    if detected_bssid != authorized.bssid:
        reason_parts.append(f"BSSID {detected_bssid} differs from authorized {authorized.bssid}")
    if detected_security != authorized.security:
        reason_parts.append(f"Security {detected_security} differs from authorized {authorized.security}")
    if channel is not None and channel != authorized.expected_channel:
        reason_parts.append(f"Channel {channel} differs from authorized {authorized.expected_channel}")
    
    return {
        "is_authorized": True,
        "risk_score": risk_score,
        "alert_type": alert_type,
        "reason": "; ".join(reason_parts) if reason_parts else "Network configuration matches authorized registry",
        "authorized_network": {
            "ssid": authorized.ssid,
            "bssid": authorized.bssid,
            "security": authorized.security,
            "expected_channel": authorized.expected_channel
        }
    }


def create_security_alert(
    wifi_measurement_id: int,
    alert_type: str,
    risk_score: int,
    reason: str
) -> SecurityAlert:
    """Create a new security alert in the database."""
    from models.database import engine
    from sqlalchemy.orm import Session
    session = Session(bind=engine)
    try:
        alert = SecurityAlert(
            wifi_measurement_id=wifi_measurement_id,
            alert_type=alert_type,
            risk_score=risk_score,
            reason=reason
        )
        session.add(alert)
        session.commit()
        session.refresh(alert)
        return alert
    finally:
        session.close()
