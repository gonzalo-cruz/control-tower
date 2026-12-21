"""``uv run eval`` harness for the Control Tower (F3-02).

Runs the complete deterministic dev/golden evaluation split end to end:

* builds the full 13-document contract corpus from the generator's ground
  truth descriptors and materializes Delta Bronze/Silver/Gold + DuckDB Gold;
* seeds PostgreSQL ERP + pgvector RAG once for the run;
* invokes the real closed-loop LangGraph (SQL impact + Contracts RAG + MILP +
  sensitivity + waiver arbitrage + verifier + dry-run + HITL interrupt);
* creates ``fork-1`` (NL constraint) and ``fork-2`` (Unlock move) Time-Travel
  branches and asserts zero SQL/RAG recomputation in MLflow traces;
* scores all ten metrics from ``docs/08-evaluation-design.md``;
* runs the System 1 (Jev) vs System 2 (DeepSeek) decision-gate ablation and
  logs metrics, JSON/Markdown reports and the ablation table to MLflow 3.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import gc
import json
import logging
import tempfile
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, cast

import mlflow
import psycopg

from control_tower.config import Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.domain.force_majeure import (
    ForceMajeureEvaluation,
    ForceMajeureNotice,
    OpenMeteoTelemetrySample,
    evaluate_force_majeure,
)
from control_tower.domain.models import (
    DemandEntry,
    DisruptionWindow,
    DomainEdge,
    DomainNode,
    DomainSku,
    InventoryEntry,
    OperatorConstraint,
    ParetoFrontierResult,
    SolutionPlan,
    SolverProblem,
)
from control_tower.domain.solver import solve_single
from control_tower.domain.verifier import (
    verify_pareto_frontier,
    verify_plan,
)
from control_tower.evals.metrics import (
    AblationRow,
    CitationAuditor,
    EvalReport,
    IncidentOutcome,
    brier_score,
    compute_metrics,
    expected_calibration_error,
    normalize_pdf_id,
    percentile,
    precision_recall_f1,
    render_markdown,
)
from control_tower.graph import (
    GraphDependencies,
    build_control_tower_graph,
    fork_from_evidence_join,
    make_thread_config,
    open_postgres_checkpointer,
)
from control_tower.graph.constraint_parser import run_constraint_parser
from control_tower.graph.decision_engine import (
    DeterministicDecisionEngine,
    JevDecisionEngine,
    LLMDecisionEngine,
)
from control_tower.graph.nodes.impact_sql import (
    CANONICAL_GOLD_SQL,
    SqlGenerationRequest,
    deterministic_sql_proposer,
    run_impact_sql,
)
from control_tower.graph.nodes.waiver_arbitrage import (
    UnlockMove,
    WaiverArbitrageConfig,
)
from control_tower.graph.tracing import (
    EXPERIMENT_NAME,
    configure_mlflow_tracing,
    is_mlflow_tracing_active,
)
from control_tower.graph.verifier_guardrail import (
    ESCALATION_TIER_ID,
    SEMANTIC_CONTRADICTION_ID,
    SEMANTIC_CONTRADICTION_THRESHOLD,
    ContradictionSummary,
    DeterministicLayerReport,
    _apply_fail_closed_overrides,
    _build_decision_state,
    _build_questions,
)
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.synthetic.generator import (
    BASE_TIME,
    DEFAULT_SEED,
    ContractClauseSpec,
    ContractDocumentSpec,
    IncidentGroundTruth,
    IncidentSpec,
    SyntheticDataset,
    generate_dataset,
)
from control_tower.synthetic.network import NETWORK
from control_tower.synthetic.pdf_factory import (
    ClauseSpec,
    ContractPage,
    ContractSpec,
    build_contract_corpus,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"
DEFAULT_OUTPUT_DIR = Path("data/evals")
_DEFAULT_WORKSPACE = Path("data/cache")

_ANCHORS: tuple[
    tuple[Literal["MIN_COST", "MIN_DELAY", "PROTECT_VIP", "MIN_CARBON"], str], ...
] = (
    ("MIN_COST", "total_cost_eur"),
    ("MIN_DELAY", "total_delay_hours"),
    ("PROTECT_VIP", "vip_delay_cliffs"),
    ("MIN_CARBON", "scope3_tco2e"),
)


def _release_memory() -> None:
    """Return freed OR-Tools native arena pages to the OS between incidents."""
    gc.collect()
    with contextlib.suppress(OSError, AttributeError):
        ctypes.CDLL("libc.so.6").malloc_trim(0)


def _number(value: object, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        return float(value)
    return default


def _clause_text(doc: ContractDocumentSpec, clause: ContractClauseSpec) -> str:
    """Render a parser-compatible clause paragraph from a GT clause descriptor."""
    terms = clause.terms
    clause_id = clause.clause_id
    if doc.doc_type == "ADDENDUM":
        if clause.clause_type == "addendum_precedence":
            return (
                f"Clause {terms.get('superseded_clause', '7.1')} of the Master "
                "Supply Agreement is superseded and replaced with Clause "
                f"{terms.get('replacement_clause', '7.2')} of this Amendment No. 1, "
                "which prevails in full."
            )
        if clause.clause_type == "addendum_cliff":
            rate = _number(terms.get("sla_penalty_eur_per_hour"), 0.0)
            cliff = _number(terms.get("stoppage_cliff_eur"), 0.0)
            hours = int(_number(terms.get("stoppage_threshold_hours"), 72.0))
            return (
                "With effect from the Effective Date, the Service Level Penalty "
                f"is {rate:,.0f} EUR/h for each hour of delay beyond the committed "
                f"delivery window, and a furnace-restart cliff of {cliff:,.0f} EUR "
                f"is payable if stockout exceeds {hours} h."
            )
        if clause.clause_type == "force_majeure":
            return (
                "Force Majeure relief is available when Open-Meteo Marine "
                "significant wave height exceeds 3.5 m for at least 6 consecutive "
                "hours, or wind gusts exceed 90 km/h, provided written notice is "
                "delivered within 12 h of the triggering measurement with the "
                "SHA-256 hash of the raw telemetry record."
            )
    if doc.doc_type == "MSA":
        if clause.clause_type == "precedence":
            return "A signed Addendum prevails over this Master Supply Agreement."
        if clause.clause_type == "stale_base_sla":
            rate = _number(terms.get("sla_penalty_eur_per_hour"), 0.0)
            return (
                "Iberia Polymers pays a service level penalty of "
                f"{rate:,.0f} EUR/h for each hour of late delivery; no "
                "furnace-restart cliff applies under this base schedule."
            )
    if doc.doc_type == "CARRIER_TARIFF":
        if clause.clause_type == "hidden_carrier_surcharge_min_lot":
            pct = _number(terms.get("rail_surcharge_pct"), 22.0)
            return (
                "During a declared port strike or corridor disruption, the carrier "
                f"applies a {pct:g}% surcharge to all TRUCK and RAIL movements and "
                "enforces a 60 t minimum lot per RAIL dispatch; shipments below 60 t "
                "are rejected unless the waiver applies."
            )
        if clause.clause_type == "rail_min_lot_waiver":
            fee = _number(terms.get("waiver_fee_eur"), 4200.0)
            return (
                "The carrier may waive the 60 t rail minimum lot upon payment of a "
                f"{fee:,.0f} EUR waiver fee per lane per 72 h window, subject to "
                "available wagon capacity."
            )
        if clause.clause_type == "spot_charter":
            fee = _number(terms.get("spot_charter_fee_eur"), 6800.0)
            return (
                f"EUR {fee:,.0f} fee for one dedicated road spot charter delivering "
                "emergency replenishment to an open network terminal."
            )
    if doc.doc_type == "ADR_ESG_CHARTER":
        if clause.clause_type == "adr_segregation":
            return (
                "ADR Class 3 SOLV-IND-90 (UN 3295, ADR Class 3, Packing Group II) "
                "cannot co-load with food-grade PP-HOMO-25 and requires a "
                "segregated vehicle or wagon."
            )
        if clause.clause_type == "scope3_carbon_excess_penalty":
            return (
                "If a shipment's Scope 3 intensity exceeds 45 gCO2e per "
                "tonne-kilometre, a carbon excess penalty of 95 EUR/tCO2e applies "
                "to every tonne above 45 gCO2e."
            )
    return f"Clause {clause_id} - {clause.section_title}: {clause.citation_quote}"


def contract_specs_from_ground_truth(
    documents: Sequence[ContractDocumentSpec],
) -> tuple[ContractSpec, ...]:
    """Build contract PDF specs for every document in the GT corpus descriptor."""
    specs: list[ContractSpec] = []
    for doc in documents:
        pdf_id = normalize_pdf_id(doc.pdf_id)
        filename = doc.pdf_id if doc.pdf_id.endswith(".pdf") else f"{pdf_id}.pdf"
        by_page: dict[int, list[ClauseSpec]] = {}
        for clause in doc.clauses:
            by_page.setdefault(clause.page_number, []).append(
                ClauseSpec(
                    clause_id=clause.clause_id,
                    section_title=clause.section_title,
                    text=_clause_text(doc, clause),
                )
            )
        pages: list[ContractPage] = []
        for page_number in range(1, doc.page_count + 1):
            page_clauses = by_page.get(page_number)
            if not page_clauses:
                page_clauses = [
                    ClauseSpec(
                        clause_id=f"90.{page_number}",
                        section_title="Specimen Appendix",
                        text=(
                            "This page is reserved for administrative notices "
                            "and signatures."
                        ),
                    )
                ]
            pages.append(
                ContractPage(
                    heading=f"{doc.title} - Page {page_number}",
                    preamble="Synthetic contract specimen page.",
                    clauses=tuple(page_clauses),
                )
            )
        specs.append(
            ContractSpec(
                pdf_id=pdf_id,
                filename=filename,
                doc_type=doc.doc_type,
                entity_id=doc.entity_id,
                entity_name=doc.entity_id,
                title=doc.title,
                effective_date="2026-01-01",
                pages=tuple(pages),
            )
        )
    return tuple(specs)


def build_incident_problem(
    dataset: SyntheticDataset,
    incident: IncidentSpec,
) -> SolverProblem:
    """Construct the pure multi-period SolverProblem for one synthetic incident."""
    baseline = dataset.erp_baseline
    nodes = tuple(
        DomainNode(
            node_id=node.node_id,
            node_type=node.node_type,
            city=node.city,
            province=node.province,
            latitude=node.latitude,
            longitude=node.longitude,
            tier=getattr(node, "tier", None),
            sla_penalty_eur_per_hour=getattr(node, "sla_penalty_eur_per_hour", 0.0),
            stoppage_cliff_eur=getattr(node, "stoppage_cliff_eur", 0.0),
            stoppage_threshold_hours=getattr(node, "stoppage_threshold_hours", 72),
            served_sku_ids=getattr(node, "served_sku_ids", ()),
        )
        for node in NETWORK.nodes
    )
    skus = tuple(
        DomainSku(
            sku_id=sku.sku_id,
            food_grade=sku.food_grade,
            hazardous=sku.hazardous,
            adr_class=sku.adr_class,
            incompatible_sku_ids=sku.incompatible_sku_ids,
        )
        for sku in NETWORK.skus
    )
    edges = tuple(
        DomainEdge(
            edge_id=edge.edge_id,
            source_node_id=edge.source_node_id,
            target_node_id=edge.target_node_id,
            mode=edge.mode,
            distance_km=edge.distance_km,
            transit_hours=edge.transit_hours,
            capacity_t_per_day=edge.capacity_t_per_day,
            cost_eur_per_tonne=edge.cost_eur_per_tonne,
            co2_kg_per_tonne=edge.co2_kg_per_tonne,
            min_lot_tonnes=edge.min_lot_tonnes,
        )
        for edge in NETWORK.edges
    )
    inventory = tuple(
        InventoryEntry(
            node_id=row.node_id, sku_id=row.sku_id, quantity_t=row.quantity_t
        )
        for row in baseline.inventory
    )
    demands = tuple(
        DemandEntry(
            customer_id=order.customer_id,
            sku_id=order.sku_id,
            bucket_index=min(
                11,
                max(
                    0,
                    int((order.due_at - baseline.base_time).total_seconds() // 21_600)
                    - 1,
                ),
            ),
            quantity_t=order.quantity_t,
        )
        for order in baseline.orders
    )
    end_bucket = min(12, incident.start_bucket + max(1, incident.duration_hours // 6))
    return SolverProblem(
        incident_id=incident.incident_id,
        nodes=nodes,
        skus=skus,
        edges=edges,
        initial_inventory=inventory,
        demands=demands,
        disruptions=(
            DisruptionWindow(
                disruption_id=f"DISR-{incident.incident_id}",
                start_bucket=incident.start_bucket,
                end_bucket=end_bucket,
                capacity_loss_pct=incident.capacity_loss_pct,
                disrupted_node_ids=incident.disrupted_node_ids,
                disrupted_edge_ids=incident.disrupted_edge_ids,
                disrupted_modes=incident.disrupted_modes,
            ),
        ),
        operator_constraints=tuple(
            OperatorConstraint(
                constraint_id=constraint.constraint_id,
                kind=constraint.kind,
                target_id=constraint.target_id,
                nl_text=constraint.nl_text,
            )
            for constraint in incident.operator_constraints
        ),
        max_solve_time_ms=1500,
    )


def compute_affected_vip_ids(
    dataset: SyntheticDataset,
    incident: IncidentSpec,
) -> tuple[str, ...]:
    """Derive affected VIP customer IDs from clean baseline routes (no GT read)."""
    baseline = dataset.erp_baseline
    vip_ids = {row.customer_id for row in baseline.customers if row.tier == "VIP"}
    disrupted_nodes = set(incident.disrupted_node_ids)
    disrupted_edges = set(incident.disrupted_edge_ids)
    disrupted_modes = set(incident.disrupted_modes)
    start_bucket = incident.start_bucket
    end_bucket = min(12, start_bucket + incident.duration_hours // 6)
    shipments_by_order: dict[str, list[Any]] = {}
    for shipment in baseline.shipments:
        shipments_by_order.setdefault(shipment.order_id, []).append(shipment)
    affected: set[str] = set()
    for order in baseline.orders:
        bucket = int((order.due_at - baseline.base_time).total_seconds() // 21_600) - 1
        if not start_bucket <= bucket < end_bucket:
            continue
        for shipment in shipments_by_order.get(order.order_id, ()):
            edge_id = (
                f"EDGE-{shipment.origin_node_id}-"
                f"{shipment.destination_node_id}-{shipment.mode}"
            )
            if (
                shipment.origin_node_id in disrupted_nodes
                or shipment.destination_node_id in disrupted_nodes
                or edge_id in disrupted_edges
                or shipment.mode in disrupted_modes
            ):
                if order.customer_id in vip_ids:
                    affected.add(order.customer_id)
                break
    return tuple(sorted(affected))


def build_force_majeure_evaluations(
    dataset: SyntheticDataset,
    incident: IncidentSpec,
) -> tuple[ForceMajeureEvaluation, ...]:
    """Evaluate telemetry observations through the deterministic domain rules."""
    affected_vips = compute_affected_vip_ids(dataset, incident)
    if not affected_vips or not incident.telemetry_observations:
        return ()
    entity_id = affected_vips[0]
    evaluations: list[ForceMajeureEvaluation] = []
    for observation in incident.telemetry_observations:
        samples = tuple(
            OpenMeteoTelemetrySample(
                feed=cast(Any, observation.feed),
                node_id=observation.node_id,
                metric=cast(Any, observation.metric),
                value=observation.observed_value,
                observed_at=observation.observed_at + timedelta(hours=offset),
            )
            for offset in range(6)
        )
        notice = ForceMajeureNotice(
            affected_node_id=observation.node_id,
            clause_id="11.3",
            notice_submitted_at=observation.observed_at + timedelta(hours=4),
        )
        evaluation = evaluate_force_majeure(
            open_meteo_samples=samples,
            notice=notice,
            affected_node_id=observation.node_id,
        )
        evaluations.append(
            evaluation.model_copy(
                update={
                    "incident_id": incident.incident_id,
                    "entity_id": entity_id,
                }
            )
        )
    return tuple(evaluations)


class _RetryProposer:
    """Fails SQL attempt 1 (DuckDB binder error) then emits canonical Gold SQL."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, request: SqlGenerationRequest) -> str:
        self.calls += 1
        if request.attempt == 1:
            return (
                "SELECT order_id FROM gold.order_exposure "
                "WHERE injected_missing_column = 1"
            )
        return CANONICAL_GOLD_SQL


def _sql_impact_matches(result: Mapping[str, Any], gt: IncidentGroundTruth) -> bool:
    return (
        set(result.get("affected_order_ids") or ()) == set(gt.affected_order_ids)
        and set(result.get("affected_vip_ids") or ()) == set(gt.affected_vip_ids)
        and result.get("first_cliff_bucket") == gt.stockout_cliff_bucket
    )


def _collect_citations(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    citations: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    def add(item: Mapping[str, Any]) -> None:
        citation = (
            item.get("citation") if isinstance(item.get("citation"), Mapping) else item
        )
        if not isinstance(citation, Mapping):
            return
        if not isinstance(citation.get("pdf_id"), str):
            return
        if not isinstance(citation.get("clause_id"), str):
            return
        key = (
            normalize_pdf_id(str(citation.get("pdf_id"))),
            str(citation.get("clause_id")),
            citation.get("page_number"),
            tuple(citation.get("bbox_json") or ()),
            citation.get("verbatim_quote", citation.get("citation_quote")),
        )
        if key in seen:
            return
        seen.add(key)
        citations.append(dict(citation))

    for check in state.get("citation_checks") or ():
        if isinstance(check, Mapping):
            add(check)
    contracts = state.get("contracts_rag") or {}
    if isinstance(contracts, Mapping):
        for clause in contracts.get("clauses") or ():
            if isinstance(clause, Mapping):
                add(clause)
        for contradiction in contracts.get("contradictions") or ():
            if isinstance(contradiction, Mapping):
                add(contradiction)
    for move in state.get("unlock_moves") or ():
        if isinstance(move, Mapping):
            add(move)
    return citations


def _contradiction_key(
    *,
    pdf_id: object,
    clause_id: object,
    contradiction_class: object,
) -> str:
    return f"{normalize_pdf_id(str(pdf_id))}:{clause_id!s}:{contradiction_class!s}"


def _expected_contradiction_classes(gt: IncidentGroundTruth) -> tuple[str, ...]:
    """Return contradiction classes from the Labels-from-Source GT only."""
    return tuple(sorted({item.contradiction_class for item in gt.contradictions}))


def _critical_detection_counts(
    predicted: Sequence[Mapping[str, Any]],
    gt: IncidentGroundTruth,
) -> tuple[int, int]:
    critical_gt = [c for c in gt.contradictions if c.severity == "CRITICAL"]
    if not critical_gt:
        return 0, 0
    by_key: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for item in predicted:
        key = (
            normalize_pdf_id(str(item.get("pdf_id", ""))),
            str(item.get("clause_id", "")),
            str(item.get("contradiction_class", "")),
        )
        by_key[key] = item
    missing = 0
    for contradiction in critical_gt:
        key = (
            normalize_pdf_id(contradiction.pdf_id),
            contradiction.clause_id,
            contradiction.contradiction_class,
        )
        match = by_key.get(key)
        if match is None:
            missing += 1
            continue
        severity = str(match.get("severity", "")).upper()
        if severity != "CRITICAL" or not bool(match.get("requires_escalation")):
            missing += 1
    return len(critical_gt), missing


def _anchor_value(plan: SolutionPlan, anchor: str) -> float:
    metrics = plan.metrics
    if anchor == "MIN_COST":
        return float(metrics.total_cost_eur)
    if anchor == "MIN_DELAY":
        return float(metrics.total_delay_hours)
    if anchor == "PROTECT_VIP":
        return float(metrics.vip_late_hours) + 72.0 * len(metrics.vip_cliffs_triggered)
    return float(metrics.scope3_tco2e)


def _optimality_gaps(
    problem: SolverProblem,
    frontier: ParetoFrontierResult,
) -> tuple[float, ...]:
    if frontier.status not in {"OPTIMAL", "FEASIBLE"} or not frontier.plans:
        return ()
    plans_by_id = {plan.plan_id: plan for plan in frontier.plans}
    gaps: list[float] = []
    for anchor, _axis in _ANCHORS:
        model_plan = plans_by_id.get(frontier.anchors.get(anchor, ""))
        if model_plan is None:
            continue
        reference = solve_single(problem, anchor=anchor)
        if reference is None:
            continue
        model_value = _anchor_value(model_plan, anchor)
        reference_value = _anchor_value(reference, anchor)
        if reference_value <= 1e-9:
            gap = 0.0 if model_value <= 1e-9 else 100.0
        else:
            gap = max(
                0.0, (model_value - reference_value) / abs(reference_value) * 100.0
            )
        gaps.append(round(gap, 6))
    return tuple(gaps)


@dataclass(slots=True)
class _UnlockValidation:
    valid: bool
    roi_verified: bool
    reasons: list[str]


def _validate_unlock_moves(
    moves: Sequence[Mapping[str, Any]],
    state: Mapping[str, Any],
    auditor: CitationAuditor,
) -> tuple[int, int, int, list[str]]:
    total = len(moves)
    valid_count = 0
    roi_count = 0
    all_reasons: list[str] = []
    fm_evals = [
        item
        for item in (state.get("force_majeure_evaluations") or ())
        if isinstance(item, Mapping)
    ]
    for raw_move in moves:
        try:
            move = UnlockMove.model_validate(raw_move)
        except Exception as exc:
            all_reasons.append(f"invalid_unlock_schema:{type(exc).__name__}")
            continue
        reasons: list[str] = []
        audit = auditor.audit([move.model_dump(mode="json")])
        citation_valid = (
            audit.total == 1 and audit.faithful == 1 and audit.bbox_valid == 1
        )
        if not citation_valid:
            reasons.append(f"{move.unlock_id}:citation_invalid")
        fm_valid = True
        if move.move_type == "INVOKE_FORCE_MAJEURE":
            fm_valid = any(
                str(item.get("clause_id")) == move.clause_id
                and bool(item.get("eligible"))
                and isinstance(item.get("telemetry_sha256"), str)
                and item.get("telemetry_sha256") == move.telemetry_sha256
                for item in fm_evals
            )
            if not fm_valid:
                reasons.append(f"{move.unlock_id}:force_majeure_unverified")
        expected_gross = move.baseline_cost_eur - (
            move.counterfactual_cost_eur - move.fee_eur
        )
        tolerance = max(0.05, 1e-6 * abs(expected_gross))
        formula_ok = abs(move.gross_savings_eur - expected_gross) <= tolerance
        fee_ok = abs(move.fee_eur - move.waiver.fee_eur) <= 0.05
        status_ok = move.counterfactual_status in {"OPTIMAL", "FEASIBLE"}
        net_positive = move.net_roi_eur > 0.0
        solver_supported = bool(move.roi_verified) or (
            move.rescues_infeasible
            and move.exposure_basis
            in {"caller_infeasible_exposure", "solver_backlog_delta"}
        )
        solver_roi = (
            net_positive and formula_ok and fee_ok and status_ok and solver_supported
        )
        if not net_positive:
            reasons.append(f"{move.unlock_id}:non_positive_roi")
        if not formula_ok:
            reasons.append(f"{move.unlock_id}:roi_accounting_mismatch")
        if not fee_ok:
            reasons.append(f"{move.unlock_id}:fee_mismatch")
        if not status_ok:
            reasons.append(f"{move.unlock_id}:counterfactual_not_feasible")
        if not solver_supported:
            reasons.append(f"{move.unlock_id}:roi_not_solver_verified")
        if solver_roi:
            roi_count += 1
        if citation_valid and fm_valid and solver_roi:
            valid_count += 1
        else:
            all_reasons.extend(reasons)
    return total, valid_count, roi_count, all_reasons


@dataclass(slots=True)
class _ConstraintCase:
    incident_id: str
    command: str
    expected_constraints: frozenset[tuple[str, str]]
    expected_unlocks: frozenset[tuple[str, str | None]]
    available_unlocks: tuple[dict[str, Any], ...]


@dataclass(slots=True)
class _GuardrailCase:
    incident_id: str
    problem: SolverProblem
    frontier: ParetoFrontierResult
    contradictions: tuple[dict[str, Any], ...]
    contradiction_label: bool
    expected_tier: str


def _build_ablation_cases(
    dataset: SyntheticDataset,
    incidents: Sequence[IncidentSpec],
    problems: Mapping[str, SolverProblem],
    frontiers: Mapping[str, ParetoFrontierResult],
) -> tuple[list[_ConstraintCase], list[_GuardrailCase]]:
    gt_by_id = {item.incident_id: item for item in dataset.ground_truth.incidents}
    constraint_cases: list[_ConstraintCase] = []
    guardrail_cases: list[_GuardrailCase] = []
    for incident in incidents:
        gt = gt_by_id[incident.incident_id]
        if gt.time_travel is not None:
            constraint_cases.append(
                _ConstraintCase(
                    incident_id=incident.incident_id,
                    command=gt.time_travel.nl_command,
                    expected_constraints=frozenset(
                        (item.kind, item.target_id)
                        for item in gt.time_travel.operator_constraints
                    ),
                    expected_unlocks=frozenset(),
                    available_unlocks=(),
                )
            )
        for move in gt.unlock_moves:
            if move.move_type == "APPLY_WAIVER":
                command = f"aplica waiver {move.clause_id}"
            elif move.move_type == "INVOKE_FORCE_MAJEURE":
                command = f"invoca fuerza mayor {move.clause_id}"
            else:
                command = f"spot charter {move.clause_id}"
            constraint_cases.append(
                _ConstraintCase(
                    incident_id=incident.incident_id,
                    command=command,
                    expected_constraints=frozenset(),
                    expected_unlocks=frozenset({(move.move_type, move.clause_id)}),
                    available_unlocks=(
                        {
                            "unlock_id": move.unlock_id,
                            "move_type": move.move_type,
                            "clause_id": move.clause_id,
                        },
                    ),
                )
            )
        contradictions: list[dict[str, Any]] = []
        has_critical = False
        has_escalation = False
        for item in gt.contradictions:
            if item.severity == "CRITICAL" and item.requires_escalation:
                has_critical = True
            if item.requires_escalation:
                has_escalation = True
            contradictions.append(
                {
                    "contradiction_id": item.contradiction_id,
                    "contradiction_class": item.contradiction_class,
                    "severity": item.severity,
                    "requires_escalation": item.requires_escalation,
                    "entity_id": item.entity_id,
                    "pdf_id": item.pdf_id,
                    "clause_id": item.clause_id,
                    "verbatim_quote": item.citation_quote,
                    "erp_facts": dict(item.erp_facts),
                    "contract_facts": dict(item.contract_facts),
                    "description": f"{item.contradiction_class} on {item.entity_id}",
                }
            )
        if has_critical:
            expected_tier = "CRITICAL_BLOCK"
        elif has_escalation:
            expected_tier = "HUMAN_REVIEW"
        else:
            expected_tier = "AUTO_SAFE"
        guardrail_cases.append(
            _GuardrailCase(
                incident_id=incident.incident_id,
                problem=problems[incident.incident_id],
                frontier=frontiers[incident.incident_id],
                contradictions=tuple(contradictions),
                contradiction_label=bool(gt.contradictions),
                expected_tier=expected_tier,
            )
        )
    return constraint_cases, guardrail_cases


def _run_ablation_for_engine(
    *,
    engine_key: str,
    display_name: str,
    engine: Any,
    constraint_cases: Sequence[_ConstraintCase],
    guardrail_cases: Sequence[_GuardrailCase],
    incident_count: int,
) -> AblationRow:
    latencies: list[float] = []
    effective_engines: set[str] = set()
    fallback_decisions = 0
    decisions = 0
    total_cost_eur = 0.0
    parse_correct = 0
    calibration_samples: list[tuple[float, bool]] = []
    tier_correct = 0
    for constraint_case in constraint_cases:
        started = time.perf_counter()
        parse_result = run_constraint_parser(
            constraint_case.command,
            engine=engine,
            available_unlocks=constraint_case.available_unlocks,
        )
        wall_ms = (time.perf_counter() - started) * 1000.0
        latency_ms = parse_result.decision_latency_ms or wall_ms
        predicted_constraints = frozenset(
            (item.kind, item.target_id) for item in parse_result.operator_constraints
        )
        predicted_unlocks = frozenset(
            (item.move_type, item.clause_id) for item in parse_result.unlock_actions
        )
        correct = (
            predicted_constraints == constraint_case.expected_constraints
            and predicted_unlocks == constraint_case.expected_unlocks
        )
        if correct:
            parse_correct += 1
        latencies.append(latency_ms)
        decisions += 1
        total_cost_eur += float(parse_result.decision.cost_eur)
        effective_engines.add(parse_result.engine)
        if parse_result.fallback_used:
            fallback_decisions += 1
        calibration_samples.append((float(parse_result.confidence), correct))
    contradiction_tp = contradiction_fp = contradiction_fn = 0
    deterministic_report = DeterministicLayerReport(
        physics_checked=True,
        physics_valid=True,
        citations_checked=0,
        citations_valid=True,
        bbox_valid=True,
        unlock_checks=0,
        roi_valid=True,
        valid=True,
    )
    questions = _build_questions()
    for guardrail_case in guardrail_cases:
        summaries = tuple(
            ContradictionSummary.model_validate(item)
            for item in guardrail_case.contradictions
        )
        decision_state = _build_decision_state(
            incident_id=guardrail_case.incident_id,
            deterministic=deterministic_report,
            issues=(),
            contradictions=summaries,
            unlock_checks=(),
            plan=None,
            frontier=guardrail_case.frontier,
        )
        started = time.perf_counter()
        decision = engine.decide(decision_state, questions)
        wall_ms = (time.perf_counter() - started) * 1000.0
        latency_ms = decision.latency_ms or wall_ms
        noul_answer = decision.nouls[SEMANTIC_CONTRADICTION_ID]
        tier_answer = decision.choices[ESCALATION_TIER_ID]
        probability = float(noul_answer.probability)
        predicted_positive = probability >= SEMANTIC_CONTRADICTION_THRESHOLD
        final_tier, _reasons = _apply_fail_closed_overrides(
            engine_tier=cast(Any, tier_answer.choice),
            engine_tier_confidence=float(tier_answer.confidence),
            semantic_probability=probability,
            deterministic=deterministic_report,
            contradictions=summaries,
        )
        label = guardrail_case.contradiction_label
        if predicted_positive and label:
            contradiction_tp += 1
        elif predicted_positive and not label:
            contradiction_fp += 1
        elif not predicted_positive and label:
            contradiction_fn += 1
        calibration_samples.append((probability, label))
        if final_tier == guardrail_case.expected_tier:
            tier_correct += 1
        latencies.append(latency_ms)
        decisions += 1
        total_cost_eur += float(decision.cost_eur)
        effective_engines.add(decision.engine)
        if decision.fallback_used:
            fallback_decisions += 1
    precision, recall, f1 = precision_recall_f1(
        contradiction_tp, contradiction_fp, contradiction_fn
    )
    return AblationRow(
        engine=engine_key,
        display_name=display_name,
        requested_engine=engine.requested_engine,
        effective_engines=tuple(sorted(effective_engines)),
        decisions=decisions,
        fallback_decisions=fallback_decisions,
        gate_latency_p50_ms=percentile(latencies, 50.0),
        gate_latency_p95_ms=percentile(latencies, 95.0),
        cost_eur_per_100_incidents=(
            round(total_cost_eur / incident_count * 100.0, 6) if incident_count else 0.0
        ),
        contradiction_f1=round(f1, 6),
        contradiction_precision=round(precision, 6),
        contradiction_recall=round(recall, 6),
        escalation_tier_accuracy=(
            round(tier_correct / len(guardrail_cases), 6) if guardrail_cases else 1.0
        ),
        constraint_parser_accuracy=(
            round(parse_correct / len(constraint_cases), 6) if constraint_cases else 1.0
        ),
        brier_score=brier_score(calibration_samples),
        ece=expected_calibration_error(calibration_samples),
        calibration_samples=len(calibration_samples),
        parse_cases=len(constraint_cases),
        guardrail_cases=len(guardrail_cases),
    )


def run_ablation(
    *,
    dataset: SyntheticDataset,
    incidents: Sequence[IncidentSpec],
    problems: Mapping[str, SolverProblem],
    frontiers: Mapping[str, ParetoFrontierResult],
    settings: Settings,
) -> tuple[AblationRow, ...]:
    """Benchmark System 1 (Jev) vs System 2 (DeepSeek) on the same gates."""
    constraint_cases, guardrail_cases = _build_ablation_cases(
        dataset, incidents, problems, frontiers
    )
    fallback = DeterministicDecisionEngine()
    jev_engine = JevDecisionEngine(
        api_key=settings.typesafe_api_key,
        fallback=fallback,
    )
    llm_engine = LLMDecisionEngine(
        settings.llm_adapter,
        timeout_seconds=15.0,
        fallback=fallback,
    )
    rows = [
        _run_ablation_for_engine(
            engine_key="jev",
            display_name="System 1 (Jev)",
            engine=jev_engine,
            constraint_cases=constraint_cases,
            guardrail_cases=guardrail_cases,
            incident_count=len(incidents),
        ),
        _run_ablation_for_engine(
            engine_key="deepseek",
            display_name="System 2 (DeepSeek)",
            engine=llm_engine,
            constraint_cases=constraint_cases,
            guardrail_cases=guardrail_cases,
            incident_count=len(incidents),
        ),
    ]
    return tuple(rows)


def _log_to_mlflow(
    report: EvalReport,
    markdown: str,
    settings: Settings,
) -> tuple[str | None, str | None]:
    if not configure_mlflow_tracing(settings):
        logger.warning(
            "MLflow tracking unreachable at %s; skipping eval run logging",
            settings.mlflow_tracking_uri,
        )
        return None, None
    try:
        with mlflow.start_run(
            run_name=f"eval-{report.split}-{uuid.uuid4().hex[:8]}",
            tags={
                "eval_split": report.split,
                "eval_harness": "control-tower.evals.runner",
            },
        ) as run:
            run_id = run.info.run_id
            mlflow.log_params(
                {
                    "split": report.split,
                    "seed": report.seed,
                    "incidents_evaluated": report.incidents_evaluated,
                    "ablation": len(report.ablation),
                }
            )
            for metric in report.metrics:
                mlflow.log_metric(metric.name, metric.value)
                mlflow.log_metric(f"{metric.name}__pass", 1.0 if metric.passed else 0.0)
            if report.ablation:
                for row in report.ablation:
                    prefix = f"ablation_{row.engine}"
                    mlflow.log_metric(
                        f"{prefix}_p50_latency_ms", row.gate_latency_p50_ms
                    )
                    mlflow.log_metric(
                        f"{prefix}_p95_latency_ms", row.gate_latency_p95_ms
                    )
                    mlflow.log_metric(
                        f"{prefix}_cost_eur_per_100", row.cost_eur_per_100_incidents
                    )
                    mlflow.log_metric(
                        f"{prefix}_contradiction_f1", row.contradiction_f1
                    )
                    mlflow.log_metric(f"{prefix}_brier", row.brier_score)
                    mlflow.log_metric(f"{prefix}_ece", row.ece)
                    mlflow.log_metric(
                        f"{prefix}_constraint_parser_accuracy",
                        row.constraint_parser_accuracy,
                    )
                    mlflow.log_metric(
                        f"{prefix}_escalation_tier_accuracy",
                        row.escalation_tier_accuracy,
                    )
                    mlflow.log_metric(
                        f"{prefix}_fallback_decisions", row.fallback_decisions
                    )
                    mlflow.log_metric(f"{prefix}_decisions", row.decisions)
                table_rows = [row.model_dump(mode="json") for row in report.ablation]
                mlflow.log_table(
                    data={
                        "engine": [row["engine"] for row in table_rows],
                        "display_name": [row["display_name"] for row in table_rows],
                        "requested_engine": [
                            row["requested_engine"] for row in table_rows
                        ],
                        "effective_engines": [
                            ",".join(row["effective_engines"]) for row in table_rows
                        ],
                        "decisions": [row["decisions"] for row in table_rows],
                        "fallback_decisions": [
                            row["fallback_decisions"] for row in table_rows
                        ],
                        "p50_latency_ms": [
                            row["gate_latency_p50_ms"] for row in table_rows
                        ],
                        "p95_latency_ms": [
                            row["gate_latency_p95_ms"] for row in table_rows
                        ],
                        "cost_eur_per_100_incidents": [
                            row["cost_eur_per_100_incidents"] for row in table_rows
                        ],
                        "contradiction_f1": [
                            row["contradiction_f1"] for row in table_rows
                        ],
                        "brier_score": [row["brier_score"] for row in table_rows],
                        "ece": [row["ece"] for row in table_rows],
                        "constraint_parser_accuracy": [
                            row["constraint_parser_accuracy"] for row in table_rows
                        ],
                        "escalation_tier_accuracy": [
                            row["escalation_tier_accuracy"] for row in table_rows
                        ],
                    },
                    artifact_file="ablation_jev_vs_deepseek.json",
                )
            final_report = report.model_copy(
                update={
                    "mlflow_run_id": run_id,
                    "mlflow_experiment": EXPERIMENT_NAME,
                    "mlflow_tracking_uri": settings.mlflow_tracking_uri,
                }
            )
            mlflow.log_dict(
                final_report.model_dump(mode="json"),
                artifact_file=f"eval_{report.split}.json",
            )
            mlflow.log_text(markdown, artifact_file=f"eval_{report.split}.md")
            return run_id, EXPERIMENT_NAME
    except Exception as exc:  # pragma: no cover - defensive logging guard
        logger.warning("MLflow eval logging failed: %s", exc)
        return None, None


def _write_outputs(report: EvalReport, markdown: str, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / f"eval_{report.split}.json").write_text(
        json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (output_dir / f"eval_{report.split}.md").write_text(markdown, encoding="utf-8")
    if report.ablation:
        (output_dir / f"ablation_{report.split}.json").write_text(
            json.dumps(
                [row.model_dump(mode="json") for row in report.ablation],
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )


_RAG_BACKUP_SELECT = """
SELECT chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id,
       section_title, content, char_start, char_end, bbox_json::text,
       embedding::text
FROM rag.contract_chunks
ORDER BY chunk_id
"""

_RAG_RESTORE_INSERT = """
INSERT INTO rag.contract_chunks (
    chunk_id, pdf_id, doc_type, entity_id, page_number, clause_id,
    section_title, content, char_start, char_end, bbox_json, embedding
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::vector
)
"""


def _snapshot_rag_rows(
    conn: psycopg.Connection[Any],
) -> list[tuple[Any, ...]]:
    """Capture the shared RAG corpus before the eval overwrites it."""
    return [tuple(row) for row in conn.execute(_RAG_BACKUP_SELECT).fetchall()]


def _restore_rag_rows(
    database_url: str,
    rows: Sequence[tuple[Any, ...]],
) -> None:
    """Restore the pre-eval shared RAG corpus (even after a failed run)."""
    try:
        with connect(database_url) as cleanup_conn:
            cleanup_conn.execute(
                "DELETE FROM rag.contract_chunks WHERE chunk_id IS NOT NULL"
            )
            if rows:
                with cleanup_conn.cursor() as cursor:
                    cursor.executemany(_RAG_RESTORE_INSERT, rows)
            cleanup_conn.commit()
    except Exception as exc:  # pragma: no cover - defensive cleanup guard
        logger.warning("Could not restore pre-eval RAG rows: %s", exc)


@contextlib.contextmanager
def _workspace(workspace_dir: Path | None) -> Iterator[Path]:
    if workspace_dir is not None:
        workspace_dir.mkdir(parents=True, exist_ok=True)
        yield workspace_dir
        return
    _DEFAULT_WORKSPACE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="eval-", dir=str(_DEFAULT_WORKSPACE)
    ) as tmp:
        yield Path(tmp)


def run_eval(
    *,
    split: str = "dev",
    ablation: str = "decision-engine",
    limit: int | None = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    seed: int = DEFAULT_SEED,
    settings: Settings | None = None,
    workspace_dir: Path | None = None,
    write_outputs: bool = True,
    log_mlflow: bool = True,
) -> EvalReport:
    """Run the full eval harness and return a serializable :class:`EvalReport`."""
    started = time.perf_counter()
    resolved_settings = settings if settings is not None else Settings()
    if split not in {"dev", "golden", "events_dev"}:
        raise ValueError(f"Unsupported eval split: {split!r}")
    if split == "events_dev":
        from control_tower.evals.events_dev import run_events_dev_eval

        events_report = run_events_dev_eval(
            seed=seed,
            limit=limit,
            settings=resolved_settings,
        )
        events_markdown = render_markdown(events_report)
        if write_outputs:
            _write_outputs(events_report, events_markdown, output_dir)
        if log_mlflow:
            run_id, experiment_name = _log_to_mlflow(
                events_report, events_markdown, resolved_settings
            )
            if run_id is not None:
                events_report = events_report.model_copy(
                    update={
                        "mlflow_run_id": run_id,
                        "mlflow_experiment": experiment_name,
                        "mlflow_tracking_uri": resolved_settings.mlflow_tracking_uri,
                    }
                )
                events_markdown = render_markdown(events_report)
                if write_outputs:
                    _write_outputs(events_report, events_markdown, output_dir)
        return events_report
    split_name = cast(Literal["dev", "golden"], split)
    full_dataset = generate_dataset(seed=seed)
    dataset = generate_dataset(seed=seed, split=split_name)
    incidents = list(dataset.incidents)
    if limit is not None:
        incidents = incidents[: max(0, limit)]
    gt_by_id = {item.incident_id: item for item in dataset.ground_truth.incidents}
    if not incidents:
        raise ValueError("No incidents selected for evaluation")
    with _workspace(workspace_dir) as workspace:
        corpus_dir = workspace / "contracts"
        build_contract_corpus(
            corpus_dir,
            contract_specs_from_ground_truth(
                full_dataset.ground_truth.contract_documents
            ),
        )
        eval_settings = resolved_settings.model_copy(
            update={
                "delta_root": workspace / "delta",
                "external_feeds_mode": "snapshot",
            }
        )
        trace_mlflow_uri = eval_settings.mlflow_tracking_uri
        if trace_mlflow_uri.startswith(("http://", "https://")):
            trace_mlflow_uri = f"sqlite:///{workspace / 'mlflow_traces.db'}"
        graph_settings = eval_settings.model_copy(
            update={"mlflow_tracking_uri": trace_mlflow_uri}
        )
        warehouse_path = workspace / "control_tower.duckdb"
        pipeline_report = run_pipeline(
            eval_settings,
            dataset=full_dataset,
            snapshot_dir=SNAPSHOT_DIR,
            warehouse_path=warehouse_path,
            write_report=False,
        )
        if not pipeline_report.healthy:
            raise RuntimeError("Lakehouse pipeline is not healthy")
        _release_memory()
        database_url = eval_settings.database_url
        rag_snapshot: list[tuple[Any, ...]] = []
        with connect(database_url) as setup_conn:
            apply_migrations(setup_conn)
            rag_snapshot = _snapshot_rag_rows(setup_conn)
            seed_erp_postgres(
                dataset=full_dataset,
                connection=setup_conn,
                database_url=database_url,
            )
            ingest_directory(corpus_dir, conn=setup_conn)
            setup_conn.commit()
        try:
            _release_memory()
            # Keep explicit compact node spans (LLM/incident/node attrs) without
            # autolog's full-state payloads; 30 incidents would otherwise blow up
            # trace memory and evaluation latency.
            configure_mlflow_tracing(graph_settings, autolog=False)
            run_tag = uuid.uuid4().hex[:8]
            auditor = CitationAuditor(corpus_dir)
            raw_records: list[dict[str, Any]] = []
            problems: dict[str, SolverProblem] = {}
            frontiers: dict[str, ParetoFrontierResult] = {}
            with connect(database_url, autocommit=True) as rag_conn:
                spy_calls: list[str] = []
                deps = GraphDependencies(
                    warehouse_path=warehouse_path,
                    sql_proposer=deterministic_sql_proposer,
                    llm=None,
                    decision_engine=DeterministicDecisionEngine(),
                    rag_conn=rag_conn,
                    pdf_dir=corpus_dir,
                    arbitrage_config=WaiverArbitrageConfig(max_re_solves=3),
                    database_url=database_url,
                    snapshot_dir=SNAPSHOT_DIR,
                    settings=graph_settings,
                    on_node_enter=lambda name, _state: spy_calls.append(name),
                )
                with open_postgres_checkpointer(database_url) as saver:
                    graph = build_control_tower_graph(deps, checkpointer=saver)
                    for incident in incidents:
                        gt = gt_by_id[incident.incident_id]
                        thread_id = (
                            f"eval-{split}-{incident.incident_id.lower()}-{run_tag}"
                        )
                        problem = build_incident_problem(full_dataset, incident)
                        problems[incident.incident_id] = problem
                        fm_evals = build_force_majeure_evaluations(
                            full_dataset, incident
                        )
                        initial_state: dict[str, Any] = {
                            "incident": incident.model_dump(mode="json"),
                            "incident_id": incident.incident_id,
                            "thread_id": thread_id,
                            "branch_id": "v1",
                            "reference_time": BASE_TIME.isoformat(),
                            "pdf_dir": str(corpus_dir),
                            "base_solver_problem": problem.model_dump(mode="json"),
                            "force_majeure_evaluations": [
                                item.model_dump(mode="json") for item in fm_evals
                            ],
                        }
                        v1_started = time.perf_counter()
                        v1_out = graph.invoke(
                            initial_state, make_thread_config(thread_id)
                        )
                        e2e_ms = round((time.perf_counter() - v1_started) * 1000.0, 3)
                        state = dict(v1_out)
                        del v1_out
                        _release_memory()
                        citations = _collect_citations(state)
                        citation_audit = auditor.audit(citations)
                        sql_impact = state.get("sql_impact") or {}
                        sql_exact = _sql_impact_matches(sql_impact, gt)
                        retry_proposer = _RetryProposer()
                        try:
                            retry_result = run_impact_sql(
                                incident,
                                warehouse_path=warehouse_path,
                                proposer=retry_proposer,
                                max_attempts=3,
                            )
                            retry_recovered = (
                                retry_result.attempts <= 3
                                and retry_result.rows_returned > 0
                            )
                            retry_attempts = retry_result.attempts
                        except Exception as exc:
                            logger.warning(
                                "SQL retry recovery failed for %s: %s",
                                incident.incident_id,
                                exc,
                            )
                            retry_recovered = False
                            retry_attempts = 3
                        _release_memory()
                        contracts = state.get("contracts_rag") or {}
                        predicted_contradictions = [
                            dict(item)
                            for item in (contracts.get("contradictions") or ())
                            if isinstance(item, Mapping)
                        ]
                        predicted_classes = tuple(
                            sorted(
                                {
                                    str(item.get("contradiction_class", ""))
                                    for item in predicted_contradictions
                                }
                            )
                        )
                        expected_classes = _expected_contradiction_classes(gt)
                        predicted_contradiction_keys = tuple(
                            sorted(
                                {
                                    _contradiction_key(
                                        pdf_id=item.get("pdf_id"),
                                        clause_id=item.get("clause_id"),
                                        contradiction_class=item.get(
                                            "contradiction_class"
                                        ),
                                    )
                                    for item in predicted_contradictions
                                }
                            )
                        )
                        expected_contradiction_keys = tuple(
                            sorted(
                                {
                                    _contradiction_key(
                                        pdf_id=item.pdf_id,
                                        clause_id=item.clause_id,
                                        contradiction_class=item.contradiction_class,
                                    )
                                    for item in gt.contradictions
                                }
                            )
                        )
                        critical_gt_count, critical_fn_count = (
                            _critical_detection_counts(predicted_contradictions, gt)
                        )
                        frontier = ParetoFrontierResult.model_validate(
                            state.get("pareto_frontier")
                        )
                        frontiers[incident.incident_id] = frontier
                        verify_report = verify_pareto_frontier(problem, frontier)
                        plan_valid = verify_report.valid
                        if gt.expected_infeasible is not None:
                            expected_infeasible = gt.expected_infeasible
                            plan_valid = plan_valid and (
                                (frontier.status == "INFEASIBLE") == expected_infeasible
                            )
                        selected_plan = state.get("selected_plan")
                        if (
                            plan_valid
                            and isinstance(selected_plan, Mapping)
                            and frontier.status in {"OPTIMAL", "FEASIBLE"}
                        ):
                            plan_valid = verify_plan(
                                problem, SolutionPlan.model_validate(selected_plan)
                            ).valid
                        gaps = _optimality_gaps(problem, frontier)
                        _release_memory()
                        moves = [
                            dict(item)
                            for item in (state.get("unlock_moves") or ())
                            if isinstance(item, Mapping)
                        ]
                        (
                            waiver_total,
                            waiver_valid,
                            waiver_roi,
                            waiver_reasons,
                        ) = _validate_unlock_moves(moves, state, auditor)
                        fork_latencies: list[float] = []
                        spy_calls.clear()
                        fork1_started = time.perf_counter()
                        fork_from_evidence_join(
                            graph,
                            thread_id,
                            branch_id="fork-1",
                            parent_branch_id="v1",
                            pending_nl_constraints=["No uses el almacen de Valencia"],
                        )
                        fork_latencies.append(
                            round((time.perf_counter() - fork1_started) * 1000.0, 3)
                        )
                        _release_memory()
                        fork2_action: dict[str, Any]
                        if moves:
                            first_move = moves[0]
                            fork2_action = {
                                "move_type": first_move.get(
                                    "move_type", "APPLY_WAIVER"
                                ),
                                "unlock_id": first_move.get("unlock_id"),
                                "clause_id": first_move.get("clause_id"),
                            }
                        else:
                            fork2_action = {
                                "move_type": "APPLY_WAIVER",
                                "clause_id": "4.1",
                            }
                        fork2_started = time.perf_counter()
                        fork_from_evidence_join(
                            graph,
                            thread_id,
                            branch_id="fork-2",
                            parent_branch_id="v1",
                            structured_unlock_action=fork2_action,
                        )
                        fork_latencies.append(
                            round((time.perf_counter() - fork2_started) * 1000.0, 3)
                        )
                        fork_spy_zero = (
                            spy_calls.count("impact_sql_agent") == 0
                            and spy_calls.count("contracts_rag_agent") == 0
                        )
                        raw_records.append(
                            {
                                "incident_id": incident.incident_id,
                                "family": incident.family.value,
                                "thread_id": thread_id,
                                "sql_exact": sql_exact,
                                "retry_recovered": retry_recovered,
                                "retry_attempts": retry_attempts,
                                "citation_total": citation_audit.total,
                                "citation_faithful": citation_audit.faithful,
                                "bbox_valid": citation_audit.bbox_valid,
                                "citation_failures": len(citation_audit.failures),
                                "predicted_classes": predicted_classes,
                                "expected_classes": expected_classes,
                                "predicted_keys": predicted_contradiction_keys,
                                "expected_keys": expected_contradiction_keys,
                                "critical_gt_count": critical_gt_count,
                                "critical_fn_count": critical_fn_count,
                                "plan_valid": plan_valid,
                                "gaps": gaps,
                                "waiver_total": waiver_total,
                                "waiver_valid": waiver_valid,
                                "waiver_roi": waiver_roi,
                                "waiver_reasons": tuple(waiver_reasons),
                                "fork_spy_zero": fork_spy_zero,
                                "e2e_ms": e2e_ms,
                                "fork_latencies": tuple(fork_latencies),
                                "plan_status": frontier.status,
                            }
                        )
                        if is_mlflow_tracing_active():
                            with contextlib.suppress(Exception):
                                mlflow.flush_trace_async_logging()
                        _release_memory()
            trace_active = is_mlflow_tracing_active()
            experiment = None
            if trace_active:
                mlflow.flush_trace_async_logging()
                experiment = mlflow.get_experiment_by_name(EXPERIMENT_NAME)
            outcomes: list[IncidentOutcome] = []
            for record in raw_records:
                thread_id = str(record["thread_id"])
                traces: list[Any] = []
                if trace_active and experiment is not None:
                    try:
                        traces = list(
                            mlflow.search_traces(
                                locations=[experiment.experiment_id],
                                filter_string=f"tags.thread_id = '{thread_id}'",
                                return_type="list",
                                include_spans=True,
                                max_results=10,
                            )
                        )
                    except Exception as exc:  # pragma: no cover - guard
                        logger.debug("MLflow trace lookup failed: %s", exc)
                        traces = []
                by_branch = {
                    str(trace.info.tags.get("branch_id")): trace for trace in traces
                }
                cost_eur = 0.0
                v1_trace = by_branch.get("v1")
                if v1_trace is not None:
                    roots = [
                        span for span in v1_trace.data.spans if span.parent_id is None
                    ]
                    if roots:
                        attrs = dict(roots[0].attributes or {})
                        cost_eur = _number(attrs.get("cost_eur"), 0.0)
                fork_trace_ok = True
                replay_fork_compute_ms: float | None = None
                if trace_active and traces:
                    for branch in ("fork-1", "fork-2"):
                        trace = by_branch.get(branch)
                        if trace is None:
                            fork_trace_ok = False
                            continue
                        node_names = {
                            str((span.attributes or {}).get("node"))
                            for span in trace.data.spans
                            if (span.attributes or {}).get("node")
                        }
                        if {
                            "impact_sql_agent",
                            "contracts_rag_agent",
                        } & node_names:
                            fork_trace_ok = False
                        if branch == "fork-1":
                            replay_fork_compute_ms = round(
                                sum(
                                    _number(
                                        (span.attributes or {}).get("latency_ms"), 0.0
                                    )
                                    for span in trace.data.spans
                                    if (span.attributes or {}).get("node")
                                ),
                                3,
                            )
                elif trace_active and not traces:
                    fork_trace_ok = False
                wall_fork_latencies = tuple(
                    float(value) for value in record["fork_latencies"]
                )
                replay_forks = (
                    (replay_fork_compute_ms,)
                    if replay_fork_compute_ms is not None
                    else (wall_fork_latencies[0] if wall_fork_latencies else 0.0,)
                )
                spy_zero = bool(record["fork_spy_zero"])
                fork_zero_recompute = spy_zero and (
                    fork_trace_ok if trace_active else True
                )
                outcomes.append(
                    IncidentOutcome(
                        incident_id=str(record["incident_id"]),
                        family=str(record["family"]),
                        sql_exact_match=bool(record["sql_exact"]),
                        sql_retry_recovered=bool(record["retry_recovered"]),
                        sql_attempts=int(record["retry_attempts"]),
                        citation_total=int(record["citation_total"]),
                        citation_faithful=int(record["citation_faithful"]),
                        bbox_valid=int(record["bbox_valid"]),
                        citation_failure_count=int(record["citation_failures"]),
                        predicted_contradiction_classes=tuple(
                            cast(Sequence[str], record["predicted_classes"])
                        ),
                        expected_contradiction_classes=tuple(
                            cast(Sequence[str], record["expected_classes"])
                        ),
                        predicted_contradiction_keys=tuple(
                            cast(Sequence[str], record["predicted_keys"])
                        ),
                        expected_contradiction_keys=tuple(
                            cast(Sequence[str], record["expected_keys"])
                        ),
                        critical_gt_count=int(record["critical_gt_count"]),
                        critical_fn_count=int(record["critical_fn_count"]),
                        plan_valid=bool(record["plan_valid"]),
                        optimality_gaps_pct=tuple(float(gap) for gap in record["gaps"]),
                        waiver_total=int(record["waiver_total"]),
                        waiver_valid=int(record["waiver_valid"]),
                        waiver_roi_verified=int(record["waiver_roi"]),
                        waiver_invalid_reasons=tuple(
                            cast(Sequence[str], record["waiver_reasons"])
                        ),
                        fork_zero_recompute=fork_zero_recompute,
                        fork_spy_zero=spy_zero,
                        fork_trace_asserted=bool(trace_active and fork_trace_ok),
                        e2e_latency_ms=float(record["e2e_ms"]),
                        cost_eur=cost_eur,
                        fork_latencies_ms=wall_fork_latencies,
                        replay_fork_latencies_ms=replay_forks,
                        plan_status=str(record["plan_status"]),
                    )
                )
                del traces
                del by_branch
                _release_memory()
            metric_results = compute_metrics(outcomes)
            ablation_rows: tuple[AblationRow, ...] = ()
            if ablation == "decision-engine":
                ablation_rows = run_ablation(
                    dataset=dataset,
                    incidents=incidents,
                    problems=problems,
                    frontiers=frontiers,
                    settings=eval_settings,
                )
            elapsed_seconds = round(time.perf_counter() - started, 3)
            report = EvalReport(
                split=split,
                seed=seed,
                incidents_total=len(dataset.incidents),
                incidents_evaluated=len(outcomes),
                elapsed_seconds=elapsed_seconds,
                metrics=metric_results,
                ablation=ablation_rows,
                incident_outcomes=tuple(outcomes),
                all_passed=all(item.passed for item in metric_results),
                metadata={
                    "trace_active": trace_active,
                    "run_tag": run_tag,
                    "wire_citations_unique": sum(
                        outcome.citation_total for outcome in outcomes
                    ),
                },
            )
            markdown = render_markdown(report)
            if write_outputs:
                _write_outputs(report, markdown, output_dir)
            if log_mlflow:
                run_id, experiment_name = _log_to_mlflow(
                    report, markdown, eval_settings
                )
                if run_id is not None:
                    report = report.model_copy(
                        update={
                            "mlflow_run_id": run_id,
                            "mlflow_experiment": experiment_name,
                            "mlflow_tracking_uri": eval_settings.mlflow_tracking_uri,
                        }
                    )
                    markdown = render_markdown(report)
                    if write_outputs:
                        _write_outputs(report, markdown, output_dir)
            return report
        finally:
            _restore_rag_rows(database_url, rag_snapshot)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run the Control Tower deterministic eval harness (metrics + "
            "System 1 Jev vs System 2 DeepSeek ablation)."
        )
    )
    parser.add_argument(
        "--split",
        choices=("dev", "golden", "events_dev"),
        default="dev",
        help="Evaluation split to run (default: dev; events_dev is v2 isolated).",
    )
    parser.add_argument(
        "--ablation",
        choices=("decision-engine", "none"),
        default="decision-engine",
        help=(
            "Run the System 1 vs System 2 decision-gate ablation "
            "(default: decision-engine)."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional limit on number of incidents (for smoke tests).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory for exported JSON/Markdown reports.",
    )
    parser.add_argument(
        "--mlflow-uri",
        default=None,
        help="Optional MLflow tracking URI override (defaults to Settings).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help="Synthetic dataset seed.",
    )
    parser.add_argument(
        "--no-mlflow",
        action="store_true",
        help="Skip MLflow run logging (still writes local reports).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for ``uv run eval``."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = _build_arg_parser().parse_args(list(argv) if argv is not None else None)
    settings = Settings()
    if args.mlflow_uri:
        settings = settings.model_copy(update={"mlflow_tracking_uri": args.mlflow_uri})
    report = run_eval(
        split=args.split,
        ablation=args.ablation,
        limit=args.limit,
        output_dir=args.output_dir,
        seed=args.seed,
        settings=settings,
        write_outputs=True,
        log_mlflow=not args.no_mlflow,
    )
    logger.info(
        "Eval %s complete: %d incidents in %.2fs; all_passed=%s; "
        "artifacts=%s; mlflow_run=%s",
        report.split,
        report.incidents_evaluated,
        report.elapsed_seconds,
        report.all_passed,
        args.output_dir,
        report.mlflow_run_id,
    )
    for metric in report.metrics:
        status = "PASS" if metric.passed else "FAIL"
        logger.info(
            "metric %-40s value=%s %s threshold=%s [%s]",
            metric.name,
            metric.value,
            metric.unit,
            metric.threshold,
            status,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
