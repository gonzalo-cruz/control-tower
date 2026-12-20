"""Typed Server-Sent Events normalized from LangGraph ``astream_events``.

The wire envelope is standard SSE (``id`` / ``event`` / ``data`` lines) where
the JSON payload validates against a strict discriminated Pydantic union. Every
event carries the incident/thread/branch identity, a unique per-stream
``stream_id``, a monotonic sequence number within that stream and a UTC
timestamp. Dedup/reconnect clients must scope ``seq`` by ``stream_id`` (the SSE
``id`` line is ``<stream_id>:<seq>``); this API streams live executions and does
not implement a Last-Event-ID replay buffer.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from control_tower.domain.models import ParetoFrontierResult
from control_tower.domain.sensitivity import SensitivityReport
from control_tower.graph.nodes.contracts_rag import ContractContradiction
from control_tower.graph.nodes.erp_executor import ErpExecutionResult
from control_tower.graph.nodes.waiver_arbitrage import UnlockMove
from control_tower.graph.state import BranchKind

_FROZEN: ConfigDict = ConfigDict(frozen=True, extra="forbid")
EventName = Literal[
    "run_started",
    "node_started",
    "node_completed",
    "contradiction_detected",
    "pareto_ready",
    "unlock_moves_ready",
    "interrupt_waiting",
    "fork_created",
    "erp_committed",
    "run_completed",
    "error",
]
NodeRunStatus = Literal["completed", "skipped", "interrupted", "failed"]
RunOutcome = Literal[
    "interrupted",
    "completed",
    "rejected",
    "committed",
    "approved_no_commit",
    "error",
]


class SSEBase(BaseModel):
    """Common envelope fields shared by every typed SSE event."""

    model_config = _FROZEN

    event: str
    stream_id: str = Field(min_length=1)
    seq: int = Field(ge=1)
    timestamp: datetime
    incident_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)


class RunStartedEvent(SSEBase):
    """Emitted once before the graph starts streaming a branch."""

    event: Literal["run_started"] = "run_started"
    mode: Literal["run", "resume", "fork"]
    parent_branch_id: str | None = None
    branch_kind: BranchKind | None = None


class NodeStartedEvent(SSEBase):
    """Emitted when a LangGraph node starts executing."""

    event: Literal["node_started"] = "node_started"
    node: str = Field(min_length=1)


class NodeCompletedEvent(SSEBase):
    """Emitted when a LangGraph node finishes, skips or is interrupted."""

    event: Literal["node_completed"] = "node_completed"
    node: str = Field(min_length=1)
    status: NodeRunStatus = "completed"
    duration_ms: float = Field(default=0.0, ge=0.0)
    output_keys: tuple[str, ...] = ()


class ContradictionDetectedEvent(SSEBase):
    """A bbox-grounded multi-document contract contradiction."""

    event: Literal["contradiction_detected"] = "contradiction_detected"
    contradiction: ContractContradiction


class ParetoReadyEvent(SSEBase):
    """3-axis Pareto frontier + dual shadow prices/IIS for the branch."""

    event: Literal["pareto_ready"] = "pareto_ready"
    pareto_frontier: ParetoFrontierResult
    sensitivity_report: SensitivityReport | None = None
    selected_plan_id: str | None = None
    plan_status: str | None = None


class UnlockMovesReadyEvent(SSEBase):
    """Solver-proven ranked Unlock Move proposals for the branch."""

    event: Literal["unlock_moves_ready"] = "unlock_moves_ready"
    unlock_moves: tuple[UnlockMove, ...] = ()


class InterruptWaitingEvent(SSEBase):
    """LangGraph ``interrupt()`` payload awaiting an operator HITL decision."""

    event: Literal["interrupt_waiting"] = "interrupt_waiting"
    payload: dict[str, Any]


class ForkCreatedEvent(SSEBase):
    """An immutable Time-Travel branch was forked at ``evidence_join``."""

    event: Literal["fork_created"] = "fork_created"
    parent_branch_id: str = Field(min_length=1)
    branch_kind: BranchKind
    fork_reason: str | None = None
    source_checkpoint_id: str = Field(min_length=1)
    fork_checkpoint_id: str = Field(min_length=1)
    zero_recompute: bool = True
    sql_executions: int = Field(default=0, ge=0)
    rag_executions: int = Field(default=0, ge=0)


class ErpCommittedEvent(SSEBase):
    """Atomic idempotent ERP execution receipt persisted in the ledger."""

    event: Literal["erp_committed"] = "erp_committed"
    receipt: ErpExecutionResult


class RunCompletedEvent(SSEBase):
    """Final outcome of one streamed branch execution."""

    event: Literal["run_completed"] = "run_completed"
    outcome: RunOutcome
    interrupt: bool = False
    plan_status: str | None = None
    selected_plan_id: str | None = None
    checkpoint_id: str | None = None


class ErrorEvent(SSEBase):
    """Normalized failure emitted inside the stream instead of a broken pipe."""

    event: Literal["error"] = "error"
    message: str
    error_type: str = Field(min_length=1)
    stage: str | None = None
    recoverable: bool = False


SSEEvent = (
    RunStartedEvent
    | NodeStartedEvent
    | NodeCompletedEvent
    | ContradictionDetectedEvent
    | ParetoReadyEvent
    | UnlockMovesReadyEvent
    | InterruptWaitingEvent
    | ForkCreatedEvent
    | ErpCommittedEvent
    | RunCompletedEvent
    | ErrorEvent
)


def format_sse_event(event: SSEEvent) -> str:
    """Serialize one typed event into an SSE frame (``id`` / ``event`` / ``data``)."""
    payload = json.dumps(
        event.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return (
        f"id: {event.stream_id}:{event.seq}\nevent: {event.event}\ndata: {payload}\n\n"
    )


__all__ = [
    "ContradictionDetectedEvent",
    "ErpCommittedEvent",
    "ErrorEvent",
    "EventName",
    "ForkCreatedEvent",
    "InterruptWaitingEvent",
    "NodeCompletedEvent",
    "NodeRunStatus",
    "NodeStartedEvent",
    "ParetoReadyEvent",
    "RunCompletedEvent",
    "RunOutcome",
    "RunStartedEvent",
    "SSEBase",
    "SSEEvent",
    "UnlockMovesReadyEvent",
    "format_sse_event",
]
