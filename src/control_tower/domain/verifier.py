"""Independent mathematical verifier for pure domain plans and legal evidence.

This module re-derives every hard invariant from ``SolverProblem`` and
``SolutionPlan`` without calling the optimizer: 72 h temporal inventory
conservation, lane capacity (weather closures, disruptions, bans, waiver
capacity uplift), ADR Class 3 segregation, rail minimum lots, Scope 3 math,
VIP stoppage cliffs, waiver ROI, and verbatim PDF citation / bbox integrity.

It is 100% pure Python + Pydantic (zero LLM/HTTP/DB/PDF imports) so it can be
used by the LangGraph verifier guardrail, evals and the proven-red CI gate.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .force_majeure import ForceMajeureEvaluation
from .models import (
    DomainEdge,
    ParetoFrontierResult,
    SolutionPlan,
    SolverProblem,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_FLOW_EPS = 1e-2
_ACCOUNT_EPS = 1e-6
_TOL_BALANCE = 0.05
_TOL_COST = 0.05
_TOL_CO2 = 1e-3
_TOL_RATIO = 0.05
_BBOX_TOL = 1e-6

MoveType = Literal["APPLY_WAIVER", "INVOKE_FORCE_MAJEURE", "SPOT_CHARTER"]


class VerificationIssue(BaseModel):
    """One deterministic invariant violation found by the verifier."""

    model_config = _FROZEN

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    entity_id: str | None = None
    bucket_index: int | None = None
    plan_id: str | None = None


class VerificationReport(BaseModel):
    """Aggregate verifier result; ``valid`` iff zero issues were found."""

    model_config = _FROZEN

    valid: bool
    plan_id: str | None = None
    issues: tuple[VerificationIssue, ...] = ()
    checked_flows: int = Field(default=0, ge=0)
    checked_inventory_points: int = Field(default=0, ge=0)
    recomputed_metrics: dict[str, float] = Field(default_factory=dict)


class CitationClaim(BaseModel):
    """Verbatim contract citation claimed by a plan, waiver or legal packet."""

    model_config = _FROZEN

    pdf_id: str = Field(min_length=1)
    doc_type: str = ""
    entity_id: str = ""
    clause_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    bbox_json: tuple[float, float, float, float]
    verbatim_quote: str = Field(min_length=1)


class ClauseEvidence(BaseModel):
    """Extracted page and bbox text supplied by the PDF ingestion boundary."""

    model_config = _FROZEN

    pdf_id: str = Field(min_length=1)
    doc_type: str = ""
    entity_id: str = ""
    clause_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    bbox_json: tuple[float, float, float, float]
    page_text: str = Field(min_length=1)
    bbox_text: str | None = None


class WaiverRoiClaim(BaseModel):
    """Solver-proven waiver / Force Majeure Unlock Move claim."""

    model_config = _FROZEN

    unlock_id: str = Field(min_length=1)
    move_type: MoveType = "APPLY_WAIVER"
    fee_eur: float = Field(ge=0.0)
    gross_savings_eur: float
    net_roi_eur: float
    roi_ratio: float | None = None
    citation: CitationClaim | None = None
    telemetry_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def normalize_whitespace(text: str) -> str:
    """Collapse whitespace so wrapped PDF text compares verbatim."""
    return " ".join(text.split())


def _issue(
    code: str,
    message: str,
    *,
    entity_id: str | None = None,
    bucket_index: int | None = None,
    plan_id: str | None = None,
) -> VerificationIssue:
    return VerificationIssue(
        code=code,
        message=message,
        entity_id=entity_id,
        bucket_index=bucket_index,
        plan_id=plan_id,
    )


def _report(
    issues: Sequence[VerificationIssue],
    *,
    plan_id: str | None = None,
    checked_flows: int = 0,
    checked_inventory_points: int = 0,
    recomputed_metrics: dict[str, float] | None = None,
) -> VerificationReport:
    return VerificationReport(
        valid=not issues,
        plan_id=plan_id,
        issues=tuple(issues),
        checked_flows=checked_flows,
        checked_inventory_points=checked_inventory_points,
        recomputed_metrics=recomputed_metrics or {},
    )


def _close(
    actual: float, expected: float, abs_tol: float, rel_tol: float = 1e-4
) -> bool:
    tolerance = max(abs_tol, rel_tol * abs(expected))
    return abs(actual - expected) <= tolerance


def _bbox_is_valid(bbox: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = bbox
    if not all(math.isfinite(value) for value in bbox):
        return False
    if not all(0.0 <= value <= 1.0 for value in bbox):
        return False
    return x0 < x1 and y0 < y1


def verify_citation(
    claim: CitationClaim,
    evidence: ClauseEvidence,
) -> VerificationReport:
    """Verify a citation matches extracted PDF text, page, clause and bbox."""
    issues: list[VerificationIssue] = []
    entity = f"{claim.pdf_id}:{claim.clause_id}:p{claim.page_number}"
    if claim.pdf_id != evidence.pdf_id:
        issues.append(
            _issue(
                "citation_pdf_mismatch",
                f"Claim cites {claim.pdf_id} but evidence is {evidence.pdf_id}",
                entity_id=entity,
            )
        )
    if claim.clause_id != evidence.clause_id:
        issues.append(
            _issue(
                "citation_clause_mismatch",
                f"Claim cites clause {claim.clause_id} but evidence is "
                f"{evidence.clause_id}",
                entity_id=entity,
            )
        )
    if claim.page_number != evidence.page_number:
        issues.append(
            _issue(
                "citation_page_mismatch",
                f"Claim cites page {claim.page_number} but evidence is page "
                f"{evidence.page_number}",
                entity_id=entity,
            )
        )
    if claim.entity_id and evidence.entity_id and claim.entity_id != evidence.entity_id:
        issues.append(
            _issue(
                "citation_entity_mismatch",
                f"Claim cites entity {claim.entity_id} but evidence is "
                f"{evidence.entity_id}",
                entity_id=entity,
            )
        )
    if not _bbox_is_valid(claim.bbox_json):
        issues.append(
            _issue(
                "citation_bbox_invalid",
                f"bbox {claim.bbox_json} is outside normalized page bounds or "
                "has non-positive area",
                entity_id=entity,
            )
        )
    if not _bbox_is_valid(evidence.bbox_json):
        issues.append(
            _issue(
                "citation_evidence_bbox_invalid",
                f"Evidence bbox {evidence.bbox_json} is invalid",
                entity_id=entity,
            )
        )
    if (
        _bbox_is_valid(claim.bbox_json)
        and _bbox_is_valid(evidence.bbox_json)
        and not (
            all(
                abs(claimed - trusted) <= _BBOX_TOL
                for claimed, trusted in zip(
                    claim.bbox_json, evidence.bbox_json, strict=True
                )
            )
        )
    ):
        issues.append(
            _issue(
                "citation_bbox_mismatch",
                f"Claim bbox {claim.bbox_json} differs from evidence bbox "
                f"{evidence.bbox_json}",
                entity_id=entity,
            )
        )
    quote = normalize_whitespace(claim.verbatim_quote)
    page_text = normalize_whitespace(evidence.page_text)
    if not quote or quote not in page_text:
        issues.append(
            _issue(
                "citation_quote_not_verbatim",
                "Verbatim quote is empty or not present in extracted page text",
                entity_id=entity,
            )
        )
    if evidence.bbox_text is not None:
        bbox_text = normalize_whitespace(evidence.bbox_text)
        if quote != bbox_text:
            issues.append(
                _issue(
                    "citation_bbox_text_mismatch",
                    "Verbatim quote does not match text extracted inside bbox",
                    entity_id=entity,
                )
            )
    return _report(issues)


def _active_waiver_state(
    problem: SolverProblem,
) -> tuple[
    float,
    bool,
    frozenset[str],
    frozenset[str],
    dict[tuple[str, str], float],
    float,
    float,
    frozenset[str],
    frozenset[str],
]:
    """Recompute aggregated waiver effects exactly as defined by the contract."""
    fee = 0.0
    waive_all_rail = False
    waived_edges: set[str] = set()
    lifted: set[str] = set()
    extra_supply: dict[tuple[str, str], float] = defaultdict(float)
    extra_cap_pct = 0.0
    sla_discount = 0.0
    sla_waived: set[str] = set()
    cliff_waived: set[str] = set()
    for waiver in problem.waivers:
        fee += waiver.fee_eur
        if waiver.waive_rail_min_lots:
            waive_all_rail = True
        waived_edges.update(waiver.waived_rail_edge_ids)
        lifted.update(waiver.lifted_constraint_ids)
        for node_id, sku_map in waiver.extra_terminal_supply_t.items():
            for sku_id, tonnes in sku_map.items():
                if tonnes > 0.0:
                    extra_supply[(node_id, sku_id)] += tonnes
        extra_cap_pct = max(extra_cap_pct, waiver.extra_edge_capacity_pct)
        sla_discount = max(sla_discount, waiver.sla_penalty_discount_pct)
        sla_waived.update(waiver.sla_waived_customer_ids)
        cliff_waived.update(waiver.cliff_waived_customer_ids)
    return (
        fee,
        waive_all_rail,
        frozenset(waived_edges),
        frozenset(lifted),
        dict(extra_supply),
        extra_cap_pct,
        max(0.0, 1.0 - sla_discount / 100.0),
        frozenset(sla_waived),
        frozenset(cliff_waived),
    )


def _active_bans(
    problem: SolverProblem, lifted: frozenset[str]
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    banned_nodes: set[str] = set()
    banned_edges: set[str] = set()
    banned_modes: set[str] = set()
    for constraint in problem.operator_constraints:
        if constraint.constraint_id in lifted:
            continue
        if constraint.kind == "ban_node":
            banned_nodes.add(constraint.target_id)
        elif constraint.kind == "ban_edge":
            banned_edges.add(constraint.target_id)
        elif constraint.kind == "ban_mode":
            banned_modes.add(constraint.target_id)
    return frozenset(banned_nodes), frozenset(banned_edges), frozenset(banned_modes)


def _edge_bucket_capacity(
    edge: DomainEdge,
    bucket: int,
    problem: SolverProblem,
    *,
    banned_nodes: frozenset[str],
    banned_edges: frozenset[str],
    banned_modes: frozenset[str],
    extra_cap_pct: float,
) -> float:
    """Independently recompute effective lane capacity for one bucket."""
    if (
        edge.source_node_id in banned_nodes
        or edge.target_node_id in banned_nodes
        or edge.edge_id in banned_edges
        or edge.mode in banned_modes
        or edge.is_sea_closed_by_weather()
    ):
        return 0.0
    factor = 1.0
    for disruption in problem.disruptions:
        if not (disruption.start_bucket <= bucket < disruption.end_bucket):
            continue
        hit = (
            edge.source_node_id in disruption.disrupted_node_ids
            or edge.target_node_id in disruption.disrupted_node_ids
            or edge.edge_id in disruption.disrupted_edge_ids
            or edge.mode in disruption.disrupted_modes
        )
        if hit:
            factor = min(factor, max(0.0, 1.0 - disruption.capacity_loss_pct / 100.0))
    if factor <= 0.0:
        return 0.0
    base = edge.bucket_capacity_tonnes(problem.bucket_hours) * factor
    return base * (1.0 + extra_cap_pct / 100.0)


def _incompatible_pairs(problem: SolverProblem) -> tuple[tuple[str, str], ...]:
    sku_ids = {sku.sku_id for sku in problem.skus}
    pairs: set[tuple[str, str]] = set()
    for sku in problem.skus:
        for other in sku.incompatible_sku_ids:
            if other in sku_ids and other != sku.sku_id:
                pair = (
                    (sku.sku_id, other) if sku.sku_id < other else (other, sku.sku_id)
                )
                pairs.add(pair)
    return tuple(sorted(pairs))


def _compare_metric(
    issues: list[VerificationIssue],
    name: str,
    actual: float,
    expected: float,
    *,
    plan_id: str,
    abs_tol: float,
) -> None:
    if not _close(actual, expected, abs_tol):
        issues.append(
            _issue(
                f"metric_{name}_mismatch",
                f"Plan metric {name}={actual} does not match recomputed {expected}",
                entity_id=name,
                plan_id=plan_id,
            )
        )


def _check_metrics(
    issues: list[VerificationIssue],
    problem: SolverProblem,
    plan: SolutionPlan,
    *,
    transport_cost: float,
    scope3_tco2e: float,
    waiver_fee: float,
    sla_penalty: float,
    cliff_penalty: float,
    carbon_penalty: float,
    total_delay_hours: float,
    weighted_transit_hours: float,
    vip_late_hours: float,
    unmet_final: float,
    total_delivered: float,
    vip_cliffs: tuple[str, ...],
    mode_shares: dict[str, float],
) -> dict[str, float]:
    """Compare declared plan metrics against independently recomputed values."""
    total_cost = (
        transport_cost + waiver_fee + sla_penalty + cliff_penalty + carbon_penalty
    )
    metrics = plan.metrics
    _compare_metric(
        issues,
        "transport_cost_eur",
        metrics.transport_cost_eur,
        transport_cost,
        plan_id=plan.plan_id,
        abs_tol=_TOL_COST,
    )
    _compare_metric(
        issues,
        "scope3_tco2e",
        metrics.scope3_tco2e,
        scope3_tco2e,
        plan_id=plan.plan_id,
        abs_tol=_TOL_CO2,
    )
    _compare_metric(
        issues,
        "waiver_fee_eur",
        metrics.waiver_fee_eur,
        waiver_fee,
        plan_id=plan.plan_id,
        abs_tol=_TOL_COST,
    )
    _compare_metric(
        issues,
        "sla_penalty_eur",
        metrics.sla_penalty_eur,
        sla_penalty,
        plan_id=plan.plan_id,
        abs_tol=_TOL_COST,
    )
    _compare_metric(
        issues,
        "cliff_penalty_eur",
        metrics.cliff_penalty_eur,
        cliff_penalty,
        plan_id=plan.plan_id,
        abs_tol=_TOL_COST,
    )
    _compare_metric(
        issues,
        "carbon_penalty_eur",
        metrics.carbon_penalty_eur,
        carbon_penalty,
        plan_id=plan.plan_id,
        abs_tol=_TOL_COST,
    )
    _compare_metric(
        issues,
        "total_cost_eur",
        metrics.total_cost_eur,
        total_cost,
        plan_id=plan.plan_id,
        abs_tol=_TOL_COST,
    )
    _compare_metric(
        issues,
        "total_delay_hours",
        metrics.total_delay_hours,
        total_delay_hours,
        plan_id=plan.plan_id,
        abs_tol=_TOL_BALANCE,
    )
    _compare_metric(
        issues,
        "weighted_transit_hours",
        metrics.weighted_transit_hours,
        weighted_transit_hours,
        plan_id=plan.plan_id,
        abs_tol=_TOL_BALANCE,
    )
    _compare_metric(
        issues,
        "vip_late_hours",
        metrics.vip_late_hours,
        vip_late_hours,
        plan_id=plan.plan_id,
        abs_tol=_TOL_BALANCE,
    )
    _compare_metric(
        issues,
        "unmet_final_tonnes",
        metrics.unmet_final_tonnes,
        unmet_final,
        plan_id=plan.plan_id,
        abs_tol=_TOL_BALANCE,
    )
    _compare_metric(
        issues,
        "total_delivered_tonnes",
        metrics.total_delivered_tonnes,
        total_delivered,
        plan_id=plan.plan_id,
        abs_tol=_TOL_BALANCE,
    )
    if tuple(metrics.vip_cliffs_triggered) != vip_cliffs:
        issues.append(
            _issue(
                "metric_vip_cliffs_triggered_mismatch",
                f"Declared cliffs {metrics.vip_cliffs_triggered} differ from "
                f"recomputed {vip_cliffs}",
                entity_id="vip_cliffs_triggered",
                plan_id=plan.plan_id,
            )
        )
    for mode, expected_share in mode_shares.items():
        field_name = f"{mode.lower()}_share_pct"
        declared = getattr(metrics, field_name)
        _compare_metric(
            issues,
            field_name,
            declared,
            expected_share,
            plan_id=plan.plan_id,
            abs_tol=_TOL_RATIO,
        )
    return {
        "total_cost_eur": total_cost,
        "transport_cost_eur": transport_cost,
        "waiver_fee_eur": waiver_fee,
        "sla_penalty_eur": sla_penalty,
        "cliff_penalty_eur": cliff_penalty,
        "carbon_penalty_eur": carbon_penalty,
        "scope3_tco2e": scope3_tco2e,
        "total_delay_hours": total_delay_hours,
        "weighted_transit_hours": weighted_transit_hours,
        "vip_late_hours": vip_late_hours,
        "unmet_final_tonnes": unmet_final,
        "total_delivered_tonnes": total_delivered,
    }


def verify_plan(problem: SolverProblem, plan: SolutionPlan) -> VerificationReport:
    """Independently audit one ``SolutionPlan`` against all hard invariants."""
    issues: list[VerificationIssue] = []
    plan_id = plan.plan_id
    if plan.status not in {"OPTIMAL", "FEASIBLE"}:
        issues.append(
            _issue(
                "plan_status_not_viable",
                f"Plan status {plan.status} is not a feasible schedule",
                plan_id=plan_id,
            )
        )

    node_by_id = {node.node_id: node for node in problem.nodes}
    edge_by_id = {edge.edge_id: edge for edge in problem.edges}
    sku_by_id = {sku.sku_id: sku for sku in problem.skus}
    bucket_count = problem.bucket_count
    bucket_hours = problem.bucket_hours
    (
        waiver_fee,
        waive_all_rail,
        waived_edges,
        lifted,
        extra_supply,
        extra_cap_pct,
        sla_factor,
        sla_waived,
        cliff_waived,
    ) = _active_waiver_state(problem)
    banned_nodes, banned_edges, banned_modes = _active_bans(problem, lifted)

    initial_stock: dict[tuple[str, str], float] = defaultdict(float)
    for entry in problem.initial_inventory:
        initial_stock[(entry.node_id, entry.sku_id)] += entry.quantity_t
    for supply_key, supply_tonnes in extra_supply.items():
        initial_stock[supply_key] += supply_tonnes
    replen_map: dict[tuple[str, str, int], float] = defaultdict(float)
    for rep in problem.replenishments:
        replen_map[(rep.node_id, rep.sku_id, rep.bucket_index)] += rep.quantity_t
    demand_map: dict[tuple[str, str, int], float] = defaultdict(float)
    customer_demanded: dict[str, set[str]] = defaultdict(set)
    for demand_entry in problem.demands:
        demand_map[
            (
                demand_entry.customer_id,
                demand_entry.sku_id,
                demand_entry.bucket_index,
            )
        ] += demand_entry.quantity_t
        customer_demanded[demand_entry.customer_id].add(demand_entry.sku_id)
    active_skus = {
        sku_id
        for sku_id in sku_by_id
        if any(demand_key[1] == sku_id for demand_key in demand_map)
    }

    by_edge_bucket: dict[tuple[str, int], dict[str, float]] = defaultdict(
        lambda: defaultdict(float)
    )
    outflow: dict[tuple[str, str, int], float] = defaultdict(float)
    inflow: dict[tuple[str, str, int], float] = defaultdict(float)
    arrived_to_customer: dict[tuple[str, str, int], float] = defaultdict(float)
    transport_cost = 0.0
    scope3 = 0.0
    weighted_transit_num = 0.0
    total_flow_tonnes = 0.0
    mode_tonnes: dict[str, float] = {"RAIL": 0.0, "TRUCK": 0.0, "SEA": 0.0}

    for flow in plan.flows:
        edge = edge_by_id.get(flow.edge_id)
        if edge is None:
            issues.append(
                _issue(
                    "flow_unknown_edge",
                    f"Flow references unknown edge {flow.edge_id}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
            continue
        if flow.sku_id not in sku_by_id:
            issues.append(
                _issue(
                    "flow_unknown_sku",
                    f"Flow on {flow.edge_id} references unknown SKU {flow.sku_id}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
            continue
        if (
            flow.source_node_id != edge.source_node_id
            or flow.target_node_id != edge.target_node_id
            or flow.mode != edge.mode
        ):
            issues.append(
                _issue(
                    "flow_edge_metadata_mismatch",
                    f"Flow metadata disagrees with edge {flow.edge_id}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        if not 0 <= flow.bucket_index < bucket_count:
            issues.append(
                _issue(
                    "flow_bucket_out_of_range",
                    f"Flow bucket {flow.bucket_index} outside [0, {bucket_count})",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
            continue
        expected_arrival = flow.bucket_index + edge.transit_buckets(bucket_hours)
        if flow.arrival_bucket != expected_arrival:
            issues.append(
                _issue(
                    "flow_arrival_bucket_mismatch",
                    f"Flow on {flow.edge_id} arrives at bucket "
                    f"{flow.arrival_bucket}, expected {expected_arrival}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        if not 0 <= flow.arrival_bucket < bucket_count:
            issues.append(
                _issue(
                    "flow_arrival_out_of_horizon",
                    f"Flow on {flow.edge_id} arrives at bucket "
                    f"{flow.arrival_bucket} outside [0, {bucket_count})",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        source_node = node_by_id.get(edge.source_node_id)
        if source_node is not None and source_node.node_type == "customer":
            issues.append(
                _issue(
                    "flow_from_customer",
                    f"Customer node {edge.source_node_id} cannot originate flows",
                    entity_id=edge.source_node_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        target_node = node_by_id.get(edge.target_node_id)
        if (
            target_node is not None
            and target_node.node_type == "customer"
            and flow.sku_id not in customer_demanded.get(edge.target_node_id, set())
        ):
            issues.append(
                _issue(
                    "flow_sku_not_demanded",
                    f"Flow on {flow.edge_id} delivers SKU {flow.sku_id} to "
                    f"{edge.target_node_id}, which never ordered it",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        if edge.source_node_id in banned_nodes or edge.target_node_id in banned_nodes:
            issues.append(
                _issue(
                    "banned_node_used",
                    f"Flow on {flow.edge_id} uses banned node",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        if flow.edge_id in banned_edges:
            issues.append(
                _issue(
                    "banned_edge_used",
                    f"Flow uses banned edge {flow.edge_id}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        if edge.mode in banned_modes:
            issues.append(
                _issue(
                    "banned_mode_used",
                    f"Flow uses banned mode {edge.mode} on {flow.edge_id}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )

        expected_cost = flow.tonnes * edge.effective_cost_eur_per_tonne()
        if not _close(flow.cost_eur, expected_cost, _TOL_COST):
            issues.append(
                _issue(
                    "flow_cost_mismatch",
                    f"Flow cost {flow.cost_eur} != {expected_cost} on {flow.edge_id}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )
        expected_co2 = flow.tonnes * edge.effective_co2_t_per_tonne()
        if not _close(flow.co2_t, expected_co2, _TOL_CO2):
            issues.append(
                _issue(
                    "flow_co2_mismatch",
                    f"Flow Scope 3 {flow.co2_t} != {expected_co2} on {flow.edge_id}",
                    entity_id=flow.edge_id,
                    bucket_index=flow.bucket_index,
                    plan_id=plan_id,
                )
            )

        by_edge_bucket[(flow.edge_id, flow.bucket_index)][flow.sku_id] += flow.tonnes
        outflow[(edge.source_node_id, flow.sku_id, flow.bucket_index)] += flow.tonnes
        inflow[(edge.target_node_id, flow.sku_id, flow.arrival_bucket)] += flow.tonnes
        transport_cost += expected_cost
        scope3 += expected_co2
        total_flow_tonnes += flow.tonnes
        weighted_transit_num += flow.tonnes * edge.transit_hours
        mode_tonnes[edge.mode] += flow.tonnes
        if target_node is not None and target_node.node_type == "customer":
            arrived_to_customer[
                (edge.target_node_id, flow.sku_id, flow.arrival_bucket)
            ] += flow.tonnes

    incompatible = (
        _incompatible_pairs(problem) if problem.enforce_adr_segregation else ()
    )
    for (edge_id, bucket), sku_totals in sorted(by_edge_bucket.items()):
        edge = edge_by_id[edge_id]
        total = sum(sku_totals.values())
        capacity = _edge_bucket_capacity(
            edge,
            bucket,
            problem,
            banned_nodes=banned_nodes,
            banned_edges=banned_edges,
            banned_modes=banned_modes,
            extra_cap_pct=extra_cap_pct,
        )
        if total > capacity + _FLOW_EPS:
            issues.append(
                _issue(
                    "capacity_exceeded",
                    f"Flow {total:.3f} t exceeds capacity {capacity:.3f} t on "
                    f"{edge_id} bucket {bucket}",
                    entity_id=edge_id,
                    bucket_index=bucket,
                    plan_id=plan_id,
                )
            )
        if (
            edge.mode == "RAIL"
            and edge.min_lot_tonnes is not None
            and problem.enforce_rail_min_lots
            and not waive_all_rail
            and edge_id not in waived_edges
            and total > _FLOW_EPS
            and total + _FLOW_EPS < edge.min_lot_tonnes
        ):
            issues.append(
                _issue(
                    "rail_min_lot_violation",
                    f"RAIL flow {total:.3f} t is below minimum lot "
                    f"{edge.min_lot_tonnes} t on {edge_id} bucket {bucket}",
                    entity_id=edge_id,
                    bucket_index=bucket,
                    plan_id=plan_id,
                )
            )
        if problem.enforce_adr_segregation:
            for sku_a, sku_b in incompatible:
                if (
                    sku_totals.get(sku_a, 0.0) > _FLOW_EPS
                    and sku_totals.get(sku_b, 0.0) > _FLOW_EPS
                ):
                    issues.append(
                        _issue(
                            "adr_segregation_violation",
                            f"Incompatible SKUs {sku_a}+{sku_b} co-loaded on "
                            f"{edge_id} bucket {bucket}",
                            entity_id=edge_id,
                            bucket_index=bucket,
                            plan_id=plan_id,
                        )
                    )

    active_lots = set(plan.active_rail_lots)
    for (edge_id, bucket), sku_totals in sorted(by_edge_bucket.items()):
        edge = edge_by_id[edge_id]
        if (
            edge.mode != "RAIL"
            or edge.min_lot_tonnes is None
            or not problem.enforce_rail_min_lots
            or waive_all_rail
            or edge_id in waived_edges
        ):
            continue
        has_flow = sum(sku_totals.values()) > _FLOW_EPS
        if has_flow and (edge_id, bucket) not in active_lots:
            issues.append(
                _issue(
                    "active_rail_lot_missing",
                    f"Min-lot RAIL dispatch on {edge_id} bucket {bucket} not "
                    "declared in active_rail_lots",
                    entity_id=edge_id,
                    bucket_index=bucket,
                    plan_id=plan_id,
                )
            )
    for edge_id, bucket in sorted(active_lots):
        edge = edge_by_id.get(edge_id)
        if edge is None or edge.mode != "RAIL":
            issues.append(
                _issue(
                    "active_rail_lot_invalid_edge",
                    f"active_rail_lots references non-RAIL/unknown edge {edge_id}",
                    entity_id=edge_id,
                    bucket_index=bucket,
                    plan_id=plan_id,
                )
            )
        elif sum(by_edge_bucket.get((edge_id, bucket), {}).values()) <= _FLOW_EPS:
            issues.append(
                _issue(
                    "active_rail_lot_without_flow",
                    f"active_rail_lots lists {edge_id} bucket {bucket} with no flow",
                    entity_id=edge_id,
                    bucket_index=bucket,
                    plan_id=plan_id,
                )
            )

    # Temporal inventory conservation for terminals and hubs.
    inventory_map: dict[tuple[str, str, int], float] = {}
    for inventory_point in plan.inventory_trajectory:
        inv_key = (
            inventory_point.node_id,
            inventory_point.sku_id,
            inventory_point.bucket_index,
        )
        if inv_key in inventory_map:
            issues.append(
                _issue(
                    "duplicate_inventory_point",
                    f"Duplicate inventory point {inv_key}",
                    entity_id=f"{inventory_point.node_id}:{inventory_point.sku_id}",
                    bucket_index=inventory_point.bucket_index,
                    plan_id=plan_id,
                )
            )
        inventory_map[inv_key] = inventory_point.ending_tonnes
        if (
            inventory_point.node_id not in node_by_id
            or inventory_point.sku_id not in sku_by_id
        ):
            issues.append(
                _issue(
                    "inventory_unknown_entity",
                    f"Inventory point references unknown {inv_key}",
                    entity_id=f"{inventory_point.node_id}:{inventory_point.sku_id}",
                    bucket_index=inventory_point.bucket_index,
                    plan_id=plan_id,
                )
            )
        elif node_by_id[inventory_point.node_id].node_type == "customer":
            issues.append(
                _issue(
                    "inventory_point_for_customer",
                    f"Customer {inventory_point.node_id} must not carry ending "
                    "inventory",
                    entity_id=inventory_point.node_id,
                    bucket_index=inventory_point.bucket_index,
                    plan_id=plan_id,
                )
            )
    non_customer_nodes = [
        node.node_id for node in problem.nodes if node.node_type != "customer"
    ]
    expected_inventory_keys = {
        (node_id, sku_id, bucket)
        for node_id in non_customer_nodes
        for sku_id in active_skus
        for bucket in range(bucket_count)
    }
    actual_inventory_keys = set(inventory_map)
    combined_node_skus = sorted(
        {
            (node_id, sku_id)
            for node_id, sku_id, _bucket in expected_inventory_keys
            | actual_inventory_keys
        }
    )
    for node_id, sku_id in combined_node_skus:
        if node_id not in node_by_id or sku_id not in sku_by_id:
            continue
        if node_by_id[node_id].node_type == "customer":
            continue
        running = initial_stock.get((node_id, sku_id), 0.0)
        for bucket in range(bucket_count):
            expected = (
                running
                + replen_map.get((node_id, sku_id, bucket), 0.0)
                + inflow.get((node_id, sku_id, bucket), 0.0)
                - outflow.get((node_id, sku_id, bucket), 0.0)
            )
            running = expected
            inv_key = (node_id, sku_id, bucket)
            if inv_key not in inventory_map:
                if inv_key in expected_inventory_keys:
                    issues.append(
                        _issue(
                            "missing_inventory_point",
                            f"Missing inventory point {inv_key}",
                            entity_id=f"{node_id}:{sku_id}",
                            bucket_index=bucket,
                            plan_id=plan_id,
                        )
                    )
                continue
            actual = inventory_map[inv_key]
            if actual < -_TOL_BALANCE:
                issues.append(
                    _issue(
                        "negative_inventory",
                        f"Inventory {actual} < 0 at {inv_key}",
                        entity_id=f"{node_id}:{sku_id}",
                        bucket_index=bucket,
                        plan_id=plan_id,
                    )
                )
            if not _close(actual, expected, _TOL_BALANCE):
                issues.append(
                    _issue(
                        "inventory_conservation_violation",
                        f"Inventory {actual} != expected {expected} at {inv_key}",
                        entity_id=f"{node_id}:{sku_id}",
                        bucket_index=bucket,
                        plan_id=plan_id,
                    )
                )

    # Customer backlog, deliveries, SLA penalties and VIP stoppage cliffs.
    backlog_map: dict[tuple[str, str, int], tuple[float, float, bool]] = {}
    for backlog_point in plan.customer_backlog:
        bl_key = (
            backlog_point.customer_id,
            backlog_point.sku_id,
            backlog_point.bucket_index,
        )
        if bl_key in backlog_map:
            issues.append(
                _issue(
                    "duplicate_backlog_point",
                    f"Duplicate backlog point {bl_key}",
                    entity_id=f"{backlog_point.customer_id}:{backlog_point.sku_id}",
                    bucket_index=backlog_point.bucket_index,
                    plan_id=plan_id,
                )
            )
        backlog_map[bl_key] = (
            backlog_point.delivered_tonnes,
            backlog_point.backlog_tonnes,
            backlog_point.late,
        )
    expected_backlog: dict[tuple[str, str, int], float] = {}
    delivered_minus: dict[tuple[str, str, int], float] = {}
    for customer_id in sorted(customer_demanded):
        for sku_id in sorted(customer_demanded[customer_id]):
            previous = 0.0
            for bucket in range(bucket_count):
                delivered = arrived_to_customer.get((customer_id, sku_id, bucket), 0.0)
                demand_qty = demand_map.get((customer_id, sku_id, bucket), 0.0)
                raw_backlog = previous + demand_qty - delivered
                if raw_backlog < -_TOL_BALANCE:
                    issues.append(
                        _issue(
                            "backlog_negative",
                            f"Delivered {delivered} t exceeds demand + backlog at "
                            f"{customer_id}:{sku_id} bucket {bucket}",
                            entity_id=f"{customer_id}:{sku_id}",
                            bucket_index=bucket,
                            plan_id=plan_id,
                        )
                    )
                expected = (
                    raw_backlog
                    if raw_backlog < -_TOL_BALANCE
                    else max(0.0, raw_backlog)
                )
                expected_backlog[(customer_id, sku_id, bucket)] = expected
                delivered_minus[(customer_id, sku_id, bucket)] = delivered
                bl_key = (customer_id, sku_id, bucket)
                backlog_entry = backlog_map.get(bl_key)
                if backlog_entry is None:
                    issues.append(
                        _issue(
                            "missing_backlog_point",
                            f"Missing customer backlog point {bl_key}",
                            entity_id=f"{customer_id}:{sku_id}",
                            bucket_index=bucket,
                            plan_id=plan_id,
                        )
                    )
                else:
                    declared_delivered = backlog_entry[0]
                    declared_backlog = backlog_entry[1]
                    declared_late = backlog_entry[2]
                    if not _close(declared_delivered, delivered, _TOL_BALANCE):
                        issues.append(
                            _issue(
                                "delivered_mismatch",
                                f"Declared delivered {declared_delivered} != "
                                f"flow arrivals {delivered} at {bl_key}",
                                entity_id=f"{customer_id}:{sku_id}",
                                bucket_index=bucket,
                                plan_id=plan_id,
                            )
                        )
                    if not _close(declared_backlog, expected, _TOL_BALANCE):
                        issues.append(
                            _issue(
                                "backlog_conservation_violation",
                                f"Declared backlog {declared_backlog} != "
                                f"recomputed {expected} at {bl_key}",
                                entity_id=f"{customer_id}:{sku_id}",
                                bucket_index=bucket,
                                plan_id=plan_id,
                            )
                        )
                    expected_late = expected > _ACCOUNT_EPS
                    if declared_late != expected_late:
                        issues.append(
                            _issue(
                                "late_flag_mismatch",
                                f"Declared late={declared_late} != {expected_late} "
                                f"at {bl_key}",
                                entity_id=f"{customer_id}:{sku_id}",
                                bucket_index=bucket,
                                plan_id=plan_id,
                            )
                        )
                previous = expected

    total_delivered = 0.0
    sla_penalty = 0.0
    total_delay_hours = 0.0
    vip_late_hours = 0.0
    vip_cliffs: list[str] = []
    cliff_penalty = 0.0
    for customer_id in sorted(customer_demanded):
        node = node_by_id[customer_id]
        late_flags: list[bool] = []
        for sku_id in sorted(customer_demanded[customer_id]):
            for bucket in range(bucket_count):
                total_delivered += delivered_minus.get(
                    (customer_id, sku_id, bucket), 0.0
                )
        for bucket in range(bucket_count):
            bucket_backlog = sum(
                expected_backlog.get((customer_id, sku_id, bucket), 0.0)
                for sku_id in customer_demanded[customer_id]
            )
            is_late = bucket_backlog > _ACCOUNT_EPS
            late_flags.append(is_late)
            if is_late:
                total_delay_hours += bucket_hours
                eff_sla = (
                    0.0
                    if customer_id in sla_waived
                    else node.sla_penalty_eur_per_hour * sla_factor
                )
                sla_penalty += eff_sla * bucket_hours
                if node.tier == "VIP":
                    vip_late_hours += bucket_hours
        cliff_eur = 0.0 if customer_id in cliff_waived else node.stoppage_cliff_eur
        if node.tier == "VIP" and cliff_eur > 0.0:
            threshold_buckets = max(
                1, math.ceil(node.stoppage_threshold_hours / bucket_hours)
            )
            streak = 0
            for flag in late_flags:
                streak = streak + 1 if flag else 0
                if streak >= threshold_buckets:
                    vip_cliffs.append(customer_id)
                    cliff_penalty += cliff_eur
                    break

    unmet_final = 0.0
    if bucket_count > 0:
        last_bucket = bucket_count - 1
        for customer_id in sorted(customer_demanded):
            for sku_id in sorted(customer_demanded[customer_id]):
                unmet_final += expected_backlog.get(
                    (customer_id, sku_id, last_bucket), 0.0
                )
    if not problem.allow_final_backlog and unmet_final > _TOL_BALANCE:
        issues.append(
            _issue(
                "final_backlog_present",
                f"Unmet final demand {unmet_final} t with final backlog disallowed",
                entity_id="unmet_final_tonnes",
                plan_id=plan_id,
            )
        )

    carbon_penalty = problem.carbon_price_eur_per_tco2 * scope3
    if (
        problem.carbon_budget_tco2 is not None
        and problem.carbon_excess_penalty_eur_per_tco2 > 0.0
    ):
        carbon_penalty += (
            max(0.0, scope3 - problem.carbon_budget_tco2)
            * problem.carbon_excess_penalty_eur_per_tco2
        )
    denom = max(total_flow_tonnes, 1e-9)
    weighted_transit_hours = weighted_transit_num / denom
    mode_shares = {
        "RAIL": 100.0 * mode_tonnes["RAIL"] / denom,
        "TRUCK": 100.0 * mode_tonnes["TRUCK"] / denom,
        "SEA": 100.0 * mode_tonnes["SEA"] / denom,
    }

    recomputed = _check_metrics(
        issues,
        problem,
        plan,
        transport_cost=transport_cost,
        scope3_tco2e=scope3,
        waiver_fee=waiver_fee,
        sla_penalty=sla_penalty,
        cliff_penalty=cliff_penalty,
        carbon_penalty=carbon_penalty,
        total_delay_hours=total_delay_hours,
        weighted_transit_hours=weighted_transit_hours,
        vip_late_hours=vip_late_hours,
        unmet_final=unmet_final,
        total_delivered=total_delivered,
        vip_cliffs=tuple(vip_cliffs),
        mode_shares=mode_shares,
    )
    return _report(
        issues,
        plan_id=plan_id,
        checked_flows=len(plan.flows),
        checked_inventory_points=len(plan.inventory_trajectory),
        recomputed_metrics=recomputed,
    )


def verify_pareto_frontier(
    problem: SolverProblem,
    result: ParetoFrontierResult,
) -> VerificationReport:
    """Verify every plan in a Pareto result and enforce honest INFEASIBLE.

    Args:
        problem: Original solver problem.
        result: Pareto frontier result emitted by ``solve_pareto_frontier``.
    """
    issues: list[VerificationIssue] = []
    if result.incident_id != problem.incident_id:
        issues.append(
            _issue(
                "incident_id_mismatch",
                f"Result incident {result.incident_id} does not match problem "
                f"{problem.incident_id}",
                entity_id=result.incident_id,
            )
        )
    if result.status == "INFEASIBLE":
        if result.plans:
            issues.append(
                _issue(
                    "infeasible_result_has_plans",
                    "INFEASIBLE result must not contain hallucinated plans",
                )
            )
        return _report(issues)
    if result.status in {"OPTIMAL", "FEASIBLE"} and not result.plans:
        issues.append(
            _issue(
                "feasible_result_without_plans",
                f"{result.status} result contains no plans",
            )
        )
    plan_ids = {plan.plan_id for plan in result.plans}
    for anchor, plan_id in sorted(result.anchors.items()):
        if plan_id not in plan_ids:
            issues.append(
                _issue(
                    "anchor_unknown_plan",
                    f"Anchor {anchor} references unknown plan {plan_id}",
                    entity_id=str(anchor),
                )
            )
    checked_flows = 0
    checked_inventory = 0
    for plan in result.plans:
        report = verify_plan(problem, plan)
        checked_flows += report.checked_flows
        checked_inventory += report.checked_inventory_points
        issues.extend(report.issues)
    return _report(
        issues,
        checked_flows=checked_flows,
        checked_inventory_points=checked_inventory,
    )


def _sum_waiver_fees(problem: SolverProblem) -> float:
    return sum(waiver.fee_eur for waiver in problem.waivers)


def verify_unlock_move(
    *,
    baseline_problem: SolverProblem,
    baseline_plan: SolutionPlan,
    counterfactual_problem: SolverProblem,
    counterfactual_plan: SolutionPlan,
    claim: WaiverRoiClaim,
    clause_evidence: ClauseEvidence | None = None,
    force_majeure_evaluation: ForceMajeureEvaluation | None = None,
    require_citation: bool = True,
) -> VerificationReport:
    """Verify a solver-backed Unlock Move claim (ROI, citation, Force Majeure).

    Gross savings are measured before the contractual waiver fee while net ROI
    is the true cost improvement after charging the fee. The counterfactual
    plan must include the fee in ``metrics.waiver_fee_eur``.
    """
    issues: list[VerificationIssue] = []
    baseline_report = verify_plan(baseline_problem, baseline_plan)
    counter_report = verify_plan(counterfactual_problem, counterfactual_plan)
    issues.extend(baseline_report.issues)
    issues.extend(counter_report.issues)

    baseline_fees = _sum_waiver_fees(baseline_problem)
    counter_fees = _sum_waiver_fees(counterfactual_problem)
    actual_fee = counter_fees - baseline_fees
    if not _close(actual_fee, claim.fee_eur, _TOL_COST):
        issues.append(
            _issue(
                "waiver_fee_mismatch",
                f"Claim fee {claim.fee_eur} EUR differs from counterfactual "
                f"waiver fee delta {actual_fee} EUR",
                entity_id=claim.unlock_id,
            )
        )
    if not _close(
        counterfactual_plan.metrics.waiver_fee_eur,
        counter_fees,
        _TOL_COST,
    ):
        issues.append(
            _issue(
                "counterfactual_fee_not_charged",
                "Counterfactual plan metrics do not include the waiver fee",
                entity_id=claim.unlock_id,
            )
        )
    baseline_cost = baseline_plan.metrics.total_cost_eur
    counter_cost = counterfactual_plan.metrics.total_cost_eur
    gross_savings = baseline_cost - (counter_cost - actual_fee)
    net_roi = gross_savings - actual_fee
    if not _close(claim.gross_savings_eur, gross_savings, _TOL_COST):
        issues.append(
            _issue(
                "waiver_gross_savings_mismatch",
                f"Claim gross savings {claim.gross_savings_eur} EUR != solver "
                f"{gross_savings} EUR",
                entity_id=claim.unlock_id,
            )
        )
    if not _close(claim.net_roi_eur, net_roi, _TOL_COST):
        issues.append(
            _issue(
                "waiver_net_roi_mismatch",
                f"Claim net ROI {claim.net_roi_eur} EUR != solver {net_roi} EUR",
                entity_id=claim.unlock_id,
            )
        )
    if net_roi <= _ACCOUNT_EPS:
        issues.append(
            _issue(
                "waiver_non_positive_roi",
                f"Solver-proven net ROI {net_roi} EUR is not positive",
                entity_id=claim.unlock_id,
            )
        )
    if claim.roi_ratio is not None:
        if actual_fee <= _ACCOUNT_EPS:
            expected_ratio = 0.0
        else:
            expected_ratio = gross_savings / actual_fee
        if not _close(claim.roi_ratio, expected_ratio, _TOL_RATIO):
            issues.append(
                _issue(
                    "waiver_roi_ratio_mismatch",
                    f"Claim ROI ratio {claim.roi_ratio} != solver {expected_ratio}",
                    entity_id=claim.unlock_id,
                )
            )
    if require_citation:
        if claim.citation is None:
            issues.append(
                _issue(
                    "citation_missing",
                    "Unlock Move must cite a bbox-grounded contract clause",
                    entity_id=claim.unlock_id,
                )
            )
        elif clause_evidence is None:
            issues.append(
                _issue(
                    "citation_evidence_missing",
                    "No extracted PDF clause evidence supplied for citation check",
                    entity_id=claim.unlock_id,
                )
            )
        else:
            citation_report = verify_citation(claim.citation, clause_evidence)
            issues.extend(citation_report.issues)
    if claim.move_type == "INVOKE_FORCE_MAJEURE":
        if force_majeure_evaluation is None:
            issues.append(
                _issue(
                    "force_majeure_evidence_missing",
                    "Force Majeure Unlock Move requires telemetry evaluation",
                    entity_id=claim.unlock_id,
                )
            )
        elif not force_majeure_evaluation.eligible:
            issues.append(
                _issue(
                    "force_majeure_not_eligible",
                    "Telemetry evaluation blocks Force Majeure invocation: "
                    + ", ".join(force_majeure_evaluation.blocking_reasons),
                    entity_id=claim.unlock_id,
                )
            )
    if (
        claim.telemetry_sha256 is not None
        and force_majeure_evaluation is not None
        and force_majeure_evaluation.telemetry_sha256 is not None
        and claim.telemetry_sha256 != force_majeure_evaluation.telemetry_sha256
    ):
        issues.append(
            _issue(
                "force_majeure_telemetry_hash_mismatch",
                "Claim telemetry SHA-256 differs from verified telemetry digest",
                entity_id=claim.unlock_id,
            )
        )
    return _report(
        issues,
        checked_flows=(baseline_report.checked_flows + counter_report.checked_flows),
        checked_inventory_points=(
            baseline_report.checked_inventory_points
            + counter_report.checked_inventory_points
        ),
        recomputed_metrics={
            "gross_savings_eur": gross_savings,
            "net_roi_eur": net_roi,
            "fee_eur": actual_fee,
        },
    )
