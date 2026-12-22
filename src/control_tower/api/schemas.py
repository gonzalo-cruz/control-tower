"""Strict Pydantic request/response contracts for the Control Tower API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from control_tower.domain.events import (
    DEFAULT_EVENT_RATE,
    DEFAULT_HORIZON_HOURS,
    DEFAULT_SCENARIO,
    DEFAULT_SEED,
    EventType,
)
from control_tower.domain.models import (
    OperatorConstraint,
    ParetoFrontierResult,
    SolutionPlan,
)
from control_tower.domain.risk import (
    DEFAULT_MONTE_CARLO_SCENARIOS,
    MAX_MONTE_CARLO_SCENARIOS,
    MIN_MONTE_CARLO_SCENARIOS,
    RiskEnvelope,
    RiskScenarioMetrics,
)
from control_tower.domain.sensitivity import IISConflict, SensitivityReport
from control_tower.domain.what_if import WhatIfConstraintKind, WhatIfDsl
from control_tower.evals.metrics import AblationRow, MetricResult
from control_tower.graph.time_travel import BranchRecord
from control_tower.lakehouse.health import (
    DeltaTableState,
    DeltaTransitionReport,
    QuarantineImpactReport,
)
from control_tower.synthetic.generator import (
    IncidentFamily,
    IncidentSpec,
    SplitName,
)
from control_tower.synthetic.network import NetworkEdge, Sku
from control_tower.watchdog.models import (
    WatchdogDecisionResult,
    WatchdogQueueRecord,
    WatchdogRecommendationRecord,
    WatchdogScanResult,
)

_FROZEN: ConfigDict = ConfigDict(frozen=True, extra="forbid")

SplitFilter = Literal["dev", "golden", "all"]
MoveType = Literal["APPLY_WAIVER", "INVOKE_FORCE_MAJEURE", "SPOT_CHARTER"]


class RunIncidentRequest(BaseModel):
    """Request body for starting a new baseline graph run (SSE)."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str | None = Field(default=None, min_length=1, max_length=128)
    branch_id: str = Field(default="v1", min_length=1, max_length=64)
    reference_time: datetime | None = None

    @field_validator("thread_id", "branch_id")
    @classmethod
    def _strip_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("identifier must not be blank")
        return cleaned


class SimEventsRequest(BaseModel):
    """Request body for ``POST /sim/events`` deterministic event streaming."""

    model_config = ConfigDict(extra="forbid")

    seed: int = Field(default=DEFAULT_SEED, ge=0, le=9_223_372_036_854_775_807)
    scenario: str = Field(default=DEFAULT_SCENARIO, min_length=1, max_length=128)
    event_rate: float = Field(default=DEFAULT_EVENT_RATE, gt=0.0, le=10.0)
    horizon_hours: int = Field(default=DEFAULT_HORIZON_HOURS, ge=1, le=168)
    persist: bool = True

    @field_validator("scenario")
    @classmethod
    def _normalize_scenario(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("scenario must not be blank")
        return cleaned


class SimEventBatchSummary(BaseModel):
    """Terminal SSE summary for one deterministic simulation event batch."""

    model_config = _FROZEN

    stream_id: str = Field(min_length=1)
    seed: int = Field(ge=0, le=9_223_372_036_854_775_807)
    scenario: str = Field(min_length=1)
    event_rate: float = Field(gt=0.0, le=10.0)
    horizon_hours: int = Field(ge=1, le=168)
    event_count: int = Field(ge=1)
    event_types: tuple[EventType, ...]
    events_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    persisted: bool
    bronze_table: str | None = None
    bronze_version: int | None = None
    rows_written: int = Field(default=0, ge=0)


class RiskEnvelopeRequest(BaseModel):
    """Request body for async Monte Carlo risk envelope SSE (D22)."""

    model_config = ConfigDict(extra="forbid")

    incident_id: str = Field(default="INC-F1-01", min_length=1, max_length=128)
    seed: int = Field(default=DEFAULT_SEED, ge=0, le=9_223_372_036_854_775_807)
    scenario: str = Field(default=DEFAULT_SCENARIO, min_length=1, max_length=128)
    event_rate: float = Field(default=DEFAULT_EVENT_RATE, gt=0.0, le=10.0)
    n_scenarios: int = Field(
        default=DEFAULT_MONTE_CARLO_SCENARIOS,
        ge=MIN_MONTE_CARLO_SCENARIOS,
        le=MAX_MONTE_CARLO_SCENARIOS,
    )
    thread_id: str | None = Field(default=None, min_length=1, max_length=128)
    branch_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("incident_id", "scenario", "thread_id", "branch_id")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("identifier must not be blank")
        return cleaned


class RiskScenarioFrame(BaseModel):
    """One streamed Monte Carlo scenario frame (``risk_scenario``)."""

    model_config = _FROZEN

    stream_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    metrics: RiskScenarioMetrics


class RiskEnvelopeFrame(BaseModel):
    """Terminal aggregated risk frame (``risk_completed``)."""

    model_config = _FROZEN

    stream_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    envelope: RiskEnvelope
    total_compute_ms: float = Field(ge=0.0)


class HitlResumeRequest(BaseModel):
    """Operator decision resuming a paused ``interrupt()`` checkpoint (SSE)."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVED", "REJECTED"]
    actor: str = Field(default="operator", min_length=1, max_length=120)
    notes: str = Field(default="", max_length=2000)
    selected_plan_id: str | None = Field(default=None, min_length=1)
    idempotency_key_override: str | None = Field(default=None, min_length=1)
    branch_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("decision", mode="before")
    @classmethod
    def _normalize_decision(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("actor")
    @classmethod
    def _normalize_actor(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("actor must not be blank")
        return cleaned

    @field_validator("selected_plan_id", "idempotency_key_override", "branch_id")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("optional identifier must not be blank")
        return cleaned


class StructuredUnlockAction(BaseModel):
    """Structured one-click Unlock Move action passed to a Time-Travel fork."""

    model_config = ConfigDict(extra="forbid")

    move_type: MoveType
    unlock_id: str | None = Field(default=None, min_length=1)
    clause_id: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _require_target(self) -> StructuredUnlockAction:
        if self.unlock_id is None and self.clause_id is None:
            raise ValueError("structured unlock action requires unlock_id or clause_id")
        return self


class TimeTravelRequest(BaseModel):
    """Request body creating an immutable ``evidence_join`` fork (SSE)."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=128)
    branch_id: str | None = Field(default=None, min_length=1, max_length=64)
    parent_branch_id: str = Field(default="v1", min_length=1, max_length=64)
    nl_command: str | None = Field(default=None, max_length=2000)
    pending_nl_constraints: tuple[str, ...] = ()
    structured_unlock_action: StructuredUnlockAction | None = None
    fork_reason: str | None = Field(default=None, max_length=500)
    inherit_nl_constraints: bool = False

    @field_validator("thread_id", "branch_id", "parent_branch_id")
    @classmethod
    def _strip_non_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("identifier must not be blank")
        return cleaned

    @model_validator(mode="after")
    def _require_fork_input(self) -> TimeTravelRequest:
        nl_items = tuple(
            item.strip() for item in self.pending_nl_constraints if item.strip()
        )
        command = self.nl_command.strip() if self.nl_command else ""
        if command and command not in nl_items:
            nl_items = (command, *nl_items)
        has_structured = self.structured_unlock_action is not None
        if not nl_items and not has_structured and not self.inherit_nl_constraints:
            raise ValueError(
                "time-travel requires pending_nl_constraints, nl_command, "
                "structured_unlock_action or inherit_nl_constraints=True"
            )
        return self.model_copy(update={"pending_nl_constraints": nl_items})


class WhatIfConstraintInput(BaseModel):
    """One structured restriction supplied by the What-If constraint editor."""

    model_config = ConfigDict(extra="forbid")

    kind: WhatIfConstraintKind
    target_id: str = Field(min_length=1, max_length=128)
    nl_text: str = Field(default="", max_length=500)

    @field_validator("target_id", "nl_text")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


class WhatIfRequest(BaseModel):
    """Multi-restriction What-If request (NL command and/or editor items)."""

    model_config = ConfigDict(extra="forbid")

    nl_command: str | None = Field(default=None, max_length=4000)
    nl_text: str | None = Field(default=None, max_length=4000)
    pending_nl_constraints: tuple[str, ...] = ()
    constraints: tuple[WhatIfConstraintInput, ...] = ()
    thread_id: str | None = Field(default=None, min_length=1, max_length=128)
    branch_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("thread_id", "branch_id")
    @classmethod
    def _strip_optional_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("identifier must not be blank")
        return cleaned

    @model_validator(mode="after")
    def _require_any_input(self) -> WhatIfRequest:
        nl_items = [
            item.strip()
            for item in (
                self.nl_command or "",
                self.nl_text or "",
                *self.pending_nl_constraints,
            )
            if item and item.strip()
        ]
        if not nl_items and not self.constraints:
            raise ValueError(
                "what-if requires nl_command, nl_text, pending_nl_constraints "
                "or structured constraints"
            )
        return self


class WhatIfResponse(BaseModel):
    """Deterministic What-If DSL parse + OR-Tools frontier/IIS result."""

    model_config = _FROZEN

    incident_id: str
    thread_id: str | None = None
    branch_id: str | None = None
    dsl: WhatIfDsl
    operator_constraints: tuple[OperatorConstraint, ...] = ()
    warnings: tuple[str, ...] = ()
    requires_review: bool = False
    status: str
    feasible: bool
    selected_plan: SolutionPlan | None = None
    pareto_frontier: ParetoFrontierResult
    sensitivity_report: SensitivityReport | None = None
    iis: IISConflict | None = None
    cost_eur: float = Field(default=0.0, ge=0.0)
    deterministic: bool = True


class IncidentSummary(BaseModel):
    """Compact incident list row for the theatre injector."""

    model_config = _FROZEN

    incident_id: str
    scenario_code: str | None = None
    family: IncidentFamily
    split: SplitName
    family_index: int = Field(ge=1, le=9)
    title: str
    description: str
    severity: Literal["low", "medium", "high", "critical"]
    start_bucket: int = Field(ge=0)
    duration_hours: int = Field(gt=0)
    capacity_loss_pct: float = Field(ge=0.0, le=100.0)
    disrupted_node_ids: tuple[str, ...] = ()
    disrupted_edge_ids: tuple[str, ...] = ()
    disrupted_modes: tuple[str, ...] = ()
    feature_tags: tuple[str, ...] = ()

    @classmethod
    def from_spec(cls, incident: IncidentSpec) -> IncidentSummary:
        """Project a full generated ``IncidentSpec`` into a list summary."""
        return cls(
            incident_id=incident.incident_id,
            scenario_code=incident.scenario_code,
            family=incident.family,
            split=incident.split,
            family_index=incident.family_index,
            title=incident.title,
            description=incident.description,
            severity=incident.severity,
            start_bucket=incident.start_bucket,
            duration_hours=incident.duration_hours,
            capacity_loss_pct=incident.capacity_loss_pct,
            disrupted_node_ids=incident.disrupted_node_ids,
            disrupted_edge_ids=incident.disrupted_edge_ids,
            disrupted_modes=incident.disrupted_modes,
            feature_tags=incident.feature_tags,
        )


class IncidentListResponse(BaseModel):
    """Filtered synthetic incident catalogue metadata."""

    model_config = _FROZEN

    split: SplitFilter
    seed: int
    count: int = Field(ge=0)
    counts_by_split: dict[str, int]
    counts_by_family: dict[str, int]
    incidents: tuple[IncidentSummary, ...]


class NetworkBounds(BaseModel):
    """Iberian Peninsula geographic bounds for the 2.5D theatre."""

    model_config = _FROZEN

    min_latitude: float
    max_latitude: float
    min_longitude: float
    max_longitude: float


class NetworkNodeView(BaseModel):
    """Unified node view covering terminals, hubs and B2B customers."""

    model_config = _FROZEN

    node_id: str
    node_type: Literal["terminal", "hub", "customer"]
    name: str
    city: str
    province: str
    latitude: float
    longitude: float
    tier: str | None = None
    sla_penalty_eur_per_hour: float | None = None
    stoppage_cliff_eur: float | None = None
    stoppage_threshold_hours: int | None = None
    served_sku_ids: tuple[str, ...] = ()
    nominal_daily_demand_t: float | None = None


class NetworkResponse(BaseModel):
    """Full Iberian network topology, SKUs and multimodal edges."""

    model_config = _FROZEN

    nodes: tuple[NetworkNodeView, ...]
    edges: tuple[NetworkEdge, ...]
    skus: tuple[Sku, ...]
    bounds: NetworkBounds
    counts: dict[str, int]


class OsrmRouteView(BaseModel):
    """Real OSRM motorway polyline for Deck.gl TripsLayer convoy routing."""

    model_config = _FROZEN

    route_id: str
    source_node_id: str
    target_node_id: str
    corridor: str
    distance_km: float = Field(gt=0.0)
    duration_hours: float = Field(gt=0.0)
    coordinates: tuple[tuple[float, float], ...] = Field(min_length=2)


class SeaLaneView(BaseModel):
    """Cached versioned GeoJSON offshore polyline for one SEA network lane."""

    model_config = _FROZEN

    edge_id: str
    source_node_id: str
    target_node_id: str
    corridor: str
    basin: str
    version: str
    coordinates: tuple[tuple[float, float], ...] = Field(min_length=2)


class NodeWeatherView(BaseModel):
    """Open-Meteo marine and wind telemetry observation at an Iberian node."""

    model_config = _FROZEN

    node_id: str
    wave_height_m: float | None = None
    wind_gusts_kmh: float | None = None
    wind_speed_kmh: float | None = None
    temperature_c: float | None = None
    precipitation_mm: float | None = None
    storm_alert: bool = False


class DgtIncidentPinView(BaseModel):
    """Geocoded DGT DATEX II highway incident pin for the 2.5D theatre."""

    model_config = _FROZEN

    incident_id: str
    road_name: str
    corridor_id: str
    latitude: float
    longitude: float
    province: str | None = None
    municipality: str | None = None
    cause_type: str | None = None
    alert_level: Literal["NEGRO", "ROJO", "NARANJA", "AMARILLO", "BLANCO"]
    is_closure: bool
    is_full_closure: bool
    force_majeure_eligible: bool
    telemetry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class NodeInventoryBaselineView(BaseModel):
    """Baseline ERP stock height for Deck.gl 3D ColumnLayer at each node."""

    model_config = _FROZEN

    node_id: str
    total_tonnes: float = Field(ge=0.0)
    capacity_tonnes: float = Field(gt=0.0)
    by_sku_tonnes: dict[str, float]


class GeospatialTelemetryProvenance(BaseModel):
    """SHA-256 provenance digests for geospatial map layers."""

    model_config = _FROZEN

    mode: Literal["live", "snapshot"]
    osrm_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    open_meteo_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dgt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sea_lanes_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class GeospatialThresholds(BaseModel):
    """Domain-authoritative marine and wind alert thresholds for map layers."""

    model_config = _FROZEN

    wave_storm_m: float = Field(gt=0.0)
    wave_swell_warn_m: float = Field(gt=0.0)
    wind_gust_storm_kmh: float = Field(gt=0.0)


class NetworkTelemetryResponse(BaseModel):
    """Real OSRM routes, cached SEA GeoJSON, marine/wind, DGT and inventory."""

    model_config = _FROZEN

    osrm_routes: tuple[OsrmRouteView, ...]
    sea_lanes: tuple[SeaLaneView, ...]
    marine_weather: tuple[NodeWeatherView, ...]
    dgt_incidents: tuple[DgtIncidentPinView, ...]
    dgt_total_count: int = Field(ge=0)
    dgt_force_majeure_count: int = Field(ge=0)
    node_inventories: tuple[NodeInventoryBaselineView, ...]
    thresholds: GeospatialThresholds
    provenance: GeospatialTelemetryProvenance


class HealthResponse(BaseModel):
    """Public liveness payload (never exposes secrets)."""

    model_config = _FROZEN

    status: Literal["ok"] = "ok"
    service: str = "control-tower-api"
    version: str = "2.0.0"
    app_mode: Literal["replay", "live"]
    external_feeds_mode: Literal["live", "snapshot"]
    decision_engine: Literal["jev", "llm", "deterministic"]
    effective_decision_engine: Literal["jev", "llm", "deterministic"]
    live_admin_key_required: bool


class LakehouseDeltaDiffResponse(BaseModel):
    """Delta ``_delta_log`` ``v0..v2`` diffs plus quarantine counterfactual."""

    model_config = _FROZEN

    schema_version: str = "1.0"
    bronze_dir: str
    versions: tuple[int, ...]
    latest_version: int | None
    tables: tuple[DeltaTableState, ...]
    transitions: tuple[DeltaTransitionReport, ...]
    quarantine: QuarantineImpactReport
    healthy: bool


class ContractClauseBox(BaseModel):
    """Bbox-grounded clause rectangle on a rendered contract PDF page."""

    model_config = _FROZEN

    clause_id: str
    section_title: str
    bbox_json: tuple[float, float, float, float]
    pixel_bbox: tuple[int, int, int, int]
    verbatim_quote: str


class ContractPageMetadata(BaseModel):
    """Rendered PNG geometry + clause bbox anchors for one PDF page."""

    model_config = _FROZEN

    pdf_id: str
    filename: str
    doc_type: str | None = None
    entity_id: str | None = None
    page_number: int = Field(ge=1)
    page_count: int | None = Field(default=None, ge=1)
    dpi: int = Field(gt=0)
    width_pt: float = Field(gt=0.0)
    height_pt: float = Field(gt=0.0)
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    pdf_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    image_url: str
    metadata_url: str
    clauses: tuple[ContractClauseBox, ...] = ()


class HitlPayloadResponse(BaseModel):
    """Current pending HITL interrupt payload for a thread/branch."""

    model_config = _FROZEN

    incident_id: str
    thread_id: str
    branch_id: str
    checkpoint_id: str | None = None
    next_nodes: tuple[str, ...] = ()
    payload: dict[str, Any]


class ThreadStateResponse(BaseModel):
    """Latest checkpoint state + branch lineage for one incident thread."""

    model_config = _FROZEN

    incident_id: str | None = None
    thread_id: str
    branch_id: str | None = None
    checkpoint_id: str | None = None
    next_nodes: tuple[str, ...] = ()
    pending_interrupts: tuple[dict[str, Any], ...] = ()
    branches: tuple[BranchRecord, ...] = ()
    state: dict[str, Any]


class BranchListResponse(BaseModel):
    """Immutable branch records for one incident thread."""

    model_config = _FROZEN

    thread_id: str
    branches: tuple[BranchRecord, ...]


class AblationResponse(BaseModel):
    """System 1 (Jev) vs System 2 (DeepSeek) ablation artifact for a split."""

    model_config = _FROZEN

    split: Literal["dev", "golden"]
    available: bool
    source_path: str
    generated_at: datetime | None = None
    rows: tuple[AblationRow, ...] = ()
    metrics: tuple[MetricResult, ...] = ()
    all_passed: bool | None = None


class WatchdogScanRequest(BaseModel):
    """Optional deterministic clock injection for one watchdog scan."""

    model_config = ConfigDict(extra="forbid")

    now: datetime | None = None


class WatchdogApproveRequest(BaseModel):
    """Operator identity approving a Recommendation Card & Fork."""

    model_config = ConfigDict(extra="forbid")

    actor: str = Field(min_length=1, max_length=120)

    @field_validator("actor")
    @classmethod
    def _normalize_actor(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("actor must not be blank")
        return cleaned


class WatchdogRejectRequest(BaseModel):
    """Operator identity + traceable reason rejecting a Recommendation Card."""

    model_config = ConfigDict(extra="forbid")

    actor: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("actor", "reason")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("value must not be blank")
        return cleaned


class WatchdogQueueListResponse(BaseModel):
    """Persisted watchdog queue rows newest-first."""

    model_config = _FROZEN

    count: int = Field(ge=0)
    items: tuple[WatchdogQueueRecord, ...] = ()


class WatchdogRecommendationListResponse(BaseModel):
    """Persisted Recommendation Card records newest-first."""

    model_config = _FROZEN

    count: int = Field(ge=0)
    items: tuple[WatchdogRecommendationRecord, ...] = ()


class WatchdogRecommendationDetailResponse(BaseModel):
    """One persisted Recommendation Card record with decision metadata."""

    model_config = _FROZEN

    recommendation: WatchdogRecommendationRecord


__all__ = [
    "AblationResponse",
    "BranchListResponse",
    "ContractClauseBox",
    "ContractPageMetadata",
    "DgtIncidentPinView",
    "GeospatialTelemetryProvenance",
    "GeospatialThresholds",
    "HealthResponse",
    "HitlPayloadResponse",
    "HitlResumeRequest",
    "IncidentListResponse",
    "IncidentSummary",
    "LakehouseDeltaDiffResponse",
    "NetworkBounds",
    "NetworkNodeView",
    "NetworkResponse",
    "NetworkTelemetryResponse",
    "NodeInventoryBaselineView",
    "NodeWeatherView",
    "OsrmRouteView",
    "RiskEnvelopeFrame",
    "RiskEnvelopeRequest",
    "RiskScenarioFrame",
    "RunIncidentRequest",
    "SeaLaneView",
    "SimEventBatchSummary",
    "SimEventsRequest",
    "StructuredUnlockAction",
    "ThreadStateResponse",
    "TimeTravelRequest",
    "WatchdogApproveRequest",
    "WatchdogDecisionResult",
    "WatchdogQueueListResponse",
    "WatchdogQueueRecord",
    "WatchdogRecommendationDetailResponse",
    "WatchdogRecommendationListResponse",
    "WatchdogRecommendationRecord",
    "WatchdogRejectRequest",
    "WatchdogScanRequest",
    "WatchdogScanResult",
    "WhatIfConstraintInput",
    "WhatIfRequest",
    "WhatIfResponse",
]
