"""Typed LangGraph subgraphs for the 4-subgraph / 5-role topology (D24).

Subgraphs:
- ``data_graph``: Event Triage (Role 1) -> SQL Impact (Role 2)
- ``contracts_graph``: Contracts & Contradiction (Role 3)
- ``decision_graph``: Constraint Parser -> Optimizer (0 EUR) -> Waiver Arbitrage
  (0 EUR) -> Independent Critic / Verifier (Role 4) -> Recommendation Synthesizer
  (0 EUR)
- ``action_graph``: Dry-Run Diff -> Legal Drafting (Role 5) -> HITL Approval ->
  ERP Executor
"""

from .action_graph import ActionGraphState, build_action_graph
from .contracts_graph import (
    ContractsGraphInput,
    ContractsGraphOutput,
    ContractsGraphState,
    build_contracts_graph,
)
from .data_graph import (
    DataGraphInput,
    DataGraphOutput,
    DataGraphState,
    build_data_graph,
)
from .decision_graph import DecisionGraphState, build_decision_graph

__all__ = [
    "ActionGraphState",
    "ContractsGraphInput",
    "ContractsGraphOutput",
    "ContractsGraphState",
    "DataGraphInput",
    "DataGraphOutput",
    "DataGraphState",
    "DecisionGraphState",
    "build_action_graph",
    "build_contracts_graph",
    "build_data_graph",
    "build_decision_graph",
]
