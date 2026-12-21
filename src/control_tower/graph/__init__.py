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
        FakeLLM,
        LLMClient,
        LLMError,
        LLMMessage,
        LLMResponse,
        OpenAICompatibleLLM,
        generate_structured,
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

_EXPORT_MODULES: dict[str, str] = {
    "GraphDependencies": ".builder",
    "build_control_tower_graph": ".builder",
    "open_async_postgres_checkpointer": ".builder",
    "open_postgres_checkpointer": ".builder",
    "make_thread_config": ".config",
    "FakeLLM": ".llm",
    "LLMClient": ".llm",
    "LLMError": ".llm",
    "LLMMessage": ".llm",
    "LLMResponse": ".llm",
    "OpenAICompatibleLLM": ".llm",
    "generate_structured": ".llm",
    "resolve_llm_client": ".llm",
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
    "DEFAULT_BRANCH_ID",
    "EVIDENCE_JOIN_NODE",
    "BranchRecord",
    "ControlTowerState",
    "FakeLLM",
    "ForkResult",
    "GraphDependencies",
    "HitlDecision",
    "LLMClient",
    "LLMError",
    "LLMMessage",
    "LLMResponse",
    "NodeExecutionEvent",
    "OpenAICompatibleLLM",
    "PreparedFork",
    "TimeTravelError",
    "afind_evidence_join_checkpoint",
    "afork_from_evidence_join",
    "alist_branches",
    "aprepare_evidence_join_fork",
    "build_control_tower_graph",
    "find_evidence_join_checkpoint",
    "fork_from_evidence_join",
    "generate_structured",
    "list_branches",
    "make_thread_config",
    "open_async_postgres_checkpointer",
    "open_postgres_checkpointer",
    "resolve_llm_client",
]
