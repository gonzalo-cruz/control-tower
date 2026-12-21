"""``decision_graph`` typed subgraph: Optimizer, Waiver, Critic (Role 4) & Synth.

Topology:
    constraint_parser -> optimizer (0 EUR) -> waiver_arbitrage (0 EUR)
        -> verifier_guardrail (Role 4: Independent Critic)
        -> recommendation_synthesizer (0 EUR) -> END
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from control_tower.graph.state import ControlTowerState
from control_tower.graph.tracing import run_traced_node


class DecisionGraphOutput(TypedDict, total=False):
    """Decision keys merged back into ``ControlTowerState`` after ``evidence_join``."""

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
    infeasible_exposure_eur: float | None
    waiver_arbitrage: dict[str, Any] | None
    unlock_moves: list[dict[str, Any]]
    available_unlocks: list[dict[str, Any]]
    unlock_checks: list[dict[str, Any]]
    verifier_guardrail: dict[str, Any] | None
    recommendation_summary: dict[str, Any] | None
    node_execution_counts: dict[str, int]
    execution_log: list[dict[str, Any]]


class DecisionGraphState(DecisionGraphOutput, total=False):
    """Full typed state visible inside ``decision_graph``."""

    incident_id: str
    thread_id: str
    branch_id: str
    parent_branch_id: str | None
    branch_kind: str
    incident: dict[str, Any]
    telemetry_proofs: list[dict[str, Any]]
    pdf_dir: str
    network_context: dict[str, Any]
    force_majeure_evaluations: list[dict[str, Any]]
    event_triage: dict[str, Any]
    sql_impact: dict[str, Any]
    contracts_rag: dict[str, Any]
    citation_checks: list[dict[str, Any]]
    pending_nl_constraints: list[str]
    nl_command: str | None
    structured_unlock_action: dict[str, Any] | None


NodeCallable = Callable[[ControlTowerState], dict[str, Any]]


def build_decision_graph(
    *,
    constraint_parser_fn: NodeCallable,
    optimizer_fn: NodeCallable,
    waiver_arbitrage_fn: NodeCallable,
    verifier_guardrail_fn: NodeCallable,
    recommendation_synthesizer_fn: NodeCallable,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Compile the typed ``decision_graph`` subgraph."""
    subgraph: StateGraph[Any, Any, Any, Any] = StateGraph(
        DecisionGraphState,
        output_schema=DecisionGraphOutput,
    )

    def _wrap(
        name: str,
        fn: NodeCallable,
        *,
        role: str | None = None,
    ) -> Any:
        def _node(state: DecisionGraphState) -> dict[str, Any]:
            return run_traced_node(
                name,
                state,
                lambda: fn(cast(ControlTowerState, state)),
                subgraph="decision_graph",
                role=role,
            )

        return _node

    subgraph.add_node(
        "constraint_parser", _wrap("constraint_parser", constraint_parser_fn)
    )
    subgraph.add_node("optimizer", _wrap("optimizer", optimizer_fn))
    subgraph.add_node(
        "waiver_arbitrage", _wrap("waiver_arbitrage", waiver_arbitrage_fn)
    )
    subgraph.add_node(
        "verifier_guardrail",
        _wrap(
            "verifier_guardrail",
            verifier_guardrail_fn,
            role="independent_critic",
        ),
    )
    subgraph.add_node(
        "recommendation_synthesizer",
        _wrap("recommendation_synthesizer", recommendation_synthesizer_fn),
    )

    subgraph.add_edge(START, "constraint_parser")
    subgraph.add_edge("constraint_parser", "optimizer")
    subgraph.add_edge("optimizer", "waiver_arbitrage")
    subgraph.add_edge("waiver_arbitrage", "verifier_guardrail")
    subgraph.add_edge("verifier_guardrail", "recommendation_synthesizer")
    subgraph.add_edge("recommendation_synthesizer", END)
    return subgraph.compile()


__all__ = ["DecisionGraphOutput", "DecisionGraphState", "build_decision_graph"]
