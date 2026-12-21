"""``action_graph`` typed subgraph: Dry-Run Diff & Legal Drafting (Role 5).

Runs ``dry_run_diff -> legal_drafting -> END`` so ``dry_run_diff``,
``legal_notice_packet`` and ``legal_draft`` are always committed to the parent
``ControlTowerState`` before the parent graph executes ``hitl_approval``
(``interrupt()``) and conditional ``erp_executor`` (both still traced under
``subgraph='action_graph'`` in MLflow).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from control_tower.graph.state import ControlTowerState
from control_tower.graph.tracing import run_traced_node


class ActionGraphOutput(TypedDict, total=False):
    """Action preparation keys merged back into ``ControlTowerState``."""

    dry_run_request: dict[str, Any] | None
    dry_run_diff: dict[str, Any] | None
    legal_notice_packet: dict[str, Any] | None
    legal_draft: dict[str, Any] | None
    node_execution_counts: dict[str, int]
    execution_log: list[dict[str, Any]]


class ActionGraphState(ActionGraphOutput, total=False):
    """Full typed state visible inside ``action_graph``."""

    incident_id: str
    thread_id: str
    branch_id: str
    parent_branch_id: str | None
    branch_kind: str
    reference_time: str
    telemetry_proofs: list[dict[str, Any]]
    legal_counterparty: str
    contracts_rag: dict[str, Any]
    pareto_frontier: dict[str, Any] | None
    selected_plan: dict[str, Any] | None
    plan: dict[str, Any] | None
    sensitivity_report: dict[str, Any] | None
    unlock_moves: list[dict[str, Any]]
    available_unlocks: list[dict[str, Any]]
    unlock_actions: list[dict[str, Any]]
    verifier_guardrail: dict[str, Any] | None
    recommendation_summary: dict[str, Any] | None


NodeCallable = Callable[[ControlTowerState], dict[str, Any]]


def build_action_graph(
    *,
    dry_run_diff_fn: NodeCallable,
    legal_drafting_fn: NodeCallable,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Compile the typed ``action_graph`` subgraph."""
    subgraph: StateGraph[Any, Any, Any, Any] = StateGraph(
        ActionGraphState,
        output_schema=ActionGraphOutput,
    )

    def _wrap(
        name: str,
        fn: NodeCallable,
        *,
        role: str | None = None,
    ) -> Any:
        def _node(state: ActionGraphState) -> dict[str, Any]:
            return run_traced_node(
                name,
                state,
                lambda: fn(cast(ControlTowerState, state)),
                subgraph="action_graph",
                role=role,
            )

        return _node

    subgraph.add_node("dry_run_diff", _wrap("dry_run_diff", dry_run_diff_fn))
    subgraph.add_node(
        "legal_drafting",
        _wrap("legal_drafting", legal_drafting_fn, role="legal_drafting"),
    )

    subgraph.add_edge(START, "dry_run_diff")
    subgraph.add_edge("dry_run_diff", "legal_drafting")
    subgraph.add_edge("legal_drafting", END)
    return subgraph.compile()


__all__ = ["ActionGraphOutput", "ActionGraphState", "build_action_graph"]
