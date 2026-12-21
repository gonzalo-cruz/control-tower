"""``data_graph`` typed subgraph: Event Triage (Role 1) -> SQL Impact (Role 2)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from control_tower.graph.state import ControlTowerState
from control_tower.graph.tracing import run_traced_node


class DataGraphInput(TypedDict, total=False):
    """Input projection accepted by ``data_graph`` from ``ControlTowerState``."""

    incident_id: str
    thread_id: str
    branch_id: str
    parent_branch_id: str | None
    branch_kind: str
    incident: dict[str, Any]
    telemetry_proofs: list[dict[str, Any]]
    reference_time: str


class DataGraphOutput(TypedDict, total=False):
    """Disjoint output keys written back to ``ControlTowerState``."""

    event_triage: dict[str, Any]
    sql_impact: dict[str, Any]


class DataGraphState(DataGraphInput, DataGraphOutput, total=False):
    """Internal working state for ``data_graph``."""


NodeCallable = Callable[[ControlTowerState], dict[str, Any]]


def build_data_graph(
    *,
    event_triage_fn: NodeCallable,
    impact_sql_fn: NodeCallable,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Compile the typed ``data_graph`` subgraph.

    Uses ``output_schema=DataGraphOutput`` so parallel execution alongside
    ``contracts_graph`` only merges ``event_triage`` and ``sql_impact`` back
    into the parent state (zero ``InvalidUpdateError`` conflicts).
    """
    subgraph: StateGraph[Any, Any, Any, Any] = StateGraph(
        DataGraphState,
        input_schema=DataGraphInput,
        output_schema=DataGraphOutput,
    )

    def _event_triage(state: DataGraphState) -> dict[str, Any]:
        return run_traced_node(
            "event_triage",
            state,
            lambda: event_triage_fn(cast(ControlTowerState, state)),
            subgraph="data_graph",
            role="event_triage",
        )

    def _impact_sql(state: DataGraphState) -> dict[str, Any]:
        return run_traced_node(
            "impact_sql_agent",
            state,
            lambda: impact_sql_fn(cast(ControlTowerState, state)),
            subgraph="data_graph",
            role="sql_impact",
        )

    subgraph.add_node("event_triage", _event_triage)
    subgraph.add_node("impact_sql_agent", _impact_sql)
    subgraph.add_edge(START, "event_triage")
    subgraph.add_edge("event_triage", "impact_sql_agent")
    subgraph.add_edge("impact_sql_agent", END)
    return subgraph.compile()


__all__ = [
    "DataGraphInput",
    "DataGraphOutput",
    "DataGraphState",
    "build_data_graph",
]
