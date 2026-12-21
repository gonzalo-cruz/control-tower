"""Deterministic Proactive Watchdog, persistent queue and Recommendation Cards."""

from __future__ import annotations

from .collect import collect_watchdog_observations
from .models import (
    QueueStatus,
    RecommendationStatus,
    WatchdogDecisionResult,
    WatchdogQueueRecord,
    WatchdogRecommendationRecord,
    WatchdogScanResult,
)
from .service import (
    DEFAULT_WATCHDOG_INCIDENT_ID,
    WATCHDOG_INCIDENT_BY_SOURCE,
    RecommendationNotFoundError,
    RecommendationStateError,
    WatchdogService,
    WatchdogServiceError,
    WatchdogValidationError,
)

__all__ = [
    "DEFAULT_WATCHDOG_INCIDENT_ID",
    "WATCHDOG_INCIDENT_BY_SOURCE",
    "QueueStatus",
    "RecommendationNotFoundError",
    "RecommendationStateError",
    "RecommendationStatus",
    "WatchdogDecisionResult",
    "WatchdogQueueRecord",
    "WatchdogRecommendationRecord",
    "WatchdogScanResult",
    "WatchdogService",
    "WatchdogServiceError",
    "WatchdogValidationError",
    "collect_watchdog_observations",
]
