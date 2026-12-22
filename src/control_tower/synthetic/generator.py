"""Deterministic generator for the synthetic ERP baseline, incidents and ground truth.

The generator is seeded by default with ``202701`` (D8, F1-02) and produces
three versioned JSON artifacts:

* ``erp_baseline.json`` -- customers, multi-period orders (12 six-hour buckets
  covering ``T+0..T+72h``), shipments, allocations and node/SKU inventory.
* ``incidents.json`` -- 45 incidents balanced across five disruption families
  (9 each) and across the ``dev`` (30 = 6 per family) / ``golden`` (15 = 3 per
  family) splits with zero split leakage.
* ``ground_truth.json`` -- exact Labels-from-Source labels per incident
  (affected orders/VIPs, stockout cliff bucket, 72 h cascade exposure,
  multi-document contract traps, Force Majeure telemetry checks, ADR/Scope 3
  trade-offs, schema-drift quarantine expectations, Time-Travel IIS/Unlock
  Moves) plus the synthetic contract document corpus descriptor.

Every artifact is serialised with canonical JSON sorting and fixed UTF-8
newlines, so two executions with the same seed produce byte-identical files
and an identical SHA-256 manifest. No wall-clock timestamps, process state or
unordered iteration are allowed in the output.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .network import NETWORK, Customer, IberianNetwork, NetworkEdge, TransportMode

DEFAULT_SEED = 202701
SCHEMA_VERSION = "1.0.0"
BASE_TIME = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
HORIZON_HOURS = 72
BUCKET_HOURS = 6
BUCKET_COUNT = HORIZON_HOURS // BUCKET_HOURS
DEFAULT_OUTPUT_DIR = Path("data/raw/generated")

JsonScalar = str | int | float | bool | None


class IncidentFamily(StrEnum):
    """Five balanced synthetic disruption families (9 incidents each)."""

    TERMINAL_CASCADE = "terminal_cascade"
    STORM_ADR_SCOPE3 = "storm_adr_scope3"
    MULTIDOC_FORCE_MAJEURE = "multidoc_force_majeure"
    SCHEMA_DRIFT_QUARANTINE = "schema_drift_quarantine"
    IIS_WAIVER_ARBITRAGE = "iis_waiver_arbitrage"


class SplitName(StrEnum):
    """Evaluation split; ``golden`` is held out from ``dev``."""

    DEV = "dev"
    GOLDEN = "golden"


FAMILY_ORDER: tuple[IncidentFamily, ...] = (
    IncidentFamily.TERMINAL_CASCADE,
    IncidentFamily.STORM_ADR_SCOPE3,
    IncidentFamily.MULTIDOC_FORCE_MAJEURE,
    IncidentFamily.SCHEMA_DRIFT_QUARANTINE,
    IncidentFamily.IIS_WAIVER_ARBITRAGE,
)

# Explicit stale VIP rates in erp.customers (the signed Addendum is authoritative).
_STALE_VIP_SLA_RATE: dict[str, float] = {
    "CUST-IBERPLAST": 1200.0,
    "CUST-POLI-EBRO": 1400.0,
    "CUST-TECNOPACK": 1800.0,
    "CUST-ENVASENORTE": 1300.0,
    "CUST-POLISUR": 900.0,
    "CUST-LUSOPLAST": 1500.0,
    "CUST-ATLANTIPOL": 1300.0,
    "CUST-BETIPLAST": 1200.0,
    "CUST-MEDIPOL": 1700.0,
}

# Deterministic hub buffer coverage in hours for the baseline inventory state.
_HUB_BUFFER_HOURS: dict[str, dict[str, float]] = {
    "HUB-MAD": {
        "PP-HOMO-25": 24.0,
        "HDPE-BLOW-10": 18.0,
        "SOLV-IND-90": 27.0,
        "ADD-LUB-40": 21.0,
    },
    "HUB-VAL": {
        "PP-HOMO-25": 18.0,
        "HDPE-BLOW-10": 21.0,
        "SOLV-IND-90": 24.0,
        "ADD-LUB-40": 24.0,
    },
    "HUB-ZAR": {
        "PP-HOMO-25": 30.0,
        "HDPE-BLOW-10": 24.0,
        "SOLV-IND-90": 27.0,
        "ADD-LUB-40": 18.0,
    },
    "HUB-BAR": {
        "PP-HOMO-25": 24.0,
        "HDPE-BLOW-10": 30.0,
        "SOLV-IND-90": 21.0,
        "ADD-LUB-40": 27.0,
    },
    "HUB-SEV": {
        "PP-HOMO-25": 27.0,
        "HDPE-BLOW-10": 21.0,
        "SOLV-IND-90": 24.0,
        "ADD-LUB-40": 30.0,
    },
    "HUB-LIS": {
        "PP-HOMO-25": 24.0,
        "HDPE-BLOW-10": 27.0,
        "SOLV-IND-90": 18.0,
        "ADD-LUB-40": 21.0,
    },
    "HUB-POR": {
        "PP-HOMO-25": 21.0,
        "HDPE-BLOW-10": 24.0,
        "SOLV-IND-90": 30.0,
        "ADD-LUB-40": 27.0,
    },
    "HUB-VLL": {
        "PP-HOMO-25": 30.0,
        "HDPE-BLOW-10": 27.0,
        "SOLV-IND-90": 24.0,
        "ADD-LUB-40": 21.0,
    },
    "HUB-BAD": {
        "PP-HOMO-25": 27.0,
        "HDPE-BLOW-10": 30.0,
        "SOLV-IND-90": 21.0,
        "ADD-LUB-40": 24.0,
    },
}
# Each synthetic terminal can supply at most 25% of a bucket's total demand on
# the original 5-terminal network (keeping 25% aggregate headroom). Scale the
# per-terminal share with the v2.1 18-20 hub network so an outage plus a banned
# terminal still makes full service infeasible while N-1 remains feasible.
_TERMINAL_DEMAND_SHARE_CAP = round(1.25 / len(NETWORK.terminals), 6)
_UNMODELED_HUB_COVERAGE_HOURS = 24.0

# Canonical S1/S2 reference savings documented in docs/01-project-spec.md.
_S1_FORCE_MAJEURE_SAVINGS_EUR = 64_000.0
_S2_WAIVER_GROSS_SAVINGS_EUR = 118_400.0

_CONTRADICTION_CLASS = Literal[
    "stale_erp_vs_addendum_cliff",
    "hidden_carrier_surcharge_min_lot_adr",
    "force_majeure_eligibility",
    "scope3_carbon_excess_penalty",
]
_Severity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
_MoveType = Literal["APPLY_WAIVER", "INVOKE_FORCE_MAJEURE", "SPOT_CHARTER"]


class _FrozenModel(BaseModel):
    """Strict immutable base model for deterministic generator records."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ContractClauseSpec(_FrozenModel):
    """Structured clause descriptor consumed by the PDF factory (F1-03)."""

    clause_id: str
    page_number: int = Field(ge=1)
    section_title: str
    clause_type: str
    terms: dict[str, JsonScalar]
    citation_quote: str


class ContractDocumentSpec(_FrozenModel):
    """Synthetic contract PDF descriptor with multi-document chain clauses."""

    pdf_id: str
    doc_type: Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
    entity_id: str
    title: str
    page_count: int = Field(ge=1)
    clauses: tuple[ContractClauseSpec, ...]


class ContractContradiction(_FrozenModel):
    """Exact injected PDF-vs-ERP contradiction tuple."""

    contradiction_id: str
    contradiction_class: _CONTRADICTION_CLASS
    severity: _Severity
    requires_escalation: bool
    pdf_id: str
    doc_type: Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
    entity_id: str
    page_number: int = Field(ge=1)
    clause_id: str
    section_title: str
    citation_quote: str
    erp_source: str
    erp_record_pk: str
    erp_facts: dict[str, JsonScalar]
    contract_facts: dict[str, JsonScalar]


class TelemetryObservation(_FrozenModel):
    """Deterministic telemetry observation supporting Force Majeure checks."""

    feed: str
    node_id: str
    metric: str
    unit: str
    observed_value: float
    observed_at: datetime


class ForceMajeureCheck(_FrozenModel):
    """Deterministic Force Majeure threshold check with telemetry digest."""

    check_id: str
    pdf_id: str
    clause_id: str
    entity_id: str
    trigger_feed: str
    threshold_wave_m: float
    observed_wave_m: float
    min_duration_hours: int = Field(ge=1)
    wind_gust_threshold_kmh: float = Field(gt=0.0)
    comparator: Literal[">", ">=", "<"]
    notice_window_hours: int = Field(ge=1)
    eligible: bool
    observation: TelemetryObservation
    telemetry_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class UnlockMoveSpec(_FrozenModel):
    """Contract-grounded Unlock Move label with deterministic reference ROI."""

    unlock_id: str
    move_type: _MoveType
    pdf_id: str
    doc_type: Literal["ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]
    clause_id: str
    page_number: int = Field(ge=1)
    entity_id: str
    fee_eur: float = Field(ge=0.0)
    reference_gross_savings_eur: float = Field(gt=0.0)
    reference_net_roi_eur: float
    expected_positive_roi: bool
    requires_telemetry: bool
    telemetry_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class OperatorConstraintSpec(_FrozenModel):
    """Structured Time-Travel operator constraint derived from NL commands."""

    constraint_id: str
    kind: Literal["ban_node", "ban_edge", "ban_mode"]
    target_id: str
    nl_text: str


class Scope3TradeoffLabel(_FrozenModel):
    """Exact TRUCK vs RAIL cost/Scope 3 trade-off on a shared corridor."""

    corridor_source_node_id: str
    corridor_target_node_id: str
    truck_distance_km: float
    truck_transit_hours: float
    truck_cost_eur_per_tonne: float
    truck_co2_kg_per_tonne: float
    rail_distance_km: float
    rail_transit_hours: float
    rail_cost_eur_per_tonne: float
    rail_co2_kg_per_tonne: float
    rail_min_lot_tonnes: float
    rail_co2_saving_pct: float
    preferred_low_carbon_mode: Literal["RAIL"] = "RAIL"
    adr_restricted_sku_id: str = "SOLV-IND-90"
    incompatible_sku_id: str = "PP-HOMO-25"
    adr_class: int = 3
    adr_un_number: int = 3295
    telemetry_drivers: tuple[str, ...] = (
        "MITECO diesel EUR/L",
        "REData grid gCO2/kWh",
    )


class QuarantineRecordSpec(_FrozenModel):
    """One expected Silver quarantine record produced by injected dirt."""

    record_pk: str
    source_table: str
    rejection_rule: str
    detail: str
    corrupt_value: float | None = None


class MalformedXmlSpec(_FrozenModel):
    """One expected malformed DGT DATEX II XML quarantine entry."""

    record_pk: str
    source_table: str = "external_dgt_incidents_raw"
    rejection_rule: str
    detail: str


class CounterfactualImpact(_FrozenModel):
    """Counterfactual impact prevented by quarantining corrupt records."""

    would_trigger_phantom_infeasible: bool
    phantom_shortfall_tonnes: float
    prevented_misallocation_eur: float
    corrupt_row_count: int = Field(ge=0)
    malformed_xml_count: int = Field(ge=0)
    expected_quarantined_total: int = Field(ge=0)


class SchemaFaultLabel(_FrozenModel):
    """Exact schema-drift and quarantine ground truth."""

    schema_drift_from: str
    schema_drift_to: str
    schema_drift_valid_promoted_count: int = Field(ge=0)
    corrupt_records: tuple[QuarantineRecordSpec, ...]
    malformed_dgt_xml_records: tuple[MalformedXmlSpec, ...]
    counterfactual_impact: CounterfactualImpact


class TimeTravelLabel(_FrozenModel):
    """Exact Time-Travel constraint, IIS and shortfall labels."""

    nl_command: str
    operator_constraints: tuple[OperatorConstraintSpec, ...]
    expected_initial_status: Literal["FEASIBLE", "INFEASIBLE"]
    iis_constraint_ids: tuple[str, ...]
    shortfall_tonnes_by_sku_bucket: dict[str, dict[str, float]]


class CascadeBucketLabel(_FrozenModel):
    """Exposure label for one 6 h bucket over the 72 h horizon."""

    bucket_index: int = Field(ge=0, lt=BUCKET_COUNT)
    bucket_start_hour: int = Field(ge=0, lt=HORIZON_HOURS)
    active_disruption: bool
    exposed_order_ids: tuple[str, ...]
    uncovered_demand_t: float = Field(ge=0.0)
    cliff_triggered_vip_ids: tuple[str, ...]


class IncidentGroundTruth(_FrozenModel):
    """Exact Labels-from-Source ground truth for one incident (D8)."""

    incident_id: str
    scenario_code: str | None
    family: IncidentFamily
    split: SplitName
    affected_order_ids: tuple[str, ...]
    affected_vip_ids: tuple[str, ...]
    affected_customer_ids: tuple[str, ...]
    stockout_cliff_bucket: int | None = Field(default=None, ge=0, le=BUCKET_COUNT)
    stockout_cliff_hour: int | None = Field(default=None, ge=0)
    vip_cliff_buckets: dict[str, int]
    cascade_72h: tuple[CascadeBucketLabel, ...]
    hub_depletion_hours: dict[str, float]
    contradictions: tuple[ContractContradiction, ...]
    force_majeure_checks: tuple[ForceMajeureCheck, ...]
    scope3_tradeoff: Scope3TradeoffLabel | None
    adr_restricted_order_ids: tuple[str, ...]
    schema_faults: SchemaFaultLabel | None
    time_travel: TimeTravelLabel | None
    unlock_moves: tuple[UnlockMoveSpec, ...]
    valid_unlock_move_ids: tuple[str, ...]
    expected_infeasible: bool | None


class ErpCustomerRow(_FrozenModel):
    """Row matching the ``erp.customers`` relational contract."""

    customer_id: str
    name: str
    tier: Literal["VIP", "STANDARD", "SPOT"]
    city: str
    latitude: float
    longitude: float
    sla_penalty_eur_per_hour: float = Field(ge=0.0)
    stoppage_cliff_eur: float = Field(ge=0.0)
    stoppage_threshold_hours: int = Field(gt=0)


class ErpOrderRow(_FrozenModel):
    """Row matching ``erp.orders`` across the multi-period horizon."""

    order_id: str
    customer_id: str
    sku_id: str
    quantity_t: float = Field(gt=0.0)
    due_at: datetime
    status: Literal["OPEN"] = "OPEN"


class ErpShipmentRow(_FrozenModel):
    """Row matching ``erp.shipments`` (one planned leg per route hop)."""

    shipment_id: str
    order_id: str
    origin_node_id: str
    destination_node_id: str
    mode: TransportMode
    sku_id: str
    quantity_t: float = Field(gt=0.0)
    depart_at: datetime
    eta_at: datetime
    status: Literal["PLANNED"] = "PLANNED"


class ErpAllocationRow(_FrozenModel):
    """Row matching ``erp.allocations``."""

    allocation_id: str
    order_id: str
    shipment_id: str
    node_id: str
    sku_id: str
    quantity_t: float = Field(gt=0.0)
    status: Literal["PLANNED"] = "PLANNED"


class ErpInventoryRow(_FrozenModel):
    """Row matching ``erp.inventory``."""

    node_id: str
    sku_id: str
    quantity_t: float = Field(ge=0.0)
    reserved_t: float = Field(ge=0.0)


class ErpBaseline(_FrozenModel):
    """Multi-period initial ERP state seeded into Postgres/Delta in F1-06."""

    seed: int
    base_time: datetime
    horizon_hours: int
    bucket_hours: int
    customers: tuple[ErpCustomerRow, ...]
    orders: tuple[ErpOrderRow, ...]
    shipments: tuple[ErpShipmentRow, ...]
    allocations: tuple[ErpAllocationRow, ...]
    inventory: tuple[ErpInventoryRow, ...]


class IncidentSpec(_FrozenModel):
    """Incident payload supplied to intake/chaos/eval runners."""

    incident_id: str
    scenario_code: str | None
    family: IncidentFamily
    split: SplitName
    family_index: int = Field(ge=1, le=9)
    title: str
    description: str
    severity: Literal["low", "medium", "high", "critical"]
    start_bucket: int = Field(ge=0, lt=BUCKET_COUNT)
    duration_hours: int = Field(gt=0, le=HORIZON_HOURS)
    capacity_loss_pct: float = Field(gt=0.0, le=100.0)
    disrupted_node_ids: tuple[str, ...]
    disrupted_edge_ids: tuple[str, ...]
    disrupted_modes: tuple[TransportMode, ...]
    operator_constraints: tuple[OperatorConstraintSpec, ...] = ()
    telemetry_observations: tuple[TelemetryObservation, ...] = ()
    feature_tags: tuple[str, ...] = ()


class BaselineReference(_FrozenModel):
    """Deterministic baseline facts useful for downstream validation."""

    customer_count: int
    order_count: int
    shipment_count: int
    allocation_count: int
    inventory_count: int
    order_buckets: tuple[int, ...]
    total_order_tonnes: float
    hub_buffer_hours: dict[str, dict[str, float]]


class GroundTruthDocument(_FrozenModel):
    """Complete ``ground_truth.json`` document."""

    schema_version: str = SCHEMA_VERSION
    seed: int
    horizon_hours: int = HORIZON_HOURS
    bucket_hours: int = BUCKET_HOURS
    bucket_count: int = BUCKET_COUNT
    included_splits: tuple[SplitName, ...]
    split_counts: dict[str, int]
    family_counts: dict[str, int]
    baseline_reference: BaselineReference
    contract_documents: tuple[ContractDocumentSpec, ...]
    incidents: tuple[IncidentGroundTruth, ...]


class SyntheticDataset(_FrozenModel):
    """In-memory generated dataset ready for serialisation or split slicing."""

    seed: int
    erp_baseline: ErpBaseline
    incidents: tuple[IncidentSpec, ...]
    ground_truth: GroundTruthDocument

    def filter_split(self, split: SplitName) -> SyntheticDataset:
        """Return a zero-leakage view containing only one evaluation split."""
        incidents = tuple(item for item in self.incidents if item.split == split)
        labels = tuple(
            item for item in self.ground_truth.incidents if item.split == split
        )
        family_counts = {
            family.value: sum(1 for item in labels if item.family == family)
            for family in FAMILY_ORDER
        }
        ground_truth = self.ground_truth.model_copy(
            update={
                "included_splits": (split,),
                "split_counts": {split.value: len(labels)},
                "family_counts": family_counts,
                "incidents": labels,
            }
        )
        return self.model_copy(
            update={"incidents": incidents, "ground_truth": ground_truth}
        )


class GeneratedManifest(_FrozenModel):
    """SHA-256 manifest emitted alongside generated JSON artifacts."""

    schema_version: str = SCHEMA_VERSION
    seed: int
    included_splits: tuple[SplitName, ...]
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    files: dict[str, str]


@dataclass(frozen=True, slots=True)
class _BaselineIndex:
    """Internal lookup tables used to compute exact incident labels."""

    network: IberianNetwork
    orders: dict[str, ErpOrderRow]
    order_buckets: dict[str, int]
    routes: dict[str, tuple[ErpShipmentRow, ...]]
    inventory: tuple[ErpInventoryRow, ...]
    hub_sku_daily: dict[tuple[str, str], float]


def _derive_rng(seed: int, *parts: str) -> random.Random:
    """Build an independent deterministic RNG from the seed and a label path."""
    digest = hashlib.sha256(":".join((str(seed), *parts)).encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _sha256_text(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(payload: object) -> str:
    """Serialize any payload with sorted keys and compact deterministic JSON."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _telemetry_digest(observation: TelemetryObservation) -> str:
    """Hash a telemetry observation payload canonically for legal packets."""
    return _sha256_text(_canonical_json(observation.model_dump(mode="json")))


def _doc_key(customer: Customer) -> str:
    """Return the compact entity token used in synthetic PDF identifiers."""
    return customer.node_id.removeprefix("CUST-")


def _stale_sla_rate(customer: Customer) -> float:
    """Return the stale ERP SLA rate or the contractual rate for non-VIPs."""
    return _STALE_VIP_SLA_RATE.get(customer.node_id, customer.sla_penalty_eur_per_hour)


def _erp_customer_row(customer: Customer) -> ErpCustomerRow:
    """Map a network customer to its (deliberately stale for VIPs) ERP row."""
    if customer.tier == "VIP":
        stale_rate = _stale_sla_rate(customer)
        stale_cliff = 0.0
    else:
        stale_rate = customer.sla_penalty_eur_per_hour
        stale_cliff = customer.stoppage_cliff_eur
    return ErpCustomerRow(
        customer_id=customer.node_id,
        name=customer.name,
        tier=customer.tier,
        city=customer.city,
        latitude=customer.latitude,
        longitude=customer.longitude,
        sla_penalty_eur_per_hour=stale_rate,
        stoppage_cliff_eur=stale_cliff,
        stoppage_threshold_hours=customer.stoppage_threshold_hours,
    )


def _candidate_paths(
    network: IberianNetwork, customer_id: str
) -> tuple[tuple[NetworkEdge, NetworkEdge], ...]:
    """Return sorted two-hop terminal->hub->customer paths for a customer."""
    nodes = network.node_by_id
    paths: list[tuple[NetworkEdge, NetworkEdge]] = []
    for last_mile in network.incoming_edges(customer_id):
        hub_id = last_mile.source_node_id
        if nodes[hub_id].node_type != "hub":
            continue
        for trunk in network.incoming_edges(hub_id):
            if nodes[trunk.source_node_id].node_type != "terminal":
                continue
            paths.append((trunk, last_mile))
    return tuple(sorted(paths, key=lambda pair: (pair[0].edge_id, pair[1].edge_id)))


def _generate_baseline(
    seed: int, network: IberianNetwork
) -> tuple[ErpBaseline, _BaselineIndex]:
    """Build the multi-period initial ERP baseline and its lookup index."""
    customers_sorted = sorted(network.customers, key=lambda item: item.node_id)
    customers = tuple(_erp_customer_row(customer) for customer in customers_sorted)

    orders: list[ErpOrderRow] = []
    shipments: list[ErpShipmentRow] = []
    allocations: list[ErpAllocationRow] = []
    order_buckets: dict[str, int] = {}
    routes: dict[str, tuple[ErpShipmentRow, ...]] = {}
    order_rows: dict[str, ErpOrderRow] = {}
    hub_sku_total: dict[tuple[str, str], float] = defaultdict(float)
    total_sku_daily: dict[str, float] = defaultdict(float)

    for customer_index, customer in enumerate(customers_sorted):
        rng = _derive_rng(seed, "customer-split", customer.node_id)
        skus = tuple(sorted(customer.served_sku_ids))
        weights: tuple[float, ...]
        if len(skus) == 2:
            high_weight = round(rng.uniform(0.55, 0.68), 2)
            weights = (high_weight, round(1.0 - high_weight, 2))
        else:
            weights = tuple(1.0 / len(skus) for _ in skus)
        sku_daily: dict[str, float] = {}
        allocated = 0.0
        for sku_index, (sku_id, weight) in enumerate(zip(skus, weights, strict=True)):
            if sku_index == len(skus) - 1:
                daily = round(customer.nominal_daily_demand_t - allocated, 3)
            else:
                daily = round(customer.nominal_daily_demand_t * weight, 3)
                allocated += daily
            sku_daily[sku_id] = daily
            total_sku_daily[sku_id] += daily

        candidates = _candidate_paths(network, customer.node_id)
        if not candidates:
            msg = f"Customer {customer.node_id} has no two-hop candidate path"
            raise ValueError(msg)
        route_offset = _derive_rng(seed, "route-offset", customer.node_id).randrange(
            len(candidates)
        )

        for sku_index, sku_id in enumerate(skus):
            bucket_quantity = round(sku_daily[sku_id] / 4.0, 3)
            for bucket in range(BUCKET_COUNT):
                due_at = BASE_TIME + timedelta(hours=(bucket + 1) * BUCKET_HOURS)
                feasible = tuple(
                    path
                    for path in candidates
                    if path[0].transit_hours + path[1].transit_hours <= (bucket + 1) * 6
                )
                if not feasible:
                    feasible = (
                        min(
                            candidates,
                            key=lambda pair: (
                                pair[0].transit_hours + pair[1].transit_hours,
                                pair[0].edge_id,
                                pair[1].edge_id,
                            ),
                        ),
                    )
                choice = (route_offset + customer_index + sku_index + bucket) % len(
                    feasible
                )
                trunk, last_mile = feasible[choice]

                order_id = f"ORD-{_doc_key(customer)}-{sku_id}-P{bucket + 1:02d}"
                order = ErpOrderRow(
                    order_id=order_id,
                    customer_id=customer.node_id,
                    sku_id=sku_id,
                    quantity_t=bucket_quantity,
                    due_at=due_at,
                )
                orders.append(order)
                order_rows[order_id] = order
                order_buckets[order_id] = bucket

                total_transit = trunk.transit_hours + last_mile.transit_hours
                depart_first = due_at - timedelta(hours=total_transit)
                eta_first = depart_first + timedelta(hours=trunk.transit_hours)
                eta_last = eta_first + timedelta(hours=last_mile.transit_hours)
                first_shipment = ErpShipmentRow(
                    shipment_id=f"SHP-{order_id}-L1",
                    order_id=order_id,
                    origin_node_id=trunk.source_node_id,
                    destination_node_id=trunk.target_node_id,
                    mode=trunk.mode,
                    sku_id=sku_id,
                    quantity_t=bucket_quantity,
                    depart_at=depart_first,
                    eta_at=eta_first,
                )
                second_shipment = ErpShipmentRow(
                    shipment_id=f"SHP-{order_id}-L2",
                    order_id=order_id,
                    origin_node_id=last_mile.source_node_id,
                    destination_node_id=last_mile.target_node_id,
                    mode=last_mile.mode,
                    sku_id=sku_id,
                    quantity_t=bucket_quantity,
                    depart_at=eta_first,
                    eta_at=eta_last,
                )
                leg_rows = (first_shipment, second_shipment)
                for leg_index, (leg, edge) in enumerate(
                    zip(leg_rows, (trunk, last_mile), strict=True), start=1
                ):
                    shipments.append(leg)
                    allocations.append(
                        ErpAllocationRow(
                            allocation_id=f"ALLOC-{order_id}-L{leg_index}",
                            order_id=order_id,
                            shipment_id=leg.shipment_id,
                            node_id=edge.target_node_id,
                            sku_id=sku_id,
                            quantity_t=bucket_quantity,
                        )
                    )
                routes[order_id] = leg_rows
                hub_id = last_mile.source_node_id
                hub_sku_total[(hub_id, sku_id)] += bucket_quantity

    horizon_days = BUCKET_COUNT * BUCKET_HOURS / 24.0
    hub_sku_daily = {key: total / horizon_days for key, total in hub_sku_total.items()}
    inventory: list[ErpInventoryRow] = []
    for hub in sorted(network.hubs, key=lambda item: item.node_id):
        for sku in sorted(network.skus, key=lambda item: item.sku_id):
            daily = hub_sku_daily.get((hub.node_id, sku.sku_id), 0.0)
            if daily <= 0.0:
                continue
            coverage = _HUB_BUFFER_HOURS[hub.node_id].get(
                sku.sku_id, _UNMODELED_HUB_COVERAGE_HOURS
            )
            quantity = round(daily * coverage / 24.0, 3)
            inventory.append(
                ErpInventoryRow(
                    node_id=hub.node_id,
                    sku_id=sku.sku_id,
                    quantity_t=quantity,
                    reserved_t=0.0,
                )
            )

    for terminal in sorted(network.terminals, key=lambda item: item.node_id):
        for sku in sorted(network.skus, key=lambda item: item.sku_id):
            total_daily = total_sku_daily[sku.sku_id]
            coverage_days = 2.65 + round(
                _derive_rng(
                    seed, "terminal-cover", terminal.node_id, sku.sku_id
                ).uniform(-0.3, 0.5),
                2,
            )
            quantity = round(total_daily * coverage_days / len(network.terminals), 3)
            inventory.append(
                ErpInventoryRow(
                    node_id=terminal.node_id,
                    sku_id=sku.sku_id,
                    quantity_t=quantity,
                    reserved_t=0.0,
                )
            )

    baseline = ErpBaseline(
        seed=seed,
        base_time=BASE_TIME,
        horizon_hours=HORIZON_HOURS,
        bucket_hours=BUCKET_HOURS,
        customers=customers,
        orders=tuple(sorted(orders, key=lambda item: item.order_id)),
        shipments=tuple(sorted(shipments, key=lambda item: item.shipment_id)),
        allocations=tuple(sorted(allocations, key=lambda item: item.allocation_id)),
        inventory=tuple(
            sorted(inventory, key=lambda item: (item.node_id, item.sku_id))
        ),
    )
    index = _BaselineIndex(
        network=network,
        orders=order_rows,
        order_buckets=order_buckets,
        routes=routes,
        inventory=baseline.inventory,
        hub_sku_daily=hub_sku_daily,
    )
    return baseline, index


def _build_contract_documents(
    network: IberianNetwork,
) -> tuple[ContractDocumentSpec, ...]:
    """Build the deterministic synthetic contract corpus descriptors."""
    documents: list[ContractDocumentSpec] = []
    contracted_customers = sorted(network.customers, key=lambda item: item.node_id)
    for customer in contracted_customers:
        key = _doc_key(customer)
        stale_rate = _stale_sla_rate(customer)
        actual_rate = customer.sla_penalty_eur_per_hour
        actual_cliff = customer.stoppage_cliff_eur
        msa = ContractDocumentSpec(
            pdf_id=f"CTR-{key}-2026-MSA.pdf",
            doc_type="MSA",
            entity_id=customer.node_id,
            title=f"Master Supply Agreement - {customer.name}",
            page_count=8,
            clauses=(
                ContractClauseSpec(
                    clause_id="1.2",
                    page_number=1,
                    section_title="Precedence",
                    clause_type="precedence",
                    terms={"addendum_prevails": True},
                    citation_quote=(
                        "Clause 1.2 - Precedence: a signed Addendum prevails over "
                        "this Master Supply Agreement."
                    ),
                ),
                ContractClauseSpec(
                    clause_id="7.1",
                    page_number=2,
                    section_title="Service Levels and Liquidated Damages",
                    clause_type="stale_base_sla",
                    terms={
                        "sla_penalty_eur_per_hour": stale_rate,
                        "stoppage_cliff_eur": 0.0,
                    },
                    citation_quote=(
                        "Clause 7.1 - Base liquidated damages: EUR "
                        f"{stale_rate:,.2f} per hour; no furnace-restart cliff is "
                        "included in this schedule."
                    ),
                ),
            ),
        )
        addendum_clauses: list[ContractClauseSpec] = [
            ContractClauseSpec(
                clause_id="7.1",
                page_number=4,
                section_title="Amendment to Schedule 7",
                clause_type="addendum_precedence",
                terms={
                    "superseded_clause": "7.1",
                    "replacement_clause": "7.2",
                },
                citation_quote=(
                    "Clause 7.1 - Clause 7.1 of the Master Supply Agreement is "
                    "superseded by the amended terms in Clause 7.2 of this "
                    "Amendment No. 1."
                ),
            ),
            ContractClauseSpec(
                clause_id="7.2",
                page_number=4,
                section_title="Liquidated Damages and Stoppage Cliff",
                clause_type="addendum_cliff",
                terms={
                    "sla_penalty_eur_per_hour": actual_rate,
                    "stoppage_cliff_eur": actual_cliff,
                    "stoppage_threshold_hours": customer.stoppage_threshold_hours,
                },
                citation_quote=(
                    "Clause 7.2 - Liquidated Damages: EUR "
                    f"{actual_rate:,.2f} per hour and EUR "
                    f"{actual_cliff:,.2f} furnace-restart stoppage cliff."
                ),
            ),
        ]
        if customer.tier == "VIP":
            addendum_clauses.append(
                ContractClauseSpec(
                    clause_id="11.3",
                    page_number=5,
                    section_title="Force Majeure",
                    clause_type="force_majeure",
                    terms={
                        "wave_threshold_m": 3.5,
                        "min_wave_duration_hours": 6,
                        "wind_gust_threshold_kmh": 90.0,
                        "notice_window_hours": 12,
                        "eligible_event": (
                            "Open-Meteo marine wave height above 3.5 m for 6 h "
                            "or wind gusts above 90 km/h"
                        ),
                    },
                    citation_quote=(
                        "Clause 11.3 - Force Majeure: relief applies when "
                        "Open-Meteo marine wave height exceeds 3.5 m for at least "
                        "6 h or wind gusts exceed 90 km/h, with written notice "
                        "within 12 h and the SHA-256 telemetry hash."
                    ),
                )
            )
        addendum = ContractDocumentSpec(
            pdf_id=f"CTR-{key}-2026-ADD.pdf",
            doc_type="ADDENDUM",
            entity_id=customer.node_id,
            title=f"Signed Addendum 2026 - {customer.name}",
            page_count=6,
            clauses=tuple(addendum_clauses),
        )
        documents.extend((msa, addendum))

    documents.extend(
        (
            ContractDocumentSpec(
                pdf_id="CTR-TRANSIBERIA.pdf",
                doc_type="CARRIER_TARIFF",
                entity_id="CARRIER-TRANSIBERIA",
                title="TransIberia Carrier Tariff 2026",
                page_count=6,
                clauses=(
                    ContractClauseSpec(
                        clause_id="3.4",
                        page_number=2,
                        section_title="Emergency Surcharge and Rail Minimum Lot",
                        clause_type="hidden_carrier_surcharge_min_lot",
                        terms={
                            "rail_surcharge_pct": 28.0,
                            "rail_min_lot_tonnes": 60.0,
                            "applies_to_modes": "TRUCK|RAIL",
                        },
                        citation_quote=(
                            "Clause 3.4 - Emergency Surcharge and Rail Minimum Lot: "
                            "+28% surcharge and a mandatory 60 t rail minimum lot."
                        ),
                    ),
                    ContractClauseSpec(
                        clause_id="4.1",
                        page_number=3,
                        section_title="Rail Min-Lot Waiver",
                        clause_type="rail_min_lot_waiver",
                        terms={
                            "waiver_fee_eur": 4200.0,
                            "waived_constraint": "rail_min_lot_tonnes",
                            "waiver_window_hours": 72,
                        },
                        citation_quote=(
                            "Clause 4.1 - Rail Min-Lot Waiver: a EUR 4,200.00 "
                            "waiver fee per lane per 72 h window waives the 60 t "
                            "rail minimum lot."
                        ),
                    ),
                    ContractClauseSpec(
                        clause_id="9.2",
                        page_number=5,
                        section_title="Emergency Spot Charter",
                        clause_type="spot_charter",
                        terms={
                            "spot_charter_fee_eur": 6800.0,
                            "transport_mode": "TRUCK",
                        },
                        citation_quote=(
                            "Clause 9.2 - Emergency Spot Charter: EUR 6,800.00 fee "
                            "for one dedicated road spot charter."
                        ),
                    ),
                ),
            ),
            ContractDocumentSpec(
                pdf_id="CTR-IBERICARGO.pdf",
                doc_type="CARRIER_TARIFF",
                entity_id="CARRIER-IBERICARGO",
                title="IberCargo Carrier Tariff 2026",
                page_count=6,
                clauses=(
                    ContractClauseSpec(
                        clause_id="3.4",
                        page_number=2,
                        section_title="Emergency Surcharge and Rail Minimum Lot",
                        clause_type="hidden_carrier_surcharge_min_lot",
                        terms={
                            "rail_surcharge_pct": 22.0,
                            "rail_min_lot_tonnes": 60.0,
                            "applies_to_modes": "TRUCK|RAIL",
                        },
                        citation_quote=(
                            "Clause 3.4 - Emergency Surcharge and Rail Minimum Lot: "
                            "+22% surcharge and a mandatory 60 t rail minimum lot."
                        ),
                    ),
                    ContractClauseSpec(
                        clause_id="4.1",
                        page_number=3,
                        section_title="Rail Min-Lot Waiver",
                        clause_type="rail_min_lot_waiver",
                        terms={
                            "waiver_fee_eur": 3600.0,
                            "waived_constraint": "rail_min_lot_tonnes",
                            "waiver_window_hours": 72,
                        },
                        citation_quote=(
                            "Clause 4.1 - Rail Min-Lot Waiver: a EUR 3,600.00 "
                            "waiver fee per lane per 72 h window waives the 60 t "
                            "rail minimum lot."
                        ),
                    ),
                    ContractClauseSpec(
                        clause_id="9.2",
                        page_number=5,
                        section_title="Emergency Spot Charter",
                        clause_type="spot_charter",
                        terms={
                            "spot_charter_fee_eur": 5900.0,
                            "transport_mode": "TRUCK",
                        },
                        citation_quote=(
                            "Clause 9.2 - Emergency Spot Charter: EUR 5,900.00 fee "
                            "for one dedicated road spot charter."
                        ),
                    ),
                ),
            ),
            ContractDocumentSpec(
                pdf_id="CTR-ADR-ESG-CHARTER-2026.pdf",
                doc_type="ADR_ESG_CHARTER",
                entity_id="CHARTER-IBERIA",
                title="ADR Safety and Scope 3 ESG Charter",
                page_count=5,
                clauses=(
                    ContractClauseSpec(
                        clause_id="3.1",
                        page_number=3,
                        section_title="ADR Class 3 Segregation",
                        clause_type="adr_segregation",
                        terms={
                            "adr_class": 3,
                            "un_number": 3295,
                            "packing_group": "II",
                            "segregated_skus": "SOLV-IND-90|PP-HOMO-25",
                            "co_load_allowed": False,
                        },
                        citation_quote=(
                            "Clause 3.1 - ADR Class 3 Segregation: SOLV-IND-90 "
                            "(UN 3295, ADR Class 3, Packing Group II) cannot co-load "
                            "with food-grade PP-HOMO-25."
                        ),
                    ),
                    ContractClauseSpec(
                        clause_id="4.2",
                        page_number=4,
                        section_title="Carbon Excess Penalty",
                        clause_type="scope3_carbon_excess_penalty",
                        terms={
                            "threshold_gco2e_per_t_km": 45.0,
                            "penalty_eur_per_tco2e": 95.0,
                        },
                        citation_quote=(
                            "Clause 4.2 - Carbon Excess Penalty: above 45 gCO2e per "
                            "tonne-kilometre, a 95 EUR/tCO2e penalty applies."
                        ),
                    ),
                ),
            ),
        )
    )
    return tuple(sorted(documents, key=lambda item: item.pdf_id))


def _find_document(
    documents: tuple[ContractDocumentSpec, ...], pdf_id: str
) -> ContractDocumentSpec:
    """Return the corpus document with ``pdf_id`` or raise a clear error."""
    for document in documents:
        if document.pdf_id == pdf_id:
            return document
    msg = f"Missing synthetic contract document {pdf_id}"
    raise KeyError(msg)


def _find_clause(
    documents: tuple[ContractDocumentSpec, ...], pdf_id: str, clause_id: str
) -> ContractClauseSpec:
    """Return the clause descriptor for a PDF/clause pair."""
    document = _find_document(documents, pdf_id)
    for clause in document.clauses:
        if clause.clause_id == clause_id:
            return clause
    msg = f"Missing clause {clause_id} in {pdf_id}"
    raise KeyError(msg)


def _addendum_pdf_id(customer: Customer) -> str:
    """Return the customer Addendum PDF identifier."""
    return f"CTR-{_doc_key(customer)}-2026-ADD.pdf"


def _addendum_contradiction(
    incident_id: str,
    customer: Customer,
    documents: tuple[ContractDocumentSpec, ...],
) -> ContractContradiction:
    """Create the stale-ERP vs signed-Addendum stoppage-cliff contradiction."""
    pdf_id = _addendum_pdf_id(customer)
    clause = _find_clause(documents, pdf_id, "7.2")
    return ContractContradiction(
        contradiction_id=f"CONTRA-{incident_id}-ADD-7.2",
        contradiction_class="stale_erp_vs_addendum_cliff",
        severity="CRITICAL",
        requires_escalation=True,
        pdf_id=pdf_id,
        doc_type="ADDENDUM",
        entity_id=customer.node_id,
        page_number=clause.page_number,
        clause_id=clause.clause_id,
        section_title=clause.section_title,
        citation_quote=clause.citation_quote,
        erp_source="erp.customers",
        erp_record_pk=customer.node_id,
        erp_facts={
            "sla_penalty_eur_per_hour": _STALE_VIP_SLA_RATE[customer.node_id],
            "stoppage_cliff_eur": 0.0,
        },
        contract_facts={
            "sla_penalty_eur_per_hour": customer.sla_penalty_eur_per_hour,
            "stoppage_cliff_eur": customer.stoppage_cliff_eur,
            "stoppage_threshold_hours": customer.stoppage_threshold_hours,
        },
    )


def _carrier_contradiction(
    incident_id: str,
    carrier: Literal["TRANSIBERIA", "IBERICARGO"],
    record_pk: str,
    documents: tuple[ContractDocumentSpec, ...],
) -> ContractContradiction:
    """Create the hidden carrier surcharge/min-lot contradiction tuple."""
    pdf_id = _carrier_pdf(carrier)
    clause = _find_clause(documents, pdf_id, "3.4")
    return ContractContradiction(
        contradiction_id=f"CONTRA-{incident_id}-TARIFF-3.4",
        contradiction_class="hidden_carrier_surcharge_min_lot_adr",
        severity="HIGH",
        requires_escalation=True,
        pdf_id=pdf_id,
        doc_type="CARRIER_TARIFF",
        entity_id=f"CARRIER-{carrier}",
        page_number=clause.page_number,
        clause_id=clause.clause_id,
        section_title=clause.section_title,
        citation_quote=clause.citation_quote,
        erp_source="erp.shipments",
        erp_record_pk=record_pk,
        erp_facts={
            "rail_surcharge_pct": 0.0,
            "rail_min_lot_tonnes": 0.0,
        },
        contract_facts=dict(clause.terms),
    )


def _adr_contradiction(
    incident_id: str,
    record_pk: str,
    documents: tuple[ContractDocumentSpec, ...],
) -> ContractContradiction:
    """Create the ADR Class 3 co-load ban contradiction tuple."""
    charter_pdf = "CTR-ADR-ESG-CHARTER-2026.pdf"
    clause = _find_clause(documents, charter_pdf, "3.1")
    return ContractContradiction(
        contradiction_id=f"CONTRA-{incident_id}-ADR-3.1",
        contradiction_class="hidden_carrier_surcharge_min_lot_adr",
        severity="HIGH",
        requires_escalation=True,
        pdf_id=charter_pdf,
        doc_type="ADR_ESG_CHARTER",
        entity_id="CHARTER-IBERIA",
        page_number=clause.page_number,
        clause_id=clause.clause_id,
        section_title=clause.section_title,
        citation_quote=clause.citation_quote,
        erp_source="erp.shipments",
        erp_record_pk=record_pk,
        erp_facts={"adr_segregation_enforced": False},
        contract_facts=dict(clause.terms),
    )


def _scope3_contradiction(
    incident_id: str,
    record_pk: str,
    documents: tuple[ContractDocumentSpec, ...],
) -> ContractContradiction:
    """Create the Scope 3 carbon excess penalty contradiction tuple."""
    charter_pdf = "CTR-ADR-ESG-CHARTER-2026.pdf"
    clause = _find_clause(documents, charter_pdf, "4.2")
    return ContractContradiction(
        contradiction_id=f"CONTRA-{incident_id}-ESG-4.2",
        contradiction_class="scope3_carbon_excess_penalty",
        severity="MEDIUM",
        requires_escalation=False,
        pdf_id=charter_pdf,
        doc_type="ADR_ESG_CHARTER",
        entity_id="CHARTER-IBERIA",
        page_number=clause.page_number,
        clause_id=clause.clause_id,
        section_title=clause.section_title,
        citation_quote=clause.citation_quote,
        erp_source="erp.shipments",
        erp_record_pk=record_pk,
        erp_facts={"scope3_carbon_penalty_eur_per_tco2e": 0.0},
        contract_facts=dict(clause.terms),
    )


def _fm_contradiction(
    incident_id: str,
    customer: Customer,
    clause: ContractClauseSpec,
    check: ForceMajeureCheck,
) -> ContractContradiction:
    """Create the Force-Majeure-eligible contradiction tuple."""
    return ContractContradiction(
        contradiction_id=f"CONTRA-{incident_id}-FM-11.3",
        contradiction_class="force_majeure_eligibility",
        severity="HIGH",
        requires_escalation=True,
        pdf_id=_addendum_pdf_id(customer),
        doc_type="ADDENDUM",
        entity_id=customer.node_id,
        page_number=clause.page_number,
        clause_id=clause.clause_id,
        section_title=clause.section_title,
        citation_quote=clause.citation_quote,
        erp_source="erp.execution_ledger",
        erp_record_pk=customer.node_id,
        erp_facts={"force_majeure_acknowledged": False},
        contract_facts={
            **clause.terms,
            "telemetry_verified": check.eligible,
            "telemetry_sha256": check.telemetry_sha256,
        },
    )


def _fm_check(
    incident_id: str,
    customer: Customer,
    clause: ContractClauseSpec,
    observation: TelemetryObservation,
    eligible: bool,
    notice_window_hours: int = 12,
    threshold_wave_m: float = 3.5,
    min_duration_hours: int = 6,
    wind_gust_threshold_kmh: float = 90.0,
) -> ForceMajeureCheck:
    """Build a deterministic Force Majeure threshold check."""
    return ForceMajeureCheck(
        check_id=f"FM-{incident_id}-11.3",
        pdf_id=_addendum_pdf_id(customer),
        clause_id=clause.clause_id,
        entity_id=customer.node_id,
        trigger_feed="open_meteo_marine",
        threshold_wave_m=threshold_wave_m,
        observed_wave_m=observation.observed_value,
        min_duration_hours=min_duration_hours,
        wind_gust_threshold_kmh=wind_gust_threshold_kmh,
        comparator=">",
        notice_window_hours=notice_window_hours,
        eligible=eligible,
        observation=observation,
        telemetry_sha256=_telemetry_digest(observation),
    )


def _wave_observation(
    seed: int,
    incident_id: str,
    node_id: str,
    observed_value: float,
) -> TelemetryObservation:
    """Create a deterministic Open-Meteo marine observation payload."""
    rng = _derive_rng(seed, "telemetry-time", incident_id)
    observed_at = BASE_TIME + timedelta(minutes=15 * rng.randrange(0, 5))
    return TelemetryObservation(
        feed="open_meteo_marine",
        node_id=node_id,
        metric="wave_height_m",
        unit="m",
        observed_value=observed_value,
        observed_at=observed_at,
    )


def _unlock_move(
    incident_id: str,
    move_type: _MoveType,
    pdf_id: str,
    document: ContractDocumentSpec,
    clause: ContractClauseSpec,
    fee_eur: float,
    gross_savings_eur: float,
    telemetry_sha256: str | None = None,
) -> UnlockMoveSpec:
    """Create a contract-grounded Unlock Move label with reference ROI."""
    if document.doc_type == "MSA":
        msg = "An Unlock Move cannot cite a base MSA document"
        raise ValueError(msg)
    net_roi = round(gross_savings_eur - fee_eur, 2)
    return UnlockMoveSpec(
        unlock_id=f"UNLOCK-{incident_id}-{move_type}",
        move_type=move_type,
        pdf_id=pdf_id,
        doc_type=document.doc_type,
        clause_id=clause.clause_id,
        page_number=clause.page_number,
        entity_id=document.entity_id,
        fee_eur=fee_eur,
        reference_gross_savings_eur=round(gross_savings_eur, 2),
        reference_net_roi_eur=net_roi,
        expected_positive_roi=net_roi > 0.0,
        requires_telemetry=telemetry_sha256 is not None,
        telemetry_sha256=telemetry_sha256,
    )


def _numeric_term(clause: ContractClauseSpec, term: str) -> float:
    """Return a validated numeric term from a contract clause."""
    value = clause.terms.get(term)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        msg = f"Clause {clause.clause_id} lacks numeric term {term!r}"
        raise ValueError(msg)
    return float(value)


def _carrier_for_index(index: int) -> Literal["TRANSIBERIA", "IBERICARGO"]:
    """Alternate synthetic carriers deterministically across incidents."""
    return "TRANSIBERIA" if index % 2 == 1 else "IBERICARGO"


def _carrier_pdf(carrier: Literal["TRANSIBERIA", "IBERICARGO"]) -> str:
    """Return the carrier tariff PDF id for a synthetic carrier token."""
    return f"CTR-{carrier}.pdf"


def _affected_order_ids(
    index: _BaselineIndex,
    *,
    disrupted_nodes: tuple[str, ...] = (),
    disrupted_edges: tuple[str, ...] = (),
    disrupted_modes: tuple[TransportMode, ...] = (),
    start_bucket: int = 0,
    end_bucket: int = BUCKET_COUNT,
) -> tuple[str, ...]:
    """Return sorted orders whose planned route touches the disruption window."""
    node_set = set(disrupted_nodes)
    edge_set = set(disrupted_edges)
    mode_set = set(disrupted_modes)
    matched: list[str] = []
    for order_id in sorted(index.orders):
        bucket = index.order_buckets[order_id]
        if not start_bucket <= bucket < end_bucket:
            continue
        route = index.routes[order_id]
        exposed = False
        for shipment in route:
            edge_id = (
                f"EDGE-{shipment.origin_node_id}-"
                f"{shipment.destination_node_id}-{shipment.mode}"
            )
            if (
                shipment.origin_node_id in node_set
                or shipment.destination_node_id in node_set
                or edge_id in edge_set
                or shipment.mode in mode_set
            ):
                exposed = True
                break
        if exposed:
            matched.append(order_id)
    return tuple(matched)


def _bucket_end(start_bucket: int, duration_hours: int) -> int:
    """Return the exclusive end bucket clipped to the 72 h horizon."""
    return min(BUCKET_COUNT, start_bucket + duration_hours // BUCKET_HOURS)


def _build_cascade(
    index: _BaselineIndex,
    affected_ids: tuple[str, ...],
    *,
    start_bucket: int,
    end_bucket: int,
    capacity_loss_pct: float,
    vip_cliff_buckets: dict[str, int],
) -> tuple[CascadeBucketLabel, ...]:
    """Build 12 exact six-hour cascade exposure buckets over T+0..T+72h."""
    by_bucket: dict[int, list[str]] = defaultdict(list)
    for order_id in affected_ids:
        by_bucket[index.order_buckets[order_id]].append(order_id)
    labels: list[CascadeBucketLabel] = []
    for bucket in range(BUCKET_COUNT):
        active = start_bucket <= bucket < end_bucket
        exposed_orders = tuple(sorted(by_bucket.get(bucket, ()))) if active else ()
        uncovered = round(
            sum(index.orders[order_id].quantity_t for order_id in exposed_orders)
            * capacity_loss_pct
            / 100.0,
            3,
        )
        cliff_vips = tuple(
            sorted(
                vip
                for vip, cliff_bucket in vip_cliff_buckets.items()
                if cliff_bucket <= bucket
            )
        )
        labels.append(
            CascadeBucketLabel(
                bucket_index=bucket,
                bucket_start_hour=bucket * BUCKET_HOURS,
                active_disruption=active,
                exposed_order_ids=exposed_orders,
                uncovered_demand_t=uncovered,
                cliff_triggered_vip_ids=cliff_vips,
            )
        )
    return tuple(labels)


def _build_vip_cliffs(
    index: _BaselineIndex,
    affected_vip_ids: tuple[str, ...],
    *,
    start_bucket: int,
    hub_depletion_hours: dict[str, float],
) -> dict[str, int]:
    """Compute VIP stoppage-cliff buckets from threshold and hub buffer stock."""
    network = index.network
    stockout_onset_hour = (
        min(hub_depletion_hours.values()) if hub_depletion_hours else 0.0
    )
    cliffs: dict[str, int] = {}
    for vip_id in affected_vip_ids:
        customer = network.node_by_id[vip_id]
        if not isinstance(customer, Customer):
            continue
        raw_hour = max(
            start_bucket * BUCKET_HOURS + customer.stoppage_threshold_hours,
            stockout_onset_hour,
        )
        cliff_bucket = min(BUCKET_COUNT, math.ceil(raw_hour / BUCKET_HOURS))
        cliffs[vip_id] = cliff_bucket
    return cliffs


def _hub_depletion_hours(
    index: _BaselineIndex, affected_ids: tuple[str, ...]
) -> dict[str, float]:
    """Derive hub buffer depletion hours from emitted inventory and daily flow."""
    touched_skus: dict[str, set[str]] = defaultdict(set)
    for order_id in affected_ids:
        order = index.orders[order_id]
        for shipment in index.routes[order_id]:
            if shipment.destination_node_id.startswith("HUB-"):
                touched_skus[shipment.destination_node_id].add(order.sku_id)
    inventory_by_key = {
        (row.node_id, row.sku_id): row.quantity_t for row in index.inventory
    }
    result: dict[str, float] = {}
    for hub_id in sorted(touched_skus):
        hours: list[float] = []
        for sku_id in sorted(touched_skus[hub_id]):
            stock = inventory_by_key.get((hub_id, sku_id), 0.0)
            daily_flow = index.hub_sku_daily.get((hub_id, sku_id), 0.0)
            if daily_flow <= 0.0:
                hours.append(0.0)
            else:
                hours.append(round(stock / daily_flow * 24.0, 1))
        result[hub_id] = min(hours)
    return result


def _transport_mode(value: str) -> TransportMode:
    """Validate and return a transport mode literal from a constraint target."""
    if value == "TRUCK":
        return "TRUCK"
    if value == "RAIL":
        return "RAIL"
    if value == "SEA":
        return "SEA"
    msg = f"Unknown operator mode constraint target {value!r}"
    raise ValueError(msg)


def _constraint_bans(
    operator_constraints: tuple[OperatorConstraintSpec, ...],
    active_ids: frozenset[str],
) -> tuple[set[str], set[str], set[str]]:
    """Resolve active operator constraints into banned nodes, edges and modes."""
    banned_nodes: set[str] = set()
    banned_edges: set[str] = set()
    banned_modes: set[str] = set()
    for constraint in operator_constraints:
        if constraint.constraint_id not in active_ids:
            continue
        if constraint.kind == "ban_node":
            banned_nodes.add(constraint.target_id)
        elif constraint.kind == "ban_edge":
            banned_edges.add(constraint.target_id)
        else:
            banned_modes.add(_transport_mode(constraint.target_id))
    return banned_nodes, banned_edges, banned_modes


class _FlowEdge:
    """Residual edge used by the deterministic Dinic feasibility max-flow."""

    __slots__ = ("cap", "original_cap", "rev", "to")

    def __init__(self, to: int, rev: int, cap: float, original_cap: float) -> None:
        self.to = to
        self.rev = rev
        self.cap = cap
        self.original_cap = original_cap


class _DinicFlow:
    """Small deterministic Dinic max-flow solver for feasibility checks."""

    def __init__(self, size: int) -> None:
        self._graph: list[list[_FlowEdge]] = [[] for _ in range(size)]

    def add_edge(self, source: int, target: int, cap: float) -> _FlowEdge:
        """Add a directed capacity edge and return its forward residual edge."""
        forward = _FlowEdge(target, len(self._graph[target]), cap, cap)
        backward = _FlowEdge(source, len(self._graph[source]), 0.0, 0.0)
        self._graph[source].append(forward)
        self._graph[target].append(backward)
        return forward

    def _dfs(
        self,
        node: int,
        sink: int,
        limit: float,
        level: list[int],
        cursor: list[int],
    ) -> float:
        """Push one augmenting flow path in the level graph."""
        if node == sink:
            return limit
        adjacency = self._graph[node]
        while cursor[node] < len(adjacency):
            edge = adjacency[cursor[node]]
            if edge.cap > 1e-9 and level[edge.to] == level[node] + 1:
                pushed = self._dfs(
                    edge.to,
                    sink,
                    min(limit, edge.cap),
                    level,
                    cursor,
                )
                if pushed > 1e-9:
                    edge.cap -= pushed
                    self._graph[edge.to][edge.rev].cap += pushed
                    return pushed
            cursor[node] += 1
        return 0.0

    def max_flow(self, source: int, sink: int) -> float:
        """Compute maximum source-to-sink flow with floating capacities."""
        total = 0.0
        size = len(self._graph)
        while True:
            level = [-1] * size
            level[source] = 0
            queue: deque[int] = deque([source])
            while queue:
                node = queue.popleft()
                for edge in self._graph[node]:
                    if edge.cap > 1e-9 and level[edge.to] < 0:
                        level[edge.to] = level[node] + 1
                        queue.append(edge.to)
            if level[sink] < 0:
                break
            cursor = [0] * size
            while True:
                pushed = self._dfs(source, sink, math.inf, level, cursor)
                if pushed <= 1e-9:
                    break
                total += pushed
        return total


def _bucket_unserved(
    index: _BaselineIndex,
    *,
    bucket: int,
    active_disruption: bool,
    disrupted_nodes: tuple[str, ...],
    disrupted_edges: tuple[str, ...],
    disrupted_modes: tuple[TransportMode, ...],
    banned_nodes: set[str],
    banned_edges: set[str],
    banned_modes: set[str],
    demand_by_customer: dict[str, float],
) -> dict[str, float]:
    """Return unserved tonnage per customer for one bucket under constraints."""
    network = index.network
    node_ids = [node.node_id for node in network.nodes]
    node_index = {node_id: idx for idx, node_id in enumerate(node_ids)}
    source = len(node_ids)
    sink = source + 1
    flow = _DinicFlow(sink + 1)
    total_demand = sum(demand_by_customer.values())
    if total_demand <= 0.0:
        return {}
    disrupted_node_set = set(disrupted_nodes) if active_disruption else set()
    disrupted_edge_set = set(disrupted_edges) if active_disruption else set()
    disrupted_mode_set = set(disrupted_modes) if active_disruption else set()

    for terminal in network.terminals:
        if terminal.node_id in banned_nodes or terminal.node_id in disrupted_node_set:
            continue
        flow.add_edge(
            source,
            node_index[terminal.node_id],
            total_demand * _TERMINAL_DEMAND_SHARE_CAP,
        )

    bucket_share = BUCKET_HOURS / 24.0
    for edge in network.edges:
        if (
            edge.source_node_id in banned_nodes
            or edge.target_node_id in banned_nodes
            or edge.edge_id in banned_edges
            or edge.mode in banned_modes
            or (
                active_disruption
                and (
                    edge.source_node_id in disrupted_node_set
                    or edge.target_node_id in disrupted_node_set
                    or edge.edge_id in disrupted_edge_set
                    or edge.mode in disrupted_mode_set
                )
            )
        ):
            continue
        flow.add_edge(
            node_index[edge.source_node_id],
            node_index[edge.target_node_id],
            edge.capacity_t_per_day * bucket_share,
        )

    sink_edges: dict[str, tuple[_FlowEdge, float]] = {}
    for customer in network.customers:
        demand = demand_by_customer.get(customer.node_id, 0.0)
        if demand <= 0.0:
            continue
        if customer.node_id in banned_nodes:
            continue
        sink_edge = flow.add_edge(node_index[customer.node_id], sink, demand)
        sink_edges[customer.node_id] = (sink_edge, demand)

    flow.max_flow(source, sink)
    unserved: dict[str, float] = {}
    for customer_id, demand in demand_by_customer.items():
        if demand <= 0.0:
            continue
        if customer_id in sink_edges:
            delivered_edge, _ = sink_edges[customer_id]
            delivered = delivered_edge.original_cap - delivered_edge.cap
        else:
            delivered = 0.0
        gap = round(demand - delivered, 6)
        if gap > 1e-4:
            unserved[customer_id] = gap
    return unserved


def _demand_by_bucket(
    index: _BaselineIndex,
) -> list[dict[str, float]]:
    """Build per-bucket customer demand maps from baseline orders."""
    buckets: list[dict[str, float]] = [defaultdict(float) for _ in range(BUCKET_COUNT)]
    for order_id, order in index.orders.items():
        bucket = index.order_buckets[order_id]
        buckets[bucket][order.customer_id] += order.quantity_t
    return buckets


def _constraint_set_feasible(
    index: _BaselineIndex,
    *,
    disruption_id: str,
    start_bucket: int,
    end_bucket: int,
    disrupted_nodes: tuple[str, ...],
    disrupted_edges: tuple[str, ...],
    disrupted_modes: tuple[TransportMode, ...],
    operator_constraints: tuple[OperatorConstraintSpec, ...],
    active_ids: frozenset[str],
) -> bool:
    """Check period-by-period capacity feasibility under active constraints."""
    banned_nodes, banned_edges, banned_modes = _constraint_bans(
        operator_constraints, active_ids
    )
    demand_buckets = _demand_by_bucket(index)
    disruption_active = disruption_id in active_ids
    for bucket in range(BUCKET_COUNT):
        unserved = _bucket_unserved(
            index,
            bucket=bucket,
            active_disruption=disruption_active and start_bucket <= bucket < end_bucket,
            disrupted_nodes=disrupted_nodes,
            disrupted_edges=disrupted_edges,
            disrupted_modes=disrupted_modes,
            banned_nodes=banned_nodes,
            banned_edges=banned_edges,
            banned_modes=banned_modes,
            demand_by_customer=demand_buckets[bucket],
        )
        if unserved:
            return False
    return True


def _shortfall_from_unserved(
    index: _BaselineIndex,
    unserved_by_bucket: dict[int, dict[str, float]],
) -> dict[str, dict[str, float]]:
    """Allocate unserved customer tonnage to SKU and T+NNh bucket cells."""
    totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    orders_by_customer_bucket: dict[tuple[int, str], list[ErpOrderRow]] = defaultdict(
        list
    )
    for order_id, order in index.orders.items():
        bucket = index.order_buckets[order_id]
        orders_by_customer_bucket[(bucket, order.customer_id)].append(order)
    for bucket, unserved in sorted(unserved_by_bucket.items()):
        for customer_id, gap in sorted(unserved.items()):
            orders = sorted(
                orders_by_customer_bucket.get((bucket, customer_id), []),
                key=lambda item: item.order_id,
            )
            total_qty = sum(order.quantity_t for order in orders)
            if not orders or total_qty <= 0.0:
                continue
            shortfall = min(gap, total_qty)
            allocations = [
                round(shortfall * order.quantity_t / total_qty, 3) for order in orders
            ]
            remainder = round(shortfall - sum(allocations), 3)
            allocations[-1] = round(allocations[-1] + remainder, 3)
            bucket_key = f"T+{bucket * BUCKET_HOURS:02d}h"
            for order, amount in zip(orders, allocations, strict=True):
                if amount > 0.0:
                    totals[order.sku_id][bucket_key] += amount
    result: dict[str, dict[str, float]] = {}
    for sku_id in sorted(totals):
        result[sku_id] = {
            bucket_key: round(value, 3)
            for bucket_key, value in sorted(totals[sku_id].items())
            if value > 0.0
        }
    return result


def _feasibility_labels(
    index: _BaselineIndex,
    *,
    incident_id: str,
    start_bucket: int,
    end_bucket: int,
    disrupted_nodes: tuple[str, ...],
    disrupted_edges: tuple[str, ...],
    disrupted_modes: tuple[TransportMode, ...],
    operator_constraints: tuple[OperatorConstraintSpec, ...],
) -> tuple[bool, tuple[str, ...], dict[str, dict[str, float]]]:
    """Compute status, irreducible IIS and shortfall from network feasibility."""
    disruption_id = f"DISRUPTION-{incident_id}"
    all_ids = (disruption_id, *(item.constraint_id for item in operator_constraints))

    def feasible(ids: tuple[str, ...]) -> bool:
        return _constraint_set_feasible(
            index,
            disruption_id=disruption_id,
            start_bucket=start_bucket,
            end_bucket=end_bucket,
            disrupted_nodes=disrupted_nodes,
            disrupted_edges=disrupted_edges,
            disrupted_modes=disrupted_modes,
            operator_constraints=operator_constraints,
            active_ids=frozenset(ids),
        )

    if feasible(all_ids):
        return False, (), {}
    kept = list(all_ids)
    for candidate in all_ids:
        trial = tuple(item for item in kept if item != candidate)
        if not feasible(trial):
            kept = list(trial)
    iis_ids = tuple(sorted(kept))
    full_ids = frozenset(all_ids)
    banned_nodes, banned_edges, banned_modes = _constraint_bans(
        operator_constraints, full_ids
    )
    demand_buckets = _demand_by_bucket(index)
    unserved_buckets: dict[int, dict[str, float]] = {}
    for bucket in range(BUCKET_COUNT):
        unserved = _bucket_unserved(
            index,
            bucket=bucket,
            active_disruption=start_bucket <= bucket < end_bucket,
            disrupted_nodes=disrupted_nodes,
            disrupted_edges=disrupted_edges,
            disrupted_modes=disrupted_modes,
            banned_nodes=banned_nodes,
            banned_edges=banned_edges,
            banned_modes=banned_modes,
            demand_by_customer=demand_buckets[bucket],
        )
        if unserved:
            unserved_buckets[bucket] = unserved
    return True, iis_ids, _shortfall_from_unserved(index, unserved_buckets)


def _reference_gross_savings(
    index: _BaselineIndex, affected_orders: tuple[str, ...]
) -> float:
    """Derive a deterministic reference savings estimate from baseline exposure."""
    network = index.network
    total = 0.0
    seen_vips: set[str] = set()
    for order_id in sorted(affected_orders):
        order = index.orders[order_id]
        customer = network.node_by_id[order.customer_id]
        if (
            isinstance(customer, Customer)
            and customer.tier == "VIP"
            and customer.node_id not in seen_vips
        ):
            seen_vips.add(customer.node_id)
            total += (
                customer.stoppage_cliff_eur + customer.sla_penalty_eur_per_hour * 12.0
            )
        for leg in index.routes[order_id]:
            edge_id = f"EDGE-{leg.origin_node_id}-{leg.destination_node_id}-{leg.mode}"
            edge = network.edge_by_id.get(edge_id)
            if edge is not None:
                total += order.quantity_t * edge.cost_eur_per_tonne
    return round(total, 2)


def _scope3_tradeoff(
    network: IberianNetwork, preferred_terminal: str | None = None
) -> Scope3TradeoffLabel:
    """Build the exact TRUCK vs RAIL Scope 3 label on a shared corridor."""
    pair_edges: dict[tuple[str, str], dict[TransportMode, NetworkEdge]] = defaultdict(
        dict
    )
    for edge in network.edges:
        pair_edges[(edge.source_node_id, edge.target_node_id)][edge.mode] = edge
    candidates = sorted(
        (pair, modes)
        for pair, modes in pair_edges.items()
        if "TRUCK" in modes
        and "RAIL" in modes
        and pair[0].startswith("TERM-")
        and pair[1].startswith("HUB-")
    )
    if not candidates:
        candidates = sorted(
            (pair, modes)
            for pair, modes in pair_edges.items()
            if "TRUCK" in modes and "RAIL" in modes
        )
    chosen: tuple[tuple[str, str], dict[TransportMode, NetworkEdge]] | None = None
    if preferred_terminal is not None:
        for pair, modes in candidates:
            if pair[0] == preferred_terminal:
                chosen = (pair, modes)
                break
    if chosen is None:
        chosen = candidates[0]
    (source_id, target_id), modes = chosen
    truck = modes["TRUCK"]
    rail = modes["RAIL"]
    saving_pct = round(
        (truck.co2_kg_per_tonne - rail.co2_kg_per_tonne)
        / truck.co2_kg_per_tonne
        * 100.0,
        2,
    )
    return Scope3TradeoffLabel(
        corridor_source_node_id=source_id,
        corridor_target_node_id=target_id,
        truck_distance_km=truck.distance_km,
        truck_transit_hours=truck.transit_hours,
        truck_cost_eur_per_tonne=truck.cost_eur_per_tonne,
        truck_co2_kg_per_tonne=truck.co2_kg_per_tonne,
        rail_distance_km=rail.distance_km,
        rail_transit_hours=rail.transit_hours,
        rail_cost_eur_per_tonne=rail.cost_eur_per_tonne,
        rail_co2_kg_per_tonne=rail.co2_kg_per_tonne,
        rail_min_lot_tonnes=rail.min_lot_tonnes or 0.0,
        rail_co2_saving_pct=saving_pct,
    )


def _build_schema_faults(
    seed: int,
    incident_id: str,
    canonical_s3: bool,
    index: _BaselineIndex,
    affected_ids: tuple[str, ...],
) -> SchemaFaultLabel:
    """Build exact schema-drift, corruption and quarantine expectations."""
    rng = _derive_rng(seed, "schema-fault", incident_id)
    ordered_affected = sorted(affected_ids)
    fallback_orders = sorted(index.orders)
    affected_orders = ordered_affected or fallback_orders
    order_a = affected_orders[0]
    order_b = affected_orders[1] if len(affected_orders) > 1 else order_a
    shipment_ids = sorted(
        shipment.shipment_id
        for order_id in (order_a, order_b)
        for shipment in index.routes[order_id]
    )
    shipment_a = shipment_ids[0] if shipment_ids else f"SHP-{order_a}-L1"
    shipment_b = shipment_ids[-1] if shipment_ids else f"SHP-{order_b}-L1"

    if canonical_s3:
        negative_node = "TERM-PUE"
        negative_sku = "PP-HOMO-25"
        negative_tons = -450.0
        valid_promoted = 12
        avoided_eur = 184_200.0
        malformed_prefix = "DGT-XML-MALFORMED"
    else:
        negative_node = rng.choice(
            ("TERM-PUE", "TERM-HUE", "TERM-BIL", "TERM-CAR", "TERM-TAR")
        )
        negative_sku = rng.choice(("PP-HOMO-25", "HDPE-BLOW-10", "ADD-LUB-40"))
        negative_tons = -round(rng.uniform(120.0, 650.0), 1)
        valid_promoted = rng.randrange(6, 15)
        avoided_eur = round(rng.uniform(80_000.0, 210_000.0), 2)
        malformed_prefix = f"DGT-{incident_id}-MALFORMED"

    reserved_sku = next(
        sku_id
        for sku_id in ("ADD-LUB-40", "HDPE-BLOW-10", "PP-HOMO-25")
        if sku_id != negative_sku
    )
    corrupt_records = (
        QuarantineRecordSpec(
            record_pk=f"{negative_node}:{negative_sku}",
            source_table="inventory",
            rejection_rule="negative_stock",
            detail=f"quantity_t={negative_tons} t is below zero",
            corrupt_value=negative_tons,
        ),
        QuarantineRecordSpec(
            record_pk=order_a,
            source_table="orders",
            rejection_rule="duplicate_primary_key",
            detail="duplicate order_id in Bronze recount dump",
        ),
        QuarantineRecordSpec(
            record_pk=f"{order_b}:NULL_CUSTOMER",
            source_table="orders",
            rejection_rule="null_required_field",
            detail="customer_id is NULL",
        ),
        QuarantineRecordSpec(
            record_pk=shipment_a,
            source_table="shipments",
            rejection_rule="invalid_enum_mode",
            detail="mode='AIR' is not in (TRUCK, RAIL, SEA)",
        ),
        QuarantineRecordSpec(
            record_pk=f"{negative_node}:{reserved_sku}",
            source_table="inventory",
            rejection_rule="negative_reserved",
            detail="reserved_t is negative",
            corrupt_value=-round(rng.uniform(5.0, 40.0), 1),
        ),
        QuarantineRecordSpec(
            record_pk=shipment_b,
            source_table="shipments",
            rejection_rule="eta_before_depart",
            detail="eta_at precedes depart_at",
        ),
    )
    malformed_xml = (
        MalformedXmlSpec(
            record_pk=f"{malformed_prefix}-001",
            rejection_rule="malformed_xml_unclosed_element",
            detail="DATEX II <sit> element is not closed",
        ),
        MalformedXmlSpec(
            record_pk=f"{malformed_prefix}-002",
            rejection_rule="missing_coordinates",
            detail="DATEX II incident lacks latitude/longitude",
        ),
    )
    impact = CounterfactualImpact(
        would_trigger_phantom_infeasible=True,
        phantom_shortfall_tonnes=abs(negative_tons),
        prevented_misallocation_eur=avoided_eur,
        corrupt_row_count=len(corrupt_records),
        malformed_xml_count=len(malformed_xml),
        expected_quarantined_total=len(corrupt_records) + len(malformed_xml),
    )
    return SchemaFaultLabel(
        schema_drift_from="delay_mins",
        schema_drift_to="eta_slip_minutes",
        schema_drift_valid_promoted_count=valid_promoted,
        corrupt_records=corrupt_records,
        malformed_dgt_xml_records=malformed_xml,
        counterfactual_impact=impact,
    )


def _operator_constraints_for_index(
    index: int,
) -> tuple[tuple[OperatorConstraintSpec, ...], str]:
    """Return deterministic Time-Travel constraints and NL command per index."""
    # Explicit table keeps S4 (index 1) command byte-exact with docs/01.
    definitions: tuple[
        tuple[
            int,
            tuple[tuple[Literal["ban_node", "ban_mode", "ban_edge"], str], ...],
            str,
        ],
        ...,
    ] = (
        (
            1,
            (("ban_node", "TERM-PUE"), ("ban_mode", "RAIL")),
            "No uses Puertollano ni transporte por ferrocarril",
        ),
        (
            2,
            (("ban_node", "HUB-VAL"), ("ban_mode", "RAIL")),
            "No uses el almacen de Valencia ni transporte por ferrocarril",
        ),
        (
            3,
            (("ban_node", "TERM-BIL"), ("ban_mode", "SEA")),
            "No uses Bilbao ni cabotaje maritimo",
        ),
        (
            4,
            (("ban_node", "HUB-MAD"), ("ban_mode", "TRUCK")),
            "No uses el almacen de Madrid ni transporte por carretera",
        ),
        (
            5,
            (("ban_node", "TERM-PUE"), ("ban_node", "HUB-VAL")),
            "No uses Puertollano ni el almacen de Valencia",
        ),
        (
            6,
            (("ban_node", "TERM-HUE"), ("ban_mode", "TRUCK")),
            "No uses Huelva ni transporte por carretera",
        ),
        (
            7,
            (("ban_node", "TERM-CAR"), ("ban_mode", "SEA")),
            "No uses Cartagena ni cabotaje maritimo",
        ),
        (
            8,
            (("ban_node", "TERM-TAR"), ("ban_mode", "RAIL")),
            "No uses Tarragona ni transporte por ferrocarril",
        ),
        (
            9,
            (("ban_node", "HUB-ZAR"), ("ban_mode", "TRUCK")),
            "No uses el almacen de Zaragoza ni transporte por carretera",
        ),
    )
    _, entries, command = next(item for item in definitions if item[0] == index)
    constraints = tuple(
        OperatorConstraintSpec(
            constraint_id=(
                f"OP-BAN-NODE-{target}"
                if kind == "ban_node"
                else f"OP-BAN-MODE-{target}"
            ),
            kind=kind,
            target_id=target,
            nl_text=nl_part,
        )
        for (kind, target), nl_part in zip(
            entries, command.split(" ni ", maxsplit=1), strict=True
        )
    )
    return constraints, command


def _select_target_vip(
    index: _BaselineIndex, affected_vip_ids: tuple[str, ...]
) -> Customer:
    """Pick a deterministic affected VIP customer for contract traps."""
    if not affected_vip_ids:
        msg = "Incident has no affected VIP; check target selection"
        raise ValueError(msg)
    node = index.network.node_by_id[affected_vip_ids[0]]
    if not isinstance(node, Customer):
        msg = f"Expected customer for {affected_vip_ids[0]}"
        raise TypeError(msg)
    return node


def _build_incident_bundle(
    seed: int,
    family: IncidentFamily,
    family_index: int,
    network: IberianNetwork,
    index: _BaselineIndex,
    documents: tuple[ContractDocumentSpec, ...],
) -> tuple[IncidentSpec, IncidentGroundTruth]:
    """Construct one incident payload and its exact ground-truth labels."""
    incident_id = f"INC-F{FAMILY_ORDER.index(family) + 1}-{family_index:02d}"
    split = SplitName.DEV if family_index <= 6 else SplitName.GOLDEN
    rng = _derive_rng(seed, "incident", family.value, str(family_index))
    scenario_code: str | None = None

    disrupted_nodes: tuple[str, ...] = ()
    disrupted_edges: tuple[str, ...] = ()
    disrupted_modes: tuple[TransportMode, ...] = ()
    operator_constraints: tuple[OperatorConstraintSpec, ...] = ()
    telemetry_observations: tuple[TelemetryObservation, ...] = ()
    contradictions: list[ContractContradiction] = []
    fm_checks: list[ForceMajeureCheck] = []
    unlock_moves: list[UnlockMoveSpec] = []
    scope3: Scope3TradeoffLabel | None = None
    schema_faults: SchemaFaultLabel | None = None
    time_travel: TimeTravelLabel | None = None
    feature_tags: list[str] = []
    start_bucket = 0
    duration_hours = 72
    capacity_loss_pct = 100.0
    severity: Literal["low", "medium", "high", "critical"] = "high"
    title = ""
    description = ""
    expected_infeasible: bool | None = None
    canonical_s3 = False
    preferred_terminal: str | None = None

    if family == IncidentFamily.TERMINAL_CASCADE:
        plan = (
            ("TERM-CAR", 72, 100.0),
            ("TERM-TAR", 48, 100.0),
            ("TERM-HUE", 72, 100.0),
            ("TERM-PUE", 48, 100.0),
            ("TERM-BIL", 72, 100.0),
            ("TERM-CAR", 48, 80.0),
            ("TERM-TAR", 72, 100.0),
            ("TERM-HUE", 48, 100.0),
            ("TERM-BIL", 48, 70.0),
        )
        target_terminal, duration_hours, capacity_loss_pct = plan[family_index - 1]
        if family_index == 2:
            target_terminal = "TERM-ALG"
            duration_hours = 72
            capacity_loss_pct = 100.0
            scenario_code = "S8"
        disrupted_nodes = (target_terminal,)
        severity = "critical" if family_index == 1 else "high"
        preferred_terminal = target_terminal
        title = f"72h cascade: {target_terminal} outage ({duration_hours}h)"
        description = (
            f"Multi-period outage at {target_terminal} drains hub buffers and "
            "pushes affected VIP accounts toward furnace-restart cliffs."
        )
        feature_tags.extend(("cascade_72h", "vip_stoppage_cliff"))
        if family_index == 1:
            scenario_code = "S1"
        elif family_index == 2:
            title = "Refinery outage: Algeciras 72h supply loss"
            description = (
                "Refinery outage at TERM-ALG drains Sevilla and Extremadura hub "
                "buffers and pushes southern VIP accounts toward stoppage cliffs."
            )
            feature_tags.append("refinery_outage")

    elif family == IncidentFamily.STORM_ADR_SCOPE3:
        terminals = (
            "TERM-TAR",
            "TERM-CAR",
            "TERM-HUE",
            "TERM-TAR",
            "TERM-BIL",
            "TERM-PUE",
            "TERM-CAR",
            "TERM-TAR",
            "TERM-BIL",
        )
        durations = (72, 48, 72, 48, 72, 48, 72, 48, 72)
        target_terminal = terminals[family_index - 1]
        duration_hours = durations[family_index - 1]
        if family_index == 2:
            target_terminal = "TERM-SIN"
            duration_hours = 48
            scenario_code = "S6"
        elif family_index == 3:
            target_terminal = "TERM-POR"
            duration_hours = 72
            scenario_code = "S7"
        disrupted_nodes = (target_terminal,)
        disrupted_modes = ("SEA",)
        capacity_loss_pct = 100.0
        preferred_terminal = target_terminal
        severity = "high"
        title = f"Storm + ADR/Scope 3: {target_terminal} strike and SEA closure"
        description = (
            "Marine storm closes coastal cabotage while a terminal strike "
            "collides with ADR Class 3 segregation and the rail-vs-road Scope 3 trade-off."
        )
        feature_tags.extend(("storm_sea_closure", "adr_class3", "scope3_tradeoff"))
        if family_index == 1:
            scenario_code = "S2"
        elif family_index == 2:
            title = "Port strike: Sines terminal blockade (48h)"
            description = (
                "Port strike blocks Sines terminal throughput while Atlantic "
                "cabotage closes; contracts and ADR segregation constrain recovery."
            )
            feature_tags.append("port_strike")
        elif family_index == 3:
            title = "Atlantic storm: Porto/Leixoes landfall and SEA closure"
            description = (
                "Atlantic storm hits Porto and closes northern cabotage; "
                "Open-Meteo marine wave telemetry drives Force Majeure eligibility."
            )
            feature_tags.append("atlantic_storm")

    elif family == IncidentFamily.MULTIDOC_FORCE_MAJEURE:
        targets = (
            "TERM-BIL",
            "TERM-TAR",
            "TERM-CAR",
            "TERM-HUE",
            "TERM-PUE",
            "HUB-MAD",
            "TERM-BIL",
            "TERM-TAR",
            "HUB-VAL",
        )
        target = targets[family_index - 1]
        disrupted_nodes = (target,)
        duration_hours = 48 if family_index % 2 == 1 else 72
        capacity_loss_pct = 100.0 if family_index % 2 == 1 else 65.0
        preferred_terminal = target if target.startswith("TERM-") else None
        severity = "critical" if family_index == 1 else "high"
        title = f"Multi-document trap + Force Majeure: {target} delay"
        description = (
            "Stale ERP clauses conflict with signed Addenda, carrier tariffs and "
            "the ADR/ESG charter; telemetry decides whether Force Majeure applies."
        )
        feature_tags.extend(
            ("multi_document_chain", "force_majeure", "scope3_tradeoff")
        )
        if family_index == 1:
            scenario_code = "S5"

    elif family == IncidentFamily.SCHEMA_DRIFT_QUARANTINE:
        hubs = (
            "HUB-MAD",
            "HUB-VAL",
            "HUB-ZAR",
            "HUB-MAD",
            "HUB-VAL",
            "HUB-ZAR",
            "HUB-VAL",
            "HUB-MAD",
            "HUB-ZAR",
        )
        target = hubs[family_index - 1]
        disrupted_nodes = (target,)
        duration_hours = (36, 24, 48, 24, 36, 48, 24, 36, 48)[family_index - 1]
        capacity_loss_pct = (55.0, 40.0, 60.0, 45.0, 55.0, 65.0, 40.0, 50.0, 60.0)[
            family_index - 1
        ]
        if family_index == 2:
            target = "HUB-BAR"
            disrupted_nodes = (target,)
            duration_hours = 36
            capacity_loss_pct = 65.0
        severity = "medium"
        title = f"Schema drift + quarantine: {target} bottleneck"
        description = (
            "Hub capacity bottleneck overlaps Bronze schema drift, negative "
            "inventory corruption and malformed DGT DATEX II XML."
        )
        feature_tags.extend(("schema_drift", "quarantine_counterfactual"))
        canonical_s3 = family_index == 1
        if canonical_s3:
            scenario_code = "S3"
        elif family_index == 2:
            scenario_code = "S10"
            severity = "high"
            title = "Demand spike: Barcelona hub +65% volume surge"
            description = (
                "Unexpected VIP demand surge saturates Hub Barcelona buffers "
                "while schema-drift quarantine checks hold."
            )
            feature_tags.append("demand_spike")

    else:
        terminals = (
            "TERM-HUE",
            "TERM-CAR",
            "TERM-TAR",
            "TERM-PUE",
            "TERM-BIL",
            "TERM-HUE",
            "TERM-CAR",
            "TERM-TAR",
            "TERM-BIL",
        )
        target_terminal = terminals[family_index - 1]
        disrupted_nodes = (
            (target_terminal, "TERM-LIS", "TERM-POR")
            if family_index == 1
            else (target_terminal,)
        )
        duration_hours = 72 if family_index % 2 == 1 else 48
        capacity_loss_pct = 100.0
        if family_index == 2:
            target_terminal = "TERM-PUE"
            disrupted_nodes = (target_terminal,)
            duration_hours = 72
            disrupted_modes = ("RAIL",)
            scenario_code = "S9"
        preferred_terminal = target_terminal
        operator_constraints, _ = _operator_constraints_for_index(family_index)
        severity = "critical" if family_index == 1 else "high"
        title = f"Time-Travel IIS + Waiver: {target_terminal} under operator bans"
        description = (
            "Operator node/mode bans interact with the terminal outage to test "
            "computed INFEASIBLE/IIS labels and contract-grounded Unlock Moves."
        )
        feature_tags.extend(("time_travel", "iis_conflict", "waiver_arbitrage"))
        if family_index == 1:
            scenario_code = "S4"
            title = "Time-Travel IIS + Waiver: Huelva/Lisboa outage under bans"
        elif family_index == 2:
            title = "Rail closure: Mediterranean corridor blockade + operator bans"
            description = (
                "Rail corridor closure and operator bans interact with the "
                "Puertollano pivot to test INFEASIBLE/IIS and waiver unlock ROI."
            )
            feature_tags.append("rail_closure")

    end_bucket = _bucket_end(start_bucket, duration_hours)
    affected_orders = _affected_order_ids(
        index,
        disrupted_nodes=disrupted_nodes,
        disrupted_edges=disrupted_edges,
        disrupted_modes=disrupted_modes,
        start_bucket=start_bucket,
        end_bucket=end_bucket,
    )
    if not affected_orders:
        msg = f"{incident_id} produced zero affected orders"
        raise ValueError(msg)
    affected_customers = tuple(
        sorted({index.orders[order_id].customer_id for order_id in affected_orders})
    )
    vip_ids = tuple(
        sorted(
            customer_id
            for customer_id in affected_customers
            if customer_id in {customer.node_id for customer in network.vip_customers}
        )
    )
    if not vip_ids:
        msg = f"{incident_id} produced zero affected VIPs"
        raise ValueError(msg)
    hub_depletion = _hub_depletion_hours(index, affected_orders)
    vip_cliffs = _build_vip_cliffs(
        index,
        vip_ids,
        start_bucket=start_bucket,
        hub_depletion_hours=hub_depletion,
    )
    earliest_cliff = min(vip_cliffs.values()) if vip_cliffs else None
    cascade = _build_cascade(
        index,
        affected_orders,
        start_bucket=start_bucket,
        end_bucket=end_bucket,
        capacity_loss_pct=capacity_loss_pct,
        vip_cliff_buckets=vip_cliffs,
    )
    adr_order_ids = tuple(
        order_id
        for order_id in affected_orders
        if index.orders[order_id].sku_id == "SOLV-IND-90"
    )

    # ----- Family-specific contract traps, telemetry and Unlock Moves ------
    if family == IncidentFamily.TERMINAL_CASCADE:
        target_vip = _select_target_vip(index, vip_ids)
        contradictions.append(
            _addendum_contradiction(incident_id, target_vip, documents)
        )
        if family_index == 1:
            addendum_pdf = _addendum_pdf_id(target_vip)
            fm_clause = _find_clause(documents, addendum_pdf, "11.3")
            observation = _wave_observation(seed, incident_id, "HUB-VAL", 3.8)
            telemetry_observations = (observation,)
            check = _fm_check(
                incident_id, target_vip, fm_clause, observation, eligible=True
            )
            fm_checks.append(check)
            contradictions.append(
                _fm_contradiction(incident_id, target_vip, fm_clause, check)
            )
            addendum_doc = _find_document(documents, addendum_pdf)
            unlock_moves.append(
                _unlock_move(
                    incident_id,
                    "INVOKE_FORCE_MAJEURE",
                    addendum_pdf,
                    addendum_doc,
                    fm_clause,
                    fee_eur=0.0,
                    gross_savings_eur=_S1_FORCE_MAJEURE_SAVINGS_EUR,
                    telemetry_sha256=check.telemetry_sha256,
                )
            )

    elif family == IncidentFamily.STORM_ADR_SCOPE3:
        carrier = _carrier_for_index(family_index)
        carrier_pdf = _carrier_pdf(carrier)
        record_pk = affected_orders[0]
        contradictions.append(
            _carrier_contradiction(incident_id, carrier, record_pk, documents)
        )
        contradictions.append(_adr_contradiction(incident_id, record_pk, documents))
        contradictions.append(_scope3_contradiction(incident_id, record_pk, documents))
        scope3 = _scope3_tradeoff(network, preferred_terminal=preferred_terminal)
        carrier_doc = _find_document(documents, carrier_pdf)
        waiver_clause = _find_clause(documents, carrier_pdf, "4.1")
        if family_index == 1:
            fee = _numeric_term(waiver_clause, "waiver_fee_eur")
            gross = _S2_WAIVER_GROSS_SAVINGS_EUR
        else:
            fee = _numeric_term(waiver_clause, "waiver_fee_eur")
            gross = _reference_gross_savings(index, affected_orders)
        unlock_moves.append(
            _unlock_move(
                incident_id,
                "APPLY_WAIVER",
                carrier_pdf,
                carrier_doc,
                waiver_clause,
                fee_eur=fee,
                gross_savings_eur=gross,
            )
        )

    elif family == IncidentFamily.MULTIDOC_FORCE_MAJEURE:
        target_vip = _select_target_vip(index, vip_ids)
        contradictions.append(
            _addendum_contradiction(incident_id, target_vip, documents)
        )
        contradictions.append(
            _scope3_contradiction(incident_id, affected_orders[0], documents)
        )
        scope3 = _scope3_tradeoff(network, preferred_terminal=preferred_terminal)
        eligible = family_index % 2 == 0
        observation_node = (
            "HUB-VAL",
            "TERM-BIL",
            "TERM-CAR",
            "TERM-TAR",
        )[family_index % 4]
        observed_wave = (
            round(rng.uniform(3.6, 4.3), 2)
            if eligible
            else round(rng.uniform(1.4, 3.1), 2)
        )
        observation = _wave_observation(
            seed, incident_id, observation_node, observed_wave
        )
        telemetry_observations = (observation,)
        addendum_pdf = _addendum_pdf_id(target_vip)
        fm_clause = _find_clause(documents, addendum_pdf, "11.3")
        check = _fm_check(
            incident_id,
            target_vip,
            fm_clause,
            observation,
            eligible=eligible,
        )
        fm_checks.append(check)
        if eligible:
            contradictions.append(
                _fm_contradiction(incident_id, target_vip, fm_clause, check)
            )
            addendum_doc = _find_document(documents, addendum_pdf)
            gross = _reference_gross_savings(index, affected_orders)
            unlock_moves.append(
                _unlock_move(
                    incident_id,
                    "INVOKE_FORCE_MAJEURE",
                    addendum_pdf,
                    addendum_doc,
                    fm_clause,
                    fee_eur=0.0,
                    gross_savings_eur=gross,
                    telemetry_sha256=check.telemetry_sha256,
                )
            )

    elif family == IncidentFamily.SCHEMA_DRIFT_QUARANTINE:
        schema_faults = _build_schema_faults(
            seed,
            incident_id,
            canonical_s3,
            index,
            affected_orders,
        )

    else:
        record_pk = affected_orders[0]
        carrier = _carrier_for_index(family_index)
        carrier_pdf = _carrier_pdf(carrier)
        contradictions.append(
            _carrier_contradiction(incident_id, carrier, record_pk, documents)
        )
        carrier_doc = _find_document(documents, carrier_pdf)
        _, command = _operator_constraints_for_index(family_index)
        expected_infeasible, iis_ids, shortfall = _feasibility_labels(
            index,
            incident_id=incident_id,
            start_bucket=start_bucket,
            end_bucket=end_bucket,
            disrupted_nodes=disrupted_nodes,
            disrupted_edges=disrupted_edges,
            disrupted_modes=disrupted_modes,
            operator_constraints=operator_constraints,
        )
        status: Literal["FEASIBLE", "INFEASIBLE"] = (
            "INFEASIBLE" if expected_infeasible else "FEASIBLE"
        )
        time_travel = TimeTravelLabel(
            nl_command=command,
            operator_constraints=operator_constraints,
            expected_initial_status=status,
            iis_constraint_ids=iis_ids,
            shortfall_tonnes_by_sku_bucket=shortfall,
        )
        if family_index == 1:
            move_type: _MoveType = "SPOT_CHARTER"
            clause_id = "9.2"
            telemetry_hash = None
        elif family_index in (3, 7):
            move_type = "INVOKE_FORCE_MAJEURE"
            clause_id = "11.3"
            target_vip = _select_target_vip(index, vip_ids)
            addendum_pdf = _addendum_pdf_id(target_vip)
            carrier_doc = _find_document(documents, addendum_pdf)
            carrier_pdf = addendum_pdf
            observation = _wave_observation(
                seed,
                incident_id,
                "HUB-VAL",
                round(rng.uniform(3.7, 4.4), 2),
            )
            telemetry_observations = (observation,)
            fm_clause = _find_clause(documents, addendum_pdf, "11.3")
            check = _fm_check(
                incident_id, target_vip, fm_clause, observation, eligible=True
            )
            fm_checks.append(check)
            contradictions.append(
                _fm_contradiction(incident_id, target_vip, fm_clause, check)
            )
            telemetry_hash = check.telemetry_sha256
        else:
            move_type = "APPLY_WAIVER"
            clause_id = "4.1"
            telemetry_hash = None
        chosen_clause = _find_clause(documents, carrier_pdf, clause_id)
        if move_type == "INVOKE_FORCE_MAJEURE":
            fee = 0.0
        elif move_type == "SPOT_CHARTER":
            fee = _numeric_term(chosen_clause, "spot_charter_fee_eur")
        else:
            fee = _numeric_term(chosen_clause, "waiver_fee_eur")
        gross = _reference_gross_savings(index, affected_orders)
        unlock_moves.append(
            _unlock_move(
                incident_id,
                move_type,
                carrier_pdf,
                carrier_doc,
                chosen_clause,
                fee_eur=fee,
                gross_savings_eur=gross,
                telemetry_sha256=telemetry_hash,
            )
        )

    # Labels-from-Source: enumerate every applicable contradiction between the
    # full contract corpus and ERP/telemetry facts, not only the family headline.
    exposed_vip_customers: list[Customer] = []
    for vip_id in vip_ids:
        candidate = index.network.node_by_id[vip_id]
        if isinstance(candidate, Customer):
            exposed_vip_customers.append(candidate)
    for customer in exposed_vip_customers:
        contradictions.append(_addendum_contradiction(incident_id, customer, documents))
    affected_route_modes = {
        shipment.mode
        for order_id in affected_orders
        for shipment in index.routes[order_id]
    }
    if affected_orders and affected_route_modes & {"TRUCK", "RAIL"}:
        contradictions.append(
            _carrier_contradiction(
                incident_id, "TRANSIBERIA", affected_orders[0], documents
            )
        )
        contradictions.append(
            _carrier_contradiction(
                incident_id, "IBERICARGO", affected_orders[0], documents
            )
        )
    if adr_order_ids:
        contradictions.append(
            _adr_contradiction(incident_id, adr_order_ids[0], documents)
        )
    if affected_orders:
        contradictions.append(
            _scope3_contradiction(incident_id, affected_orders[0], documents)
        )
    matching_telemetry = next(
        (
            observation
            for observation in telemetry_observations
            if duration_hours >= 6
            and (
                (
                    "wave" in observation.metric.lower()
                    and observation.observed_value > 3.5
                )
                or (
                    (
                        "gust" in observation.metric.lower()
                        or "wind" in observation.metric.lower()
                    )
                    and observation.observed_value > 90.0
                )
            )
        ),
        None,
    )
    if matching_telemetry is not None:
        for customer in exposed_vip_customers:
            addendum_pdf = _addendum_pdf_id(customer)
            fm_clause = _find_clause(documents, addendum_pdf, "11.3")
            existing_check = next(
                (
                    item
                    for item in fm_checks
                    if item.pdf_id == addendum_pdf
                    and item.clause_id == fm_clause.clause_id
                ),
                None,
            )
            resolved_check = (
                existing_check
                if existing_check is not None
                else _fm_check(
                    incident_id,
                    customer,
                    fm_clause,
                    matching_telemetry,
                    eligible=True,
                )
            )
            contradictions.append(
                _fm_contradiction(incident_id, customer, fm_clause, resolved_check)
            )
    deduped_contradictions: dict[tuple[str, str, str, str], ContractContradiction] = {}
    for item in contradictions:
        key = (
            item.contradiction_class,
            item.entity_id,
            item.pdf_id,
            item.clause_id,
        )
        deduped_contradictions.setdefault(key, item)
    contradictions = [
        deduped_contradictions[key] for key in sorted(deduped_contradictions)
    ]

    valid_unlock_ids = tuple(
        sorted(move.unlock_id for move in unlock_moves if move.expected_positive_roi)
    )
    incident = IncidentSpec(
        incident_id=incident_id,
        scenario_code=scenario_code,
        family=family,
        split=split,
        family_index=family_index,
        title=title,
        description=description,
        severity=severity,
        start_bucket=start_bucket,
        duration_hours=duration_hours,
        capacity_loss_pct=capacity_loss_pct,
        disrupted_node_ids=disrupted_nodes,
        disrupted_edge_ids=disrupted_edges,
        disrupted_modes=disrupted_modes,
        operator_constraints=operator_constraints,
        telemetry_observations=telemetry_observations,
        feature_tags=tuple(feature_tags),
    )
    labels = IncidentGroundTruth(
        incident_id=incident_id,
        scenario_code=scenario_code,
        family=family,
        split=split,
        affected_order_ids=affected_orders,
        affected_vip_ids=vip_ids,
        affected_customer_ids=affected_customers,
        stockout_cliff_bucket=earliest_cliff,
        stockout_cliff_hour=(
            earliest_cliff * BUCKET_HOURS if earliest_cliff is not None else None
        ),
        vip_cliff_buckets=vip_cliffs,
        cascade_72h=cascade,
        hub_depletion_hours=hub_depletion,
        contradictions=tuple(contradictions),
        force_majeure_checks=tuple(fm_checks),
        scope3_tradeoff=scope3,
        adr_restricted_order_ids=adr_order_ids,
        schema_faults=schema_faults,
        time_travel=time_travel,
        unlock_moves=tuple(unlock_moves),
        valid_unlock_move_ids=valid_unlock_ids,
        expected_infeasible=expected_infeasible,
    )
    return incident, labels


def _baseline_reference(baseline: ErpBaseline) -> BaselineReference:
    """Summarize generated baseline with deterministic checksum-relevant facts."""
    bucket_values = tuple(
        sorted(
            int(
                (order.due_at - baseline.base_time).total_seconds()
                // (BUCKET_HOURS * 3600)
            )
            - 1
            for order in baseline.orders
        )
    )
    unique_buckets = tuple(sorted(set(bucket_values)))
    total_tonnes = round(sum(order.quantity_t for order in baseline.orders), 3)
    return BaselineReference(
        customer_count=len(baseline.customers),
        order_count=len(baseline.orders),
        shipment_count=len(baseline.shipments),
        allocation_count=len(baseline.allocations),
        inventory_count=len(baseline.inventory),
        order_buckets=unique_buckets,
        total_order_tonnes=total_tonnes,
        hub_buffer_hours={
            hub_id: dict(sorted(skus.items()))
            for hub_id, skus in sorted(_HUB_BUFFER_HOURS.items())
        },
    )


def generate_dataset(
    seed: int = DEFAULT_SEED,
    split: Literal["all", "dev", "golden"] = "all",
) -> SyntheticDataset:
    """Generate the full deterministic dataset or one leakage-free split.

    Args:
        seed: Deterministic seed (defaults to ``202701``).
        split: ``"all"`` for 45 incidents, or ``"dev"``/``"golden"`` for a
            filtered view whose incidents and ground truth contain only that split.

    Returns:
        A fully validated ``SyntheticDataset`` instance.
    """
    network = NETWORK
    documents = _build_contract_documents(network)
    baseline, index = _generate_baseline(seed, network)
    incidents: list[IncidentSpec] = []
    labels: list[IncidentGroundTruth] = []
    for family in FAMILY_ORDER:
        for family_index in range(1, 10):
            incident, label = _build_incident_bundle(
                seed, family, family_index, network, index, documents
            )
            incidents.append(incident)
            labels.append(label)
    ordered_incidents = tuple(sorted(incidents, key=lambda item: item.incident_id))
    ordered_labels = tuple(sorted(labels, key=lambda item: item.incident_id))
    gt = GroundTruthDocument(
        seed=seed,
        included_splits=(SplitName.DEV, SplitName.GOLDEN),
        split_counts={
            SplitName.DEV.value: sum(
                1 for item in ordered_labels if item.split == SplitName.DEV
            ),
            SplitName.GOLDEN.value: sum(
                1 for item in ordered_labels if item.split == SplitName.GOLDEN
            ),
        },
        family_counts={
            family.value: sum(1 for item in ordered_labels if item.family == family)
            for family in FAMILY_ORDER
        },
        baseline_reference=_baseline_reference(baseline),
        contract_documents=documents,
        incidents=ordered_labels,
    )
    dataset = SyntheticDataset(
        seed=seed,
        erp_baseline=baseline,
        incidents=ordered_incidents,
        ground_truth=gt,
    )
    if split == "all":
        return dataset
    return dataset.filter_split(SplitName(split))


def _serialize_json(payload: object) -> bytes:
    """Serialize any payload as canonical UTF-8 JSON with one trailing newline."""
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
        allow_nan=False,
    )
    return (text + "\n").encode("utf-8")


def _artifact_payloads(dataset: SyntheticDataset) -> dict[str, object]:
    """Return the deterministic payload mapping for all dataset artifacts."""
    incidents_payload = {
        "schema_version": SCHEMA_VERSION,
        "seed": dataset.seed,
        "included_splits": [
            split.value for split in dataset.ground_truth.included_splits
        ],
        "incidents": [item.model_dump(mode="json") for item in dataset.incidents],
    }
    return {
        "erp_baseline.json": dataset.erp_baseline.model_dump(mode="json"),
        "incidents.json": incidents_payload,
        "ground_truth.json": dataset.ground_truth.model_dump(mode="json"),
    }


def write_dataset(dataset: SyntheticDataset, output_dir: Path) -> GeneratedManifest:
    """Write canonical JSON artifacts plus SHA-256 manifest to ``output_dir``.

    Args:
        dataset: Generated dataset (full or split-filtered).
        output_dir: Target directory; created if missing.

    Returns:
        The emitted ``GeneratedManifest`` including ``dataset_sha256``.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    payloads = _artifact_payloads(dataset)
    files: dict[str, str] = {}
    for filename in sorted(payloads):
        content = _serialize_json(payloads[filename])
        (output_dir / filename).write_bytes(content)
        files[filename] = hashlib.sha256(content).hexdigest()
    combined = "".join(f"{name}:{files[name]}\n" for name in sorted(files))
    manifest = GeneratedManifest(
        seed=dataset.seed,
        included_splits=dataset.ground_truth.included_splits,
        dataset_sha256=_sha256_text(combined),
        files=files,
    )
    manifest_bytes = _serialize_json(manifest.model_dump(mode="json"))
    (output_dir / "manifest.json").write_bytes(manifest_bytes)
    return manifest


def write_generated_dataset(
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    *,
    seed: int = DEFAULT_SEED,
    split: Literal["all", "dev", "golden"] = "all",
) -> GeneratedManifest:
    """Generate and persist deterministic artifacts in one call."""
    dataset = generate_dataset(seed=seed, split=split)
    return write_dataset(dataset, output_dir)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point emitting generated artifacts and the manifest checksum."""
    parser = argparse.ArgumentParser(
        description="Generate the deterministic synthetic control-tower dataset."
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--split",
        choices=("all", "dev", "golden"),
        default="all",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
    )
    args = parser.parse_args(argv)
    manifest = write_generated_dataset(
        args.output,
        seed=args.seed,
        split=args.split,
    )
    sys.stdout.write(f"{manifest.dataset_sha256}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
