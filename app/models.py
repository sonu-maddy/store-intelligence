"""
models.py — Pydantic event schema + request/response models.
"""

from pydantic import BaseModel, Field, field_validator
from typing import Optional, Literal
from enum import Enum


class EventType(str, Enum):
    ENTRY = "ENTRY"
    EXIT = "EXIT"
    ZONE_ENTER = "ZONE_ENTER"
    ZONE_EXIT = "ZONE_EXIT"
    ZONE_DWELL = "ZONE_DWELL"
    BILLING_QUEUE_JOIN = "BILLING_QUEUE_JOIN"
    BILLING_QUEUE_ABANDON = "BILLING_QUEUE_ABANDON"
    REENTRY = "REENTRY"


class EventMetadata(BaseModel):
    queue_depth: Optional[int] = None
    sku_zone: Optional[str] = None
    session_seq: int = 0


class StoreEvent(BaseModel):
    event_id: str = Field(..., description="UUID v4 — globally unique")
    store_id: str
    camera_id: str
    visitor_id: str
    event_type: EventType
    timestamp: str = Field(..., description="ISO-8601 UTC")
    zone_id: Optional[str] = None
    dwell_ms: int = 0
    is_staff: bool = False
    confidence: float = Field(..., ge=0.0, le=1.0)
    metadata: EventMetadata = Field(default_factory=EventMetadata)

    @field_validator("timestamp")
    @classmethod
    def validate_timestamp(cls, v):
        from datetime import datetime
        try:
            datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"timestamp must be ISO-8601 UTC, got: {v}")
        return v


class IngestRequest(BaseModel):
    events: list[StoreEvent] = Field(..., max_length=500)


class IngestResponse(BaseModel):
    accepted: int
    rejected: int
    duplicate: int
    errors: list[dict] = []


class ZoneDwell(BaseModel):
    zone_id: str
    avg_dwell_seconds: float
    visit_count: int


class StoreMetrics(BaseModel):
    store_id: str
    unique_visitors: int
    conversion_rate: float
    avg_dwell_per_zone: list[ZoneDwell]
    queue_depth: int
    abandonment_rate: float
    window_start: str
    window_end: str


class FunnelStage(BaseModel):
    stage: str
    count: int
    drop_off_pct: float


class StoreFunnel(BaseModel):
    store_id: str
    stages: list[FunnelStage]
    window_start: str
    window_end: str


class ZoneHeatmap(BaseModel):
    zone_id: str
    visit_count: int
    avg_dwell_seconds: float
    normalised_score: float  # 0–100
    data_confidence: bool    # False if fewer than 20 sessions


class StoreHeatmap(BaseModel):
    store_id: str
    zones: list[ZoneHeatmap]
    window_start: str
    window_end: str


class Anomaly(BaseModel):
    anomaly_id: str
    anomaly_type: str
    severity: Literal["INFO", "WARN", "CRITICAL"]
    description: str
    suggested_action: str
    detected_at: str
    store_id: str
    zone_id: Optional[str] = None


class StoreAnomalies(BaseModel):
    store_id: str
    anomalies: list[Anomaly]
    checked_at: str


class StoreHealth(BaseModel):
    store_id: str
    status: str
    last_event_timestamp: Optional[str]
    lag_seconds: Optional[float]
    is_stale: bool


class HealthResponse(BaseModel):
    service: str
    status: str
    db_healthy: bool
    stores: list[StoreHealth]
    checked_at: str
