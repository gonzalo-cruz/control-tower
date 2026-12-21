"""``contracts_graph`` typed subgraph: Contracts & Contradiction (Role 3)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from control_tower.graph.state import ControlTowerState
from control_tower.graph.tracing import run_traced_node


class ContractsGraphInput(TypedDict, total=False):
    """Input projection accepted by ``contracts_graph`` from ``ControlTowerState``."""

    incident_id: str
    thread_id: str
    branch_id: str
    parent_branch_id: str | None
    branch_kind: str
    incident: dict[str, Any]
    pdf_dir: str
    erp_context: dict[str, Any]
    affected_order_ids: list[str]
    contract_chunks: list[dict[str, Any]]
    telemetry_proofs: list[dict[str, Any]]


class ContractsGraphOutput(TypedDict, total=False):
    """Disjoint output keys written back to ``ControlTowerState``."""

    contracts_rag: dict[str, Any]


class ContractsGraphState(ContractsGraphInput, ContractsGraphOutput, total=False):
    """Internal working state for ``contracts_graph``."""


NodeCallable = Callable[[ControlTowerState], dict[str, Any]]


def build_contracts_graph(
    *,
    contracts_rag_fn: NodeCallable,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Compile the typed ``contracts_graph`` subgraph.

    Uses ``output_schema=ContractsGraphOutput`` so parallel execution alongside
    ``data_graph`` only merges ``contracts_rag`` back into the parent state.
    """
    subgraph: StateGraph[Any, Any, Any, Any] = StateGraph(
        ContractsGraphState,
        input_schema=ContractsGraphInput,
        output_schema=ContractsGraphOutput,
    )

    def _contracts_rag(state: ContractsGraphState) -> dict[str, Any]:
        return run_traced_node(
            "contracts_rag_agent",
            state,
            lambda: contracts_rag_fn(cast(ControlTowerState, state)),
            subgraph="contracts_graph",
            role="contracts_contradiction",
        )

    subgraph.add_node("contracts_rag_agent", _contracts_rag)
    subgraph.add_edge(START, "contracts_rag_agent")
    subgraph.add_edge("contracts_rag_agent", END)
    return subgraph.compile()


__all__ = [
    "ContractsGraphInput",
    "ContractsGraphOutput",
    "ContractsGraphState",
    "build_contracts_graph",
]
