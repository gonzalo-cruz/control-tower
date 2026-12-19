"""Deterministic Force Majeure eligibility evaluator (D17, D19).

Pure Python domain logic (zero LLM/HTTP/DB imports) that re-checks raw
Open-Meteo marine/wind telemetry and DGT DATEX II closure signals against
contractual Force Majeure thresholds and the 12 h written-notice window.

The evaluator is intentionally strict and deterministic:

* Open-Meteo marine wave height must exceed the contractual threshold for at
  least ``min_wave_duration_hours`` consecutive samples.
* Open-Meteo wind gusts must exceed the contractual threshold for at least
  ``min_wind_duration_hours`` consecutive samples.
* DGT DATEX II incidents qualify only when they are a ``NEGRO``/``ROJO``
  full closure flagged Force Majeure eligible by the connector.
* Written notice must identify the affected node/clause and be filed within
  ``notice_window_hours`` of the first qualifying measurement.
* Every evaluation carries a SHA-256 digest of the triggering telemetry
  record (given or canonically computed) for the Legal Dispatch Packet.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_WAVE_THRESHOLD_M = 3.5
DEFAULT_WIND_GUST_THRESHOLD_KMH = 90.0
DEFAULT_WAVE_DURATION_HOURS = 6
DEFAULT_WIND_DURATION_HOURS = 1
DEFAULT_NOTICE_WINDOW_HOURS = 12
DEFAULT_SAMPLE_PERIOD_HOURS = 1.0

DgtAlertLevel = Literal["NEGRO", "ROJO", "NARANJA", "AMARILLO", "BLANCO"]
TelemetryMetric = Literal["wave_height_m", "wind_gusts_kmh"]
ThresholdComparator = Literal[">", ">="]
TriggerKind = Literal["open_meteo_wave", "open_meteo_wind", "dgt_closure"]

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_EPS = 1e-9


class ForceMajeureTerms(BaseModel):
    """Contractual Force Majeure thresholds and filing window."""

    model_config = _FROZEN

    clause_id: str = Field(default="11.3", min_length=1)
    wave_threshold_m: float = Field(default=DEFAULT_WAVE_THRESHOLD_M, gt=0.0)
    wind_gust_threshold_kmh: float = Field(
        default=DEFAULT_WIND_GUST_THRESHOLD_KMH, gt=0.0
    )
    min_wave_duration_hours: int = Field(default=DEFAULT_WAVE_DURATION_HOURS, ge=1)
    min_wind_duration_hours: int = Field(default=DEFAULT_WIND_DURATION_HOURS, ge=0)
    notice_window_hours: int = Field(default=DEFAULT_NOTICE_WINDOW_HOURS, ge=1)
    wave_comparator: ThresholdComparator = ">"
    wind_comparator: ThresholdComparator = ">"
    sample_period_hours: float = Field(default=DEFAULT_SAMPLE_PERIOD_HOURS, gt=0.0)


class OpenMeteoTelemetrySample(BaseModel):
    """One Open-Meteo marine or wind telemetry observation."""

    model_config = _FROZEN

    feed: Literal["open_meteo_marine", "open_meteo_weather"] = "open_meteo_marine"
    node_id: str = Field(min_length=1)
    metric: TelemetryMetric
    value: float
    observed_at: datetime
    telemetry_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class DgtIncidentTelemetry(BaseModel):
    """DGT DATEX II closure signal used for Force Majeure verification."""

    model_config = _FROZEN

    incident_id: str = Field(min_length=1)
    node_id: str = ""
    corridor_id: str = ""
    alert_level: DgtAlertLevel
    is_closure: bool
    force_majeure_eligible: bool
    observed_at: datetime
    started_at: datetime | None = None
    telemetry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ForceMajeureNotice(BaseModel):
    """Written Force Majeure notice metadata used to check the 12 h window."""

    model_config = _FROZEN

    affected_node_id: str = Field(min_length=1)
    clause_id: str = Field(default="11.3", min_length=1)
    notice_submitted_at: datetime
    legal_notice_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ForceMajeureEvaluation(BaseModel):
    """Deterministic Force Majeure eligibility audit with telemetry proof."""

    model_config = _FROZEN

    eligible: bool
    clause_id: str
    incident_id: str | None = None
    entity_id: str | None = None
    trigger_kind: TriggerKind | None = None
    affected_node_id: str | None = None
    trigger_started_at: datetime | None = None
    trigger_ended_at: datetime | None = None
    notice_deadline_at: datetime | None = None
    notice_submitted_at: datetime | None = None
    notice_timely: bool = False
    notice_window_hours: int
    run_duration_hours: float | None = None
    min_duration_hours: int | None = None
    peak_observed_value: float | None = None
    threshold_value: float | None = None
    telemetry_sha256: str | None = None
    satisfied_conditions: tuple[str, ...] = ()
    blocking_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _TriggerCandidate:
    kind: TriggerKind
    node_id: str
    corridor_id: str
    started_at: datetime
    ended_at: datetime
    duration_hours: float | None
    peak_value: float
    threshold_value: float | None
    min_duration_hours: int | None
    telemetry_sha256: str
    conditions: tuple[str, ...]


@dataclass(slots=True)
class _WeatherDiagnostics:
    any_exceedance: bool = False
    best_duration_hours: float | None = None
    best_peak: float | None = None
    best_threshold: float | None = None


def _utc(moment: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC for deterministic comparison."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def compute_telemetry_sha256(payload: Mapping[str, object]) -> str:
    """Return the SHA-256 of canonical JSON telemetry bytes."""
    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def sample_telemetry_sha256(sample: OpenMeteoTelemetrySample) -> str:
    """Return the sample's supplied digest or its canonical payload digest."""
    if sample.telemetry_sha256 is not None:
        return sample.telemetry_sha256
    return compute_telemetry_sha256(
        {
            "feed": sample.feed,
            "node_id": sample.node_id,
            "metric": sample.metric,
            "value": sample.value,
            "observed_at": _utc(sample.observed_at).isoformat(),
        }
    )


def _exceeds(value: float, threshold: float, comparator: ThresholdComparator) -> bool:
    if comparator == ">=":
        return value >= threshold
    return value > threshold


def _close_open_meteo_run(
    run: Sequence[OpenMeteoTelemetrySample],
    *,
    node_id: str,
    kind: TriggerKind,
    threshold: float,
    min_duration: int,
    condition_prefix: str,
    terms: ForceMajeureTerms,
    diagnostics: _WeatherDiagnostics,
    candidates: list[_TriggerCandidate],
) -> None:
    """Record one consecutive above-threshold run and emit candidates."""
    if not run:
        return
    first_at = _utc(run[0].observed_at)
    last_at = _utc(run[-1].observed_at)
    duration = (last_at - first_at).total_seconds() / 3600.0
    duration += terms.sample_period_hours
    peak_sample = max(run, key=lambda item: item.value)
    peak = peak_sample.value
    if (
        diagnostics.best_duration_hours is None
        or duration > diagnostics.best_duration_hours
    ):
        diagnostics.best_duration_hours = round(duration, 4)
        diagnostics.best_peak = peak
        diagnostics.best_threshold = threshold
    if duration + _EPS < float(min_duration):
        return
    candidates.append(
        _TriggerCandidate(
            kind=kind,
            node_id=node_id,
            corridor_id="",
            started_at=first_at,
            ended_at=last_at + timedelta(hours=terms.sample_period_hours),
            duration_hours=round(duration, 4),
            peak_value=peak,
            threshold_value=threshold,
            min_duration_hours=min_duration,
            telemetry_sha256=(
                peak_sample.telemetry_sha256 or sample_telemetry_sha256(peak_sample)
            ),
            conditions=(
                f"{condition_prefix}_threshold_exceeded",
                f"{condition_prefix}_duration_satisfied",
            ),
        )
    )


def _evaluate_open_meteo(
    samples: Sequence[OpenMeteoTelemetrySample],
    terms: ForceMajeureTerms,
    target_node: str | None,
) -> tuple[list[_TriggerCandidate], _WeatherDiagnostics]:
    """Find qualifying sustained Open-Meteo threshold runs."""
    grouped: dict[tuple[str, str, str], list[OpenMeteoTelemetrySample]] = defaultdict(
        list
    )
    for sample in samples:
        if target_node is not None and sample.node_id != target_node:
            continue
        grouped[(sample.feed, sample.node_id, sample.metric)].append(sample)

    max_gap_hours = max(terms.sample_period_hours * 1.5, terms.sample_period_hours)
    candidates: list[_TriggerCandidate] = []
    diagnostics = _WeatherDiagnostics()

    for (_feed, node_id, metric), group in sorted(grouped.items()):
        ordered = sorted(group, key=lambda item: _utc(item.observed_at))
        if metric == "wave_height_m":
            threshold = terms.wave_threshold_m
            comparator = terms.wave_comparator
            min_duration = terms.min_wave_duration_hours
            kind: TriggerKind = "open_meteo_wave"
            condition_prefix = "wave"
        else:
            threshold = terms.wind_gust_threshold_kmh
            comparator = terms.wind_comparator
            min_duration = terms.min_wind_duration_hours
            kind = "open_meteo_wind"
            condition_prefix = "wind_gust"

        run: list[OpenMeteoTelemetrySample] = []
        for sample in ordered:
            if not _exceeds(sample.value, threshold, comparator):
                continue
            diagnostics.any_exceedance = True
            if run:
                gap_hours = (
                    _utc(sample.observed_at) - _utc(run[-1].observed_at)
                ).total_seconds() / 3600.0
                if gap_hours > max_gap_hours + _EPS:
                    _close_open_meteo_run(
                        run,
                        node_id=node_id,
                        kind=kind,
                        threshold=threshold,
                        min_duration=min_duration,
                        condition_prefix=condition_prefix,
                        terms=terms,
                        diagnostics=diagnostics,
                        candidates=candidates,
                    )
                    run = []
            run.append(sample)
        _close_open_meteo_run(
            run,
            node_id=node_id,
            kind=kind,
            threshold=threshold,
            min_duration=min_duration,
            condition_prefix=condition_prefix,
            terms=terms,
            diagnostics=diagnostics,
            candidates=candidates,
        )

    return candidates, diagnostics


def _evaluate_dgt(
    incidents: Sequence[DgtIncidentTelemetry],
    target_node: str | None,
) -> tuple[list[_TriggerCandidate], bool]:
    """Find qualifying DGT highway closure signals."""
    candidates: list[_TriggerCandidate] = []
    saw_signal = False
    eligible_levels = {"NEGRO", "ROJO"}
    for incident in sorted(incidents, key=lambda item: item.incident_id):
        node_id = incident.node_id or incident.corridor_id
        if target_node is not None and target_node not in {
            incident.node_id,
            incident.corridor_id,
        }:
            continue
        saw_signal = True
        is_qualifying = (
            incident.alert_level in eligible_levels
            and incident.is_closure
            and incident.force_majeure_eligible
        )
        if not is_qualifying:
            continue
        started_at = _utc(incident.started_at or incident.observed_at)
        observed_at = max(_utc(incident.observed_at), started_at)
        candidates.append(
            _TriggerCandidate(
                kind="dgt_closure",
                node_id=node_id,
                corridor_id=incident.corridor_id,
                started_at=started_at,
                ended_at=observed_at,
                duration_hours=None,
                peak_value=0.0,
                threshold_value=None,
                min_duration_hours=None,
                telemetry_sha256=incident.telemetry_sha256,
                conditions=("dgt_closure_confirmed",),
            )
        )
    return candidates, saw_signal


def evaluate_force_majeure(
    terms: ForceMajeureTerms | None = None,
    *,
    open_meteo_samples: Sequence[OpenMeteoTelemetrySample] = (),
    dgt_incidents: Sequence[DgtIncidentTelemetry] = (),
    notice: ForceMajeureNotice | None = None,
    affected_node_id: str | None = None,
    require_notice: bool = True,
) -> ForceMajeureEvaluation:
    """Deterministically evaluate Force Majeure eligibility.

    Args:
        terms: Contractual thresholds; defaults to Clause 11.3 terms.
        open_meteo_samples: Timestamped marine wave / wind gust samples.
        dgt_incidents: DGT DATEX II closure signals.
        notice: Optional written notice used to validate the 12 h window.
        affected_node_id: Optional node filter; defaults to the notice node.
        require_notice: Whether a timely written notice is required.

    Returns:
        A deterministic evaluation carrying blocking reasons, deadlines, and
        the SHA-256 telemetry digest for the Legal Dispatch Packet.
    """
    active_terms = terms or ForceMajeureTerms()
    target_node = affected_node_id or (
        notice.affected_node_id if notice is not None else None
    )

    weather_candidates, weather_diag = _evaluate_open_meteo(
        open_meteo_samples, active_terms, target_node
    )
    dgt_candidates, saw_dgt = _evaluate_dgt(dgt_incidents, target_node)
    candidates = sorted(
        (*weather_candidates, *dgt_candidates),
        key=lambda item: (item.started_at, item.kind, item.node_id),
    )

    if not candidates:
        blocking: list[str] = []
        if weather_diag.any_exceedance:
            blocking.append("duration_below_threshold")
        elif open_meteo_samples:
            blocking.append("threshold_not_met")
        if dgt_incidents and saw_dgt:
            blocking.append("dgt_not_force_majeure")
        if not blocking:
            blocking.append("no_qualifying_telemetry")
        return ForceMajeureEvaluation(
            eligible=False,
            clause_id=active_terms.clause_id,
            affected_node_id=target_node,
            notice_window_hours=active_terms.notice_window_hours,
            notice_submitted_at=(
                _utc(notice.notice_submitted_at) if notice is not None else None
            ),
            run_duration_hours=weather_diag.best_duration_hours,
            peak_observed_value=weather_diag.best_peak,
            threshold_value=weather_diag.best_threshold,
            blocking_reasons=tuple(blocking),
        )

    candidate = candidates[0]
    deadline = candidate.started_at + timedelta(hours=active_terms.notice_window_hours)
    blocking_reasons: list[str] = []
    satisfied = list(candidate.conditions)
    notice_timely = False

    if notice is None:
        if require_notice:
            blocking_reasons.append("notice_missing")
        else:
            notice_timely = True
    else:
        submitted_at = _utc(notice.notice_submitted_at)
        if notice.clause_id != active_terms.clause_id:
            blocking_reasons.append("notice_clause_mismatch")
        if notice.affected_node_id not in {
            candidate.node_id,
            candidate.corridor_id,
        }:
            blocking_reasons.append("notice_node_mismatch")
        delta_hours = (submitted_at - candidate.started_at).total_seconds() / 3600.0
        if delta_hours < -_EPS:
            blocking_reasons.append("notice_before_trigger")
        elif delta_hours > active_terms.notice_window_hours + _EPS:
            blocking_reasons.append("notice_window_expired")
        else:
            notice_timely = True
            satisfied.append("notice_within_window")

    eligible = not blocking_reasons
    return ForceMajeureEvaluation(
        eligible=eligible,
        clause_id=active_terms.clause_id,
        trigger_kind=candidate.kind,
        affected_node_id=candidate.node_id,
        trigger_started_at=candidate.started_at,
        trigger_ended_at=candidate.ended_at,
        notice_deadline_at=deadline,
        notice_submitted_at=(
            _utc(notice.notice_submitted_at) if notice is not None else None
        ),
        notice_timely=notice_timely,
        notice_window_hours=active_terms.notice_window_hours,
        run_duration_hours=candidate.duration_hours,
        min_duration_hours=candidate.min_duration_hours,
        peak_observed_value=candidate.peak_value,
        threshold_value=candidate.threshold_value,
        telemetry_sha256=candidate.telemetry_sha256,
        satisfied_conditions=tuple(satisfied),
        blocking_reasons=tuple(blocking_reasons),
    )
