"""Multi-branch LangGraph Time-Travel forking over ``evidence_join`` checkpoints (D6).

Implements immutable ``v1 -> fork-1 -> fork-2`` branch creation via
``update_state(..., as_node="evidence_join")`` /
``aupdate_state(..., as_node="evidence_join")`` and resumes execution directly
from ``constraint_parser``. ``impact_sql_agent`` and ``contracts_rag_agent`` are
guaranteed 0 re-executions on every fork.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph
    from langgraph.types import StateSnapshot
from pydantic import BaseModel, ConfigDict, Field

from control_tower.graph.config import make_thread_config
from control_tower.graph.state import (
    DEFAULT_BRANCH_ID,
    DOWNSTREAM_FORK_RESET_KEYS,
    BranchKind,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

EVIDENCE_JOIN_NODE = "evidence_join"


class TimeTravelError(RuntimeError):
    """Raised when a Time-Travel fork cannot locate its checkpoint anchor."""


class BranchRecord(BaseModel):
    """Immutable summary of a branch captured in ``PostgresSaver`` history."""

    model_config = _FROZEN

    thread_id: str
    branch_id: str
    parent_branch_id: str | None = None
    branch_kind: BranchKind = "baseline"
    checkpoint_id: str
    parent_checkpoint_id: str | None = None
    next_nodes: tuple[str, ...] = ()
    fork_reason: str | None = None
    status: str | None = None
    total_cost_eur: float | None = None
    total_delay_hours: float | None = None
    total_co2_t: float | None = None
    sql_executions: int = 0
    rag_executions: int = 0


class ForkResult(BaseModel):
    """Result returned by synchronous or asynchronous Time-Travel forks."""

    model_config = _FROZEN

    thread_id: str
    branch_id: str
    parent_branch_id: str
    branch_kind: BranchKind
    source_checkpoint_id: str
    fork_checkpoint_id: str
    fork_config: dict[str, Any]
    resume_config: dict[str, Any]
    state: dict[str, Any]
    interrupts: list[Any] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PreparedFork:
    """Fork checkpoint written at ``evidence_join`` before resuming execution."""

    thread_id: str
    branch_id: str
    parent_branch_id: str
    branch_kind: BranchKind
    source_checkpoint_id: str
    fork_checkpoint_id: str
    fork_config: dict[str, Any]
    fork_reason: str | None = None
    sql_executions: int = 0
    rag_executions: int = 0


def _snapshot_checkpoint_id(snapshot: StateSnapshot) -> str:
    configurable = snapshot.config.get("configurable") or {}
    cid = configurable.get("checkpoint_id")
    if not isinstance(cid, str) or not cid:
        raise TimeTravelError("StateSnapshot is missing configurable.checkpoint_id")
    return cid


def _snapshot_parent_checkpoint_id(snapshot: StateSnapshot) -> str | None:
    parent = snapshot.parent_config
    if not isinstance(parent, Mapping):
        return None
    configurable = parent.get("configurable") or {}
    cid = configurable.get("checkpoint_id")
    return str(cid) if cid else None


def _is_evidence_join_snapshot(
    snapshot: StateSnapshot,
    *,
    preferred_branch_id: str | None = None,
) -> bool:
    """Identify the checkpoint written right after ``evidence_join``."""
    next_nodes = tuple(snapshot.next or ())
    values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
    if not (
        bool(values.get("evidence_joined"))
        and ("constraint_parser" in next_nodes or "decision_graph" in next_nodes)
    ):
        return False
    if preferred_branch_id is None:
        return True
    return values.get("branch_id") == preferred_branch_id


def _is_canonical_evidence_join_snapshot(snapshot: StateSnapshot) -> bool:
    """Identify the original non-fork ``evidence_join`` barrier."""
    if not _is_evidence_join_snapshot(snapshot):
        return False
    values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
    return values.get("parent_branch_id") is None and values.get("branch_kind") in (
        None,
        "baseline",
    )


def _find_branch_latest_snapshot(
    snapshots: Sequence[StateSnapshot],
    branch_id: str,
) -> StateSnapshot | None:
    """Return the newest snapshot strictly belonging to ``branch_id``."""
    for snapshot in snapshots:
        values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
        if values.get("branch_id") == branch_id:
            return snapshot
    return None


def _borrow_parent_unlocks(
    source_values: dict[str, Any],
    parent_snapshot: StateSnapshot | None,
) -> None:
    """Inherit Unlock Moves strictly from ``parent_branch_id``'s snapshot."""
    if parent_snapshot is None or not isinstance(parent_snapshot.values, Mapping):
        return
    parent_values = parent_snapshot.values
    if "available_unlocks" not in source_values and parent_values.get(
        "available_unlocks"
    ):
        source_values["available_unlocks"] = parent_values["available_unlocks"]
    if "unlock_moves" not in source_values and parent_values.get("unlock_moves"):
        source_values["unlock_moves"] = parent_values["unlock_moves"]


def _build_fork_patch(
    *,
    source_values: Mapping[str, Any],
    branch_id: str,
    parent_branch_id: str,
    source_checkpoint_id: str,
    pending_nl_constraints: Sequence[str] | None,
    structured_unlock_action: Mapping[str, Any] | None,
    extra_available_unlocks: Sequence[Mapping[str, Any]] | None,
    inherit_nl_constraints: bool,
    fork_reason: str | None,
) -> tuple[dict[str, Any], BranchKind]:
    """Build the clean state patch applied ``as_node='evidence_join'``."""
    nl_list = [
        item.strip()
        for item in (pending_nl_constraints or ())
        if isinstance(item, str) and item.strip()
    ]
    if inherit_nl_constraints and not nl_list:
        prior_nl = source_values.get("pending_nl_constraints") or ()
        nl_list = [
            item.strip() for item in prior_nl if isinstance(item, str) and item.strip()
        ]
    if not nl_list and structured_unlock_action is None:
        raise TimeTravelError(
            "Time-Travel fork requires pending_nl_constraints or "
            "structured_unlock_action"
        )
    branch_kind: BranchKind = (
        "unlock_move" if structured_unlock_action is not None else "nl_constraint"
    )
    patch: dict[str, Any] = {}
    for key in DOWNSTREAM_FORK_RESET_KEYS:
        if key in {
            "operator_constraints",
            "unlock_actions",
            "applied_waivers",
            "unlock_moves",
            "unlock_checks",
        }:
            patch[key] = []
        else:
            patch[key] = None

    # Carry forward known Unlock Moves so fork-N can invoke one discovered on v1.
    merged_unlocks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for pool in (
        source_values.get("available_unlocks") or (),
        source_values.get("unlock_moves") or (),
        extra_available_unlocks or (),
    ):
        for item in pool:
            if isinstance(item, Mapping):
                uid = str(item.get("unlock_id") or "")
                if uid and uid not in seen_ids:
                    merged_unlocks.append(dict(item))
                    seen_ids.add(uid)

    patch.update(
        {
            "branch_id": branch_id,
            "parent_branch_id": parent_branch_id,
            "branch_kind": branch_kind,
            "fork_reason": fork_reason or branch_kind,
            "evidence_join_checkpoint_id": source_checkpoint_id,
            "pending_nl_constraints": nl_list,
            "nl_command": "; ".join(nl_list) if nl_list else None,
            "structured_unlock_action": (
                dict(structured_unlock_action)
                if structured_unlock_action is not None
                else None
            ),
            "available_unlocks": merged_unlocks,
            "evidence_joined": True,
        }
    )
    return patch, branch_kind


def _extract_interrupts(raw_state: Mapping[str, Any]) -> list[Any]:
    raw_interrupts = raw_state.get("__interrupt__")
    if not raw_interrupts:
        return []
    result: list[Any] = []
    for item in raw_interrupts:
        value = getattr(item, "value", item)
        result.append(value)
    return result


def _branch_record_from_snapshot(
    thread_id: str,
    snapshot: StateSnapshot,
) -> BranchRecord | None:
    values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
    branch_id = values.get("branch_id")
    if not isinstance(branch_id, str) or not branch_id:
        return None
    frontier = values.get("pareto_frontier") or {}
    plan = values.get("selected_plan") or values.get("plan") or {}
    metrics = plan.get("metrics") if isinstance(plan, Mapping) else None
    counts = values.get("node_execution_counts") or {}
    return BranchRecord(
        thread_id=thread_id,
        branch_id=branch_id,
        parent_branch_id=values.get("parent_branch_id"),
        branch_kind=cast(BranchKind, values.get("branch_kind") or "baseline"),
        checkpoint_id=_snapshot_checkpoint_id(snapshot),
        parent_checkpoint_id=_snapshot_parent_checkpoint_id(snapshot),
        next_nodes=tuple(str(node) for node in (snapshot.next or ())),
        fork_reason=values.get("fork_reason"),
        status=(frontier.get("status") if isinstance(frontier, Mapping) else None),
        total_cost_eur=(
            float(metrics["total_cost_eur"])
            if isinstance(metrics, Mapping) and "total_cost_eur" in metrics
            else None
        ),
        total_delay_hours=(
            float(metrics["total_delay_hours"])
            if isinstance(metrics, Mapping) and "total_delay_hours" in metrics
            else None
        ),
        total_co2_t=(
            float(metrics["total_co2_t"])
            if isinstance(metrics, Mapping) and "total_co2_t" in metrics
            else None
        ),
        sql_executions=int(counts.get("impact_sql_agent", 0)),
        rag_executions=int(counts.get("contracts_rag_agent", 0)),
    )


def find_evidence_join_checkpoint(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    thread_id: str,
    *,
    branch_id: str | None = None,
) -> StateSnapshot:
    """Locate the canonical ``evidence_join`` checkpoint in sync history.

    When ``branch_id`` is omitted, prefers the original baseline barrier
    (``parent_branch_id is None``) so sequential sibling forks (``fork-1``,
    ``fork-2``) never accidentally branch off a previous fork's patched anchor.
    """
    config = make_thread_config(thread_id)
    fallback: StateSnapshot | None = None
    for snapshot in graph.get_state_history(config):
        if branch_id is not None:
            if _is_evidence_join_snapshot(snapshot, preferred_branch_id=branch_id):
                return snapshot
            continue
        if _is_canonical_evidence_join_snapshot(snapshot):
            return snapshot
        if _is_evidence_join_snapshot(snapshot):
            fallback = snapshot
    if fallback is not None:
        return fallback
    raise TimeTravelError(
        f"No '{EVIDENCE_JOIN_NODE}' checkpoint found for thread_id={thread_id!r}"
    )


async def afind_evidence_join_checkpoint(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    thread_id: str,
    *,
    branch_id: str | None = None,
) -> StateSnapshot:
    """Locate the canonical ``evidence_join`` checkpoint in async history."""
    config = make_thread_config(thread_id)
    fallback: StateSnapshot | None = None
    async for snapshot in graph.aget_state_history(config):
        if branch_id is not None:
            if _is_evidence_join_snapshot(snapshot, preferred_branch_id=branch_id):
                return snapshot
            continue
        if _is_canonical_evidence_join_snapshot(snapshot):
            return snapshot
        if _is_evidence_join_snapshot(snapshot):
            fallback = snapshot
    if fallback is not None:
        return fallback
    raise TimeTravelError(
        f"No '{EVIDENCE_JOIN_NODE}' checkpoint found for thread_id={thread_id!r}"
    )


def list_branches(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    thread_id: str,
) -> list[BranchRecord]:
    """Return latest immutable snapshot per ``branch_id`` for ``thread_id``."""
    config = make_thread_config(thread_id)
    seen: dict[str, BranchRecord] = {}
    for snapshot in graph.get_state_history(config):
        record = _branch_record_from_snapshot(thread_id, snapshot)
        if record is not None and record.branch_id not in seen:
            seen[record.branch_id] = record
    return list(reversed(list(seen.values())))


async def alist_branches(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    thread_id: str,
) -> list[BranchRecord]:
    """Async version of :func:`list_branches`."""
    config = make_thread_config(thread_id)
    seen: dict[str, BranchRecord] = {}
    async for snapshot in graph.aget_state_history(config):
        record = _branch_record_from_snapshot(thread_id, snapshot)
        if record is not None and record.branch_id not in seen:
            seen[record.branch_id] = record
    return list(reversed(list(seen.values())))


def fork_from_evidence_join(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    thread_id: str,
    *,
    branch_id: str,
    parent_branch_id: str = DEFAULT_BRANCH_ID,
    pending_nl_constraints: Sequence[str] | None = None,
    structured_unlock_action: Mapping[str, Any] | None = None,
    extra_available_unlocks: Sequence[Mapping[str, Any]] | None = None,
    inherit_nl_constraints: bool = False,
    fork_reason: str | None = None,
) -> ForkResult:
    """Create and execute a Time-Travel fork from ``evidence_join`` (sync).

    Calls ``update_state(..., as_node='evidence_join')`` so execution resumes
    at ``constraint_parser`` with 0 re-calls to ``impact_sql_agent`` and
    ``contracts_rag_agent``.
    """
    history = list(graph.get_state_history(make_thread_config(thread_id)))
    anchor = find_evidence_join_checkpoint(graph, thread_id)
    source_values = dict(anchor.values)
    # Borrow discovered Unlock Moves strictly from the requested parent branch
    # (never from the thread's latest snapshot, which may belong to a sibling fork).
    parent_snapshot = _find_branch_latest_snapshot(history, parent_branch_id)
    _borrow_parent_unlocks(source_values, parent_snapshot)
    source_checkpoint_id = _snapshot_checkpoint_id(anchor)

    patch, branch_kind = _build_fork_patch(
        source_values=source_values,
        branch_id=branch_id,
        parent_branch_id=parent_branch_id,
        source_checkpoint_id=source_checkpoint_id,
        pending_nl_constraints=pending_nl_constraints,
        structured_unlock_action=structured_unlock_action,
        extra_available_unlocks=extra_available_unlocks,
        inherit_nl_constraints=inherit_nl_constraints,
        fork_reason=fork_reason,
    )
    fork_config = dict(
        graph.update_state(
            anchor.config,
            patch,
            as_node=EVIDENCE_JOIN_NODE,
        )
    )
    raw_configurable = fork_config.get("configurable")
    fork_checkpoint_id = (
        str(raw_configurable.get("checkpoint_id") or "")
        if isinstance(raw_configurable, Mapping)
        else ""
    )
    output = graph.invoke(None, cast(Any, fork_config))
    out_map = dict(output) if isinstance(output, Mapping) else {}
    latest = graph.get_state(make_thread_config(thread_id))
    return ForkResult(
        thread_id=thread_id,
        branch_id=branch_id,
        parent_branch_id=parent_branch_id,
        branch_kind=branch_kind,
        source_checkpoint_id=source_checkpoint_id,
        fork_checkpoint_id=fork_checkpoint_id,
        fork_config=fork_config,
        resume_config=dict(latest.config),
        state={k: v for k, v in out_map.items() if k != "__interrupt__"},
        interrupts=_extract_interrupts(out_map),
    )


async def aprepare_evidence_join_fork(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    thread_id: str,
    *,
    branch_id: str,
    parent_branch_id: str = DEFAULT_BRANCH_ID,
    pending_nl_constraints: Sequence[str] | None = None,
    structured_unlock_action: Mapping[str, Any] | None = None,
    extra_available_unlocks: Sequence[Mapping[str, Any]] | None = None,
    inherit_nl_constraints: bool = False,
    fork_reason: str | None = None,
) -> PreparedFork:
    """Write the immutable ``evidence_join`` fork checkpoint without resuming.

    Callers that want to stream a fork via ``astream_events`` prepare the fork
    here, emit ``fork_created`` and then stream ``None`` under
    ``prepared.fork_config`` (resuming at ``constraint_parser`` with 0 SQL/RAG
    re-executions).
    """
    history = [
        snapshot
        async for snapshot in graph.aget_state_history(make_thread_config(thread_id))
    ]
    anchor = await afind_evidence_join_checkpoint(graph, thread_id)
    source_values = dict(anchor.values)
    parent_snapshot = _find_branch_latest_snapshot(history, parent_branch_id)
    _borrow_parent_unlocks(source_values, parent_snapshot)
    source_checkpoint_id = _snapshot_checkpoint_id(anchor)

    patch, branch_kind = _build_fork_patch(
        source_values=source_values,
        branch_id=branch_id,
        parent_branch_id=parent_branch_id,
        source_checkpoint_id=source_checkpoint_id,
        pending_nl_constraints=pending_nl_constraints,
        structured_unlock_action=structured_unlock_action,
        extra_available_unlocks=extra_available_unlocks,
        inherit_nl_constraints=inherit_nl_constraints,
        fork_reason=fork_reason,
    )
    fork_config = dict(
        await graph.aupdate_state(
            anchor.config,
            patch,
            as_node=EVIDENCE_JOIN_NODE,
        )
    )
    raw_configurable = fork_config.get("configurable")
    fork_checkpoint_id = (
        str(raw_configurable.get("checkpoint_id") or "")
        if isinstance(raw_configurable, Mapping)
        else ""
    )
    counts = source_values.get("node_execution_counts") or {}
    sql_executions = (
        int(counts.get("impact_sql_agent", 0)) if isinstance(counts, Mapping) else 0
    )
    rag_executions = (
        int(counts.get("contracts_rag_agent", 0)) if isinstance(counts, Mapping) else 0
    )
    return PreparedFork(
        thread_id=thread_id,
        branch_id=branch_id,
        parent_branch_id=parent_branch_id,
        branch_kind=branch_kind,
        source_checkpoint_id=source_checkpoint_id,
        fork_checkpoint_id=fork_checkpoint_id,
        fork_config=dict(fork_config),
        fork_reason=fork_reason,
        sql_executions=sql_executions,
        rag_executions=rag_executions,
    )


async def afork_from_evidence_join(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    thread_id: str,
    *,
    branch_id: str,
    parent_branch_id: str = DEFAULT_BRANCH_ID,
    pending_nl_constraints: Sequence[str] | None = None,
    structured_unlock_action: Mapping[str, Any] | None = None,
    extra_available_unlocks: Sequence[Mapping[str, Any]] | None = None,
    inherit_nl_constraints: bool = False,
    fork_reason: str | None = None,
) -> ForkResult:
    """Create and execute a Time-Travel fork from ``evidence_join`` (async, D6).

    Calls ``await graph.aupdate_state(..., as_node='evidence_join')`` and
    resumes via ``await graph.ainvoke(None, fork_config)`` directly from
    ``constraint_parser`` with 0 re-calls to SQL/RAG.
    """
    prepared = await aprepare_evidence_join_fork(
        graph,
        thread_id,
        branch_id=branch_id,
        parent_branch_id=parent_branch_id,
        pending_nl_constraints=pending_nl_constraints,
        structured_unlock_action=structured_unlock_action,
        extra_available_unlocks=extra_available_unlocks,
        inherit_nl_constraints=inherit_nl_constraints,
        fork_reason=fork_reason,
    )
    output = await graph.ainvoke(None, cast(Any, prepared.fork_config))
    out_map = dict(output) if isinstance(output, Mapping) else {}
    latest = await graph.aget_state(make_thread_config(thread_id))
    return ForkResult(
        thread_id=prepared.thread_id,
        branch_id=prepared.branch_id,
        parent_branch_id=prepared.parent_branch_id,
        branch_kind=prepared.branch_kind,
        source_checkpoint_id=prepared.source_checkpoint_id,
        fork_checkpoint_id=prepared.fork_checkpoint_id,
        fork_config=prepared.fork_config,
        resume_config=dict(latest.config),
        state={k: v for k, v in out_map.items() if k != "__interrupt__"},
        interrupts=_extract_interrupts(out_map),
    )


__all__ = [
    "EVIDENCE_JOIN_NODE",
    "BranchRecord",
    "ForkResult",
    "PreparedFork",
    "TimeTravelError",
    "afind_evidence_join_checkpoint",
    "afork_from_evidence_join",
    "alist_branches",
    "aprepare_evidence_join_fork",
    "find_evidence_join_checkpoint",
    "fork_from_evidence_join",
    "list_branches",
]
