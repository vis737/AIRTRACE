from pydantic import BaseModel, Field
from typing import Optional, Literal
from datetime import datetime


class SensingDataCreate(BaseModel):
    """Schema for creating sensing data."""
    wifi_measurement_id: int
    presence: Literal["EMPTY", "PRESENT", "MOVEMENT"]
    movement_level: Literal["NONE", "LOW", "MEDIUM", "HIGH"]
    confidence: int = Field(..., ge=0, le=100)
    features: Optional[dict] = None


class SensingDataResponse(SensingDataCreate):
    """Schema for sensing data response."""
    id: int
    timestamp: datetime

    class Config:
        from_attributes = True


class SensingDataSummary(BaseModel):
    """Schema for sensing data summary/dashboard display."""
    presence: Literal["EMPTY", "PRESENT", "MOVEMENT"]
    movement_level: Literal["NONE", "LOW", "MEDIUM", "HIGH"]
    confidence: int
    timestamp: datetime