"""Pure deterministic Stochastic Event Engine with a closed 10-type taxonomy.

The engine is seeded exclusively by ``(seed, scenario, event_rate)`` using a
self-contained SplitMix64 PRNG over a SHA-256 seed derivation, so runs never
depend on process state, wall-clock time, Python's global ``random`` module or
unordered container iteration. It imports no LLM, DB, HTTP or filesystem APIs
(the domain boundary test enforces this).

Every emitted :class:`StochasticEvent` carries the affected Iberian topology
elements, a sampled duration/severity curve, a typed ``legal_trigger``, a
verifiable ``telemetry_proof_sha256`` and deterministic cascades restricted to
the same closed taxonomy (D21).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from control_tower.domain.models import TransportMode

DEFAULT_SEED = 202701
DEFAULT_SCENARIO = "iberia-baseline"
DEFAULT_EVENT_RATE = 1.0
DEFAULT_HORIZON_HOURS = 72
DEFAULT_BASE_TIME = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
MAX_EVENTS_PER_BATCH = 120
MAX_EVENT_RATE = 10.0
MAX_HORIZON_HOURS = 168

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_MASK_64 = (1 << 64) - 1
_MODES: tuple[TransportMode, ...] = ("TRUCK", "RAIL", "SEA")


class EventType(StrEnum):
    """Closed 10-type disruption taxonomy (D21)."""

    PORT_STRIKE = "PORT_STRIKE"
    CORRIDOR_CLOSURE_DGT = "CORRIDOR_CLOSURE_DGT"
    MARINE_STORM = "MARINE_STORM"
    REFINERY_OUTAGE = "REFINERY_OUTAGE"
    CARRIER_CAPACITY_DROP = "CARRIER_CAPACITY_DROP"
    DEMAND_SPIKE = "DEMAND_SPIKE"
    FUEL_PRICE_SHOCK = "FUEL_PRICE_SHOCK"
    CONTRACT_ADDENDUM = "CONTRACT_ADDENDUM"
    WAREHOUSE_FAULT = "WAREHOUSE_FAULT"
    CUSTOMS_INSPECTION = "CUSTOMS_INSPECTION"


EVENT_TYPES: tuple[EventType, ...] = tuple(EventType)

EventSeverity = Literal["low", "medium", "high", "critical"]
CurveShape = Literal[
    "ramp_plateau",
    "bell",
    "step_decay",
    "spike_decay",
    "double_peak",
]
LegalTriggerKind = Literal[
    "force_majeure",
    "waiver_arbitrage",
    "sla_cliff",
    "customs_detention",
    "price_indexation",
    "addendum_review",
    "supply_failure",
]
TelemetryFeed = Literal[
    "dgt_datex2",
    "open_meteo_marine",
    "open_meteo_weather",
    "miteco_fuel_prices",
    "ree_redata",
    "contract_pdf",
    "erp_ledger",
]

_SEVERITY_LEVELS: tuple[EventSeverity, ...] = (
    "low",
    "medium",
    "high",
    "critical",
)
_SEVERITY_BANDS: dict[EventSeverity, tuple[float, float]] = {
    "low": (18.0, 38.0),
    "medium": (42.0, 64.0),
    "high": (68.0, 86.0),
    "critical": (88.0, 100.0),
}
_DURATION_RANGES: dict[EventType, tuple[float, float]] = {
    EventType.PORT_STRIKE: (18.0, 48.0),
    EventType.CORRIDOR_CLOSURE_DGT: (2.0, 14.0),
    EventType.MARINE_STORM: (6.0, 26.0),
    EventType.REFINERY_OUTAGE: (12.0, 48.0),
    EventType.CARRIER_CAPACITY_DROP: (6.0, 24.0),
    EventType.DEMAND_SPIKE: (4.0, 18.0),
    EventType.FUEL_PRICE_SHOCK: (12.0, 48.0),
    EventType.CONTRACT_ADDENDUM: (18.0, 60.0),
    EventType.WAREHOUSE_FAULT: (4.0, 24.0),
    EventType.CUSTOMS_INSPECTION: (3.0, 16.0),
}
_SEVERITY_WEIGHTS: dict[EventType, tuple[float, float, float, float]] = {
    EventType.PORT_STRIKE: (0.2, 0.35, 0.3, 0.15),
    EventType.CORRIDOR_CLOSURE_DGT: (0.25, 0.35, 0.28, 0.12),
    EventType.MARINE_STORM: (0.15, 0.3, 0.35, 0.2),
    EventType.REFINERY_OUTAGE: (0.1, 0.25, 0.4, 0.25),
    EventType.CARRIER_CAPACITY_DROP: (0.25, 0.4, 0.25, 0.1),
    EventType.DEMAND_SPIKE: (0.2, 0.4, 0.3, 0.1),
    EventType.FUEL_PRICE_SHOCK: (0.2, 0.35, 0.3, 0.15),
    EventType.CONTRACT_ADDENDUM: (0.25, 0.35, 0.3, 0.1),
    EventType.WAREHOUSE_FAULT: (0.2, 0.35, 0.35, 0.1),
    EventType.CUSTOMS_INSPECTION: (0.3, 0.4, 0.22, 0.08),
}
_CURVE_SHAPES: dict[EventType, CurveShape] = {
    EventType.PORT_STRIKE: "ramp_plateau",
    EventType.CORRIDOR_CLOSURE_DGT: "step_decay",
    EventType.MARINE_STORM: "bell",
    EventType.REFINERY_OUTAGE: "step_decay",
    EventType.CARRIER_CAPACITY_DROP: "ramp_plateau",
    EventType.DEMAND_SPIKE: "double_peak",
    EventType.FUEL_PRICE_SHOCK: "ramp_plateau",
    EventType.CONTRACT_ADDENDUM: "step_decay",
    EventType.WAREHOUSE_FAULT: "spike_decay",
    EventType.CUSTOMS_INSPECTION: "step_decay",
}
_DEFAULT_SKUS: tuple[str, ...] = (
    "PP-HOMO-25",
    "HDPE-BLOW-10",
    "SOLV-IND-90",
    "ADD-LUB-40",
)
_DEFAULT_TERMINALS: tuple[str, ...] = (
    "TERM-CAR",
    "TERM-TAR",
    "TERM-HUE",
    "TERM-PUE",
    "TERM-BIL",
    "TERM-SIN",
    "TERM-POR",
    "TERM-ALG",
    "TERM-GIJ",
)
_DEFAULT_HUBS: tuple[str, ...] = (
    "HUB-MAD",
    "HUB-VAL",
    "HUB-ZAR",
    "HUB-BAR",
    "HUB-SEV",
    "HUB-LIS",
    "HUB-POR",
    "HUB-VLL",
    "HUB-BAD",
)
_DEFAULT_VIPS: tuple[str, ...] = (
    "CUST-IBERPLAST",
    "CUST-POLI-EBRO",
    "CUST-TECNOPACK",
    "CUST-ENVASENORTE",
    "CUST-POLISUR",
    "CUST-LUSOPLAST",
    "CUST-ATLANTIPOL",
    "CUST-BETIPLAST",
    "CUST-MEDIPOL",
)
_DEFAULT_CUSTOMERS: tuple[str, ...] = (
    *_DEFAULT_VIPS,
    "CUST-CARTONAJES",
    "CUST-ARRABAL",
    "CUST-LAMANCHA",
    "CUST-DUERO",
    "CUST-ALICANTE",
    "CUST-NAVARRA",
    "CUST-TAJO",
    "CUST-RIOJA",
    "CUST-TALLERES",
    "CUST-COMERCIAL-IB",
    "CUST-BIDASOA",
    "CUST-RECICLADOS",
    "CUST-EXTREMENA",
    "CUST-GALICIA",
    "CUST-ALENTEJO",
    "CUST-VALE",
    "CUST-ARAGON",
    "CUST-LEVANTE-SUR",
    "CUST-CANTABRIA",
    "CUST-ALGECIRAS",
    "CUST-DOURENSE",
    "CUST-CASTILLA",
    "CUST-ALGARVE",
    "CUST-MINHO",
    "CUST-NAVARRA-SUR",
    "CUST-SORIA",
    "CUST-ALMERIA",
    "CUST-SALAMANCA",
)
_DEFAULT_COASTAL: tuple[str, ...] = (
    "TERM-CAR",
    "TERM-TAR",
    "TERM-HUE",
    "TERM-BIL",
    "TERM-SIN",
    "TERM-POR",
    "TERM-ALG",
    "TERM-GIJ",
    "HUB-VAL",
    "HUB-BAR",
    "HUB-SEV",
    "HUB-LIS",
    "HUB-POR",
)
_DEFAULT_EDGE_IDS: tuple[str, ...] = (
    "EDGE-TERM-CAR-HUB-VAL-TRUCK",
    "EDGE-TERM-CAR-HUB-VAL-RAIL",
    "EDGE-TERM-CAR-HUB-VAL-SEA",
    "EDGE-TERM-CAR-HUB-MAD-TRUCK",
    "EDGE-TERM-CAR-HUB-MAD-RAIL",
    "EDGE-TERM-TAR-HUB-ZAR-TRUCK",
    "EDGE-TERM-TAR-HUB-ZAR-RAIL",
    "EDGE-TERM-TAR-HUB-VAL-TRUCK",
    "EDGE-TERM-TAR-HUB-VAL-RAIL",
    "EDGE-TERM-TAR-HUB-VAL-SEA",
    "EDGE-TERM-TAR-HUB-MAD-TRUCK",
    "EDGE-TERM-TAR-HUB-MAD-RAIL",
    "EDGE-TERM-HUE-HUB-MAD-TRUCK",
    "EDGE-TERM-HUE-HUB-MAD-RAIL",
    "EDGE-TERM-HUE-HUB-VAL-SEA",
    "EDGE-TERM-PUE-HUB-MAD-TRUCK",
    "EDGE-TERM-PUE-HUB-MAD-RAIL",
    "EDGE-TERM-PUE-HUB-VAL-TRUCK",
    "EDGE-TERM-PUE-HUB-VAL-RAIL",
    "EDGE-TERM-PUE-HUB-ZAR-TRUCK",
    "EDGE-TERM-BIL-HUB-ZAR-TRUCK",
    "EDGE-TERM-BIL-HUB-ZAR-RAIL",
    "EDGE-TERM-BIL-HUB-MAD-TRUCK",
    "EDGE-TERM-BIL-HUB-MAD-RAIL",
    "EDGE-HUB-MAD-HUB-VAL-TRUCK",
    "EDGE-HUB-VAL-HUB-MAD-TRUCK",
    "EDGE-HUB-MAD-HUB-VAL-RAIL",
    "EDGE-HUB-VAL-HUB-MAD-RAIL",
    "EDGE-HUB-MAD-HUB-ZAR-TRUCK",
    "EDGE-HUB-ZAR-HUB-MAD-TRUCK",
    "EDGE-HUB-MAD-HUB-ZAR-RAIL",
    "EDGE-HUB-ZAR-HUB-MAD-RAIL",
    "EDGE-HUB-VAL-HUB-ZAR-TRUCK",
    "EDGE-HUB-ZAR-HUB-VAL-TRUCK",
    "EDGE-HUB-VAL-HUB-ZAR-RAIL",
    "EDGE-HUB-ZAR-HUB-VAL-RAIL",
    "EDGE-TERM-CAR-TERM-TAR-SEA",
    "EDGE-TERM-TAR-TERM-CAR-SEA",
    "EDGE-TERM-HUE-TERM-BIL-SEA",
    "EDGE-TERM-BIL-TERM-HUE-SEA",
    "EDGE-HUB-VAL-CUST-IBERPLAST-TRUCK",
    "EDGE-HUB-MAD-CUST-IBERPLAST-TRUCK",
    "EDGE-HUB-ZAR-CUST-POLI-EBRO-TRUCK",
    "EDGE-HUB-MAD-CUST-POLI-EBRO-TRUCK",
    "EDGE-HUB-MAD-CUST-TECNOPACK-TRUCK",
    "EDGE-HUB-ZAR-CUST-TECNOPACK-RAIL",
    "EDGE-HUB-VAL-CUST-TECNOPACK-TRUCK",
    "EDGE-HUB-ZAR-CUST-ENVASENORTE-TRUCK",
    "EDGE-HUB-MAD-CUST-ENVASENORTE-TRUCK",
    "EDGE-HUB-VAL-CUST-POLISUR-TRUCK",
    "EDGE-HUB-MAD-CUST-POLISUR-TRUCK",
    "EDGE-HUB-VAL-CUST-CARTONAJES-TRUCK",
    "EDGE-HUB-ZAR-CUST-ARRABAL-TRUCK",
    "EDGE-HUB-MAD-CUST-LAMANCHA-TRUCK",
    "EDGE-HUB-MAD-CUST-DUERO-TRUCK",
    "EDGE-HUB-ZAR-CUST-DUERO-TRUCK",
    "EDGE-HUB-VAL-CUST-ALICANTE-TRUCK",
    "EDGE-HUB-ZAR-CUST-NAVARRA-TRUCK",
    "EDGE-HUB-MAD-CUST-TAJO-TRUCK",
    "EDGE-HUB-ZAR-CUST-RIOJA-TRUCK",
    "EDGE-HUB-MAD-CUST-RIOJA-TRUCK",
    "EDGE-HUB-VAL-CUST-TALLERES-TRUCK",
    "EDGE-HUB-MAD-CUST-COMERCIAL-IB-TRUCK",
    "EDGE-HUB-ZAR-CUST-BIDASOA-TRUCK",
    "EDGE-HUB-VAL-CUST-RECICLADOS-TRUCK",
    "EDGE-HUB-MAD-CUST-RECICLADOS-TRUCK",
    "EDGE-HUB-MAD-CUST-EXTREMENA-TRUCK",
    "EDGE-TERM-SIN-HUB-LIS-TRUCK",
    "EDGE-TERM-SIN-HUB-LIS-RAIL",
    "EDGE-TERM-SIN-HUB-LIS-SEA",
    "EDGE-TERM-SIN-HUB-SEV-TRUCK",
    "EDGE-TERM-SIN-HUB-SEV-SEA",
    "EDGE-TERM-SIN-HUB-BAD-TRUCK",
    "EDGE-TERM-SIN-HUB-BAD-RAIL",
    "EDGE-TERM-POR-HUB-LIS-TRUCK",
    "EDGE-TERM-POR-HUB-POR-TRUCK",
    "EDGE-TERM-POR-HUB-POR-SEA",
    "EDGE-TERM-ALG-HUB-SEV-TRUCK",
    "EDGE-TERM-ALG-HUB-SEV-SEA",
    "EDGE-TERM-ALG-HUB-BAD-TRUCK",
    "EDGE-TERM-ALG-HUB-MAD-TRUCK",
    "EDGE-TERM-ALG-HUB-VAL-SEA",
    "EDGE-TERM-GIJ-HUB-VLL-TRUCK",
    "EDGE-TERM-GIJ-HUB-POR-SEA",
    "EDGE-TERM-TAR-HUB-BAR-TRUCK",
    "EDGE-TERM-TAR-HUB-BAR-RAIL",
    "EDGE-TERM-TAR-HUB-BAR-SEA",
    "EDGE-TERM-CAR-HUB-BAR-SEA",
    "EDGE-TERM-HUE-HUB-SEV-TRUCK",
    "EDGE-TERM-HUE-HUB-SEV-RAIL",
    "EDGE-TERM-PUE-HUB-VLL-TRUCK",
    "EDGE-TERM-PUE-HUB-VLL-RAIL",
    "EDGE-TERM-PUE-HUB-BAD-TRUCK",
    "EDGE-TERM-BIL-HUB-VLL-TRUCK",
    "EDGE-HUB-ZAR-HUB-BAR-TRUCK",
    "EDGE-HUB-BAR-HUB-ZAR-TRUCK",
    "EDGE-HUB-ZAR-HUB-BAR-RAIL",
    "EDGE-HUB-BAR-HUB-ZAR-RAIL",
    "EDGE-HUB-MAD-HUB-VLL-TRUCK",
    "EDGE-HUB-VLL-HUB-MAD-TRUCK",
    "EDGE-HUB-MAD-HUB-VLL-RAIL",
    "EDGE-HUB-VLL-HUB-MAD-RAIL",
    "EDGE-HUB-VLL-HUB-POR-TRUCK",
    "EDGE-HUB-POR-HUB-VLL-TRUCK",
    "EDGE-HUB-MAD-HUB-BAD-TRUCK",
    "EDGE-HUB-BAD-HUB-MAD-TRUCK",
    "EDGE-HUB-BAD-HUB-SEV-TRUCK",
    "EDGE-HUB-SEV-HUB-BAD-TRUCK",
    "EDGE-HUB-SEV-HUB-LIS-TRUCK",
    "EDGE-HUB-LIS-HUB-SEV-TRUCK",
    "EDGE-HUB-LIS-HUB-POR-TRUCK",
    "EDGE-HUB-POR-HUB-LIS-TRUCK",
    "EDGE-TERM-SIN-TERM-HUE-SEA",
    "EDGE-TERM-POR-TERM-BIL-SEA",
    "EDGE-TERM-SIN-TERM-ALG-SEA",
    "EDGE-TERM-GIJ-TERM-BIL-SEA",
    "EDGE-HUB-LIS-CUST-LUSOPLAST-TRUCK",
    "EDGE-HUB-POR-CUST-LUSOPLAST-TRUCK",
    "EDGE-HUB-POR-CUST-ATLANTIPOL-TRUCK",
    "EDGE-HUB-VLL-CUST-ATLANTIPOL-TRUCK",
    "EDGE-HUB-SEV-CUST-BETIPLAST-TRUCK",
    "EDGE-HUB-BAD-CUST-BETIPLAST-TRUCK",
    "EDGE-HUB-BAR-CUST-MEDIPOL-TRUCK",
    "EDGE-HUB-ZAR-CUST-MEDIPOL-RAIL",
    "EDGE-HUB-POR-CUST-GALICIA-TRUCK",
    "EDGE-HUB-LIS-CUST-ALENTEJO-TRUCK",
    "EDGE-HUB-POR-CUST-VALE-TRUCK",
    "EDGE-HUB-ZAR-CUST-ARAGON-TRUCK",
    "EDGE-HUB-VAL-CUST-LEVANTE-SUR-TRUCK",
    "EDGE-HUB-VLL-CUST-CANTABRIA-TRUCK",
    "EDGE-HUB-SEV-CUST-ALGECIRAS-TRUCK",
    "EDGE-HUB-POR-CUST-DOURENSE-TRUCK",
    "EDGE-HUB-VLL-CUST-CASTILLA-TRUCK",
    "EDGE-HUB-LIS-CUST-ALGARVE-TRUCK",
    "EDGE-HUB-POR-CUST-MINHO-TRUCK",
    "EDGE-HUB-ZAR-CUST-NAVARRA-SUR-TRUCK",
    "EDGE-HUB-ZAR-CUST-SORIA-TRUCK",
    "EDGE-HUB-VAL-CUST-ALMERIA-TRUCK",
    "EDGE-HUB-VLL-CUST-SALAMANCA-TRUCK",
)


class CorridorEdge(BaseModel):
    """Minimal corridor projection required for event targeting."""

    model_config = _FROZEN

    edge_id: str = Field(min_length=1)
    source_node_id: str = Field(min_length=1)
    target_node_id: str = Field(min_length=1)
    mode: TransportMode
    corridor: str = ""


class EventTopology(BaseModel):
    """Iberian topology snapshot used to bind events to real network ids."""

    model_config = _FROZEN

    terminal_ids: tuple[str, ...] = Field(min_length=1)
    hub_ids: tuple[str, ...] = Field(min_length=1)
    customer_ids: tuple[str, ...] = Field(min_length=1)
    vip_customer_ids: tuple[str, ...] = Field(min_length=1)
    coastal_node_ids: tuple[str, ...] = Field(min_length=1)
    sku_ids: tuple[str, ...] = Field(min_length=1)
    edges: tuple[CorridorEdge, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_topology(self) -> Self:
        node_ids = {
            *self.terminal_ids,
            *self.hub_ids,
            *self.customer_ids,
            *self.vip_customer_ids,
            *self.coastal_node_ids,
        }
        if not set(self.vip_customer_ids).issubset(self.customer_ids):
            raise ValueError("vip_customer_ids must be a subset of customer_ids")
        edge_ids = [edge.edge_id for edge in self.edges]
        if len(edge_ids) != len(set(edge_ids)):
            raise ValueError("edges must have unique edge_id values")
        for edge in self.edges:
            if (
                edge.source_node_id not in node_ids
                or edge.target_node_id not in node_ids
            ):
                raise ValueError(
                    f"Edge {edge.edge_id} references an unknown topology node"
                )
        return self


def _parse_edge_id(edge_id: str, node_ids: Sequence[str]) -> CorridorEdge:
    """Reconstruct a corridor edge from the canonical ``EDGE-<src>-<dst>-<mode>`` id."""
    body = edge_id.removeprefix("EDGE-")
    ordered = sorted(node_ids, key=len, reverse=True)
    for source in ordered:
        prefix = f"{source}-"
        if not body.startswith(prefix):
            continue
        rest = body[len(prefix) :]
        for target in ordered:
            target_prefix = f"{target}-"
            if not rest.startswith(target_prefix):
                continue
            mode = rest[len(target_prefix) :]
            if mode not in _MODES:
                raise ValueError(f"Unsupported transport mode in edge id {edge_id!r}")
            return CorridorEdge(
                edge_id=edge_id,
                source_node_id=source,
                target_node_id=target,
                mode=mode,
            )
    raise ValueError(f"Could not parse edge id {edge_id!r}")


def build_default_topology() -> EventTopology:
    """Build the deterministic Iberian default topology from canonical ids."""
    node_ids: tuple[str, ...] = (
        *_DEFAULT_TERMINALS,
        *_DEFAULT_HUBS,
        *_DEFAULT_CUSTOMERS,
    )
    return EventTopology(
        terminal_ids=_DEFAULT_TERMINALS,
        hub_ids=_DEFAULT_HUBS,
        customer_ids=_DEFAULT_CUSTOMERS,
        vip_customer_ids=_DEFAULT_VIPS,
        coastal_node_ids=_DEFAULT_COASTAL,
        sku_ids=_DEFAULT_SKUS,
        edges=tuple(_parse_edge_id(edge_id, node_ids) for edge_id in _DEFAULT_EDGE_IDS),
    )


DEFAULT_TOPOLOGY: EventTopology = build_default_topology()


class SeverityCurvePoint(BaseModel):
    """One point of a piecewise-linear duration/severity curve."""

    model_config = _FROZEN

    offset_hours: float = Field(ge=0.0)
    severity_pct: float = Field(ge=0.0, le=100.0)


class LegalTrigger(BaseModel):
    """Typed legal/contract hook attached to a simulated disruption."""

    model_config = _FROZEN

    kind: LegalTriggerKind
    clause_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    requires_written_notice: bool = False
    notice_window_hours: int | None = Field(default=None, ge=1)
    evidence_feed: TelemetryFeed

    @model_validator(mode="after")
    def _validate_notice_fields(self) -> Self:
        if self.requires_written_notice and self.notice_window_hours is None:
            raise ValueError("requires_written_notice requires notice_window_hours")
        if not self.requires_written_notice and self.notice_window_hours is not None:
            raise ValueError("notice_window_hours requires requires_written_notice")
        return self


class EventCascade(BaseModel):
    """Deterministic secondary disruption induced by a primary event."""

    model_config = _FROZEN

    cascade_id: str = Field(min_length=1)
    source_event_type: EventType
    target_event_type: EventType
    delay_hours: float = Field(ge=0.25, le=168.0)
    severity_pct: float = Field(ge=0.0, le=100.0)
    impact_pct: float = Field(ge=0.0, le=100.0)
    affected_node_ids: tuple[str, ...] = ()
    affected_edge_ids: tuple[str, ...] = ()
    affected_modes: tuple[TransportMode, ...] = ()
    affected_sku_ids: tuple[str, ...] = ()
    rationale: str = Field(min_length=1)


class StochasticEvent(BaseModel):
    """Strict immutable payload emitted by the deterministic event engine."""

    model_config = _FROZEN

    event_id: str = Field(min_length=1)
    stream_id: str = Field(min_length=1)
    sequence: int = Field(ge=1)
    event_type: EventType
    scenario: str = Field(min_length=1)
    seed: int
    occurred_at: datetime
    duration_hours: float = Field(gt=0.0)
    severity: EventSeverity
    severity_score: float = Field(gt=0.0, le=100.0)
    curve_shape: CurveShape
    severity_curve: tuple[SeverityCurvePoint, ...] = Field(min_length=2)
    affected_node_ids: tuple[str, ...] = Field(min_length=1)
    affected_edge_ids: tuple[str, ...] = Field(min_length=1)
    affected_modes: tuple[TransportMode, ...] = Field(min_length=1)
    affected_sku_ids: tuple[str, ...] = Field(min_length=1)
    legal_trigger: LegalTrigger
    telemetry_measurements: dict[str, float]
    telemetry_proof_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    cascades: tuple[EventCascade, ...] = Field(min_length=1)

    @field_validator("occurred_at")
    @classmethod
    def _normalize_occurred_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _validate_curve_and_cascades(self) -> Self:
        curve = self.severity_curve
        if curve[0].offset_hours != 0.0:
            raise ValueError("severity_curve must start at offset 0")
        if abs(curve[-1].offset_hours - self.duration_hours) > 1e-6:
            raise ValueError("severity_curve must end at duration_hours")
        offsets = [point.offset_hours for point in curve]
        if any(
            current <= previous for previous, current in itertools.pairwise(offsets)
        ):
            raise ValueError("severity_curve offsets must be strictly increasing")
        peak = max(point.severity_pct for point in curve)
        if abs(peak - self.severity_score) > 1e-6:
            raise ValueError("severity_score must equal the curve peak")
        cascade_ids = [cascade.cascade_id for cascade in self.cascades]
        if len(cascade_ids) != len(set(cascade_ids)):
            raise ValueError("cascade_id values must be unique per event")
        return self


class DeterministicPRNG:
    """Self-contained SplitMix64 PRNG with reproducible sampling helpers."""

    def __init__(self, seed: int) -> None:
        """Initialize state directly from a 64-bit unsigned integer seed."""
        self._state = int(seed) & _MASK_64

    def next_uint64(self) -> int:
        """Return the next unsigned 64-bit pseudo-random integer."""
        self._state = (self._state + 0x9E3779B97F4A7C15) & _MASK_64
        value = self._state
        value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & _MASK_64
        value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & _MASK_64
        return value ^ (value >> 31)

    def next_float(self) -> float:
        """Return a uniform float in ``[0, 1)`` from 53 random bits."""
        return (self.next_uint64() >> 11) / float(1 << 53)

    def uniform(self, low: float, high: float) -> float:
        """Return a uniform float in ``[low, high)``."""
        if high < low:
            raise ValueError("high must be >= low")
        return low + (high - low) * self.next_float()

    def randint(self, low: int, high: int) -> int:
        """Return a uniform integer in the inclusive range ``[low, high]``."""
        if high < low:
            raise ValueError("high must be >= low")
        span = high - low + 1
        return low + (self.next_uint64() % span)

    def choice(self, items: Sequence[str]) -> str:
        """Return one deterministic element from a non-empty string sequence."""
        if not items:
            raise ValueError("cannot choose from an empty sequence")
        return items[self.randint(0, len(items) - 1)]

    def weighted_choice(
        self,
        items: Sequence[str],
        weights: Sequence[float],
    ) -> str:
        """Return one element sampled by non-negative weights."""
        if not items or len(items) != len(weights):
            raise ValueError("items and weights must be non-empty and equal length")
        total = sum(max(0.0, weight) for weight in weights)
        if total <= 0.0:
            raise ValueError("weights must sum to a positive value")
        threshold = self.next_float() * total
        cumulative = 0.0
        for item, raw_weight in zip(items, weights, strict=True):
            cumulative += max(0.0, raw_weight)
            if threshold < cumulative:
                return item
        return items[-1]

    def shuffle(self, items: list[str]) -> None:
        """Shuffle a string list in place with Fisher-Yates."""
        for index in range(len(items) - 1, 0, -1):
            swap_index = self.randint(0, index)
            items[index], items[swap_index] = items[swap_index], items[index]

    def sample_without_replacement(
        self,
        items: Sequence[str],
        count: int,
    ) -> tuple[str, ...]:
        """Sample ``count`` unique items deterministically without replacement."""
        if count <= 0 or not items:
            return ()
        pool = list(items)
        shuffled: list[str] = []
        for _ in range(min(count, len(pool))):
            index = self.randint(0, len(pool) - 1)
            shuffled.append(pool.pop(index))
        return tuple(shuffled)


def canonical_json(payload: object) -> str:
    """Serialize a JSON-compatible payload canonically for hashing."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def compute_telemetry_proof_sha256(payload: Mapping[str, object]) -> str:
    """Return the SHA-256 of a canonically serialized telemetry payload."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _derive_prng_digest(seed: int, scenario: str, event_rate: float) -> str:
    """Derive the deterministic PRNG stream secret from ``(seed, scenario, rate)``."""
    normalized_scenario = scenario.strip()
    if not normalized_scenario:
        raise ValueError("scenario must not be blank")
    if not math.isfinite(event_rate) or event_rate <= 0.0:
        raise ValueError("event_rate must be a finite positive number")
    if event_rate > MAX_EVENT_RATE:
        raise ValueError(f"event_rate must be <= {MAX_EVENT_RATE}")
    material = canonical_json(
        {
            "seed": int(seed),
            "scenario": normalized_scenario,
            "event_rate": f"{float(event_rate):.6f}",
        }
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def derive_stream_seed(seed: int, scenario: str, event_rate: float) -> int:
    """Return the 64-bit PRNG seed derived from ``(seed, scenario, event_rate)``."""
    return int.from_bytes(
        hashlib.sha256(
            _derive_prng_digest(seed, scenario, event_rate).encode("utf-8")
        ).digest()[:8],
        "big",
    )


def _topology_sha256(topology: EventTopology) -> str:
    """Return the canonical digest of the topology used for event binding."""
    payload = topology.model_dump(mode="json")
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _derive_stream_digest(
    seed: int,
    scenario: str,
    event_rate: float,
    *,
    horizon_hours: int,
    reference_time: datetime,
    topology: EventTopology,
) -> str:
    """Derive a payload-unique stream id from every generation input."""
    normalized_reference = (
        reference_time.replace(tzinfo=UTC)
        if reference_time.tzinfo is None
        else reference_time.astimezone(UTC)
    )
    material = canonical_json(
        {
            "prng": _derive_prng_digest(seed, scenario, event_rate),
            "horizon_hours": int(horizon_hours),
            "reference_time": normalized_reference.isoformat(),
            "topology_sha256": _topology_sha256(topology),
        }
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def event_count_for(event_rate: float, horizon_hours: int) -> int:
    """Return the deterministic event count for a rate/horizon pair.

    Baseline ``event_rate=1.0`` over 72 hours emits 10 events: one complete
    taxonomy sweep shuffled deterministically. Higher rates scale linearly up
    to :data:`MAX_EVENTS_PER_BATCH`; lower positive rates scale down to at
    least one event.
    """
    if not math.isfinite(event_rate) or event_rate <= 0.0:
        raise ValueError("event_rate must be a finite positive number")
    if event_rate > MAX_EVENT_RATE:
        raise ValueError(f"event_rate must be <= {MAX_EVENT_RATE}")
    if horizon_hours < 1 or horizon_hours > MAX_HORIZON_HOURS:
        raise ValueError(f"horizon_hours must be between 1 and {MAX_HORIZON_HOURS}")
    raw = (
        float(len(EVENT_TYPES))
        * event_rate
        * (float(horizon_hours) / float(DEFAULT_HORIZON_HOURS))
    )
    return max(1, min(MAX_EVENTS_PER_BATCH, math.floor(raw + 0.5)))


@dataclass(frozen=True, slots=True)
class _CascadeRule:
    target: EventType
    delay_range: tuple[float, float]
    probability: float
    rationale: str


_CASCADE_RULES: dict[EventType, tuple[_CascadeRule, ...]] = {
    EventType.PORT_STRIKE: (
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(4.0, 18.0),
            probability=1.0,
            rationale="Port queue backlog cuts carrier turns and capacity",
        ),
        _CascadeRule(
            target=EventType.WAREHOUSE_FAULT,
            delay_range=(12.0, 30.0),
            probability=0.55,
            rationale="Inbound delay overflows hub receiving buffers",
        ),
    ),
    EventType.CORRIDOR_CLOSURE_DGT: (
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(1.0, 6.0),
            probability=1.0,
            rationale="Corridor diversion absorbs truck and rail capacity",
        ),
        _CascadeRule(
            target=EventType.DEMAND_SPIKE,
            delay_range=(6.0, 18.0),
            probability=0.4,
            rationale="Delayed deliveries pull forward emergency demand",
        ),
    ),
    EventType.MARINE_STORM: (
        _CascadeRule(
            target=EventType.CORRIDOR_CLOSURE_DGT,
            delay_range=(1.0, 4.0),
            probability=1.0,
            rationale="Coastal storm forces road and port access closures",
        ),
        _CascadeRule(
            target=EventType.PORT_STRIKE,
            delay_range=(4.0, 12.0),
            probability=0.35,
            rationale="Storm safety stoppage escalates into port labour halt",
        ),
    ),
    EventType.REFINERY_OUTAGE: (
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(3.0, 12.0),
            probability=1.0,
            rationale="Missing terminal supply idles contracted carrier slots",
        ),
        _CascadeRule(
            target=EventType.DEMAND_SPIKE,
            delay_range=(8.0, 24.0),
            probability=0.45,
            rationale="Refinery outage triggers customer panic buying",
        ),
    ),
    EventType.CARRIER_CAPACITY_DROP: (
        _CascadeRule(
            target=EventType.DEMAND_SPIKE,
            delay_range=(2.0, 10.0),
            probability=1.0,
            rationale="Carrier shortfall leaves unserved demand in the queue",
        ),
        _CascadeRule(
            target=EventType.WAREHOUSE_FAULT,
            delay_range=(6.0, 20.0),
            probability=0.5,
            rationale="Concentrated re-routing stalls hub throughput",
        ),
    ),
    EventType.DEMAND_SPIKE: (
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(1.0, 8.0),
            probability=1.0,
            rationale="Demand surge exhausts spot carrier capacity",
        ),
        _CascadeRule(
            target=EventType.CUSTOMS_INSPECTION,
            delay_range=(6.0, 18.0),
            probability=0.3,
            rationale="Expedited cross-border loads trigger customs review",
        ),
    ),
    EventType.FUEL_PRICE_SHOCK: (
        _CascadeRule(
            target=EventType.CONTRACT_ADDENDUM,
            delay_range=(8.0, 24.0),
            probability=1.0,
            rationale="Indexed carriers request a price revision addendum",
        ),
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(4.0, 16.0),
            probability=0.4,
            rationale="Higher fuel costs park marginal truck capacity",
        ),
    ),
    EventType.CONTRACT_ADDENDUM: (
        _CascadeRule(
            target=EventType.DEMAND_SPIKE,
            delay_range=(4.0, 16.0),
            probability=1.0,
            rationale="Revised SLA terms change committed customer demand",
        ),
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(8.0, 24.0),
            probability=0.4,
            rationale="New commercial terms reduce reserved carrier capacity",
        ),
    ),
    EventType.WAREHOUSE_FAULT: (
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(1.0, 6.0),
            probability=1.0,
            rationale="Hub outage strands outbound carrier slots",
        ),
        _CascadeRule(
            target=EventType.DEMAND_SPIKE,
            delay_range=(6.0, 18.0),
            probability=0.45,
            rationale="Buffer depletion concentrates demand on surviving hubs",
        ),
    ),
    EventType.CUSTOMS_INSPECTION: (
        _CascadeRule(
            target=EventType.CORRIDOR_CLOSURE_DGT,
            delay_range=(2.0, 10.0),
            probability=1.0,
            rationale="Detained paperwork backs up port access corridors",
        ),
        _CascadeRule(
            target=EventType.CARRIER_CAPACITY_DROP,
            delay_range=(4.0, 14.0),
            probability=0.4,
            rationale="Inspection queues reduce effective carrier turns",
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class _DraftCascade:
    target_event_type: EventType
    delay_hours: float
    severity_pct: float
    impact_pct: float
    rationale: str


@dataclass(frozen=True, slots=True)
class _EventDraft:
    order: int
    event_type: EventType
    start_hour: float
    duration_hours: float
    severity: EventSeverity
    severity_score: float
    curve_shape: CurveShape
    severity_curve: tuple[SeverityCurvePoint, ...]
    affected_node_ids: tuple[str, ...]
    affected_edge_ids: tuple[str, ...]
    affected_modes: tuple[TransportMode, ...]
    affected_sku_ids: tuple[str, ...]
    legal_trigger: LegalTrigger
    telemetry_measurements: dict[str, float]
    cascades: tuple[_DraftCascade, ...]


def _unique_sorted(values: Sequence[str]) -> tuple[str, ...]:
    """Return unique strings in first-seen order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return tuple(ordered)


def _sample_ids(
    rng: DeterministicPRNG,
    items: Sequence[str],
    *,
    minimum: int,
    maximum: int,
) -> tuple[str, ...]:
    """Sample unique ids and sort them for stable representation."""
    if not items:
        raise ValueError("cannot sample from an empty id collection")
    upper = min(maximum, len(items))
    lower = min(minimum, upper)
    count = rng.randint(lower, upper) if lower < upper else lower
    return tuple(sorted(rng.sample_without_replacement(sorted(items), count)))


def _sample_edges(
    rng: DeterministicPRNG,
    edges: Sequence[CorridorEdge],
    *,
    minimum: int,
    maximum: int,
) -> tuple[CorridorEdge, ...]:
    """Sample unique corridor edges deterministically ordered by edge id."""
    ordered = sorted(edges, key=lambda edge: edge.edge_id)
    ids = [edge.edge_id for edge in ordered]
    by_id = {edge.edge_id: edge for edge in ordered}
    sampled = _sample_ids(rng, ids, minimum=minimum, maximum=maximum)
    return tuple(by_id[edge_id] for edge_id in sampled)


def _edges_for_mode(
    topology: EventTopology, mode: TransportMode
) -> tuple[CorridorEdge, ...]:
    """Return all topology edges for one transport mode."""
    return tuple(edge for edge in topology.edges if edge.mode == mode)


def _incident_edges(
    topology: EventTopology,
    node_id: str,
    *,
    modes: Sequence[TransportMode] | None = None,
) -> tuple[CorridorEdge, ...]:
    """Return edges touching ``node_id``, optionally filtered by mode."""
    allowed = set(modes) if modes is not None else set(_MODES)
    return tuple(
        edge
        for edge in topology.edges
        if edge.mode in allowed
        and node_id in (edge.source_node_id, edge.target_node_id)
    )


def _select_blocks(
    rng: DeterministicPRNG,
    event_type: EventType,
    topology: EventTopology,
) -> tuple[
    tuple[str, ...],
    tuple[CorridorEdge, ...],
    tuple[TransportMode, ...],
    tuple[str, ...],
]:
    """Bind an event type to deterministic affected nodes/edges/modes/SKUs."""
    skus = tuple(sorted(topology.sku_ids))
    if event_type == EventType.PORT_STRIKE:
        ports = (
            tuple(
                node_id
                for node_id in topology.coastal_node_ids
                if node_id in topology.terminal_ids
            )
            or topology.terminal_ids
        )
        port = rng.choice(ports)
        candidates = _incident_edges(
            topology, port, modes=("SEA", "TRUCK")
        ) or _incident_edges(topology, port)
        edges = _sample_edges(rng, candidates, minimum=2, maximum=4)
        nodes = _unique_sorted(
            (
                port,
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=2, maximum=len(skus))
    elif event_type == EventType.CORRIDOR_CLOSURE_DGT:
        corridors = (
            tuple(edge for edge in topology.edges if edge.mode in ("TRUCK", "RAIL"))
            or topology.edges
        )
        first = rng.choice(
            [edge.edge_id for edge in sorted(corridors, key=lambda e: e.edge_id)]
        )
        first_edge = next(edge for edge in corridors if edge.edge_id == first)
        same_mode = tuple(
            edge
            for edge in corridors
            if edge.mode == first_edge.mode and edge.edge_id != first_edge.edge_id
        )
        edges = (first_edge,)
        if same_mode and rng.next_float() < 0.6:
            second_id = rng.choice(
                [edge.edge_id for edge in sorted(same_mode, key=lambda e: e.edge_id)]
            )
            second_edge = next(edge for edge in same_mode if edge.edge_id == second_id)
            edges = tuple(sorted((first_edge, second_edge), key=lambda e: e.edge_id))
        nodes = _unique_sorted(
            (
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=1, maximum=len(skus))
    elif event_type == EventType.MARINE_STORM:
        sea_edges = _edges_for_mode(topology, "SEA") or topology.edges
        edges = _sample_edges(rng, sea_edges, minimum=2, maximum=len(sea_edges))
        nodes = _unique_sorted(
            (
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=1, maximum=len(skus))
    elif event_type == EventType.REFINERY_OUTAGE:
        terminal = rng.choice(sorted(topology.terminal_ids))
        candidates = _incident_edges(topology, terminal) or topology.edges
        edges = _sample_edges(rng, candidates, minimum=2, maximum=4)
        nodes = _unique_sorted(
            (
                terminal,
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=2, maximum=len(skus))
    elif event_type == EventType.CARRIER_CAPACITY_DROP:
        carrier_mode = cast(
            TransportMode,
            rng.weighted_choice(_MODES, (0.5, 0.3, 0.2)),
        )
        mode_edges = _edges_for_mode(topology, carrier_mode) or topology.edges
        edges = _sample_edges(rng, mode_edges, minimum=2, maximum=4)
        nodes = _unique_sorted(
            (
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=2, maximum=len(skus))
        modes = _unique_modes(edges)
        return nodes, edges, modes, selected_skus
    elif event_type == EventType.DEMAND_SPIKE:
        customer = rng.choice(sorted(topology.vip_customer_ids))
        candidates = _incident_edges(topology, customer) or topology.edges
        edges = _sample_edges(rng, candidates, minimum=1, maximum=2)
        nodes = _unique_sorted(
            (
                customer,
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=2, maximum=len(skus))
    elif event_type == EventType.FUEL_PRICE_SHOCK:
        power_shock = rng.next_float() < 0.35
        mode: TransportMode = "RAIL" if power_shock else "TRUCK"
        mode_edges = _edges_for_mode(topology, mode) or topology.edges
        edges = _sample_edges(rng, mode_edges, minimum=2, maximum=4)
        nodes = _unique_sorted(
            (
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=2, maximum=len(skus))
    elif event_type == EventType.CONTRACT_ADDENDUM:
        pool = (
            sorted(topology.vip_customer_ids)
            if rng.next_float() < 0.7
            else sorted(topology.customer_ids)
        )
        customer = rng.choice(pool)
        candidates = _incident_edges(topology, customer) or topology.edges
        edges = _sample_edges(rng, candidates, minimum=1, maximum=2)
        nodes = _unique_sorted(
            (
                customer,
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=1, maximum=len(skus))
    elif event_type == EventType.WAREHOUSE_FAULT:
        hub = rng.choice(sorted(topology.hub_ids))
        candidates = _incident_edges(topology, hub) or topology.edges
        edges = _sample_edges(rng, candidates, minimum=2, maximum=4)
        nodes = _unique_sorted(
            (
                hub,
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=2, maximum=len(skus))
    else:  # CUSTOMS_INSPECTION
        coastal = sorted(topology.coastal_node_ids)
        node = rng.choice(coastal)
        candidates = _incident_edges(
            topology, node, modes=("SEA", "TRUCK")
        ) or _incident_edges(topology, node)
        edges = _sample_edges(rng, candidates, minimum=1, maximum=3)
        nodes = _unique_sorted(
            (
                node,
                *(edge.source_node_id for edge in edges),
                *(edge.target_node_id for edge in edges),
            )
        )
        selected_skus = _sample_ids(rng, skus, minimum=1, maximum=len(skus))

    return nodes, edges, _unique_modes(edges), selected_skus


def _unique_modes(edges: Sequence[CorridorEdge]) -> tuple[TransportMode, ...]:
    """Return unique modes in canonical TRUCK/RAIL/SEA order."""
    present = {edge.mode for edge in edges}
    ordered = tuple(mode for mode in _MODES if mode in present)
    if not ordered:
        raise ValueError("selected edges must cover at least one transport mode")
    return ordered


def _build_curve(
    shape: CurveShape,
    duration_hours: float,
    peak: float,
) -> tuple[SeverityCurvePoint, ...]:
    """Build a monotonic duration/severity curve peaking at ``peak``."""
    duration = round(duration_hours, 2)

    def point(fraction: float, value: float) -> SeverityCurvePoint:
        offset = (
            0.0
            if fraction <= 0.0
            else duration
            if fraction >= 1.0
            else round(duration * fraction, 2)
        )
        return SeverityCurvePoint(
            offset_hours=offset,
            severity_pct=round(min(100.0, max(0.0, value)), 1),
        )

    points: tuple[SeverityCurvePoint, ...]
    if shape == "ramp_plateau":
        points = (
            point(0.0, peak * 0.15),
            point(0.18, peak),
            point(0.72, peak * 0.92),
            point(1.0, peak * 0.1),
        )
    elif shape == "bell":
        points = (
            point(0.0, peak * 0.1),
            point(0.25, peak * 0.65),
            point(0.5, peak),
            point(0.75, peak * 0.55),
            point(1.0, 0.0),
        )
    elif shape == "step_decay":
        points = (
            point(0.0, peak),
            point(0.55, peak),
            point(0.82, peak * 0.6),
            point(1.0, 0.0),
        )
    elif shape == "spike_decay":
        points = (
            point(0.0, peak),
            point(0.18, peak * 0.82),
            point(0.55, peak * 0.35),
            point(1.0, 0.0),
        )
    else:  # double_peak
        points = (
            point(0.0, peak * 0.2),
            point(0.22, peak * 0.8),
            point(0.45, peak * 0.55),
            point(0.68, peak),
            point(1.0, peak * 0.1),
        )
    # Ensure exact peak value is present even after rounding.
    if max(item.severity_pct for item in points) != round(peak, 1):
        points = tuple(
            SeverityCurvePoint(
                offset_hours=item.offset_hours,
                severity_pct=round(peak, 1)
                if item.severity_pct
                == max(candidate.severity_pct for candidate in points)
                else item.severity_pct,
            )
            for item in points
        )
    return points


def _legal_trigger_for(
    rng: DeterministicPRNG,
    event_type: EventType,
) -> LegalTrigger:
    """Return the typed contractual/legal trigger for an event type."""
    if event_type == EventType.PORT_STRIKE:
        return LegalTrigger(
            kind="force_majeure",
            clause_id="11.3",
            title="Force Majeure — Port Strike",
            requires_written_notice=True,
            notice_window_hours=12,
            evidence_feed="dgt_datex2",
        )
    if event_type == EventType.CORRIDOR_CLOSURE_DGT:
        return LegalTrigger(
            kind="force_majeure",
            clause_id="11.3",
            title="Force Majeure — DGT Corridor Closure",
            requires_written_notice=True,
            notice_window_hours=12,
            evidence_feed="dgt_datex2",
        )
    if event_type == EventType.MARINE_STORM:
        return LegalTrigger(
            kind="force_majeure",
            clause_id="11.3",
            title="Force Majeure — Marine Storm",
            requires_written_notice=True,
            notice_window_hours=12,
            evidence_feed="open_meteo_marine",
        )
    if event_type == EventType.REFINERY_OUTAGE:
        return LegalTrigger(
            kind="supply_failure",
            clause_id="8.1",
            title="Supply Failure — Refinery Outage",
            requires_written_notice=True,
            notice_window_hours=24,
            evidence_feed="erp_ledger",
        )
    if event_type == EventType.CARRIER_CAPACITY_DROP:
        return LegalTrigger(
            kind="waiver_arbitrage",
            clause_id="4.1",
            title="Carrier Capacity Shortfall — Waiver Review",
            evidence_feed="contract_pdf",
        )
    if event_type == EventType.DEMAND_SPIKE:
        return LegalTrigger(
            kind="sla_cliff",
            clause_id="7.2",
            title="Demand Spike — VIP SLA Stoppage Cliff",
            evidence_feed="erp_ledger",
        )
    if event_type == EventType.FUEL_PRICE_SHOCK:
        feed: TelemetryFeed = (
            "ree_redata" if rng.next_float() < 0.35 else "miteco_fuel_prices"
        )
        return LegalTrigger(
            kind="price_indexation",
            clause_id="4.2",
            title="Fuel/Power Price Shock — Indexation Clause",
            evidence_feed=feed,
        )
    if event_type == EventType.CONTRACT_ADDENDUM:
        return LegalTrigger(
            kind="addendum_review",
            clause_id="7.2",
            title="Incoming Contract Addendum — Rule Diff Review",
            evidence_feed="contract_pdf",
        )
    if event_type == EventType.WAREHOUSE_FAULT:
        return LegalTrigger(
            kind="force_majeure",
            clause_id="11.3",
            title="Force Majeure — Hub Warehouse Fault",
            requires_written_notice=True,
            notice_window_hours=12,
            evidence_feed="erp_ledger",
        )
    return LegalTrigger(
        kind="customs_detention",
        clause_id="9.4",
        title="Customs Inspection Detention — Release Escalation",
        requires_written_notice=True,
        notice_window_hours=24,
        evidence_feed="dgt_datex2",
    )


def _measurements_for(
    rng: DeterministicPRNG,
    event_type: EventType,
    severity_score: float,
    trigger: LegalTrigger,
    modes: Sequence[TransportMode],
) -> dict[str, float]:
    """Sample deterministic telemetry measurements backing the proof hash."""
    intensity = severity_score / 100.0
    if event_type == EventType.PORT_STRIKE:
        return {
            "dock_queue_hours": round(rng.uniform(6.0, 36.0) * (0.6 + intensity), 2),
            "berthed_vessels": float(rng.randint(3, 14)),
            "crane_utilization_pct": round(rng.uniform(5.0, 35.0), 1),
        }
    if event_type == EventType.CORRIDOR_CLOSURE_DGT:
        return {
            "closure_length_km": round(rng.uniform(4.0, 85.0), 1),
            "detour_km": round(rng.uniform(12.0, 140.0), 1),
            "alert_level": float(rng.randint(3, 4)),
        }
    if event_type == EventType.MARINE_STORM:
        return {
            "wave_height_m": round(
                max(3.6, rng.uniform(3.6, 7.5) * intensity + 1.0), 2
            ),
            "wind_gusts_kmh": round(max(72.0, rng.uniform(72.0, 125.0) * intensity), 1),
            "precipitation_mm": round(rng.uniform(8.0, 60.0), 1),
        }
    if event_type == EventType.REFINERY_OUTAGE:
        return {
            "capacity_loss_pct": round(
                rng.uniform(25.0, 90.0) * (0.5 + intensity / 2), 1
            ),
            "flared_tonnes": round(rng.uniform(40.0, 320.0), 1),
            "restart_hours": round(rng.uniform(8.0, 36.0), 1),
        }
    if event_type == EventType.CARRIER_CAPACITY_DROP:
        return {
            "capacity_loss_pct": round(rng.uniform(15.0, 65.0), 1),
            "spot_rate_premium_pct": round(
                rng.uniform(8.0, 45.0) * (0.5 + intensity), 1
            ),
            "affected_lanes": float(rng.randint(1, 4)),
        }
    if event_type == EventType.DEMAND_SPIKE:
        return {
            "demand_spike_pct": round(
                rng.uniform(18.0, 95.0) * (0.5 + intensity / 2), 1
            ),
            "order_volume_t": round(rng.uniform(120.0, 640.0), 1),
            "vip_orders": float(rng.randint(1, 5)),
        }
    if event_type == EventType.FUEL_PRICE_SHOCK:
        if trigger.evidence_feed == "ree_redata":
            return {
                "electricity_price_eur_mwh": round(
                    rng.uniform(70.0, 240.0) * (0.6 + intensity / 2), 2
                ),
                "grid_carbon_gco2_kwh": round(rng.uniform(120.0, 310.0), 1),
                "price_delta_pct": round(rng.uniform(12.0, 55.0), 1),
            }
        return {
            "diesel_price_eur_per_l": round(
                rng.uniform(1.5, 2.4) * (0.7 + intensity / 3), 3
            ),
            "price_delta_pct": round(rng.uniform(8.0, 42.0), 1),
            "province_count": float(rng.randint(1, 8)),
        }
    if event_type == EventType.CONTRACT_ADDENDUM:
        return {
            "changed_clauses": float(rng.randint(1, 5)),
            "fee_delta_eur": round(rng.uniform(-12_000.0, 25_000.0), 0),
            "pages_affected": float(rng.randint(1, 6)),
        }
    if event_type == EventType.WAREHOUSE_FAULT:
        return {
            "buffer_loss_hours": round(rng.uniform(6.0, 48.0) * (0.5 + intensity), 1),
            "lost_tonnes": round(rng.uniform(25.0, 280.0), 1),
            "docked_modes": float(len(modes)),
        }
    return {
        "inspection_delay_hours": round(rng.uniform(3.0, 28.0) * (0.5 + intensity), 1),
        "documents_flagged": float(rng.randint(1, 12)),
        "containers_held": float(rng.randint(2, 24)),
    }


def _draft_cascades(
    rng: DeterministicPRNG,
    event_type: EventType,
    severity_score: float,
) -> tuple[_DraftCascade, ...]:
    """Sample the deterministic cascade set for one event draft."""
    cascades: list[_DraftCascade] = []
    for rule in _CASCADE_RULES[event_type]:
        if rule.probability < 1.0 and rng.next_float() >= rule.probability:
            continue
        delay = round(rng.uniform(rule.delay_range[0], rule.delay_range[1]), 2)
        cascade_severity = round(
            min(100.0, max(5.0, severity_score * rng.uniform(0.45, 0.9))), 1
        )
        impact = round(
            min(
                100.0,
                max(5.0, rng.uniform(12.0, 55.0) * (0.5 + severity_score / 200.0)),
            ),
            1,
        )
        cascades.append(
            _DraftCascade(
                target_event_type=rule.target,
                delay_hours=max(0.25, delay),
                severity_pct=cascade_severity,
                impact_pct=impact,
                rationale=rule.rationale,
            )
        )
    return tuple(cascades)


def _sample_event_types(rng: DeterministicPRNG, count: int) -> tuple[EventType, ...]:
    """Sample event types in shuffled full-taxonomy cycles."""
    cycles = (count + len(EVENT_TYPES) - 1) // len(EVENT_TYPES)
    sampled: list[EventType] = []
    for _ in range(cycles):
        cycle = [event_type.value for event_type in EVENT_TYPES]
        rng.shuffle(cycle)
        sampled.extend(EventType(value) for value in cycle)
    return tuple(sampled[:count])


@dataclass(frozen=True, slots=True)
class _DraftPlan:
    seed: int
    scenario: str
    event_rate: float
    horizon_hours: int
    reference_time: datetime
    topology: EventTopology
    stream_digest: str


class StochasticEventEngine:
    """Deterministic event generator bound to ``(seed, scenario, event_rate)``."""

    def __init__(
        self,
        *,
        seed: int = DEFAULT_SEED,
        scenario: str = DEFAULT_SCENARIO,
        event_rate: float = DEFAULT_EVENT_RATE,
        horizon_hours: int = DEFAULT_HORIZON_HOURS,
        reference_time: datetime = DEFAULT_BASE_TIME,
        topology: EventTopology | None = None,
    ) -> None:
        """Validate and freeze all deterministic generation inputs."""
        normalized_scenario = scenario.strip()
        if not normalized_scenario:
            raise ValueError("scenario must not be blank")
        if horizon_hours < 1 or horizon_hours > MAX_HORIZON_HOURS:
            raise ValueError(f"horizon_hours must be between 1 and {MAX_HORIZON_HOURS}")
        normalized_reference = (
            reference_time.replace(tzinfo=UTC)
            if reference_time.tzinfo is None
            else reference_time.astimezone(UTC)
        )
        resolved_topology = topology if topology is not None else DEFAULT_TOPOLOGY
        stream_digest = _derive_stream_digest(
            seed,
            normalized_scenario,
            event_rate,
            horizon_hours=horizon_hours,
            reference_time=normalized_reference,
            topology=resolved_topology,
        )
        self._plan = _DraftPlan(
            seed=int(seed),
            scenario=normalized_scenario,
            event_rate=float(event_rate),
            horizon_hours=int(horizon_hours),
            reference_time=normalized_reference,
            topology=resolved_topology,
            stream_digest=stream_digest,
        )

    @property
    def stream_id(self) -> str:
        """Return the deterministic stream identifier for these inputs."""
        return f"sim-{self._plan.stream_digest[:12]}"

    def generate(self) -> tuple[StochasticEvent, ...]:
        """Generate the deterministic event batch ordered by occurrence."""
        plan = self._plan
        stream_id = f"sim-{plan.stream_digest[:12]}"
        rng = DeterministicPRNG(
            derive_stream_seed(plan.seed, plan.scenario, plan.event_rate)
        )
        count = event_count_for(plan.event_rate, plan.horizon_hours)
        event_types = _sample_event_types(rng, count)
        drafts: list[_EventDraft] = []
        for order, event_type in enumerate(event_types):
            min_duration, max_duration = _DURATION_RANGES[event_type]
            duration = min(
                float(plan.horizon_hours),
                max(1.0, round(rng.uniform(min_duration, max_duration), 2)),
            )
            max_start = max(0.0, float(plan.horizon_hours) - duration)
            start_hour = round(rng.uniform(0.0, max_start), 2)
            severity_key = rng.weighted_choice(
                _SEVERITY_LEVELS, _SEVERITY_WEIGHTS[event_type]
            )
            severity = cast(EventSeverity, severity_key)
            low_score, high_score = _SEVERITY_BANDS[severity]
            severity_score = round(rng.uniform(low_score, high_score), 1)
            curve_shape = _CURVE_SHAPES[event_type]
            severity_curve = _build_curve(curve_shape, duration, severity_score)
            nodes, edges, modes, skus = _select_blocks(rng, event_type, plan.topology)
            legal_trigger = _legal_trigger_for(rng, event_type)
            measurements = _measurements_for(
                rng, event_type, severity_score, legal_trigger, modes
            )
            cascades = _draft_cascades(rng, event_type, severity_score)
            drafts.append(
                _EventDraft(
                    order=order,
                    event_type=event_type,
                    start_hour=start_hour,
                    duration_hours=duration,
                    severity=severity,
                    severity_score=severity_score,
                    curve_shape=curve_shape,
                    severity_curve=severity_curve,
                    affected_node_ids=nodes,
                    affected_edge_ids=tuple(edge.edge_id for edge in edges),
                    affected_modes=modes,
                    affected_sku_ids=skus,
                    legal_trigger=legal_trigger,
                    telemetry_measurements=measurements,
                    cascades=cascades,
                )
            )

        drafts.sort(
            key=lambda draft: (
                draft.start_hour,
                draft.event_type.value,
                draft.order,
            )
        )
        events: list[StochasticEvent] = []
        for sequence, draft in enumerate(drafts, start=1):
            event_id = f"{stream_id}-e{sequence:02d}"
            cascade_models = tuple(
                EventCascade(
                    cascade_id=f"{event_id}-c{index:02d}",
                    source_event_type=draft.event_type,
                    target_event_type=cascade.target_event_type,
                    delay_hours=cascade.delay_hours,
                    severity_pct=cascade.severity_pct,
                    impact_pct=cascade.impact_pct,
                    affected_node_ids=draft.affected_node_ids,
                    affected_edge_ids=draft.affected_edge_ids,
                    affected_modes=draft.affected_modes,
                    affected_sku_ids=draft.affected_sku_ids,
                    rationale=cascade.rationale,
                )
                for index, cascade in enumerate(draft.cascades, start=1)
            )
            occurred_at = plan.reference_time + timedelta(hours=draft.start_hour)
            event = StochasticEvent(
                event_id=event_id,
                stream_id=stream_id,
                sequence=sequence,
                event_type=draft.event_type,
                scenario=plan.scenario,
                seed=plan.seed,
                occurred_at=occurred_at,
                duration_hours=draft.duration_hours,
                severity=draft.severity,
                severity_score=draft.severity_score,
                curve_shape=draft.curve_shape,
                severity_curve=draft.severity_curve,
                affected_node_ids=draft.affected_node_ids,
                affected_edge_ids=draft.affected_edge_ids,
                affected_modes=draft.affected_modes,
                affected_sku_ids=draft.affected_sku_ids,
                legal_trigger=draft.legal_trigger,
                telemetry_measurements=draft.telemetry_measurements,
                telemetry_proof_sha256="0" * 64,
                cascades=cascade_models,
            )
            proof_payload = event.model_dump(
                mode="json", exclude={"telemetry_proof_sha256"}
            )
            proof_sha256 = compute_telemetry_proof_sha256(proof_payload)
            events.append(
                event.model_copy(update={"telemetry_proof_sha256": proof_sha256})
            )
        return tuple(events)

    def iterate(self) -> Iterator[StochasticEvent]:
        """Yield events one by one in deterministic occurrence order."""
        yield from self.generate()


EventEngine = StochasticEventEngine


def generate_events(
    seed: int = DEFAULT_SEED,
    scenario: str = DEFAULT_SCENARIO,
    event_rate: float = DEFAULT_EVENT_RATE,
    *,
    horizon_hours: int = DEFAULT_HORIZON_HOURS,
    reference_time: datetime = DEFAULT_BASE_TIME,
    topology: EventTopology | None = None,
) -> tuple[StochasticEvent, ...]:
    """Generate a deterministic event batch for ``(seed, scenario, event_rate)``."""
    return StochasticEventEngine(
        seed=seed,
        scenario=scenario,
        event_rate=event_rate,
        horizon_hours=horizon_hours,
        reference_time=reference_time,
        topology=topology,
    ).generate()


def verify_event_telemetry_proof(event: StochasticEvent) -> bool:
    """Return whether the event's ``telemetry_proof_sha256`` matches its payload."""
    payload = event.model_dump(mode="json", exclude={"telemetry_proof_sha256"})
    return compute_telemetry_proof_sha256(payload) == event.telemetry_proof_sha256


def compute_events_sha256(events: Sequence[StochasticEvent]) -> str:
    """Return the canonical SHA-256 digest of an ordered event batch."""
    payload = [event.model_dump(mode="json") for event in events]
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


__all__ = [
    "DEFAULT_BASE_TIME",
    "DEFAULT_EVENT_RATE",
    "DEFAULT_HORIZON_HOURS",
    "DEFAULT_SCENARIO",
    "DEFAULT_SEED",
    "DEFAULT_TOPOLOGY",
    "EVENT_TYPES",
    "MAX_EVENTS_PER_BATCH",
    "MAX_EVENT_RATE",
    "MAX_HORIZON_HOURS",
    "CorridorEdge",
    "CurveShape",
    "DeterministicPRNG",
    "EventCascade",
    "EventEngine",
    "EventSeverity",
    "EventTopology",
    "EventType",
    "LegalTrigger",
    "LegalTriggerKind",
    "SeverityCurvePoint",
    "StochasticEvent",
    "StochasticEventEngine",
    "TelemetryFeed",
    "build_default_topology",
    "canonical_json",
    "compute_events_sha256",
    "compute_telemetry_proof_sha256",
    "derive_stream_seed",
    "event_count_for",
    "generate_events",
    "verify_event_telemetry_proof",
]
