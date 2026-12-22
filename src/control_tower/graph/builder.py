"""Closed-loop 4-subgraph / 5-role LangGraph builder + PostgresSaver (D6, D17, D24).

Execution topology:
    START -> intake
    intake -> [data_graph, contracts_graph]     (parallel typed subgraphs)
        data_graph:      event_triage (Role 1) -> impact_sql_agent (Role 2)
        contracts_graph: contracts_rag_agent (Role 3)
    [data_graph, contracts_graph] -> evidence_join   (canonical fork anchor)
    evidence_join -> decision_graph
        decision_graph:  constraint_parser -> optimizer (0 EUR)
                         -> waiver_arbitrage (0 EUR)
                         -> verifier_guardrail (Role 4: Independent Critic)
                         -> recommendation_synthesizer (0 EUR)
    decision_graph -> action_graph
        action_graph:    dry_run_diff -> legal_drafting (Role 5)
                         -> hitl_approval (interrupt())
                         -> erp_executor (if APPROVED & feasible & mutations > 0) | END
    action_graph -> END
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import psycopg
import pymupdf
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from psycopg.rows import dict_row

from control_tower.config import Settings
from control_tower.domain.force_majeure import ForceMajeureEvaluation
from control_tower.domain.models import (
    OperatorConstraint,
    ParetoFrontierResult,
    SolutionPlan,
    SolverProblem,
    WaiverRelaxation,
)
from control_tower.domain.sensitivity import analyze_sensitivity
from control_tower.domain.solver import solve_pareto_frontier
from control_tower.domain.verifier import (
    CitationClaim,
    ClauseEvidence,
    normalize_whitespace,
)
from control_tower.graph.config import make_thread_config
from control_tower.graph.constraint_parser import (
    AUTO_APPLY_CONFIDENCE,
    constraint_parser_node,
)
from control_tower.graph.decision_engine import DecisionEngine
from control_tower.graph.llm import (
    LLMBudgetBreachError,
    LLMBudgetPolicy,
    LLMClient,
    OpenAICompatibleLLM,
    llm_budget_scope,
)
from control_tower.graph.nodes.contracts_rag import (
    _clip_rect,
    _resolve_pdf_path,
    contracts_rag_node,
)
from control_tower.graph.nodes.dry_run_diff import (
    DryRunDiffResult,
    DryRunRequest,
    LegalCitation,
    LegalNoticeRequest,
    TelemetryProof,
    dry_run_diff_node,
    resolve_idempotency_key,
)
from control_tower.graph.nodes.erp_executor import (
    ErpExecutionRequest,
    erp_executor_node,
)
from control_tower.graph.nodes.hitl_approval import hitl_approval_node
from control_tower.graph.nodes.impact_sql import (
    _SYSTEM_PROMPT as _SQL_SYSTEM_PROMPT,
)
from control_tower.graph.nodes.impact_sql import (
    SqlGenerationRequest,
    SqlProposer,
    deterministic_sql_proposer,
    impact_sql_node,
)
from control_tower.graph.nodes.intake import intake_node
from control_tower.graph.nodes.waiver_arbitrage import (
    RetrieverFn,
    UnlockMove,
    WaiverArbitrageConfig,
    waiver_arbitrage_node,
)
from control_tower.graph.roles import (
    event_triage_node,
    legal_drafting_node,
    recommendation_synthesizer_node,
)
from control_tower.graph.state import (
    DEFAULT_BRANCH_ID,
    ControlTowerState,
    increment_node_count,
)
from control_tower.graph.subgraphs import (
    build_action_graph,
    build_contracts_graph,
    build_data_graph,
    build_decision_graph,
)
from control_tower.graph.tracing import (
    TracedGraph,
    configure_mlflow_tracing,
    node_audit_scope,
    run_traced_node,
)
from control_tower.graph.verifier_guardrail import (
    CitationCheck,
    UnlockMoveCheck,
    verifier_guardrail_node,
)
from control_tower.ops.audit import NodeAuditRecord

logger = logging.getLogger(__name__)

ProblemBuilderFn = Callable[[ControlTowerState], SolverProblem]
DryRunRequestBuilderFn = Callable[[ControlTowerState], DryRunRequest | None]
ForceMajeureEvaluatorFn = Callable[
    [ControlTowerState], Sequence[ForceMajeureEvaluation]
]
NodeSpyFn = Callable[[str, ControlTowerState], None]

_DEFAULT_SNAPSHOT_DIR = Path("data/external/snapshots")
_DEFAULT_EFFECTIVE_AT = datetime(2026, 3, 15, 8, 0, tzinfo=UTC)


@dataclass(slots=True)
class GraphDependencies:
    """Injectable runtime handles kept strictly outside ``ControlTowerState``."""

    warehouse_path: Path | None = None
    sql_proposer: SqlProposer | None = None
    llm: LLMClient | None = None
    legal_llm: LLMClient | None = None
    budget_policy: LLMBudgetPolicy | None = None
    decision_engine: DecisionEngine | None = None
    rag_conn: psycopg.Connection[Any] | None = None
    rag_chunks: Sequence[object] | None = None
    pdf_dir: Path | None = None
    erp_context: Mapping[str, Any] | None = None
    arbitrage_retriever: RetrieverFn | None = None
    clause_evidence_by_chunk: Mapping[str, ClauseEvidence] | None = None
    arbitrage_config: WaiverArbitrageConfig | None = None
    problem_builder: ProblemBuilderFn | None = None
    dry_run_request_builder: DryRunRequestBuilderFn | None = None
    force_majeure_evaluator: ForceMajeureEvaluatorFn | None = None
    erp_connection: psycopg.Connection[Any] | None = None
    database_url: str | None = None
    snapshot_dir: Path | None = _DEFAULT_SNAPSHOT_DIR
    settings: Settings | None = None
    confidence_threshold: float = AUTO_APPLY_CONFIDENCE
    citation_require_evidence: bool = True
    on_node_enter: NodeSpyFn | None = None
    node_audit_sink: Callable[[NodeAuditRecord], None] | None = None


def _notify(deps: GraphDependencies, node_name: str, state: ControlTowerState) -> None:
    if deps.on_node_enter is not None:
        deps.on_node_enter(node_name, state)


def _select_primary_plan(frontier: ParetoFrontierResult) -> SolutionPlan | None:
    """Pick the canonical default plan from a Pareto frontier."""
    if not frontier.plans:
        return None
    for preferred in ("PROTECT_VIP", "MIN_COST", "MIN_DELAY", "MIN_CARBON"):
        for plan in frontier.plans:
            if plan.anchor == preferred:
                return plan
    return frontier.plans[0]


def _resolve_base_problem(
    state: ControlTowerState,
    deps: GraphDependencies,
) -> SolverProblem:
    raw_base = state.get("base_solver_problem")
    if isinstance(raw_base, Mapping):
        return SolverProblem.model_validate(raw_base)
    raw_solver = state.get("solver_problem")
    if isinstance(raw_solver, Mapping):
        return SolverProblem.model_validate(raw_solver)
    if deps.problem_builder is not None:
        return deps.problem_builder(state)
    raise ValueError(
        "optimizer node requires base_solver_problem/solver_problem in state "
        "or GraphDependencies.problem_builder"
    )


def _resolve_selected_waivers(
    state: ControlTowerState,
) -> list[WaiverRelaxation]:
    """Match parsed unlock actions against available Unlock Moves or direct specs."""
    unlock_actions = state.get("unlock_actions") or []
    if not unlock_actions:
        return []
    available = state.get("available_unlocks") or state.get("unlock_moves") or []
    by_unlock_id: dict[str, dict[str, Any]] = {}
    by_clause_id: dict[str, dict[str, Any]] = {}
    for item in available:
        if isinstance(item, Mapping):
            uid = item.get("unlock_id")
            cid = item.get("clause_id")
            if isinstance(uid, str):
                by_unlock_id[uid] = dict(item)
            if isinstance(cid, str) and cid not in by_clause_id:
                by_clause_id[cid] = dict(item)

    waivers: list[WaiverRelaxation] = []
    seen_ids: set[str] = set()
    for action in unlock_actions:
        if not isinstance(action, Mapping):
            continue
        matched: dict[str, Any] | None = None
        action_unlock_id = action.get("unlock_id")
        action_clause_id = action.get("clause_id")
        if isinstance(action_unlock_id, str) and action_unlock_id in by_unlock_id:
            matched = by_unlock_id[action_unlock_id]
        elif isinstance(action_clause_id, str) and action_clause_id in by_clause_id:
            matched = by_clause_id[action_clause_id]
        if matched is None:
            continue
        raw_waiver = matched.get("waiver")
        if not isinstance(raw_waiver, Mapping):
            continue
        waiver = WaiverRelaxation.model_validate(raw_waiver)
        if waiver.waiver_id not in seen_ids:
            waivers.append(waiver)
            seen_ids.add(waiver.waiver_id)
    return waivers


def _merge_problem_with_branch_inputs(
    base_problem: SolverProblem,
    operator_constraints: Sequence[OperatorConstraint],
    waivers: Sequence[WaiverRelaxation],
) -> SolverProblem:
    existing_constraint_ids = {
        c.constraint_id for c in base_problem.operator_constraints
    }
    merged_constraints = list(base_problem.operator_constraints)
    for constraint in operator_constraints:
        if constraint.constraint_id not in existing_constraint_ids:
            merged_constraints.append(constraint)
            existing_constraint_ids.add(constraint.constraint_id)

    existing_waiver_ids = {w.waiver_id for w in base_problem.waivers}
    merged_waivers = list(base_problem.waivers)
    for waiver in waivers:
        if waiver.waiver_id not in existing_waiver_ids:
            merged_waivers.append(waiver)
            existing_waiver_ids.add(waiver.waiver_id)

    return base_problem.model_copy(
        update={
            "operator_constraints": tuple(merged_constraints),
            "waivers": tuple(merged_waivers),
        }
    )


def _extract_effective_at(state: ControlTowerState) -> datetime:
    raw = state.get("reference_time")
    if isinstance(raw, str) and raw.strip():
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return _DEFAULT_EFFECTIVE_AT


def _build_default_dry_run_request(
    state: ControlTowerState,
) -> DryRunRequest | None:
    """Construct a ``DryRunRequest`` from state when citations exist."""
    selected_plan = state.get("selected_plan") or state.get("plan")
    incident_id = str(state.get("incident_id") or "")
    thread_id = str(state.get("thread_id") or f"thread-{incident_id}")
    branch_id = str(state.get("branch_id") or DEFAULT_BRANCH_ID)
    plan_id = str(
        selected_plan.get("plan_id")
        if isinstance(selected_plan, Mapping)
        else "INFEASIBLE"
    )

    unlock_moves = state.get("unlock_moves") or []
    available_unlocks = state.get("available_unlocks") or []
    unlock_actions = state.get("unlock_actions") or []
    applied_move: dict[str, Any] | None = None
    if unlock_actions:
        target_uid = unlock_actions[0].get("unlock_id")
        target_cid = unlock_actions[0].get("clause_id")
        for candidate in (*available_unlocks, *unlock_moves):
            if isinstance(candidate, Mapping) and (
                (target_uid and candidate.get("unlock_id") == target_uid)
                or (target_cid and candidate.get("clause_id") == target_cid)
            ):
                applied_move = dict(candidate)
                break
    primary_move = applied_move or (
        dict(unlock_moves[0])
        if unlock_moves and isinstance(unlock_moves[0], Mapping)
        else None
    )

    citations: list[LegalCitation] = []
    if primary_move is not None:
        citations.append(
            LegalCitation(
                pdf_id=str(primary_move["pdf_id"]),
                doc_type=cast(Any, primary_move["doc_type"]),
                entity_id=str(primary_move["entity_id"]),
                clause_id=str(primary_move["clause_id"]),
                page_number=int(primary_move["page_number"]),
                bbox_json=tuple(float(v) for v in primary_move["bbox_json"]),  # type: ignore[arg-type]
                verbatim_quote=str(primary_move["verbatim_quote"]),
            )
        )
    else:
        contracts = state.get("contracts_rag") or {}
        for clause in contracts.get("clauses") or ():
            if not isinstance(clause, Mapping):
                continue
            bbox = clause.get("bbox_json") or clause.get("bbox")
            quote = clause.get("verbatim_quote")
            if bbox and quote:
                citations.append(
                    LegalCitation(
                        pdf_id=str(clause["pdf_id"]),
                        doc_type=cast(Any, clause["doc_type"]),
                        entity_id=str(clause["entity_id"]),
                        clause_id=str(clause["clause_id"]),
                        page_number=int(clause["page_number"]),
                        bbox_json=tuple(float(v) for v in bbox),  # type: ignore[arg-type]
                        verbatim_quote=str(quote),
                    )
                )
                break

    if not citations:
        return None

    notice_type: Literal["INVOKE_FORCE_MAJEURE", "APPLY_WAIVER"] = "APPLY_WAIVER"
    if (
        primary_move is not None
        and primary_move.get("move_type") == "INVOKE_FORCE_MAJEURE"
    ):
        notice_type = "INVOKE_FORCE_MAJEURE"

    raw_proofs = state.get("telemetry_proofs") or []
    proofs = tuple(TelemetryProof.model_validate(item) for item in raw_proofs)
    legal_notice = LegalNoticeRequest(
        notice_type=notice_type,
        entity_id=citations[0].entity_id,
        counterparty=str(state.get("legal_counterparty") or citations[0].entity_id),
        subject=f"{incident_id} {branch_id} {notice_type}",
        citations=tuple(citations),
        telemetry_proofs=proofs,
        unlock_id=(
            str(primary_move["unlock_id"]) if primary_move is not None else None
        ),
        fee_eur=float(primary_move.get("fee_eur", 0.0))
        if primary_move is not None
        else 0.0,
        gross_savings_eur=(
            float(primary_move["gross_savings_eur"])
            if primary_move is not None
            and primary_move.get("gross_savings_eur") is not None
            else None
        ),
        net_roi_eur=(
            float(primary_move["net_roi_eur"])
            if primary_move is not None and primary_move.get("net_roi_eur") is not None
            else None
        ),
    )
    return DryRunRequest(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=branch_id,
        plan_id=plan_id,
        selected_plan=plan_id,
        effective_at=_extract_effective_at(state),
        mutations=(),
        legal_notice=legal_notice,
    )


def _llm_client_sql_proposer(llm: LLMClient) -> SqlProposer:
    """Adapt an injected ``LLMClient`` into an Impact SQL proposer."""

    def _propose(request: SqlGenerationRequest) -> str:
        prompt = {
            "incident": request.incident.model_dump(mode="json"),
            "attempt": request.attempt,
            "max_attempts": request.max_attempts,
            "gold_schema_hint": request.gold_schema_hint,
            "previous_sql": request.previous_sql,
            "previous_error": request.previous_error,
            "error_history": [
                item.model_dump(mode="json") for item in request.error_history
            ],
        }
        messages = [
            {"role": "system", "content": _SQL_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(prompt, sort_keys=True, separators=(",", ":")),
            },
        ]
        try:
            if isinstance(llm, OpenAICompatibleLLM):
                response = llm.complete(
                    messages,
                    role="sql_impact",
                    prompt_version="sql_impact.v1",
                    subgraph="data_graph",
                    fallback_fn=lambda: deterministic_sql_proposer(request),
                )
            else:
                response = llm.complete(messages)
        except LLMBudgetBreachError as exc:
            logger.warning(
                "SQL LLM call blocked (%s); falling back to deterministic SQL",
                exc.reason,
            )
            return deterministic_sql_proposer(request)
        return response.content

    return _propose


def _extract_clause_evidence_from_pdf(
    *,
    pdf_dir: Path,
    pdf_id: str,
    doc_type: str,
    entity_id: str,
    clause_id: str,
    page_number: int,
    bbox_json: tuple[float, float, float, float],
) -> ClauseEvidence | None:
    """Extract independent page + clipped bbox text directly from the source PDF."""
    try:
        pdf_path = _resolve_pdf_path(pdf_id, pdf_dir)
        with pymupdf.open(pdf_path) as doc:  # type: ignore[no-untyped-call]
            if page_number < 1 or page_number > doc.page_count:
                return None
            page = doc[page_number - 1]
            page_text = normalize_whitespace(page.get_text("text"))
            clip = _clip_rect(
                bbox_json,
                float(page.rect.width),
                float(page.rect.height),
            )
            bbox_text = normalize_whitespace(
                page.get_text("text", clip=clip, sort=True)
            )
    except (OSError, RuntimeError, ValueError):
        return None
    if not page_text:
        return None
    return ClauseEvidence(
        pdf_id=pdf_id,
        doc_type=doc_type,
        entity_id=entity_id,
        clause_id=clause_id,
        page_number=page_number,
        bbox_json=bbox_json,
        page_text=page_text,
        bbox_text=bbox_text or None,
    )


def _build_citation_checks_from_rag(
    state: ControlTowerState,
    *,
    pdf_dir: Path | None,
    clause_evidence_by_chunk: Mapping[str, ClauseEvidence] | None,
) -> list[dict[str, Any]]:
    """Build independent ``CitationCheck`` items from ``contracts_rag`` clauses."""
    contracts = state.get("contracts_rag") or {}
    raw_clauses = contracts.get("clauses") or ()
    evidence_by_clause: dict[str, ClauseEvidence] = {}
    if clause_evidence_by_chunk:
        for ev in clause_evidence_by_chunk.values():
            evidence_by_clause.setdefault(f"{ev.pdf_id}:{ev.clause_id}", ev)

    resolved_pdf_dir: Path | None = pdf_dir
    if resolved_pdf_dir is None:
        state_pdf = state.get("pdf_dir")
        if isinstance(state_pdf, str | Path):
            resolved_pdf_dir = Path(state_pdf)

    checks: list[dict[str, Any]] = []
    seen_claims: set[tuple[str, str, int, tuple[float, float, float, float]]] = set()
    for clause in raw_clauses:
        if not isinstance(clause, Mapping):
            continue
        raw_bbox = clause.get("bbox_json") or clause.get("bbox")
        quote = clause.get("verbatim_quote")
        if not raw_bbox or not isinstance(quote, str) or not quote.strip():
            continue
        bbox_values = tuple(float(v) for v in raw_bbox)
        if len(bbox_values) != 4:
            continue
        bbox = (bbox_values[0], bbox_values[1], bbox_values[2], bbox_values[3])
        pdf_id = str(clause["pdf_id"])
        doc_type = str(clause.get("doc_type") or "")
        entity_id = str(clause.get("entity_id") or "")
        clause_id = str(clause["clause_id"])
        page_number = int(clause["page_number"])
        dedup_key = (pdf_id, clause_id, page_number, bbox)
        if dedup_key in seen_claims:
            continue
        seen_claims.add(dedup_key)

        claim = CitationClaim(
            pdf_id=pdf_id,
            doc_type=doc_type,
            entity_id=entity_id,
            clause_id=clause_id,
            page_number=page_number,
            bbox_json=bbox,
            verbatim_quote=quote,
        )
        evidence = evidence_by_clause.get(f"{pdf_id}:{clause_id}")
        if evidence is None and resolved_pdf_dir is not None:
            evidence = _extract_clause_evidence_from_pdf(
                pdf_dir=resolved_pdf_dir,
                pdf_id=pdf_id,
                doc_type=doc_type,
                entity_id=entity_id,
                clause_id=clause_id,
                page_number=page_number,
                bbox_json=bbox,
            )
        checks.append(
            CitationCheck(
                citation=claim,
                evidence=evidence,
                require_evidence=True,
            ).model_dump(mode="json")
        )
    return checks


def _unlock_checks_from_state(
    state: ControlTowerState,
    *,
    clause_evidence_by_chunk: Mapping[str, ClauseEvidence] | None = None,
) -> list[dict[str, Any]]:
    raw_moves = state.get("unlock_moves") or []
    raw_fm = state.get("force_majeure_evaluations") or []
    fm_by_clause: dict[str, ForceMajeureEvaluation] = {}
    for item in raw_fm:
        if isinstance(item, Mapping):
            fm_eval = ForceMajeureEvaluation.model_validate(item)
            fm_by_clause.setdefault(fm_eval.clause_id, fm_eval)

    evidence_by_clause: dict[str, ClauseEvidence] = {}
    if clause_evidence_by_chunk:
        for ev in clause_evidence_by_chunk.values():
            evidence_by_clause.setdefault(f"{ev.pdf_id}:{ev.clause_id}", ev)

    checks: list[dict[str, Any]] = []
    for item in raw_moves:
        if not isinstance(item, Mapping):
            continue
        move = UnlockMove.model_validate(item)
        matched_evidence = evidence_by_clause.get(f"{move.pdf_id}:{move.clause_id}")
        matched_fm = (
            fm_by_clause.get(move.clause_id)
            if move.move_type == "INVOKE_FORCE_MAJEURE"
            else None
        )
        require_citation = not (
            matched_evidence is None
            and move.verified
            and move.citation_verified_independently
        )
        checks.append(
            UnlockMoveCheck(
                claim=move.roi_claim,
                clause_evidence=matched_evidence,
                force_majeure_evaluation=matched_fm,
                require_citation=require_citation,
            ).model_dump(mode="json")
        )
    return checks


def build_control_tower_graph(
    dependencies: GraphDependencies | None = None,
    *,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Assemble and compile the closed-loop parallel Control Tower LangGraph.

    Args:
        dependencies: Injectable runtime adapters (DB, warehouse, RAG, LLM, Jev).
        checkpointer: ``PostgresSaver``, ``AsyncPostgresSaver`` or compatible
            LangGraph checkpointer enabling ``interrupt()`` and D6 Time-Travel.

    Returns:
        Compiled ``StateGraph`` ready for ``invoke``/``ainvoke`` and checkpoint forks.
    """
    deps = dependencies if dependencies is not None else GraphDependencies()
    configure_mlflow_tracing(deps.settings)

    def _intake(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "intake", state)
        return intake_node(state, snapshot_dir=deps.snapshot_dir)

    def _event_triage(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "event_triage", state)
        return event_triage_node(
            state,
            engine=deps.decision_engine,
            settings=deps.settings,
        )

    def _impact_sql(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "impact_sql_agent", state)
        proposer = deps.sql_proposer
        if proposer is None and deps.llm is not None:
            proposer = _llm_client_sql_proposer(deps.llm)
        # Parallel branch writes only its own key to avoid reducer conflicts.
        return impact_sql_node(
            state,
            warehouse_path=deps.warehouse_path,
            proposer=proposer,
            settings=deps.settings,
        )

    def _contracts_rag(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "contracts_rag_agent", state)
        # Parallel branch writes only its own key to avoid reducer conflicts.
        return contracts_rag_node(
            state,
            chunks=deps.rag_chunks,
            conn=deps.rag_conn,
            database_url=deps.database_url,
            pdf_dir=deps.pdf_dir,
            erp_context=deps.erp_context,
            settings=deps.settings,
        )

    def _evidence_join(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "evidence_join", state)
        counts = dict(state.get("node_execution_counts") or {})
        log = list(state.get("execution_log") or [])
        branch_id = str(state.get("branch_id") or DEFAULT_BRANCH_ID)
        for node_name in (
            "event_triage",
            "impact_sql_agent",
            "contracts_rag_agent",
            "evidence_join",
        ):
            counts[node_name] = counts.get(node_name, 0) + 1
            log.append(
                {
                    "node": node_name,
                    "branch_id": branch_id,
                    "status": "completed",
                    "detail": (
                        "parallel evidence gathered"
                        if node_name != "evidence_join"
                        else "canonical Time-Travel checkpoint anchor"
                    ),
                }
            )
        citation_checks = _build_citation_checks_from_rag(
            state,
            pdf_dir=deps.pdf_dir,
            clause_evidence_by_chunk=deps.clause_evidence_by_chunk,
        )
        updates: dict[str, Any] = {
            "evidence_joined": True,
            "citation_checks": citation_checks,
            "node_execution_counts": counts,
            "execution_log": log,
        }
        if "base_solver_problem" not in state:
            if isinstance(state.get("solver_problem"), Mapping):
                updates["base_solver_problem"] = dict(state["solver_problem"])
            elif deps.problem_builder is not None:
                problem = deps.problem_builder(state)
                updates["base_solver_problem"] = problem.model_dump(mode="json")
        if (
            "force_majeure_evaluations" not in state
            and deps.force_majeure_evaluator is not None
        ):
            fm_evals = deps.force_majeure_evaluator(state)
            updates["force_majeure_evaluations"] = [
                item.model_dump(mode="json") for item in fm_evals
            ]
        return updates

    def _constraint_parser(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "constraint_parser", state)
        pending_nl = state.get("pending_nl_constraints") or []
        nl_command = state.get("nl_command")
        structured = state.get("structured_unlock_action")
        has_input = bool(pending_nl) or bool(nl_command) or structured is not None
        if not has_input:
            updates: dict[str, Any] = {
                "operator_constraints": [],
                "unlock_actions": [],
                "constraint_parse": None,
            }
            updates.update(
                increment_node_count(
                    state,
                    "constraint_parser",
                    status="skipped",
                    detail="no pending constraints on baseline branch",
                )
            )
            return updates
        result = constraint_parser_node(
            state,
            engine=deps.decision_engine,
            settings=deps.settings,
            confidence_threshold=deps.confidence_threshold,
        )
        result.update(
            increment_node_count(
                state,
                "constraint_parser",
                detail=(
                    f"{len(result['operator_constraints'])} constraint(s), "
                    f"{len(result['unlock_actions'])} unlock action(s)"
                ),
            )
        )
        return result

    def _optimizer(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "optimizer", state)
        base_problem = _resolve_base_problem(state, deps)
        raw_constraints = state.get("operator_constraints") or []
        parsed_constraints = tuple(
            OperatorConstraint.model_validate(item) for item in raw_constraints
        )
        selected_waivers = _resolve_selected_waivers(state)
        effective_problem = _merge_problem_with_branch_inputs(
            base_problem, parsed_constraints, selected_waivers
        )
        frontier = solve_pareto_frontier(effective_problem)
        selected = _select_primary_plan(frontier)
        sensitivity = analyze_sensitivity(effective_problem, selected)

        infeasible_exposure: float | None = state.get("infeasible_exposure_eur")
        if infeasible_exposure is None:
            sql_impact = state.get("sql_impact") or {}
            total_exposure = sql_impact.get("total_exposure_eur")
            if isinstance(total_exposure, int | float) and total_exposure > 0:
                infeasible_exposure = float(total_exposure)

        updates: dict[str, Any] = {
            "base_solver_problem": base_problem.model_dump(mode="json"),
            "solver_problem": effective_problem.model_dump(mode="json"),
            "applied_waivers": [w.model_dump(mode="json") for w in selected_waivers],
            "pareto_frontier": frontier.model_dump(mode="json"),
            "baseline_plan": selected.model_dump(mode="json") if selected else None,
            "selected_plan": selected.model_dump(mode="json") if selected else None,
            "plan": selected.model_dump(mode="json") if selected else None,
            "sensitivity_report": sensitivity.model_dump(mode="json"),
            "infeasible_exposure_eur": infeasible_exposure,
        }
        updates.update(
            increment_node_count(
                state,
                "optimizer",
                detail=(
                    f"status={frontier.status}, plans={len(frontier.plans)}, "
                    f"waivers={len(selected_waivers)}"
                ),
            )
        )
        return updates

    def _waiver_arbitrage(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "waiver_arbitrage", state)
        is_nl_fork = (
            str(state.get("branch_id") or DEFAULT_BRANCH_ID) != DEFAULT_BRANCH_ID
            and bool(state.get("pending_nl_constraints"))
            and state.get("structured_unlock_action") is None
        )
        if is_nl_fork:
            # NL-constraint forks reuse the evidence_join unlock catalogue
            # without a new RAG round-trip (keeps interactive forks <300 ms).
            existing_unlocks = [
                dict(item)
                for item in (state.get("available_unlocks") or ())
                if isinstance(item, Mapping)
            ]
            current_moves = [
                dict(item)
                for item in (state.get("unlock_moves") or ())
                if isinstance(item, Mapping)
            ]
            result: dict[str, Any] = {
                "waiver_arbitrage": dict(state.get("waiver_arbitrage") or {}),
                "unlock_moves": current_moves or existing_unlocks,
                "available_unlocks": existing_unlocks or current_moves,
                "unlock_checks": list(state.get("unlock_checks") or []),
            }
            result.update(
                increment_node_count(
                    state,
                    "waiver_arbitrage",
                    detail=f"{len(result['unlock_moves'])} carried unlock move(s)",
                )
            )
            return result
        result = waiver_arbitrage_node(
            state,
            conn=deps.rag_conn,
            database_url=deps.database_url,
            retriever=deps.arbitrage_retriever,
            clause_evidence_by_chunk=deps.clause_evidence_by_chunk,
            pdf_dir=deps.pdf_dir,
            config=deps.arbitrage_config,
        )
        merged_unlocks = list(result["unlock_moves"])
        seen_ids = {
            str(item["unlock_id"])
            for item in merged_unlocks
            if isinstance(item, Mapping) and "unlock_id" in item
        }
        for existing in state.get("available_unlocks") or ():
            if isinstance(existing, Mapping):
                uid = str(existing.get("unlock_id") or "")
                if uid and uid not in seen_ids:
                    merged_unlocks.append(dict(existing))
                    seen_ids.add(uid)
        result["available_unlocks"] = merged_unlocks
        merged_state = dict(state)
        merged_state.update(result)
        result["unlock_checks"] = _unlock_checks_from_state(
            cast(ControlTowerState, merged_state),
            clause_evidence_by_chunk=deps.clause_evidence_by_chunk,
        )
        result.update(
            increment_node_count(
                state,
                "waiver_arbitrage",
                detail=f"{len(result['unlock_moves'])} unlock move(s)",
            )
        )
        return result

    def _verifier_guardrail(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "verifier_guardrail", state)
        result = verifier_guardrail_node(
            state,
            engine=deps.decision_engine,
            settings=deps.settings,
            citation_require_evidence=deps.citation_require_evidence,
        )
        guardrail = result["verifier_guardrail"]
        result.update(
            increment_node_count(
                state,
                "verifier_guardrail",
                detail=(
                    f"tier={guardrail['escalation_tier']}, "
                    f"valid={guardrail['deterministic_valid']}"
                ),
            )
        )
        return result

    def _recommendation_synthesizer(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "recommendation_synthesizer", state)
        return recommendation_synthesizer_node(state)

    def _legal_drafting(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "legal_drafting", state)
        return legal_drafting_node(state, llm=deps.legal_llm)

    def _dry_run_diff(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "dry_run_diff", state)
        request = (
            deps.dry_run_request_builder(state)
            if deps.dry_run_request_builder is not None
            else _build_default_dry_run_request(state)
        )
        if request is None:
            incident_id = str(state.get("incident_id") or "")
            thread_id = str(state.get("thread_id") or f"thread-{incident_id}")
            branch_id = str(state.get("branch_id") or DEFAULT_BRANCH_ID)
            selected_plan = state.get("selected_plan") or {}
            plan_id = str(selected_plan.get("plan_id") or "INFEASIBLE")
            idempotency_key = resolve_idempotency_key(
                incident_id=incident_id,
                branch_id=branch_id,
                plan_id=plan_id,
            )
            updates: dict[str, Any] = {
                "dry_run_request": None,
                "dry_run_diff": {
                    "incident_id": incident_id,
                    "thread_id": thread_id,
                    "branch_id": branch_id,
                    "plan_id": plan_id,
                    "idempotency_key": idempotency_key,
                    "mutations": [],
                    "sql_diff": "",
                    "diff_sha256": None,
                    "legal_notice_sha256": None,
                },
                "legal_notice_packet": None,
            }
            updates.update(
                increment_node_count(
                    state,
                    "dry_run_diff",
                    status="skipped",
                    detail="no citations or ERP mutations for dry-run packet",
                )
            )
            return updates

        dry_run_result: DryRunDiffResult = dry_run_diff_node(
            request,
            connection=deps.erp_connection,
            database_url=deps.database_url,
            snapshot_dir=deps.snapshot_dir or _DEFAULT_SNAPSHOT_DIR,
        )
        updates = {
            "dry_run_request": request.model_dump(mode="json"),
            "dry_run_diff": dry_run_result.model_dump(mode="json"),
            "legal_notice_packet": dry_run_result.legal_packet.model_dump(mode="json"),
        }
        updates.update(
            increment_node_count(
                state,
                "dry_run_diff",
                detail=(
                    f"{len(dry_run_result.mutations)} mutation(s), "
                    f"diff={dry_run_result.diff_sha256[:10]}"
                ),
            )
        )
        return updates

    def _hitl_approval(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "hitl_approval", state)
        return hitl_approval_node(state)

    def _route_after_hitl(
        state: ControlTowerState,
    ) -> Literal["erp_executor", "__end__"]:
        decision = state.get("hitl_decision") or {}
        if decision.get("decision") != "APPROVED":
            return "__end__"
        frontier = state.get("pareto_frontier") or {}
        if str(frontier.get("status") or "").upper() not in {"OPTIMAL", "FEASIBLE"}:
            return "__end__"
        dry_run = state.get("dry_run_diff") or {}
        mutations = dry_run.get("mutations") or []
        if (
            not mutations
            or not dry_run.get("diff_sha256")
            or not dry_run.get("legal_notice_sha256")
        ):
            return "__end__"
        return "erp_executor"

    def _erp_executor(state: ControlTowerState) -> dict[str, Any]:
        _notify(deps, "erp_executor", state)
        dry_run = state.get("dry_run_diff") or {}
        dry_run_req = state.get("dry_run_request") or {}
        decision = state.get("hitl_decision") or {}
        selected_plan = state.get("selected_plan") or {}
        dry_run_plan_id = str(
            dry_run.get("plan_id") or selected_plan.get("plan_id") or "PLAN"
        )
        requested_plan_id = decision.get("selected_plan_id")
        if (
            isinstance(requested_plan_id, str)
            and requested_plan_id.strip()
            and requested_plan_id.strip() != dry_run_plan_id
        ):
            raise ValueError(
                f"Approved selected_plan_id={requested_plan_id!r} does not match "
                f"dry-run plan_id={dry_run_plan_id!r}; rebuild dry-run diff "
                "before committing"
            )
        plan_id = dry_run_plan_id
        exec_request = ErpExecutionRequest(
            incident_id=str(state["incident_id"]),
            thread_id=str(state["thread_id"]),
            branch_id=str(state.get("branch_id") or DEFAULT_BRANCH_ID),
            plan_id=plan_id,
            selected_plan=plan_id,
            idempotency_key=(
                decision.get("idempotency_key_override")
                or dry_run.get("idempotency_key")
            ),
            diff_sha256=str(dry_run["diff_sha256"]),
            legal_notice_sha256=str(dry_run["legal_notice_sha256"]),
            executed_by=str(decision.get("actor") or "operator"),
            effective_at=(
                datetime.fromisoformat(
                    str(dry_run_req["effective_at"]).replace("Z", "+00:00")
                )
                if dry_run_req.get("effective_at")
                else _extract_effective_at(state)
            ),
            mutations=tuple(dry_run_req.get("mutations") or ()),
        )
        receipt = erp_executor_node(
            exec_request,
            connection=deps.erp_connection,
            database_url=deps.database_url,
        )
        updates: dict[str, Any] = {
            "erp_execution": receipt.model_dump(mode="json"),
        }
        updates.update(
            increment_node_count(
                state,
                "erp_executor",
                detail=(
                    f"applied={receipt.applied}, "
                    f"already_executed={receipt.already_executed}, "
                    f"rows={receipt.rows_affected}"
                ),
            )
        )
        return updates

    def _traced_node(
        name: str,
        fn: Callable[[ControlTowerState], dict[str, Any]],
    ) -> Any:
        def _wrapped(state: ControlTowerState) -> dict[str, Any]:
            return run_traced_node(name, state, lambda: fn(state))

        return _wrapped

    data_graph = build_data_graph(
        event_triage_fn=_event_triage,
        impact_sql_fn=_impact_sql,
    )
    contracts_graph = build_contracts_graph(
        contracts_rag_fn=_contracts_rag,
    )
    decision_graph = build_decision_graph(
        constraint_parser_fn=_constraint_parser,
        optimizer_fn=_optimizer,
        waiver_arbitrage_fn=_waiver_arbitrage,
        verifier_guardrail_fn=_verifier_guardrail,
        recommendation_synthesizer_fn=_recommendation_synthesizer,
    )
    action_graph = build_action_graph(
        dry_run_diff_fn=_dry_run_diff,
        legal_drafting_fn=_legal_drafting,
    )

    workflow: StateGraph[Any, Any, Any, Any] = StateGraph(ControlTowerState)
    workflow.add_node("intake", _traced_node("intake", _intake))
    workflow.add_node("data_graph", data_graph)
    workflow.add_node("contracts_graph", contracts_graph)
    workflow.add_node("evidence_join", _traced_node("evidence_join", _evidence_join))
    workflow.add_node("decision_graph", decision_graph)
    workflow.add_node("action_graph", action_graph)
    workflow.add_node("hitl_approval", _traced_node("hitl_approval", _hitl_approval))
    workflow.add_node("erp_executor", _traced_node("erp_executor", _erp_executor))

    workflow.add_edge(START, "intake")
    workflow.add_edge("intake", "data_graph")
    workflow.add_edge("intake", "contracts_graph")
    workflow.add_edge(["data_graph", "contracts_graph"], "evidence_join")
    workflow.add_edge("evidence_join", "decision_graph")
    workflow.add_edge("decision_graph", "action_graph")
    workflow.add_edge("action_graph", "hitl_approval")
    workflow.add_conditional_edges(
        "hitl_approval",
        _route_after_hitl,
        {"erp_executor": "erp_executor", "__end__": END},
    )
    workflow.add_edge("erp_executor", END)

    budget_policy = (
        deps.budget_policy
        if deps.budget_policy is not None
        else LLMBudgetPolicy.from_settings(deps.settings)
    )

    @contextmanager
    def _run_context() -> Iterator[None]:
        with llm_budget_scope(budget_policy), node_audit_scope(deps.node_audit_sink):
            yield

    compiled = workflow.compile(checkpointer=checkpointer)
    return cast(
        CompiledStateGraph[Any, Any, Any, Any],
        TracedGraph(
            compiled,
            run_context_factory=_run_context,
        ),
    )


@contextmanager
def open_postgres_checkpointer(
    database_url: str | None = None,
) -> Iterator[PostgresSaver]:
    """Open a synchronous ``PostgresSaver`` and ensure checkpoint tables exist."""
    resolved = database_url if database_url is not None else Settings().database_url
    with psycopg.connect(resolved, autocommit=True, row_factory=dict_row) as conn:
        saver = PostgresSaver(conn)
        saver.setup()
        yield saver


@asynccontextmanager
async def open_async_postgres_checkpointer(
    database_url: str | None = None,
) -> AsyncIterator[AsyncPostgresSaver]:
    """Open an async ``AsyncPostgresSaver`` and ensure checkpoint tables exist."""
    resolved = database_url if database_url is not None else Settings().database_url
    async with await psycopg.AsyncConnection.connect(
        resolved,
        autocommit=True,
        row_factory=dict_row,
    ) as conn:
        saver = AsyncPostgresSaver(conn)
        await saver.setup()
        yield saver


__all__ = [
    "DryRunRequestBuilderFn",
    "ForceMajeureEvaluatorFn",
    "GraphDependencies",
    "NodeSpyFn",
    "ProblemBuilderFn",
    "build_control_tower_graph",
    "make_thread_config",
    "open_async_postgres_checkpointer",
    "open_postgres_checkpointer",
]
