"""Human-in-the-loop approval gate using LangGraph ``interrupt()``.

Exposes the complete decision package (Pareto frontier, 72 h trajectories,
bbox-highlighted contradictions, ranked Unlock Moves, verifier guardrail,
Git-style ERP SQL diff, and Legal Dispatch Packet) before pausing execution
for operator approval or rejection. Never mutates ``erp.*`` directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from control_tower.graph.state import (
    DEFAULT_BRANCH_ID,
    ControlTowerState,
    HitlDecision,
    increment_node_count,
)


def build_hitl_payload(state: ControlTowerState) -> dict[str, Any]:
    """Assemble the JSON-serializable review payload surfaced by ``interrupt()``."""
    frontier = state.get("pareto_frontier") or {}
    selected_plan = state.get("selected_plan") or state.get("plan")
    contracts = state.get("contracts_rag") or {}
    dry_run = state.get("dry_run_diff") or {}
    status = str(frontier.get("status") or "").upper()
    infeasible = (
        status not in {"OPTIMAL", "FEASIBLE"} if status else selected_plan is None
    )
    mutations = dry_run.get("mutations") or []
    return {
        "incident_id": state.get("incident_id"),
        "thread_id": state.get("thread_id"),
        "branch_id": state.get("branch_id") or DEFAULT_BRANCH_ID,
        "parent_branch_id": state.get("parent_branch_id"),
        "branch_kind": state.get("branch_kind") or "baseline",
        "infeasible": infeasible,
        "pareto_frontier": frontier or None,
        "selected_plan": selected_plan,
        "contradictions": contracts.get("contradictions") or [],
        "unlock_moves": state.get("unlock_moves") or [],
        "sensitivity_report": state.get("sensitivity_report"),
        "verifier_guardrail": state.get("verifier_guardrail"),
        "dry_run_diff": {
            "idempotency_key": dry_run.get("idempotency_key"),
            "diff_sha256": dry_run.get("diff_sha256"),
            "legal_notice_sha256": dry_run.get("legal_notice_sha256"),
            "sql_diff": dry_run.get("sql_diff"),
            "mutation_count": len(mutations),
        }
        if dry_run
        else None,
        "legal_notice_packet": state.get("legal_notice_packet"),
        "telemetry_proofs": state.get("telemetry_proofs") or [],
        "idempotency_key": dry_run.get("idempotency_key"),
    }


def _normalize_resume_decision(response: Any) -> HitlDecision:
    if isinstance(response, HitlDecision):
        return response
    if isinstance(response, str):
        raw_decision = response.strip().upper()
        if raw_decision not in {"APPROVED", "REJECTED"}:
            raise ValueError(
                f"HITL resume string must be 'APPROVED' or 'REJECTED', got {response!r}"
            )
        return HitlDecision(
            decision=cast(Any, raw_decision),
            actor="operator",
        )
    if isinstance(response, Mapping):
        raw = dict(response)
        decision = str(raw.get("decision") or "").strip().upper()
        if decision not in {"APPROVED", "REJECTED"}:
            raise ValueError(
                f"HITL resume decision must be 'APPROVED' or 'REJECTED', got {decision!r}"
            )
        actor = str(raw.get("actor") or raw.get("decided_by") or "operator").strip()
        if not actor:
            actor = "operator"
        return HitlDecision(
            decision=cast(Any, decision),
            actor=actor,
            notes=str(raw.get("notes") or ""),
            selected_plan_id=(
                str(raw["selected_plan_id"])
                if raw.get("selected_plan_id") is not None
                else None
            ),
            idempotency_key_override=(
                str(raw["idempotency_key_override"])
                if raw.get("idempotency_key_override") is not None
                else None
            ),
        )
    raise ValueError(f"Unsupported HITL resume payload type: {type(response).__name__}")


def hitl_approval_node(state: ControlTowerState) -> dict[str, Any]:
    """Pause the graph via ``interrupt()`` and return the normalized operator decision."""
    from langgraph.types import interrupt

    payload = build_hitl_payload(state)
    response = interrupt(payload)
    decision = _normalize_resume_decision(response)
    updates: dict[str, Any] = {
        "hitl_payload": payload,
        "hitl_decision": decision.model_dump(mode="json"),
    }
    updates.update(
        increment_node_count(
            state,
            "hitl_approval",
            status="completed",
            detail=f"{decision.decision} by {decision.actor}",
        )
    )
    return updates


__all__ = ["build_hitl_payload", "hitl_approval_node"]
