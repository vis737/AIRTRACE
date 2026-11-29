from sqlalchemy import Column, Integer, String, Float, DateTime, Boolean, ForeignKey, JSON
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship
from .base import Base


class WifiMeasurement(Base):
    __tablename__ = "wifi_measurements"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    room_id = Column(String, nullable=False)
    x_coordinate = Column(Float, nullable=False)
    y_coordinate = Column(Float, nullable=False)
    ssid = Column(String, nullable=True)
    bssid = Column(String, nullable=True)
    rssi = Column(Float, nullable=False)
    channel = Column(Integer, nullable=True)
    band = Column(String, nullable=True)
    security = Column(String, nullable=True)
    source = Column(String, nullable=True)  # simulated, csv, live, csvsense

    # Relationships
    sensing_data = relationship("SensingData", back_populates="wifi_measurement", uselist=False)
    security_alerts = relationship("SecurityAlert", back_populates="wifi_measurement")


class AuthorizedNetwork(Base):
    __tablename__ = "authorized_networks"

    id = Column(Integer, primary_key=True, index=True)
    ssid = Column(String, nullable=False, unique=True)
    bssid = Column(String, nullable=True)
    security = Column(String, nullable=True)
    expected_channel = Column(Integer, nullable=True)
    expected_config = Column(String, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class SecurityAlert(Base):
    __tablename__ = "security_alerts"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    risk_score = Column(Integer, nullable=False)  # 0-100
    alert_type = Column(String, nullable=False)  # unknown_bssid, unexpected_security, unexpected_channel
    reason = Column(String, nullable=False)
    status = Column(String, nullable=True, default="open")  # open, resolved, dismissed
    wifi_measurement_id = Column(Integer, ForeignKey("wifi_measurements.id"), nullable=True)

    # Relationships
    wifi_measurement = relationship("WifiMeasurement", back_populates="security_alerts")


class SensingData(Base):
    __tablename__ = "sensing_data"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    presence = Column(String, nullable=True)  # EMPTY, PRESENT, MOVEMENT
    movement_level = Column(String, nullable=True)  # NONE, LOW, MEDIUM, HIGH
    confidence = Column(Integer, nullable=True)  # 0-100
    source = Column(String, nullable=False, default="SIMULATION")
    features = Column(JSON, nullable=True)
    wifi_measurement_id = Column(Integer, ForeignKey("wifi_measurements.id"), nullable=True)

    # Relationships
    wifi_measurement = relationship("WifiMeasurement", back_populates="sensing_data")


class SystemSession(Base):
    __tablename__ = "system_sessions"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=True)
    start_time = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    end_time = Column(DateTime(timezone=True), nullable=True)
    description = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
