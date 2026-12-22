"""JSON/msgpack-serializable LangGraph state contract for Control Tower v2.0.

All runtime handles (database pools, DuckDB connections, HTTP clients, LLM
adapters, retriever callables) live strictly in ``GraphDependencies`` inside
``builder.py`` — never inside ``ControlTowerState`` — so ``PostgresSaver``
checkpoints remain deterministically serializable across process restarts and
Time-Travel forks (D3, D6).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field


def _keep_last[T](_current: T, new: T) -> T:
    """Keep the latest value when parallel subgraphs echo shared context keys."""
    return new


BranchKind = Literal["baseline", "nl_constraint", "unlock_move"]
HitlDecisionStatus = Literal["APPROVED", "REJECTED"]

_FROZEN = ConfigDict(frozen=True, extra="forbid")

DEFAULT_BRANCH_ID = "v1"


class NodeExecutionEvent(BaseModel):
    """Structured execution record appended to ``execution_log`` per node."""

    model_config = _FROZEN

    node: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    status: Literal["completed", "skipped", "interrupted", "failed"] = "completed"
    detail: str = ""


class HitlDecision(BaseModel):
    """Normalized operator decision returned when resuming from ``interrupt()``."""

    model_config = _FROZEN

    decision: HitlDecisionStatus
    actor: str = Field(min_length=1)
    notes: str = ""
    selected_plan_id: str | None = None
    idempotency_key_override: str | None = None


class ControlTowerState(TypedDict, total=False):
    """Canonical LangGraph state shared across all closed-loop nodes.

    Every value must be plain JSON/msgpack-serializable data (strings, ints,
    floats, bools, dicts, lists, None). Pydantic models are stored via
    ``model_dump(mode="json")``.
    """

    # --- Identity & Branch Lineage (D6) ---
    incident_id: Annotated[str, _keep_last]
    thread_id: Annotated[str, _keep_last]
    branch_id: Annotated[str, _keep_last]
    parent_branch_id: Annotated[str | None, _keep_last]
    branch_kind: Annotated[BranchKind, _keep_last]
    fork_reason: Annotated[str | None, _keep_last]
    evidence_join_checkpoint_id: Annotated[str | None, _keep_last]
    reference_time: Annotated[str, _keep_last]

    # --- Raw Incident & Telemetry Provenance ---
    incident: Annotated[dict[str, Any], _keep_last]
    telemetry_proofs: Annotated[list[dict[str, Any]], _keep_last]
    pdf_dir: str
    erp_context: dict[str, Any]
    network_context: dict[str, Any]
    affected_order_ids: list[str]
    contract_chunks: list[dict[str, Any]]
    force_majeure_evaluations: list[dict[str, Any]]
    infeasible_exposure_eur: float | None
    legal_counterparty: str

    # --- Parallel Evidence Super-Step (cached across forks at evidence_join) ---
    event_triage: dict[str, Any]
    sql_impact: dict[str, Any]
    contracts_rag: dict[str, Any]
    evidence_joined: bool

    # --- Time-Travel Fork Inputs (cleared or replaced per fork) ---
    pending_nl_constraints: list[str]
    nl_command: str | None
    structured_unlock_action: dict[str, Any] | None
    available_unlocks: list[dict[str, Any]]

    # --- Base vs Effective Optimization Problem & Results ---
    base_solver_problem: dict[str, Any]
    solver_problem: dict[str, Any]
    constraint_parse: dict[str, Any] | None
    operator_constraints: list[dict[str, Any]]
    unlock_actions: list[dict[str, Any]]
    applied_waivers: list[dict[str, Any]]

    pareto_frontier: dict[str, Any] | None
    baseline_plan: dict[str, Any] | None
    selected_plan: dict[str, Any] | None
    plan: dict[str, Any] | None
    sensitivity_report: dict[str, Any] | None

    # --- Closed-Loop Waiver Arbitrage (D17) ---
    waiver_arbitrage: dict[str, Any] | None
    unlock_moves: list[dict[str, Any]]

    # --- Independent Verifier & System-1/2 Guardrail ---
    citation_checks: list[dict[str, Any]]
    unlock_checks: list[dict[str, Any]]
    verifier_guardrail: dict[str, Any] | None
    recommendation_summary: dict[str, Any] | None

    # --- Dual Dry-Run Artifact & HITL Gate ---
    dry_run_request: dict[str, Any] | None
    dry_run_diff: dict[str, Any] | None
    legal_notice_packet: dict[str, Any] | None
    legal_draft: dict[str, Any] | None
    hitl_payload: dict[str, Any] | None
    hitl_decision: dict[str, Any] | None

    # --- Idempotent ACID ERP Execution ---
    erp_execution: dict[str, Any] | None

    # --- Observability & Execution Accounting (no side-effect objects) ---
    mlflow_trace: dict[str, Any]
    node_execution_counts: dict[str, int]
    execution_log: list[dict[str, Any]]


DOWNSTREAM_FORK_RESET_KEYS: tuple[str, ...] = (
    "constraint_parse",
    "operator_constraints",
    "unlock_actions",
    "applied_waivers",
    "pareto_frontier",
    "baseline_plan",
    "selected_plan",
    "plan",
    "sensitivity_report",
    "waiver_arbitrage",
    "unlock_moves",
    "unlock_checks",
    "verifier_guardrail",
    "recommendation_summary",
    "dry_run_request",
    "dry_run_diff",
    "legal_notice_packet",
    "legal_draft",
    "hitl_payload",
    "hitl_decision",
    "erp_execution",
)


def increment_node_count(
    state: ControlTowerState,
    node_name: str,
    *,
    status: Literal["completed", "skipped", "interrupted", "failed"] = "completed",
    detail: str = "",
) -> dict[str, Any]:
    """Return updated ``node_execution_counts`` and ``execution_log`` slices.

    Plain copy-on-write updates (instead of implicit append reducers) ensure
    every forked checkpoint cleanly reflects only the nodes executed on its
    own branch lineage plus the inherited ``evidence_join`` counts.
    """
    counts = dict(state.get("node_execution_counts") or {})
    counts[node_name] = counts.get(node_name, 0) + 1
    branch_id = str(state.get("branch_id") or DEFAULT_BRANCH_ID)
    log = list(state.get("execution_log") or [])
    event = NodeExecutionEvent(
        node=node_name,
        branch_id=branch_id,
        status=status,
        detail=detail,
    )
    log.append(event.model_dump(mode="json"))
    return {
        "node_execution_counts": counts,
        "execution_log": log,
    }


__all__ = [
    "DEFAULT_BRANCH_ID",
    "DOWNSTREAM_FORK_RESET_KEYS",
    "BranchKind",
    "ControlTowerState",
    "HitlDecision",
    "HitlDecisionStatus",
    "NodeExecutionEvent",
    "increment_node_count",
]
