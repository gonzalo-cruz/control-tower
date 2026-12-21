"""Closed-loop neuro-symbolic LangGraph package (D6, D17).

Public exports are loaded lazily (PEP 562) so importing lightweight helpers
such as ``control_tower.graph.state`` or ``graph.time_travel`` in the Replay
API does not pull LangGraph/LangChain at process startup.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .builder import (
        GraphDependencies,
        build_control_tower_graph,
        open_async_postgres_checkpointer,
        open_postgres_checkpointer,
    )
    from .config import make_thread_config
    from .llm import (
        ContentAddressedLLMCache,
        FakeLLM,
        LLMBudgetBreachError,
        LLMBudgetPolicy,
        LLMClient,
        LLMError,
        LLMMessage,
        LLMResponse,
        LLMRunBudget,
        OpenAICompatibleLLM,
        compute_llm_cache_key,
        compute_llm_input_hash,
        generate_structured,
        llm_budget_scope,
        resolve_llm_client,
    )
    from .state import (
        DEFAULT_BRANCH_ID,
        ControlTowerState,
        HitlDecision,
        NodeExecutionEvent,
    )
    from .time_travel import (
        EVIDENCE_JOIN_NODE,
        BranchRecord,
        ForkResult,
        PreparedFork,
        TimeTravelError,
        afind_evidence_join_checkpoint,
        afork_from_evidence_join,
        alist_branches,
        aprepare_evidence_join_fork,
        find_evidence_join_checkpoint,
        fork_from_evidence_join,
        list_branches,
    )
    from .tracing import (
        COGNITIVE_ROLES,
        DETERMINISTIC_NODES,
        SUBGRAPH_NAMES,
    )

_EXPORT_MODULES: dict[str, str] = {
    "GraphDependencies": ".builder",
    "build_control_tower_graph": ".builder",
    "open_async_postgres_checkpointer": ".builder",
    "open_postgres_checkpointer": ".builder",
    "make_thread_config": ".config",
    "ContentAddressedLLMCache": ".llm",
    "FakeLLM": ".llm",
    "LLMBudgetBreachError": ".llm",
    "LLMBudgetPolicy": ".llm",
    "LLMClient": ".llm",
    "LLMError": ".llm",
    "LLMMessage": ".llm",
    "LLMResponse": ".llm",
    "LLMRunBudget": ".llm",
    "OpenAICompatibleLLM": ".llm",
    "compute_llm_cache_key": ".llm",
    "compute_llm_input_hash": ".llm",
    "generate_structured": ".llm",
    "llm_budget_scope": ".llm",
    "resolve_llm_client": ".llm",
    "COGNITIVE_ROLES": ".tracing",
    "DETERMINISTIC_NODES": ".tracing",
    "SUBGRAPH_NAMES": ".tracing",
    "DEFAULT_BRANCH_ID": ".state",
    "ControlTowerState": ".state",
    "HitlDecision": ".state",
    "NodeExecutionEvent": ".state",
    "EVIDENCE_JOIN_NODE": ".time_travel",
    "BranchRecord": ".time_travel",
    "ForkResult": ".time_travel",
    "PreparedFork": ".time_travel",
    "TimeTravelError": ".time_travel",
    "afind_evidence_join_checkpoint": ".time_travel",
    "afork_from_evidence_join": ".time_travel",
    "alist_branches": ".time_travel",
    "aprepare_evidence_join_fork": ".time_travel",
    "find_evidence_join_checkpoint": ".time_travel",
    "fork_from_evidence_join": ".time_travel",
    "list_branches": ".time_travel",
}


def __getattr__(name: str) -> Any:
    """Import a public graph symbol on first access."""
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


__all__ = [
    "COGNITIVE_ROLES",
    "DEFAULT_BRANCH_ID",
    "DETERMINISTIC_NODES",
    "EVIDENCE_JOIN_NODE",
    "SUBGRAPH_NAMES",
    "BranchRecord",
    "ContentAddressedLLMCache",
    "ControlTowerState",
    "FakeLLM",
    "ForkResult",
    "GraphDependencies",
    "HitlDecision",
    "LLMBudgetBreachError",
    "LLMBudgetPolicy",
    "LLMClient",
    "LLMError",
    "LLMMessage",
    "LLMResponse",
    "LLMRunBudget",
    "NodeExecutionEvent",
    "OpenAICompatibleLLM",
    "PreparedFork",
    "TimeTravelError",
    "afind_evidence_join_checkpoint",
    "afork_from_evidence_join",
    "alist_branches",
    "aprepare_evidence_join_fork",
    "build_control_tower_graph",
    "compute_llm_cache_key",
    "compute_llm_input_hash",
    "find_evidence_join_checkpoint",
    "fork_from_evidence_join",
    "generate_structured",
    "list_branches",
    "llm_budget_scope",
    "make_thread_config",
    "open_async_postgres_checkpointer",
    "open_postgres_checkpointer",
    "resolve_llm_client",
]
