from pydantic import BaseModel, Field
from typing import Optional, Literal
from datetime import datetime


class WifiMeasurementCreate(BaseModel):
    """Schema for creating a new Wi-Fi measurement."""
    timestamp: datetime
    room_id: str
    x_coordinate: float = Field(..., ge=-180, le=180)
    y_coordinate: float = Field(..., ge=-90, le=90)
    ssid: Optional[str] = None
    bssid: Optional[str] = None
    rssi: float = Field(..., ge=-100, le=0)
    channel: Optional[int] = None
    band: Optional[str] = None  # e.g., "2.4GHz", "5GHz", "6GHz"
    security: Optional[str] = None  # e.g., "WPA2", "WPA3", "Open"
    source: Literal["simulated", "csv", "live", "csie"] = "simulated"


class WifiMeasurementResponse(WifiMeasurementCreate):
    """Schema for Wi-Fi measurement response."""
    id: int
    created_at: datetime

    class Config:
        from_attributes = True


class WifiMeasurementFilter(BaseModel):
    """Schema for filtering Wi-Fi measurements."""
    room_id: Optional[str] = None
    min_rssi: Optional[float] = None
    max_rssi: Optional[float] = None
    source: Optional[Literal["simulated", "csv", "live", "csie"]] = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None