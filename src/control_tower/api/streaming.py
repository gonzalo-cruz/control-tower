"""LangGraph execution streaming, SSE normalization and checkpoint inspection."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any, Literal, cast

from langgraph.errors import GraphInterrupt
from langgraph.types import Command, Interrupt
from starlette.concurrency import run_in_threadpool

from control_tower.domain.models import ParetoFrontierResult
from control_tower.domain.sensitivity import SensitivityReport
from control_tower.graph import (
    BranchRecord,
    alist_branches,
    aprepare_evidence_join_fork,
    build_control_tower_graph,
    make_thread_config,
    open_async_postgres_checkpointer,
)
from control_tower.graph.nodes.contracts_rag import ContractContradiction
from control_tower.graph.nodes.erp_executor import ErpExecutionResult
from control_tower.graph.nodes.waiver_arbitrage import UnlockMove
from control_tower.graph.state import BranchKind
from control_tower.graph.time_travel import PreparedFork

from .events import (
    ContradictionDetectedEvent,
    ErpCommittedEvent,
    ErrorEvent,
    ForkCreatedEvent,
    InterruptWaitingEvent,
    NodeCompletedEvent,
    NodeStartedEvent,
    ParetoReadyEvent,
    RunCompletedEvent,
    RunOutcome,
    RunStartedEvent,
    SSEEvent,
    UnlockMovesReadyEvent,
    format_sse_event,
)
from .runtime import ApiRuntime
from .schemas import (
    HitlPayloadResponse,
    HitlResumeRequest,
    RunIncidentRequest,
    ThreadStateResponse,
    TimeTravelRequest,
)

logger = logging.getLogger(__name__)

GRAPH_NODE_NAMES: frozenset[str] = frozenset(
    {
        "intake",
        "impact_sql_agent",
        "contracts_rag_agent",
        "evidence_join",
        "constraint_parser",
        "optimizer",
        "waiver_arbitrage",
        "verifier_guardrail",
        "dry_run_diff",
        "hitl_approval",
        "erp_executor",
    }
)


class _EventFactory:
    """Assign monotonic sequence numbers and UTC timestamps to SSE events."""

    def __init__(self, incident_id: str, thread_id: str, branch_id: str) -> None:
        self._incident_id = incident_id
        self._thread_id = thread_id
        self._branch_id = branch_id
        self._stream_id = uuid.uuid4().hex
        self._seq = 0

    def base(self) -> dict[str, Any]:
        self._seq += 1
        return {
            "stream_id": self._stream_id,
            "seq": self._seq,
            "timestamp": datetime.now(tz=UTC),
            "incident_id": self._incident_id,
            "thread_id": self._thread_id,
            "branch_id": self._branch_id,
        }


def _is_graph_interrupt(error: Any) -> bool:
    return isinstance(error, GraphInterrupt) or type(error).__name__ == "GraphInterrupt"


def _interrupt_payloads(value: Any) -> list[dict[str, Any]]:
    """Extract JSON-compatible ``interrupt()`` payloads from LangGraph objects."""
    if isinstance(value, Interrupt):
        payload = value.value
        return [payload if isinstance(payload, dict) else {"value": payload}]
    if isinstance(value, BaseException):
        result: list[dict[str, Any]] = []
        for arg in value.args:
            result.extend(_interrupt_payloads(arg))
        return result
    if isinstance(value, Mapping):
        raw_interrupts = value.get("__interrupt__")
        if raw_interrupts is not None:
            return _interrupt_payloads(raw_interrupts)
        return []
    if isinstance(value, (tuple, list)):
        result = []
        for item in value:
            result.extend(_interrupt_payloads(item))
        return result
    return []


def _emit_node_updates(
    factory: _EventFactory,
    node: str,
    output: Mapping[str, Any],
) -> list[SSEEvent]:
    """Map node output slices into typed domain SSE events."""
    emitted: list[SSEEvent] = []
    if node == "contracts_rag_agent":
        contracts = output.get("contracts_rag")
        if isinstance(contracts, Mapping):
            contradictions = contracts.get("contradictions") or ()
            if isinstance(contradictions, (tuple, list)):
                for raw in contradictions:
                    contradiction = ContractContradiction.model_validate(raw)
                    emitted.append(
                        ContradictionDetectedEvent(
                            **factory.base(),
                            contradiction=contradiction,
                        )
                    )
    elif node == "optimizer":
        raw_frontier = output.get("pareto_frontier")
        if isinstance(raw_frontier, Mapping):
            frontier = ParetoFrontierResult.model_validate(raw_frontier)
            raw_sensitivity = output.get("sensitivity_report")
            sensitivity = (
                SensitivityReport.model_validate(raw_sensitivity)
                if isinstance(raw_sensitivity, Mapping)
                else None
            )
            selected = output.get("selected_plan") or output.get("baseline_plan")
            selected_plan_id = (
                str(selected.get("plan_id"))
                if isinstance(selected, Mapping) and selected.get("plan_id")
                else None
            )
            emitted.append(
                ParetoReadyEvent(
                    **factory.base(),
                    pareto_frontier=frontier,
                    sensitivity_report=sensitivity,
                    selected_plan_id=selected_plan_id,
                    plan_status=frontier.status,
                )
            )
    elif node == "waiver_arbitrage":
        raw_moves = output.get("unlock_moves") or ()
        if isinstance(raw_moves, (tuple, list)):
            moves = tuple(UnlockMove.model_validate(item) for item in raw_moves)
            emitted.append(UnlockMovesReadyEvent(**factory.base(), unlock_moves=moves))
    elif node == "erp_executor":
        raw_receipt = output.get("erp_execution")
        if isinstance(raw_receipt, Mapping):
            receipt = ErpExecutionResult.model_validate(raw_receipt)
            emitted.append(ErpCommittedEvent(**factory.base(), receipt=receipt))
    return emitted


def _snapshot_checkpoint_id(snapshot: Any) -> str | None:
    config = getattr(snapshot, "config", None)
    if not isinstance(config, Mapping):
        return None
    configurable = config.get("configurable")
    if not isinstance(configurable, Mapping):
        return None
    checkpoint_id = configurable.get("checkpoint_id")
    return str(checkpoint_id) if checkpoint_id else None


def _snapshot_interrupts(snapshot: Any) -> tuple[Any, ...]:
    raw = getattr(snapshot, "interrupts", ()) or ()
    return tuple(raw)


async def stream_graph_execution(
    graph: Any,
    payload: Any,
    config: Any,
    *,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    mode: Literal["run", "resume", "fork"],
    parent_branch_id: str | None = None,
    branch_kind: BranchKind | None = None,
    prepared_fork: PreparedFork | None = None,
) -> AsyncIterator[SSEEvent]:
    """Normalize ``graph.astream_events(version='v2')`` into typed SSE events."""
    factory = _EventFactory(incident_id, thread_id, branch_id)
    yield RunStartedEvent(
        **factory.base(),
        mode=mode,
        parent_branch_id=parent_branch_id,
        branch_kind=branch_kind,
    )
    if prepared_fork is not None:
        yield ForkCreatedEvent(
            **factory.base(),
            parent_branch_id=prepared_fork.parent_branch_id,
            branch_kind=prepared_fork.branch_kind,
            fork_reason=(
                None if prepared_fork.fork_reason is None else prepared_fork.fork_reason
            ),
            source_checkpoint_id=prepared_fork.source_checkpoint_id,
            fork_checkpoint_id=prepared_fork.fork_checkpoint_id,
            zero_recompute=True,
            sql_executions=prepared_fork.sql_executions,
            rag_executions=prepared_fork.rag_executions,
        )

    started: dict[str, float] = {}
    interrupt_emitted = False
    had_error = False
    try:
        async for raw in graph.astream_events(payload, config, version="v2"):
            event_type = raw.get("event")
            name = raw.get("name")
            metadata = raw.get("metadata") or {}
            node = (
                metadata.get("langgraph_node")
                if isinstance(metadata, Mapping)
                else None
            )
            data = raw.get("data") or {}
            if not isinstance(data, Mapping):
                data = {}
            if node not in GRAPH_NODE_NAMES or name != node:
                if event_type == "on_chain_stream":
                    chunk = data.get("chunk")
                    if isinstance(chunk, Mapping) and "__interrupt__" in chunk:
                        for interrupt_value in _interrupt_payloads(chunk):
                            if interrupt_emitted:
                                break
                            interrupt_emitted = True
                            yield InterruptWaitingEvent(
                                **factory.base(),
                                payload=interrupt_value,
                            )
                continue
            node_name = str(node)
            if event_type == "on_chain_start":
                started[node_name] = time.perf_counter()
                yield NodeStartedEvent(**factory.base(), node=node_name)
            elif event_type == "on_chain_end":
                elapsed_ms = round(
                    max(
                        0.0,
                        (
                            time.perf_counter()
                            - started.pop(node_name, time.perf_counter())
                        )
                        * 1000.0,
                    ),
                    3,
                )
                output_raw = data.get("output")
                output: Mapping[str, Any] = (
                    output_raw if isinstance(output_raw, Mapping) else {}
                )
                yield NodeCompletedEvent(
                    **factory.base(),
                    node=node_name,
                    status="completed",
                    duration_ms=elapsed_ms,
                    output_keys=tuple(sorted(str(key) for key in output)),
                )
                for event in _emit_node_updates(factory, node_name, output):
                    yield event
            elif event_type == "on_chain_error":
                error = data.get("error")
                if _is_graph_interrupt(error) or (
                    node_name == "hitl_approval" and _interrupt_payloads(error)
                ):
                    elapsed_ms = round(
                        max(
                            0.0,
                            (
                                time.perf_counter()
                                - started.pop(node_name, time.perf_counter())
                            )
                            * 1000.0,
                        ),
                        3,
                    )
                    yield NodeCompletedEvent(
                        **factory.base(),
                        node=node_name,
                        status="interrupted",
                        duration_ms=elapsed_ms,
                    )
                    for interrupt_value in _interrupt_payloads(error):
                        if interrupt_emitted:
                            break
                        interrupt_emitted = True
                        yield InterruptWaitingEvent(
                            **factory.base(),
                            payload=interrupt_value,
                        )
                else:
                    had_error = True
                    yield ErrorEvent(
                        **factory.base(),
                        message=str(error),
                        error_type=type(error).__name__,
                        stage=node_name,
                        recoverable=False,
                    )
    except Exception as exc:
        if not had_error:
            had_error = True
            yield ErrorEvent(
                **factory.base(),
                message=str(exc),
                error_type=type(exc).__name__,
                stage=None,
                recoverable=False,
            )

    snapshot: Any = None
    values: dict[str, Any] = {}
    try:
        snapshot = await graph.aget_state(make_thread_config(thread_id))
        raw_values = getattr(snapshot, "values", None)
        if isinstance(raw_values, Mapping):
            values = dict(raw_values)
    except Exception as exc:  # pragma: no cover - defensive state inspection
        logger.debug("Could not inspect final state for %s: %s", thread_id, exc)
    snapshot_interrupts = _snapshot_interrupts(snapshot)
    if snapshot_interrupts:
        for item in snapshot_interrupts:
            for interrupt_value in _interrupt_payloads(item):
                if interrupt_emitted:
                    break
                interrupt_emitted = True
                yield InterruptWaitingEvent(
                    **factory.base(),
                    payload=interrupt_value,
                )

    frontier = values.get("pareto_frontier")
    frontier_map = frontier if isinstance(frontier, Mapping) else {}
    selected_plan = values.get("selected_plan") or values.get("plan")
    selected_plan_id = (
        str(selected_plan.get("plan_id"))
        if isinstance(selected_plan, Mapping) and selected_plan.get("plan_id")
        else None
    )
    outcome: RunOutcome
    if had_error:
        outcome = "error"
    elif interrupt_emitted or snapshot_interrupts:
        outcome = "interrupted"
    else:
        decision = values.get("hitl_decision")
        decision_value = (
            str(decision.get("decision") or "") if isinstance(decision, Mapping) else ""
        )
        if decision_value == "REJECTED":
            outcome = "rejected"
        elif decision_value == "APPROVED":
            outcome = (
                "committed" if values.get("erp_execution") else "approved_no_commit"
            )
        else:
            outcome = "completed"
    yield RunCompletedEvent(
        **factory.base(),
        outcome=outcome,
        interrupt=bool(interrupt_emitted or snapshot_interrupts),
        plan_status=(
            str(frontier_map.get("status"))
            if frontier_map.get("status") is not None
            else None
        ),
        selected_plan_id=selected_plan_id,
        checkpoint_id=_snapshot_checkpoint_id(snapshot),
    )


async def _stream_with_error_envelope(
    *,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    stream: AsyncIterator[SSEEvent],
) -> AsyncIterator[str]:
    """Format typed events as SSE frames and keep failures inside the stream."""
    last_event: SSEEvent | None = None
    try:
        async for event in stream:
            last_event = event
            yield format_sse_event(event)
    except Exception as exc:
        logger.exception("SSE stream failed for thread %s", thread_id)
        if last_event is None:
            factory = _EventFactory(incident_id, thread_id, branch_id)
            error = ErrorEvent(
                **factory.base(),
                message=str(exc),
                error_type=type(exc).__name__,
                stage="stream",
                recoverable=False,
            )
            completed = RunCompletedEvent(**factory.base(), outcome="error")
        else:
            base: dict[str, Any] = {
                "timestamp": datetime.now(tz=UTC),
                "stream_id": last_event.stream_id,
                "incident_id": last_event.incident_id,
                "thread_id": last_event.thread_id,
                "branch_id": last_event.branch_id,
            }
            error = ErrorEvent(
                seq=last_event.seq + 1,
                **base,
                message=str(exc),
                error_type=type(exc).__name__,
                stage="stream",
                recoverable=False,
            )
            completed = RunCompletedEvent(
                seq=last_event.seq + 2,
                **base,
                outcome="error",
            )
        yield format_sse_event(error)
        yield format_sse_event(completed)


async def _aprepare_fork(
    graph: Any,
    request: TimeTravelRequest,
    branch_id: str,
) -> PreparedFork:
    structured = (
        request.structured_unlock_action.model_dump(mode="json")
        if request.structured_unlock_action is not None
        else None
    )
    prepared = await aprepare_evidence_join_fork(
        graph,
        request.thread_id,
        branch_id=branch_id,
        parent_branch_id=request.parent_branch_id,
        pending_nl_constraints=request.pending_nl_constraints,
        structured_unlock_action=structured,
        inherit_nl_constraints=request.inherit_nl_constraints,
        fork_reason=request.fork_reason,
    )
    return prepared


def stream_incident_run(
    runtime: ApiRuntime,
    incident_id: str,
    thread_id: str,
    request: RunIncidentRequest,
) -> AsyncIterator[str]:
    """Stream a fresh baseline v1 run as normalized SSE frames."""

    async def _events() -> AsyncIterator[SSEEvent]:
        incident = runtime.get_incident(incident_id)
        await run_in_threadpool(runtime.ensure_contracts)
        async with open_async_postgres_checkpointer(runtime.database_url) as saver:
            graph = build_control_tower_graph(
                runtime.graph_dependencies(),
                checkpointer=saver,
            )
            state = runtime.initial_state(
                incident,
                thread_id=thread_id,
                branch_id=request.branch_id,
                reference_time=request.reference_time,
            )
            config = make_thread_config(thread_id)
            async for event in stream_graph_execution(
                graph,
                state,
                config,
                incident_id=incident_id,
                thread_id=thread_id,
                branch_id=request.branch_id,
                mode="run",
            ):
                yield event

    return _stream_with_error_envelope(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=request.branch_id,
        stream=_events(),
    )


def stream_incident_time_travel(
    runtime: ApiRuntime,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    request: TimeTravelRequest,
) -> AsyncIterator[str]:
    """Stream an immutable ``evidence_join`` Time-Travel fork as SSE frames."""

    async def _events() -> AsyncIterator[SSEEvent]:
        await run_in_threadpool(runtime.ensure_contracts)
        async with open_async_postgres_checkpointer(runtime.database_url) as saver:
            graph = build_control_tower_graph(
                runtime.graph_dependencies(),
                checkpointer=saver,
            )
            prepared = await _aprepare_fork(graph, request, branch_id)
            async for event in stream_graph_execution(
                graph,
                None,
                prepared.fork_config,
                incident_id=incident_id,
                thread_id=thread_id,
                branch_id=branch_id,
                mode="fork",
                parent_branch_id=prepared.parent_branch_id,
                branch_kind=prepared.branch_kind,
                prepared_fork=prepared,
            ):
                yield event

    return _stream_with_error_envelope(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=branch_id,
        stream=_events(),
    )


def stream_incident_resume(
    runtime: ApiRuntime,
    incident_id: str,
    thread_id: str,
    request: HitlResumeRequest,
) -> AsyncIterator[str]:
    """Stream HITL resume execution (approve/reject) as normalized SSE frames."""
    branch_label = request.branch_id or "latest"

    async def _events() -> AsyncIterator[SSEEvent]:
        async with open_async_postgres_checkpointer(runtime.database_url) as saver:
            graph = build_control_tower_graph(
                runtime.graph_dependencies(),
                checkpointer=saver,
            )
            resolved_branch = request.branch_id
            checkpoint_id: str | None = None
            if resolved_branch is not None:
                branches = await alist_branches(graph, thread_id)
                match = next(
                    (item for item in branches if item.branch_id == resolved_branch),
                    None,
                )
                if match is None:
                    raise LookupError(
                        f"Branch {resolved_branch!r} not found for thread {thread_id!r}"
                    )
                checkpoint_id = match.checkpoint_id
            target_config = make_thread_config(
                thread_id,
                checkpoint_id=checkpoint_id,
            )
            snapshot = await graph.aget_state(target_config)
            raw_values = getattr(snapshot, "values", None)
            values = dict(raw_values) if isinstance(raw_values, Mapping) else {}
            state_incident = str(values.get("incident_id") or "")
            if state_incident and state_incident != incident_id:
                raise LookupError(
                    f"Thread {thread_id!r} belongs to incident {state_incident!r}"
                )
            branch_id = str(values.get("branch_id") or resolved_branch or "v1")
            resume_payload: dict[str, Any] = {
                "decision": request.decision,
                "actor": request.actor,
                "notes": request.notes,
            }
            if request.selected_plan_id is not None:
                resume_payload["selected_plan_id"] = request.selected_plan_id
            if request.idempotency_key_override is not None:
                resume_payload["idempotency_key_override"] = (
                    request.idempotency_key_override
                )
            async for event in stream_graph_execution(
                graph,
                Command(resume=resume_payload),
                target_config,
                incident_id=incident_id,
                thread_id=thread_id,
                branch_id=branch_id,
                mode="resume",
            ):
                yield event

    return _stream_with_error_envelope(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=branch_label,
        stream=_events(),
    )


async def _load_thread_snapshot(
    graph: Any,
    thread_id: str,
    branch_id: str | None,
) -> tuple[Any, tuple[BranchRecord, ...]]:
    branches = await alist_branches(graph, thread_id)
    checkpoint_id: str | None = None
    if branch_id is not None:
        match = next((item for item in branches if item.branch_id == branch_id), None)
        if match is None:
            raise LookupError(
                f"Branch {branch_id!r} not found for thread {thread_id!r}"
            )
        checkpoint_id = match.checkpoint_id
    config = make_thread_config(thread_id, checkpoint_id=checkpoint_id)
    snapshot = await graph.aget_state(config)
    raw_values = getattr(snapshot, "values", None)
    if not isinstance(raw_values, Mapping) or not raw_values:
        raise LookupError(f"Thread {thread_id!r} not found")
    return snapshot, tuple(branches)


def _interrupt_dict(item: Any, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "interrupt_id": getattr(item, "id", None),
        "value": dict(payload),
    }


async def inspect_thread_state(
    runtime: ApiRuntime,
    thread_id: str,
    *,
    branch_id: str | None = None,
    expected_incident_id: str | None = None,
) -> ThreadStateResponse:
    """Return the checkpoint state, pending interrupts and branch tree."""
    async with open_async_postgres_checkpointer(runtime.database_url) as saver:
        graph = build_control_tower_graph(
            runtime.graph_dependencies(),
            checkpointer=saver,
        )
        snapshot, branches = await _load_thread_snapshot(graph, thread_id, branch_id)
        values = dict(cast(Mapping[str, Any], snapshot.values))
        state_incident_id = values.get("incident_id")
        if (
            expected_incident_id is not None
            and str(state_incident_id or "") != expected_incident_id
        ):
            raise LookupError(
                f"Thread {thread_id!r} belongs to incident "
                f"{state_incident_id!r}, not {expected_incident_id!r}"
            )
        pending: list[dict[str, Any]] = []
        for item in _snapshot_interrupts(snapshot):
            for payload in _interrupt_payloads(item):
                pending.append(_interrupt_dict(item, payload))
        return ThreadStateResponse(
            incident_id=(
                str(state_incident_id) if state_incident_id is not None else None
            ),
            thread_id=thread_id,
            branch_id=(
                str(values.get("branch_id")) if values.get("branch_id") else branch_id
            ),
            checkpoint_id=_snapshot_checkpoint_id(snapshot),
            next_nodes=tuple(str(node) for node in (snapshot.next or ())),
            pending_interrupts=tuple(pending),
            branches=branches,
            state=values,
        )


async def get_pending_hitl(
    runtime: ApiRuntime,
    incident_id: str,
    thread_id: str,
    *,
    branch_id: str | None = None,
) -> HitlPayloadResponse:
    """Return the active ``interrupt()`` payload for a paused thread/branch."""
    async with open_async_postgres_checkpointer(runtime.database_url) as saver:
        graph = build_control_tower_graph(
            runtime.graph_dependencies(),
            checkpointer=saver,
        )
        snapshot, _branches = await _load_thread_snapshot(graph, thread_id, branch_id)
        values = dict(cast(Mapping[str, Any], snapshot.values))
        state_incident_id = str(values.get("incident_id") or "")
        if state_incident_id != incident_id:
            raise LookupError(
                f"Thread {thread_id!r} belongs to incident "
                f"{state_incident_id!r}, not {incident_id!r}"
            )
        interrupts = _snapshot_interrupts(snapshot)
        payloads: list[dict[str, Any]] = []
        for item in interrupts:
            payloads.extend(_interrupt_payloads(item))
        if not payloads:
            raise ValueError(f"Thread {thread_id!r} has no pending HITL interrupt")
        return HitlPayloadResponse(
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=str(values.get("branch_id") or branch_id or "v1"),
            checkpoint_id=_snapshot_checkpoint_id(snapshot),
            next_nodes=tuple(str(node) for node in (snapshot.next or ())),
            payload=payloads[0],
        )


async def thread_exists(runtime: ApiRuntime, thread_id: str) -> bool:
    """Return whether ``thread_id`` has at least one checkpoint."""
    async with open_async_postgres_checkpointer(runtime.database_url) as saver:
        graph = build_control_tower_graph(
            runtime.graph_dependencies(),
            checkpointer=saver,
        )
        snapshot = await graph.aget_state(make_thread_config(thread_id))
        raw_values = getattr(snapshot, "values", None)
        return isinstance(raw_values, Mapping) and bool(raw_values)


__all__ = [
    "GRAPH_NODE_NAMES",
    "get_pending_hitl",
    "inspect_thread_state",
    "stream_graph_execution",
    "stream_incident_resume",
    "stream_incident_run",
    "stream_incident_time_travel",
    "thread_exists",
]
