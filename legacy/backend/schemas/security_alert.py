from pydantic import BaseModel, Field
from typing import Optional, Literal
from datetime import datetime


class SecurityAlertCreate(BaseModel):
    """Schema for creating a security alert."""
    wifi_measurement_id: Optional[int] = None
    alert_type: Literal["unknown_bssid", "unexpected_security", "unexpected_channel", "suspicious_pattern"] = "unknown_bssid"
    risk_score: int = Field(..., ge=0, le=100)
    reason: str = Field(..., min_length=1, max_length=255)


class SecurityAlertResponse(SecurityAlertCreate):
    """Schema for security alert response."""
    id: int
    timestamp: datetime
    status: Literal["open", "resolved", "dismissed"] = "open"

    class Config:
        from_attributes = True


class SecurityAlertUpdate(BaseModel):
    """Schema for updating a security alert status."""
    status: Literal["open", "resolved", "dismissed"]