from pydantic import BaseModel, Field
from typing import Optional, Literal
from datetime import datetime


class AuthorizedNetworkCreate(BaseModel):
    """Schema for creating/updating an authorized network."""
    ssid: str = Field(..., min_length=1, max_length=64)
    bssid: Optional[str] = Field(None, max_length=17)  # MAC address format
    security: Optional[Literal["WPA2", "WPA3", "WPA2-WPA3", "WPA", "Open"]] = None
    expected_channel: Optional[int] = Field(None, ge=1, le=165)
    expected_config: Optional[str] = None
    is_active: bool = True


class AuthorizedNetworkResponse(AuthorizedNetworkCreate):
    """Schema for authorized network response."""
    id: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class AuthorizedNetworkFilter(BaseModel):
    """Schema for filtering authorized networks."""
    ssid: Optional[str] = None
    security: Optional[Literal["WPA2", "WPA3", "WPA2-WPA3", "WPA", "Open"]] = None
    is_active: Optional[bool] = None