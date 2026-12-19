"""Pure immutable contracts for the multi-period MILP solver (D5, D16, D19).

This module deliberately imports only the Python standard library and
Pydantic so ``src/control_tower/domain/`` stays free of LLM, LangGraph, DB,
HTTP, and filesystem dependencies.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_HORIZON_HOURS = 72
DEFAULT_BUCKET_HOURS = 6
DEFAULT_BUCKET_COUNT = DEFAULT_HORIZON_HOURS // DEFAULT_BUCKET_HOURS

# Telemetry enrichment constants aligned with dbt gold/network_edges.sql.
TRUCK_LITERS_PER_KM = 0.28
TRUCK_PAYLOAD_TONNES = 24.0
REFERENCE_DIESEL_EUR_PER_L = 1.45
RAIL_KWH_PER_T_KM = 0.20
REFERENCE_ELECTRICITY_EUR_MWH = 65.0
STORM_WAVE_THRESHOLD_M = 3.5
SEVERE_WIND_GUST_KMH = 90.0

NodeType = Literal["terminal", "hub", "customer"]
CustomerTier = Literal["VIP", "STANDARD", "SPOT"]
TransportMode = Literal["TRUCK", "RAIL", "SEA"]
ConstraintKind = Literal["ban_node", "ban_edge", "ban_mode"]
SolverStatus = Literal["OPTIMAL", "FEASIBLE", "INFEASIBLE", "TIMEOUT", "ERROR"]
ParetoAnchor = Literal[
    "MIN_COST",
    "MIN_DELAY",
    "PROTECT_VIP",
    "MIN_CARBON",
    "BALANCED",
]

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class DomainNode(BaseModel):
    """Terminal, logistics hub, or B2B customer node in the solver graph."""

    model_config = _FROZEN

    node_id: str = Field(min_length=1)
    node_type: NodeType
    city: str = ""
    province: str = ""
    latitude: float = 0.0
    longitude: float = 0.0
    tier: CustomerTier | None = None
    sla_penalty_eur_per_hour: float = Field(default=0.0, ge=0.0)
    stoppage_cliff_eur: float = Field(default=0.0, ge=0.0)
    stoppage_threshold_hours: int = Field(default=72, gt=0)
    served_sku_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_customer_fields(self) -> Self:
        if self.node_type == "customer" and self.tier is None:
            raise ValueError(f"Customer node {self.node_id} requires a tier")
        if self.node_type != "customer" and self.tier is not None:
            raise ValueError(f"Non-customer node {self.node_id} must not set tier")
        return self


class DomainSku(BaseModel):
    """Industrial SKU definition with ADR hazard and incompatibility rules."""

    model_config = _FROZEN

    sku_id: str = Field(min_length=1)
    food_grade: bool = False
    hazardous: bool = False
    adr_class: int | None = Field(default=None, ge=1, le=9)
    incompatible_sku_ids: tuple[str, ...] = ()


class DomainEdge(BaseModel):
    """Directed multimodal lane with optional public telemetry enrichment."""

    model_config = _FROZEN

    edge_id: str = Field(min_length=1)
    source_node_id: str = Field(min_length=1)
    target_node_id: str = Field(min_length=1)
    mode: TransportMode
    distance_km: float = Field(gt=0.0)
    transit_hours: float = Field(gt=0.0)
    capacity_t_per_day: float = Field(gt=0.0)
    cost_eur_per_tonne: float = Field(ge=0.0)
    co2_kg_per_tonne: float = Field(ge=0.0)
    min_lot_tonnes: float | None = Field(default=None, gt=0.0)
    cost_surcharge_pct: float = Field(default=0.0, ge=0.0)
    fuel_price_eur_per_l: float | None = Field(default=None, gt=0.0)
    electricity_price_eur_mwh: float | None = None
    grid_carbon_gco2_kwh: float | None = Field(default=None, gt=0.0)
    wave_height_m: float | None = Field(default=None, ge=0.0)
    wind_gusts_kmh: float | None = Field(default=None, ge=0.0)
    effective_cost_override_eur_per_tonne: float | None = Field(default=None, ge=0.0)
    effective_co2_override_kg_per_tonne: float | None = Field(default=None, ge=0.0)

    def is_sea_closed_by_weather(self) -> bool:
        """Return whether Open-Meteo marine or wind thresholds close a SEA lane."""
        if self.mode != "SEA":
            return False
        wave_closed = (
            self.wave_height_m is not None
            and self.wave_height_m >= STORM_WAVE_THRESHOLD_M
        )
        wind_closed = (
            self.wind_gusts_kmh is not None
            and self.wind_gusts_kmh >= SEVERE_WIND_GUST_KMH
        )
        return wave_closed or wind_closed

    def effective_cost_eur_per_tonne(self) -> float:
        """Compute per-tonne lane cost including surcharges and fuel/power deltas."""
        if self.effective_cost_override_eur_per_tonne is not None:
            return self.effective_cost_override_eur_per_tonne
        base = self.cost_eur_per_tonne * (1.0 + self.cost_surcharge_pct / 100.0)
        if self.mode == "TRUCK" and self.fuel_price_eur_per_l is not None:
            liters_per_tonne = self.distance_km * (
                TRUCK_LITERS_PER_KM / TRUCK_PAYLOAD_TONNES
            )
            diesel_delta = liters_per_tonne * (
                self.fuel_price_eur_per_l - REFERENCE_DIESEL_EUR_PER_L
            )
            base += diesel_delta
        elif self.mode == "RAIL" and self.electricity_price_eur_mwh is not None:
            mwh_per_tonne = (self.distance_km * RAIL_KWH_PER_T_KM) / 1000.0
            power_delta = mwh_per_tonne * (
                self.electricity_price_eur_mwh - REFERENCE_ELECTRICITY_EUR_MWH
            )
            base += power_delta
        return max(0.0, base)

    def effective_co2_kg_per_tonne(self) -> float:
        """Compute per-tonne Scope 3 emissions in kg CO2e using REData when set."""
        if self.effective_co2_override_kg_per_tonne is not None:
            return self.effective_co2_override_kg_per_tonne
        if self.mode == "RAIL" and self.grid_carbon_gco2_kwh is not None:
            return (
                self.distance_km
                * (self.grid_carbon_gco2_kwh * RAIL_KWH_PER_T_KM)
                / 1000.0
            )
        return self.co2_kg_per_tonne

    def effective_co2_t_per_tonne(self) -> float:
        """Compute per-tonne Scope 3 emissions in metric tonnes CO2e."""
        return self.effective_co2_kg_per_tonne() / 1000.0

    def transit_buckets(self, bucket_hours: int) -> int:
        """Return discrete bucket transit lag (floor preserves sub-bucket legs)."""
        return max(0, int(self.transit_hours // bucket_hours))

    def bucket_capacity_tonnes(self, bucket_hours: int) -> float:
        """Return nominal lane capacity scaled to one time bucket."""
        return self.capacity_t_per_day * (bucket_hours / 24.0)


class InventoryEntry(BaseModel):
    """Initial SKU stock at a terminal or hub node."""

    model_config = _FROZEN

    node_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    quantity_t: float = Field(ge=0.0)


class ReplenishmentEntry(BaseModel):
    """Scheduled exogenous supply inflow entering a terminal in one bucket."""

    model_config = _FROZEN

    node_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    bucket_index: int = Field(ge=0)
    quantity_t: float = Field(ge=0.0)


class DemandEntry(BaseModel):
    """Customer SKU demand falling due in a discrete time bucket."""

    model_config = _FROZEN

    customer_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    bucket_index: int = Field(ge=0)
    quantity_t: float = Field(gt=0.0)


class DisruptionWindow(BaseModel):
    """Active outage or capacity loss spanning ``[start_bucket, end_bucket)``."""

    model_config = _FROZEN

    disruption_id: str = Field(min_length=1)
    start_bucket: int = Field(ge=0)
    end_bucket: int = Field(gt=0)
    capacity_loss_pct: float = Field(default=100.0, gt=0.0, le=100.0)
    disrupted_node_ids: tuple[str, ...] = ()
    disrupted_edge_ids: tuple[str, ...] = ()
    disrupted_modes: tuple[TransportMode, ...] = ()

    @model_validator(mode="after")
    def _validate_window(self) -> Self:
        if self.end_bucket <= self.start_bucket:
            raise ValueError(
                f"Disruption {self.disruption_id}: end_bucket must exceed start_bucket"
            )
        return self


class OperatorConstraint(BaseModel):
    """Structured Time-Travel operator restriction mapped from NL commands."""

    model_config = _FROZEN

    constraint_id: str = Field(min_length=1)
    kind: ConstraintKind
    target_id: str = Field(min_length=1)
    nl_text: str = ""


class WaiverRelaxation(BaseModel):
    """Contractual Unlock Move applied deterministically during re-solves (D17)."""

    model_config = _FROZEN

    waiver_id: str = Field(min_length=1)
    fee_eur: float = Field(default=0.0, ge=0.0)
    waive_rail_min_lots: bool = False
    waived_rail_edge_ids: tuple[str, ...] = ()
    lifted_constraint_ids: tuple[str, ...] = ()
    extra_terminal_supply_t: dict[str, dict[str, float]] = Field(default_factory=dict)
    extra_edge_capacity_pct: float = Field(default=0.0, ge=0.0)
    sla_penalty_discount_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    sla_waived_customer_ids: tuple[str, ...] = ()
    cliff_waived_customer_ids: tuple[str, ...] = ()


class SolverProblem(BaseModel):
    """Complete self-contained problem instance for the pure MILP engine."""

    model_config = _FROZEN

    incident_id: str = Field(min_length=1)
    horizon_hours: int = Field(default=DEFAULT_HORIZON_HOURS, gt=0)
    bucket_hours: int = Field(default=DEFAULT_BUCKET_HOURS, gt=0)
    nodes: tuple[DomainNode, ...]
    skus: tuple[DomainSku, ...]
    edges: tuple[DomainEdge, ...]
    initial_inventory: tuple[InventoryEntry, ...]
    demands: tuple[DemandEntry, ...]
    replenishments: tuple[ReplenishmentEntry, ...] = ()
    disruptions: tuple[DisruptionWindow, ...] = ()
    operator_constraints: tuple[OperatorConstraint, ...] = ()
    waivers: tuple[WaiverRelaxation, ...] = ()
    carbon_price_eur_per_tco2: float = Field(default=0.0, ge=0.0)
    carbon_budget_tco2: float | None = Field(default=None, gt=0.0)
    carbon_excess_penalty_eur_per_tco2: float = Field(default=0.0, ge=0.0)
    enforce_adr_segregation: bool = True
    enforce_rail_min_lots: bool = True
    allow_final_backlog: bool = False
    max_solve_time_ms: int = Field(default=800, gt=0)

    @property
    def bucket_count(self) -> int:
        """Number of discrete time buckets in the planning horizon."""
        return self.horizon_hours // self.bucket_hours

    @model_validator(mode="after")
    def _validate_problem(self) -> Self:
        if self.horizon_hours % self.bucket_hours != 0:
            raise ValueError("horizon_hours must be divisible by bucket_hours")
        bucket_count = self.bucket_count
        node_ids = [n.node_id for n in self.nodes]
        if len(set(node_ids)) != len(node_ids):
            raise ValueError("Duplicate node_id in SolverProblem")
        node_set = set(node_ids)
        sku_ids = [s.sku_id for s in self.skus]
        if len(set(sku_ids)) != len(sku_ids):
            raise ValueError("Duplicate sku_id in SolverProblem")
        sku_set = set(sku_ids)
        edge_ids = [e.edge_id for e in self.edges]
        if len(set(edge_ids)) != len(edge_ids):
            raise ValueError("Duplicate edge_id in SolverProblem")
        for edge in self.edges:
            if (
                edge.source_node_id not in node_set
                or edge.target_node_id not in node_set
            ):
                raise ValueError(f"Edge {edge.edge_id} references unknown node")
        for inv in self.initial_inventory:
            if inv.node_id not in node_set or inv.sku_id not in sku_set:
                raise ValueError(
                    f"Inventory entry ({inv.node_id}, {inv.sku_id}) invalid"
                )
        for dem in self.demands:
            if dem.customer_id not in node_set or dem.sku_id not in sku_set:
                raise ValueError(
                    f"Demand entry ({dem.customer_id}, {dem.sku_id}) invalid"
                )
            if dem.bucket_index >= bucket_count:
                raise ValueError(
                    f"Demand bucket {dem.bucket_index} exceeds horizon ({bucket_count})"
                )
        for rep in self.replenishments:
            if rep.node_id not in node_set or rep.sku_id not in sku_set:
                raise ValueError(f"Replenishment ({rep.node_id}, {rep.sku_id}) invalid")
            if rep.bucket_index >= bucket_count:
                raise ValueError(
                    f"Replenishment bucket {rep.bucket_index} exceeds {bucket_count}"
                )
        return self


class EdgeFlowPoint(BaseModel):
    """Non-zero SKU shipment departing on one edge during one time bucket."""

    model_config = _FROZEN

    edge_id: str
    source_node_id: str
    target_node_id: str
    mode: TransportMode
    sku_id: str
    bucket_index: int = Field(ge=0)
    arrival_bucket: int = Field(ge=0)
    tonnes: float = Field(gt=0.0)
    cost_eur: float = Field(ge=0.0)
    co2_t: float = Field(ge=0.0)


class InventoryPoint(BaseModel):
    """End-of-bucket inventory level at a terminal or hub node."""

    model_config = _FROZEN

    node_id: str
    sku_id: str
    bucket_index: int = Field(ge=0)
    ending_tonnes: float = Field(ge=0.0)


class CustomerBacklogPoint(BaseModel):
    """Per-bucket delivery and cumulative backlog state for one customer/SKU."""

    model_config = _FROZEN

    customer_id: str
    sku_id: str
    bucket_index: int = Field(ge=0)
    delivered_tonnes: float = Field(ge=0.0)
    backlog_tonnes: float = Field(ge=0.0)
    late: bool


class PlanMetrics(BaseModel):
    """Aggregated financial, delay, VIP cliff, and Scope 3 metrics of one plan."""

    model_config = _FROZEN

    total_cost_eur: float = Field(ge=0.0)
    transport_cost_eur: float = Field(ge=0.0)
    waiver_fee_eur: float = Field(ge=0.0)
    sla_penalty_eur: float = Field(ge=0.0)
    cliff_penalty_eur: float = Field(ge=0.0)
    carbon_penalty_eur: float = Field(ge=0.0)
    total_delay_hours: float = Field(ge=0.0)
    weighted_transit_hours: float = Field(ge=0.0)
    scope3_tco2e: float = Field(ge=0.0)
    vip_cliffs_triggered: tuple[str, ...] = ()
    vip_late_hours: float = Field(ge=0.0)
    unmet_final_tonnes: float = Field(ge=0.0)
    total_delivered_tonnes: float = Field(ge=0.0)
    rail_share_pct: float = Field(ge=0.0, le=100.0)
    truck_share_pct: float = Field(ge=0.0, le=100.0)
    sea_share_pct: float = Field(ge=0.0, le=100.0)


class ObjectiveWeights(BaseModel):
    """Scalarization weights over (cost, delay, vip_protection, carbon)."""

    model_config = _FROZEN

    cost: float = Field(default=1.0, ge=0.0)
    delay_eur_per_hour: float = Field(default=0.0, ge=0.0)
    vip_cliff_multiplier: float = Field(default=1.0, ge=0.0)
    vip_delay_eur_per_hour: float = Field(default=0.0, ge=0.0)
    carbon_eur_per_tco2: float = Field(default=0.0, ge=0.0)
    transit_eur_per_tonne_hour: float = Field(default=0.0, ge=0.0)


class SolutionPlan(BaseModel):
    """One feasible multi-period schedule and its full 72 h trajectories."""

    model_config = _FROZEN

    plan_id: str
    anchor: ParetoAnchor
    status: SolverStatus
    metrics: PlanMetrics
    flows: tuple[EdgeFlowPoint, ...]
    inventory_trajectory: tuple[InventoryPoint, ...]
    customer_backlog: tuple[CustomerBacklogPoint, ...]
    active_rail_lots: tuple[tuple[str, int], ...] = ()
    solve_time_ms: float = Field(ge=0.0)
    weights: ObjectiveWeights


class ParetoFrontierResult(BaseModel):
    """3-axis Pareto frontier (Cost x Delay x Scope 3) emitted by the MILP."""

    model_config = _FROZEN

    incident_id: str
    status: SolverStatus
    plans: tuple[SolutionPlan, ...] = ()
    anchors: dict[ParetoAnchor, str] = Field(default_factory=dict)
    infeasible_reason: str | None = None
    shortfall_by_sku_t: dict[str, float] = Field(default_factory=dict)
    total_solve_time_ms: float = Field(ge=0.0)
    solver_backend: str = "SCIP+GLOP"
    variable_count: int = Field(default=0, ge=0)
    constraint_count: int = Field(default=0, ge=0)
    applied_waiver_ids: tuple[str, ...] = ()
    applied_constraint_ids: tuple[str, ...] = ()
