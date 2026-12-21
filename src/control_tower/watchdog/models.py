"""Typed watchdog queue, scan and recommendation persistence contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_tower.domain.recommendation import RecommendationCard
from control_tower.domain.watchdog import WatchdogAlert

_FROZEN = ConfigDict(frozen=True, extra="forbid")

QueueStatus = Literal["queued", "recommended", "approved", "rejected", "expired"]
RecommendationStatus = Literal["pending", "approved", "rejected"]


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class WatchdogQueueRecord(BaseModel):
    """Persistent Postgres queue row with its typed alert payload."""

    model_config = _FROZEN

    queue_id: int = Field(ge=1)
    dedupe_key: str = Field(min_length=1)
    source: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    severity: str = Field(min_length=1)
    status: QueueStatus
    alert: WatchdogAlert
    alert_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    occurrences: int = Field(ge=1)
    first_detected_at: datetime
    last_detected_at: datetime
    cooldown_until: datetime
    recommendation_id: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator(
        "first_detected_at",
        "last_detected_at",
        "cooldown_until",
        "created_at",
        "updated_at",
    )
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)


class WatchdogRecommendationRecord(BaseModel):
    """Persistent Recommendation Card row with traceable decision metadata."""

    model_config = _FROZEN

    recommendation_id: str = Field(min_length=1)
    queue_id: int = Field(ge=1)
    dedupe_key: str = Field(min_length=1)
    incident_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    status: RecommendationStatus
    card: RecommendationCard
    card_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    actor: str | None = None
    reason: str | None = None
    branch_id: str | None = None
    created_at: datetime
    updated_at: datetime
    decided_at: datetime | None = None

    @field_validator("created_at", "updated_at", "decided_at")
    @classmethod
    def _ensure_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _normalize_utc(value)


class WatchdogScanResult(BaseModel):
    """Outcome of one deterministic watchdog scan over feeds + ``erp.*``."""

    model_config = _FROZEN

    scanned_at: datetime
    duration_ms: float = Field(ge=0.0)
    sources: tuple[str, ...] = ()
    observations_evaluated: int = Field(ge=0)
    alerts_detected: int = Field(ge=0)
    queue_inserted: int = Field(ge=0)
    queue_deduped: int = Field(ge=0)
    recommendations_created: int = Field(ge=0)
    recommendations: tuple[RecommendationCard, ...] = ()
    queue_items: tuple[WatchdogQueueRecord, ...] = ()
    deduped_queue_ids: tuple[int, ...] = ()

    @field_validator("scanned_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)


class WatchdogDecisionResult(BaseModel):
    """Result of approving or rejecting a persisted recommendation card."""

    model_config = _FROZEN

    recommendation_id: str = Field(min_length=1)
    queue_id: int = Field(ge=1)
    status: Literal["approved", "rejected"]
    actor: str = Field(min_length=1)
    reason: str | None = None
    branch_id: str | None = None
    decided_at: datetime
    card_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    audit_event_id: int | None = Field(default=None, ge=1)

    @field_validator("decided_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)


__all__ = [
    "QueueStatus",
    "RecommendationStatus",
    "WatchdogDecisionResult",
    "WatchdogQueueRecord",
    "WatchdogRecommendationRecord",
    "WatchdogScanResult",
]
