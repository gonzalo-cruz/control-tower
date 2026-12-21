"""Deterministic proactive watchdog domain logic (D23).

Pure threshold + EWMA evaluation over the five Iberian public feeds and the
``erp.*`` baseline. Persistence, dedupe, cooldown and queueing live outside the
domain package; this module only transforms immutable observations into typed
alerts and never touches the network, database or an LLM.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_FROZEN = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

ComparisonOp = Literal["ge", "gt", "le", "lt"]
AlertSeverity = Literal["low", "medium", "high", "critical"]
BreachKind = Literal["threshold", "ewma_shock", "threshold+ewma_shock"]


def _normalize_utc(value: datetime) -> datetime:
    """Return a timezone-aware UTC datetime (naive values assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _json_default(value: Any) -> Any:
    """Convert domain values into deterministic JSON-compatible primitives."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, tuple | set | frozenset):
        return list(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def canonical_json_sha256(payload: Any) -> str:
    """Return the SHA-256 of canonical UTF-8 sorted-key JSON for ``payload``."""
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(mode="json")
    rendered = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


class WatchdogThreshold(BaseModel):
    """One deterministic threshold + EWMA policy rule for a signal."""

    model_config = _FROZEN

    source: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    comparison: ComparisonOp = "ge"
    threshold: float
    unit: str = ""
    severity: AlertSeverity = "high"
    ewma_alpha: float = Field(default=0.3, gt=0.0, le=1.0)
    ewma_shock_ratio: float = Field(default=0.15, ge=0.0)
    min_ewma_samples: int = Field(default=3, ge=1)
    cooldown_minutes: int = Field(default=30, ge=1)
    description: str = ""

    @field_validator("threshold")
    @classmethod
    def _finite_threshold(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("threshold must be finite")
        return value


class WatchdogObservation(BaseModel):
    """One normalized telemetry or ERP signal observation from a scan."""

    model_config = _FROZEN

    source: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    value: float
    unit: str = ""
    observed_at: datetime
    telemetry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    details: dict[str, str] = Field(default_factory=dict)

    @field_validator("observed_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)

    @field_validator("value")
    @classmethod
    def _finite_value(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("value must be finite")
        return value


class EwmaEvaluation(BaseModel):
    """Result of evaluating one observation against its watchdog threshold."""

    model_config = _FROZEN

    previous_ewma: float | None = None
    ewma_value: float
    sample_count: int = Field(ge=1)
    relative_deviation: float | None = None
    adverse_deviation: float | None = None
    threshold_breached: bool
    ewma_shock: bool
    triggered: bool
    breach_kind: BreachKind | None = None


class WatchdogAlert(BaseModel):
    """Typed alert emitted when a signal breaches threshold or EWMA shock."""

    model_config = _FROZEN

    dedupe_key: str = Field(min_length=1)
    source: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    value: float
    unit: str = ""
    threshold: float
    comparison: ComparisonOp
    severity: AlertSeverity
    breach_kind: BreachKind
    ewma_value: float
    previous_ewma: float | None = None
    sample_count: int = Field(ge=1)
    observed_at: datetime
    telemetry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    description: str = ""
    details: dict[str, str] = Field(default_factory=dict)

    @field_validator("observed_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)


class WatchdogPolicy(BaseModel):
    """Closed set of threshold rules evaluated by every deterministic scan."""

    model_config = _FROZEN

    thresholds: tuple[WatchdogThreshold, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_rules(self) -> WatchdogPolicy:
        seen: set[tuple[str, str]] = set()
        for rule in self.thresholds:
            key = (rule.source, rule.metric)
            if key in seen:
                raise ValueError(f"Duplicate watchdog rule for {key!r}")
            seen.add(key)
        return self

    def threshold_for(
        self,
        source: str,
        metric: str,
    ) -> WatchdogThreshold | None:
        """Return the configured rule for ``(source, metric)`` or ``None``."""
        for rule in self.thresholds:
            if rule.source == source and rule.metric == metric:
                return rule
        return None


class WatchdogPolicyError(ValueError):
    """Raised when a watchdog policy is unusable."""


def default_watchdog_policy() -> WatchdogPolicy:
    """Return the deterministic Iberian 5-feed + ``erp.*`` watchdog policy."""
    return WatchdogPolicy(
        thresholds=(
            WatchdogThreshold(
                source="miteco_fuel_prices",
                metric="fuel_price_eur_per_l",
                comparison="ge",
                threshold=1.65,
                unit="EUR/L",
                severity="high",
                ewma_alpha=0.3,
                ewma_shock_ratio=0.10,
                cooldown_minutes=30,
                description="Diesel retail price at or above EUR 1.65/L.",
            ),
            WatchdogThreshold(
                source="open_meteo_weather",
                metric="max_wave_height_m",
                comparison="ge",
                threshold=3.5,
                unit="m",
                severity="critical",
                ewma_alpha=0.4,
                ewma_shock_ratio=0.20,
                cooldown_minutes=30,
                description="Marine significant wave height at 3.5 m or above.",
            ),
            WatchdogThreshold(
                source="open_meteo_weather",
                metric="max_wind_gust_kmh",
                comparison="ge",
                threshold=90.0,
                unit="km/h",
                severity="high",
                ewma_alpha=0.4,
                ewma_shock_ratio=0.20,
                cooldown_minutes=30,
                description="Wind gust at 90 km/h or above.",
            ),
            WatchdogThreshold(
                source="osrm_routes",
                metric="max_route_duration_hours",
                comparison="ge",
                threshold=8.0,
                unit="h",
                severity="medium",
                ewma_alpha=0.3,
                ewma_shock_ratio=0.20,
                cooldown_minutes=30,
                description="OSRM corridor driving time at 8 h or above.",
            ),
            WatchdogThreshold(
                source="dgt_datex2",
                metric="force_majeure_closures",
                comparison="ge",
                threshold=1.0,
                unit="closures",
                severity="critical",
                ewma_alpha=0.3,
                ewma_shock_ratio=0.20,
                cooldown_minutes=30,
                description="At least one DGT closure eligible for Force Majeure.",
            ),
            WatchdogThreshold(
                source="ree_redata_grid",
                metric="max_carbon_intensity_gco2_kwh",
                comparison="ge",
                threshold=220.0,
                unit="gCO2/kWh",
                severity="medium",
                ewma_alpha=0.3,
                ewma_shock_ratio=0.15,
                cooldown_minutes=30,
                description="Peninsular grid carbon intensity at 220 gCO2/kWh.",
            ),
            WatchdogThreshold(
                source="ree_redata_grid",
                metric="max_electricity_price_eur_mwh",
                comparison="ge",
                threshold=250.0,
                unit="EUR/MWh",
                severity="high",
                ewma_alpha=0.3,
                ewma_shock_ratio=0.15,
                cooldown_minutes=30,
                description="Peninsular electricity spot price at EUR 250/MWh.",
            ),
            WatchdogThreshold(
                source="erp.inventory",
                metric="min_available_tonnes",
                comparison="le",
                threshold=15.0,
                unit="t",
                severity="high",
                ewma_alpha=0.3,
                ewma_shock_ratio=0.20,
                cooldown_minutes=30,
                description="Lowest unbuffered ERP inventory at 15 t or below.",
            ),
            WatchdogThreshold(
                source="erp.orders",
                metric="overdue_open_orders",
                comparison="ge",
                threshold=1.0,
                unit="orders",
                severity="high",
                ewma_alpha=0.3,
                ewma_shock_ratio=0.20,
                cooldown_minutes=30,
                description="One or more open ERP orders past due.",
            ),
        )
    )


def _comparison_breached(
    value: float,
    threshold: float,
    comparison: ComparisonOp,
) -> bool:
    """Evaluate one deterministic comparison operator."""
    if comparison == "ge":
        return value >= threshold
    if comparison == "gt":
        return value > threshold
    if comparison == "le":
        return value <= threshold
    return value < threshold


def update_ewma(
    previous_ewma: float | None,
    sample: float,
    alpha: float,
) -> float:
    """Return the next EWMA value after observing ``sample``."""
    if not 0.0 < alpha <= 1.0:
        raise ValueError("EWMA alpha must be in (0, 1]")
    if not math.isfinite(sample):
        raise ValueError("EWMA sample must be finite")
    if previous_ewma is None:
        return sample
    return alpha * sample + (1.0 - alpha) * previous_ewma


def evaluate_observation(
    observation: WatchdogObservation,
    threshold: WatchdogThreshold,
    *,
    previous_ewma: float | None,
    sample_count: int,
) -> EwmaEvaluation:
    """Evaluate one observation using threshold + EWMA shock rules.

    Args:
        observation: Normalized signal observation.
        threshold: Policy rule for this ``(source, metric)`` pair.
        previous_ewma: Last persisted EWMA value or ``None`` for first sample.
        sample_count: Number of samples previously persisted (>= 0).

    Returns:
        Typed EWMA/trigger evaluation ready to persist.
    """
    if sample_count < 0:
        raise ValueError("sample_count must be >= 0")
    if not math.isfinite(observation.value):
        raise ValueError("observation value must be finite")

    ewma_value = update_ewma(previous_ewma, observation.value, threshold.ewma_alpha)
    relative_deviation: float | None = None
    adverse_deviation: float | None = None
    if previous_ewma is not None:
        denominator = max(abs(previous_ewma), 1e-9)
        # Signed relative movement: adverse direction depends on the rule.
        relative_deviation = (observation.value - previous_ewma) / denominator
        adverse_deviation = (
            relative_deviation
            if threshold.comparison in {"ge", "gt"}
            else -relative_deviation
        )
    threshold_breached = _comparison_breached(
        observation.value,
        threshold.threshold,
        threshold.comparison,
    )
    ewma_shock = bool(
        previous_ewma is not None
        and threshold.ewma_shock_ratio > 0.0
        and sample_count >= threshold.min_ewma_samples
        and adverse_deviation is not None
        and adverse_deviation >= threshold.ewma_shock_ratio
    )
    if threshold_breached and ewma_shock:
        breach_kind: BreachKind | None = "threshold+ewma_shock"
    elif threshold_breached:
        breach_kind = "threshold"
    elif ewma_shock:
        breach_kind = "ewma_shock"
    else:
        breach_kind = None
    return EwmaEvaluation(
        previous_ewma=previous_ewma,
        ewma_value=ewma_value,
        sample_count=sample_count + 1,
        relative_deviation=relative_deviation,
        adverse_deviation=adverse_deviation,
        threshold_breached=threshold_breached,
        ewma_shock=ewma_shock,
        triggered=threshold_breached or ewma_shock,
        breach_kind=breach_kind,
    )


def watch_dedupe_key(observation: WatchdogObservation) -> str:
    """Return the stable dedupe identity for an observation signal."""
    return f"{observation.source}:{observation.metric}:{observation.entity_id}"


def build_watchdog_alert(
    observation: WatchdogObservation,
    threshold: WatchdogThreshold,
    evaluation: EwmaEvaluation,
) -> WatchdogAlert:
    """Build a typed alert from a triggered evaluation.

    Raises:
        WatchdogPolicyError: If the observation source/metric does not match
            the supplied threshold rule.
    """
    if (observation.source, observation.metric) != (
        threshold.source,
        threshold.metric,
    ):
        raise WatchdogPolicyError(
            "Observation does not match threshold rule: "
            f"{observation.source}/{observation.metric} != "
            f"{threshold.source}/{threshold.metric}"
        )
    if not evaluation.triggered or evaluation.breach_kind is None:
        raise WatchdogPolicyError(
            "Cannot build a watchdog alert from a non-triggered evaluation"
        )
    return WatchdogAlert(
        dedupe_key=watch_dedupe_key(observation),
        source=observation.source,
        entity_id=observation.entity_id,
        metric=observation.metric,
        value=observation.value,
        unit=observation.unit or threshold.unit,
        threshold=threshold.threshold,
        comparison=threshold.comparison,
        severity=threshold.severity,
        breach_kind=evaluation.breach_kind,
        ewma_value=evaluation.ewma_value,
        previous_ewma=evaluation.previous_ewma,
        sample_count=evaluation.sample_count,
        observed_at=observation.observed_at,
        telemetry_sha256=observation.telemetry_sha256,
        description=threshold.description,
        details=dict(observation.details),
    )


def alert_sha256(alert: WatchdogAlert) -> str:
    """Return the canonical SHA-256 digest of an alert payload."""
    return canonical_json_sha256(alert.model_dump(mode="json"))


def alert_from_payload(payload: Mapping[str, Any]) -> WatchdogAlert:
    """Validate a persisted alert JSON payload back into a typed alert."""
    return WatchdogAlert.model_validate(dict(payload))


__all__ = [
    "AlertSeverity",
    "BreachKind",
    "ComparisonOp",
    "EwmaEvaluation",
    "WatchdogAlert",
    "WatchdogObservation",
    "WatchdogPolicy",
    "WatchdogPolicyError",
    "WatchdogThreshold",
    "alert_from_payload",
    "alert_sha256",
    "build_watchdog_alert",
    "canonical_json_sha256",
    "default_watchdog_policy",
    "evaluate_observation",
    "update_ewma",
    "watch_dedupe_key",
]
