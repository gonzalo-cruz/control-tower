"""Replay-mode SSE engine backed by recorded traces and live OR-Tools forks (D9).

Replay mode streams recorded normalized SSE traces from ``data/replays/*.jsonl``
with **zero LLM calls** and zero SQL/RAG re-execution on baseline runs, while
Time-Travel constraints and one-click Unlock Moves execute the deterministic
``constraint_parser`` + multi-period OR-Tools MILP + sensitivity/waiver +
``dry_run_diff`` pipeline live on the server.

A trace file is JSONL:

1. A ``trace_meta`` record with the incident/scenario identity and the full
   JSON-serializable graph state captured at recording time.
2. One ``sse_event`` record per recorded normalized SSE event.

Recorded events are re-enveloped per HTTP stream with a fresh ``stream_id``,
monotonic ``seq`` and UTC timestamp. Live fork branches and resumable HITL
sessions live in memory (the deployed Replay process is single-worker).
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from control_tower.db.postgres import connect
from control_tower.domain.force_majeure import ForceMajeureEvaluation
from control_tower.domain.models import (
    OperatorConstraint,
    ParetoFrontierResult,
    SolutionPlan,
    SolverProblem,
    WaiverRelaxation,
)
from control_tower.domain.sensitivity import SensitivityReport, analyze_sensitivity
from control_tower.domain.solver import solve_pareto_frontier
from control_tower.domain.verifier import ClauseEvidence
from control_tower.graph.constraint_parser import (
    AUTO_APPLY_CONFIDENCE,
    constraint_parser_node,
)
from control_tower.graph.decision_engine import DeterministicDecisionEngine
from control_tower.graph.nodes.dry_run_diff import (
    dry_run_diff_node,
    resolve_idempotency_key,
)
from control_tower.graph.nodes.erp_executor import (
    ErpExecutionRequest,
    erp_executor_node,
)
from control_tower.graph.nodes.hitl_approval import build_hitl_payload
from control_tower.graph.nodes.waiver_arbitrage import (
    UnlockMove,
    WaiverArbitrageResult,
    run_waiver_arbitrage,
)
from control_tower.graph.state import (
    DEFAULT_BRANCH_ID,
    DOWNSTREAM_FORK_RESET_KEYS,
    ControlTowerState,
    increment_node_count,
)
from control_tower.graph.time_travel import BranchRecord
from control_tower.graph.verifier_guardrail import verifier_guardrail_node
from control_tower.rag.retriever import DocType, RetrievalHit, RetrievalResult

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
    RunStartedEvent,
    SSEEvent,
    UnlockMovesReadyEvent,
    format_sse_event,
)
from .schemas import (
    HitlPayloadResponse,
    HitlResumeRequest,
    RunIncidentRequest,
    ThreadStateResponse,
    TimeTravelRequest,
)

if TYPE_CHECKING:
    from .runtime import ApiRuntime

logger = logging.getLogger(__name__)

_ENVELOPE_KEYS: tuple[str, ...] = (
    "stream_id",
    "seq",
    "timestamp",
    "incident_id",
    "thread_id",
    "branch_id",
)
_LIST_RESET_KEYS: frozenset[str] = frozenset(
    {
        "operator_constraints",
        "unlock_actions",
        "applied_waivers",
        "unlock_moves",
        "unlock_checks",
    }
)
_UPSTREAM_COUNT_NODES: frozenset[str] = frozenset(
    {"intake", "impact_sql_agent", "contracts_rag_agent", "evidence_join"}
)
_FROZEN = ConfigDict(frozen=True, extra="forbid")
_SolverFuture = Future[
    tuple[
        ParetoFrontierResult,
        SensitivityReport | None,
        SolutionPlan | None,
    ]
]


class ReplayTraceError(RuntimeError):
    """Raised when a replay trace file is malformed or unusable."""


class ReplayTraceMeta(BaseModel):
    """Header metadata for a recorded replay trace JSONL file."""

    model_config = _FROZEN

    kind: Literal["trace_meta"] = "trace_meta"
    schema_version: str = "1.0"
    incident_id: str = Field(min_length=1)
    scenario_code: str | None = None
    thread_id: str | None = None
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    source: str = "recorded"
    llm_calls: int = Field(default=0, ge=0)
    duration_ms: float | None = Field(default=None, ge=0.0)
    state: dict[str, Any] = Field(default_factory=dict)


class RecordedSSEEvent(BaseModel):
    """One recorded typed SSE event (envelope fields stripped)."""

    model_config = _FROZEN

    kind: Literal["sse_event"] = "sse_event"
    event: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ReplayTrace:
    """Parsed trace file with metadata and recorded SSE events."""

    path: Path
    meta: ReplayTraceMeta
    events: tuple[RecordedSSEEvent, ...]


@dataclass(slots=True)
class ReplayBranch:
    """One immutable branch held in an in-memory replay session."""

    thread_id: str
    branch_id: str
    parent_branch_id: str | None
    branch_kind: Literal["baseline", "nl_constraint", "unlock_move"]
    fork_reason: str | None
    checkpoint_id: str
    parent_checkpoint_id: str | None
    state: dict[str, Any]
    pending_payload: dict[str, Any] | None = None
    warm_start: SolutionPlan | None = None
    warm_starts: tuple[SolutionPlan, ...] = ()
    warm_cache_ready: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))
    audit_events: tuple[Any, ...] = ()


@dataclass(slots=True)
class ReplaySession:
    """In-memory replay session for one incident thread."""

    incident_id: str
    scenario_code: str | None
    trace: ReplayTrace
    thread_id: str
    anchor_state: dict[str, Any]
    baseline_unlock_checks: list[dict[str, Any]]
    branches: dict[str, ReplayBranch] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ForkComputation:
    """Live-computed fork result ready to commit to the replay session."""

    branch: ReplayBranch
    events: tuple[SSEEvent, ...]


@dataclass(frozen=True, slots=True)
class ResumeComputation:
    """Live-computed HITL resume result for a replay branch."""

    branch: ReplayBranch
    events: tuple[SSEEvent, ...]


def _json_default(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _event_type_map() -> dict[str, type[Any]]:
    return {
        "run_started": RunStartedEvent,
        "node_started": NodeStartedEvent,
        "node_completed": NodeCompletedEvent,
        "contradiction_detected": ContradictionDetectedEvent,
        "pareto_ready": ParetoReadyEvent,
        "unlock_moves_ready": UnlockMovesReadyEvent,
        "interrupt_waiting": InterruptWaitingEvent,
        "fork_created": ForkCreatedEvent,
        "erp_committed": ErpCommittedEvent,
        "run_completed": RunCompletedEvent,
        "error": ErrorEvent,
    }


_EVENT_TYPES = _event_type_map()


def _record_event(event: SSEEvent | Mapping[str, Any]) -> RecordedSSEEvent:
    if isinstance(event, BaseModel):
        payload = event.model_dump(mode="json")
    else:
        payload = dict(event)
    payload = dict(payload)
    name = payload.pop("event", None)
    if not isinstance(name, str) or not name:
        raise ReplayTraceError("Recorded event is missing a valid 'event' name")
    if set(payload) == {"data"} and isinstance(payload.get("data"), Mapping):
        payload = dict(cast(Mapping[str, Any], payload["data"]))
    for key in _ENVELOPE_KEYS:
        payload.pop(key, None)
    return RecordedSSEEvent(event=name, data=payload)


def _compact_trace_state(state: Mapping[str, Any]) -> dict[str, Any]:
    """Keep upstream evidence state; downstream artifacts live in events."""
    compact = copy.deepcopy(dict(state))
    for key in DOWNSTREAM_FORK_RESET_KEYS:
        compact.pop(key, None)
    compact.pop("available_unlocks", None)
    return compact


def write_replay_trace(
    path: Path,
    *,
    incident_id: str,
    state: Mapping[str, Any],
    events: Sequence[SSEEvent | Mapping[str, Any]],
    scenario_code: str | None = None,
    thread_id: str | None = None,
    source: str = "recorded",
    llm_calls: int = 0,
    duration_ms: float | None = None,
    recorded_at: datetime | None = None,
) -> Path:
    """Persist a replay trace JSONL file deterministically.

    Only the upstream evidence/SQL/RAG state is embedded in ``trace_meta``;
    downstream artifacts (Pareto frontier, Unlock Moves, HITL payload, legal
    packet) are reconstructed from the recorded SSE events on replay so the
    trace stays compact without losing fidelity.

    Args:
        path: Destination ``*.jsonl`` path.
        incident_id: Incident identifier the trace belongs to.
        state: JSON-serializable graph state captured at recording time.
        events: Recorded normalized SSE events (Pydantic or mapping form).
        scenario_code: Optional headline scenario code (``S1``..``S5``).
        thread_id: Original recording thread id.
        source: Provenance label (for example ``"llm"`` or ``"deterministic"``).
        llm_calls: Number of LLM calls made while recording.
        duration_ms: Original recording wall time in milliseconds.
        recorded_at: UTC recording timestamp (defaults to now).

    Returns:
        The written path.
    """
    meta = ReplayTraceMeta(
        incident_id=incident_id,
        scenario_code=scenario_code,
        thread_id=thread_id,
        recorded_at=recorded_at or datetime.now(tz=UTC),
        source=source,
        llm_calls=llm_calls,
        duration_ms=duration_ms,
        state=_compact_trace_state(state),
    )
    lines = [
        json.dumps(
            meta.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            default=_json_default,
        )
    ]
    for event in events:
        record = _record_event(event)
        lines.append(
            json.dumps(
                record.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
                default=_json_default,
            )
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _parse_trace_file(path: Path) -> ReplayTrace:
    meta: ReplayTraceMeta | None = None
    events: list[RecordedSSEEvent] = []
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ReplayTraceError(f"Cannot read replay trace {path}: {exc}") from exc
    for line_number, line in enumerate(raw_lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            raw: Any = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ReplayTraceError(
                f"{path}:{line_number}: invalid JSON ({exc})"
            ) from exc
        if not isinstance(raw, Mapping):
            raise ReplayTraceError(f"{path}:{line_number}: line must be an object")
        raw_map = cast(Mapping[str, Any], raw)
        kind = raw_map.get("kind")
        if kind == "trace_meta" or (meta is None and "incident_id" in raw_map):
            meta = ReplayTraceMeta.model_validate(raw_map)
            continue
        if kind == "sse_event" or "event" in raw_map:
            if kind == "sse_event" or isinstance(raw_map.get("data"), Mapping):
                events.append(RecordedSSEEvent.model_validate(raw_map))
                continue
            event_name = raw_map.get("event")
            data = {
                str(key): value
                for key, value in raw_map.items()
                if key not in {"event", *_ENVELOPE_KEYS}
            }
            if not isinstance(event_name, str) or not event_name:
                raise ReplayTraceError(
                    f"{path}:{line_number}: plain event lacks a valid name"
                )
            events.append(RecordedSSEEvent(event=event_name, data=data))
    if meta is None:
        raise ReplayTraceError(f"{path}: missing trace_meta header record")
    return ReplayTrace(path=path, meta=meta, events=tuple(events))


class ReplayTraceStore:
    """Cached loader + incident/scenario index over ``data/replays/*.jsonl``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._dir_signature: tuple[tuple[str, int, int], ...] | None = None
        self._cache: dict[Path, tuple[int, int, ReplayTrace]] = {}
        self._traces: tuple[ReplayTrace, ...] = ()
        self._by_incident: dict[str, ReplayTrace] = {}
        self._by_scenario: dict[str, ReplayTrace] = {}

    def _refresh(self) -> None:
        with self._lock:
            if not self.root.is_dir():
                if self._dir_signature is not None:
                    self._dir_signature = None
                    self._cache.clear()
                    self._traces = ()
                    self._by_incident = {}
                    self._by_scenario = {}
                return
            paths = sorted(self.root.glob("*.jsonl"))
            stats: list[tuple[Path, int, int]] = []
            for path in paths:
                try:
                    file_stat = path.stat()
                except OSError:
                    continue
                stats.append((path, file_stat.st_mtime_ns, file_stat.st_size))
            signature = tuple(
                (str(path), mtime_ns, size) for path, mtime_ns, size in stats
            )
            if signature == self._dir_signature:
                return
            valid_paths = {path for path, _mtime, _size in stats}
            self._cache = {
                path: entry
                for path, entry in self._cache.items()
                if path in valid_paths
            }
            traces: list[ReplayTrace] = []
            for path, mtime_ns, size in stats:
                cached = self._cache.get(path)
                if cached is not None and cached[0:2] == (mtime_ns, size):
                    traces.append(cached[2])
                    continue
                try:
                    trace = _parse_trace_file(path)
                except Exception as exc:
                    logger.warning("Skipping invalid replay trace %s: %s", path, exc)
                    continue
                self._cache[path] = (mtime_ns, size, trace)
                traces.append(trace)
            self._traces = tuple(traces)
            self._by_incident = {}
            self._by_scenario = {}
            for trace in traces:
                self._by_incident.setdefault(trace.meta.incident_id, trace)
                if trace.meta.scenario_code:
                    self._by_scenario.setdefault(trace.meta.scenario_code, trace)
            self._dir_signature = signature

    def get(
        self,
        incident_id: str,
        scenario_code: str | None = None,
    ) -> ReplayTrace | None:
        """Return the trace matching ``incident_id`` or headline scenario."""
        self._refresh()
        with self._lock:
            trace = self._by_incident.get(incident_id)
            if trace is not None:
                return trace
            if scenario_code:
                return self._by_scenario.get(scenario_code)
            return None

    def all(self) -> tuple[ReplayTrace, ...]:
        """Return all valid traces currently indexed."""
        self._refresh()
        with self._lock:
            return self._traces


class _ReplayEventFactory:
    """Per-stream identity and monotonic SSE sequence allocator."""

    def __init__(self, incident_id: str, thread_id: str, branch_id: str) -> None:
        self._incident_id = incident_id
        self._thread_id = thread_id
        self._branch_id = branch_id
        self.stream_id = uuid.uuid4().hex
        self._seq = 0

    def base(self) -> dict[str, Any]:
        self._seq += 1
        return {
            "stream_id": self.stream_id,
            "seq": self._seq,
            "timestamp": datetime.now(tz=UTC),
            "incident_id": self._incident_id,
            "thread_id": self._thread_id,
            "branch_id": self._branch_id,
        }


def _duration_ms(started: float) -> float:
    return round(max(0.0, (time.perf_counter() - started) * 1000.0), 3)


def _increment_node_count(
    state: dict[str, Any],
    node_name: str,
    *,
    status: Literal["completed", "skipped", "interrupted", "failed"] = "completed",
    detail: str = "",
) -> dict[str, Any]:
    return increment_node_count(
        cast(ControlTowerState, state),
        node_name,
        status=status,
        detail=detail,
    )


def _compute_dry_run_updates(
    runtime: ApiRuntime,
    state: dict[str, Any],
    selected_plan_id: str | None,
    branch_id: str,
) -> tuple[dict[str, Any], str, str]:
    """Compute dry-run request/diff/legal packet updates (read-only DB)."""
    with connect(runtime.database_url) as conn:
        try:
            request_doc = runtime.build_dry_run_request(
                cast(ControlTowerState, state),
                connection=conn,
            )
            if request_doc is None:
                incident_id = str(state.get("incident_id") or "")
                thread_id = str(state.get("thread_id") or f"thread-{incident_id}")
                raw_selected = state.get("selected_plan") or {}
                plan_id = str(
                    selected_plan_id
                    or (
                        raw_selected.get("plan_id")
                        if isinstance(raw_selected, Mapping)
                        else None
                    )
                    or "INFEASIBLE"
                )
                return (
                    {
                        "dry_run_request": None,
                        "dry_run_diff": {
                            "incident_id": incident_id,
                            "thread_id": thread_id,
                            "branch_id": branch_id,
                            "plan_id": plan_id,
                            "idempotency_key": resolve_idempotency_key(
                                incident_id=incident_id,
                                branch_id=branch_id,
                                plan_id=plan_id,
                            ),
                            "mutations": [],
                            "sql_diff": "",
                            "diff_sha256": None,
                            "legal_notice_sha256": None,
                        },
                        "legal_notice_packet": None,
                    },
                    "skipped",
                    "no citations or ERP mutations for dry-run packet",
                )
            dry_result = dry_run_diff_node(
                request_doc,
                connection=conn,
                snapshot_dir=runtime.snapshot_dir,
            )
        finally:
            conn.rollback()
    return (
        {
            "dry_run_request": request_doc.model_dump(mode="json"),
            "dry_run_diff": dry_result.model_dump(mode="json"),
            "legal_notice_packet": dry_result.legal_packet.model_dump(mode="json"),
        },
        "completed",
        (
            f"{len(dry_result.mutations)} mutation(s), "
            f"diff={dry_result.diff_sha256[:10]}"
        ),
    )


def _warm_start_from_state(state: Mapping[str, Any]) -> SolutionPlan | None:
    """Extract the parent branch plan to seed a fork MILP with hints."""
    for key in ("selected_plan", "baseline_plan", "plan"):
        raw = state.get(key)
        if not isinstance(raw, Mapping):
            continue
        try:
            return SolutionPlan.model_validate(raw)
        except ValueError as exc:
            logger.debug("Ignoring invalid warm-start plan key %s: %s", key, exc)
            continue
    return None


def _warm_starts_from_state(
    state: Mapping[str, Any],
    *,
    fallback: SolutionPlan | None = None,
) -> tuple[SolutionPlan, ...]:
    """Extract recorded parent frontier plans keyed by their objective weights."""
    plans: list[SolutionPlan] = []
    seen_ids: set[str] = set()
    frontier = state.get("pareto_frontier")
    if isinstance(frontier, Mapping):
        raw_plans = frontier.get("plans") or ()
        if isinstance(raw_plans, Sequence) and not isinstance(raw_plans, str | bytes):
            for raw_plan in raw_plans:
                if not isinstance(raw_plan, Mapping):
                    continue
                try:
                    plan = SolutionPlan.model_validate(raw_plan)
                except ValueError as exc:
                    logger.debug("Ignoring invalid warm-start frontier plan: %s", exc)
                    continue
                if plan.plan_id not in seen_ids:
                    plans.append(plan)
                    seen_ids.add(plan.plan_id)
    resolved_fallback = (
        fallback if fallback is not None else _warm_start_from_state(state)
    )
    if resolved_fallback is not None and resolved_fallback.plan_id not in seen_ids:
        plans.append(resolved_fallback)
    return tuple(plans)


def _branch_warm_plans(
    branch: ReplayBranch,
) -> tuple[SolutionPlan | None, tuple[SolutionPlan, ...]]:
    """Return cached validated warm-start plans for a branch (parse once)."""
    if not branch.warm_cache_ready:
        warm_start = _warm_start_from_state(branch.state)
        warm_starts = _warm_starts_from_state(branch.state, fallback=warm_start)
        branch.warm_start = warm_start
        branch.warm_starts = warm_starts
        branch.warm_cache_ready = True
    return branch.warm_start, branch.warm_starts


def _select_primary_plan(frontier: ParetoFrontierResult) -> SolutionPlan | None:
    if not frontier.plans:
        return None
    for preferred in ("PROTECT_VIP", "MIN_COST", "MIN_DELAY", "MIN_CARBON"):
        for plan in frontier.plans:
            if plan.anchor == preferred:
                return plan
    return frontier.plans[0]


def _resolve_selected_waivers(state: Mapping[str, Any]) -> list[WaiverRelaxation]:
    unlock_actions = state.get("unlock_actions") or []
    if not (
        isinstance(unlock_actions, Sequence)
        and not isinstance(unlock_actions, str | bytes)
    ):
        return []
    available = state.get("available_unlocks") or state.get("unlock_moves") or []
    by_unlock_id: dict[str, dict[str, Any]] = {}
    by_clause_id: dict[str, dict[str, Any]] = {}
    if isinstance(available, Sequence) and not isinstance(available, str | bytes):
        for item in available:
            if not isinstance(item, Mapping):
                continue
            candidate = dict(cast(Mapping[str, Any], item))
            uid = candidate.get("unlock_id")
            cid = candidate.get("clause_id")
            if isinstance(uid, str):
                by_unlock_id[uid] = candidate
            if isinstance(cid, str) and cid not in by_clause_id:
                by_clause_id[cid] = candidate
    waivers: list[WaiverRelaxation] = []
    seen_ids: set[str] = set()
    for action in unlock_actions:
        if not isinstance(action, Mapping):
            continue
        action_map = cast(Mapping[str, Any], action)
        matched: dict[str, Any] | None = None
        action_unlock_id = action_map.get("unlock_id")
        action_clause_id = action_map.get("clause_id")
        if isinstance(action_unlock_id, str) and action_unlock_id in by_unlock_id:
            matched = by_unlock_id[action_unlock_id]
        elif isinstance(action_clause_id, str) and action_clause_id in by_clause_id:
            matched = by_clause_id[action_clause_id]
        if matched is None or not isinstance(matched.get("waiver"), Mapping):
            continue
        waiver = WaiverRelaxation.model_validate(matched["waiver"])
        if waiver.waiver_id not in seen_ids:
            waivers.append(waiver)
            seen_ids.add(waiver.waiver_id)
    return waivers


def _merge_problem_with_branch_inputs(
    base_problem: SolverProblem,
    operator_constraints: Sequence[OperatorConstraint],
    waivers: Sequence[WaiverRelaxation],
) -> SolverProblem:
    existing_constraint_ids = {
        c.constraint_id for c in base_problem.operator_constraints
    }
    merged_constraints = list(base_problem.operator_constraints)
    for constraint in operator_constraints:
        if constraint.constraint_id not in existing_constraint_ids:
            merged_constraints.append(constraint)
            existing_constraint_ids.add(constraint.constraint_id)
    existing_waiver_ids = {w.waiver_id for w in base_problem.waivers}
    merged_waivers = list(base_problem.waivers)
    for waiver in waivers:
        if waiver.waiver_id not in existing_waiver_ids:
            merged_waivers.append(waiver)
            existing_waiver_ids.add(waiver.waiver_id)
    return base_problem.model_copy(
        update={
            "operator_constraints": tuple(merged_constraints),
            "waivers": tuple(merged_waivers),
        }
    )


def _solve_frontier_and_sensitivity(
    problem: SolverProblem,
    *,
    warm_start: SolutionPlan | None = None,
    warm_starts: Sequence[SolutionPlan] = (),
) -> tuple[ParetoFrontierResult, SensitivityReport | None, SolutionPlan | None]:
    """Solve the multi-period Pareto frontier and sensitivity concurrently.

    Sensitivity analysis starts as soon as the canonical primary profile
    finishes inside :func:`solve_pareto_frontier`, overlapping with the
    remaining profile solves to keep live Replay forks inside the 300 ms
    budget. The replay path skips degenerate finite-difference re-solves
    (``verify_degeneracy=False``) for latency while keeping raw LP duals.
    """
    report_box: dict[str, Any] = {}

    def _analyze(primary_plan: SolutionPlan) -> None:
        report_box["plan_id"] = primary_plan.plan_id
        report_box["report"] = analyze_sensitivity(
            problem,
            primary_plan,
            verify_degeneracy=False,
        )

    frontier = solve_pareto_frontier(
        problem,
        on_primary_plan=_analyze,
        warm_start=warm_start,
        warm_starts=warm_starts,
    )
    selected = _select_primary_plan(frontier)
    report: SensitivityReport | None = None
    boxed = report_box.get("report")
    if (
        isinstance(boxed, SensitivityReport)
        and selected is not None
        and report_box.get("plan_id") == selected.plan_id
    ):
        report = boxed
    if report is None:
        report = analyze_sensitivity(
            problem,
            selected,
            verify_degeneracy=False,
        )
    return frontier, report, selected


class _TraceRetriever:
    """Offline RAG retriever over contract clauses cached in the replay trace.

    Used only when a trace carries no recorded Unlock Moves, so the live
    waiver-arbitrage fallback still runs deterministically with zero DB/LLM
    calls. Hits keep the recorded verbatim bbox citations.
    """

    def __init__(self, hits: tuple[RetrievalHit, ...]) -> None:
        self._hits = hits

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> _TraceRetriever:
        contracts = state.get("contracts_rag") or {}
        raw_clauses = (
            contracts.get("clauses") if isinstance(contracts, Mapping) else ()
        ) or ()
        hits: list[RetrievalHit] = []
        if isinstance(raw_clauses, Sequence) and not isinstance(
            raw_clauses, str | bytes
        ):
            for index, raw in enumerate(raw_clauses):
                if not isinstance(raw, Mapping):
                    continue
                clause = cast(Mapping[str, Any], raw)
                quote = clause.get("verbatim_quote")
                bbox = clause.get("bbox_json")
                if not isinstance(quote, str) or not quote.strip():
                    continue
                if not isinstance(bbox, Sequence) or len(bbox) != 4:
                    continue
                coords = tuple(float(value) for value in bbox)
                hits.append(
                    RetrievalHit(
                        chunk_id=str(
                            clause.get("extraction_id")
                            or f"{clause.get('pdf_id')}:{clause.get('clause_id')}:{index}"
                        ),
                        pdf_id=str(clause.get("pdf_id") or ""),
                        doc_type=cast(DocType, clause.get("doc_type") or "MSA"),
                        entity_id=str(clause.get("entity_id") or ""),
                        page_number=int(clause.get("page_number") or 1),
                        clause_id=str(clause.get("clause_id") or ""),
                        section_title=str(clause.get("section_title") or ""),
                        content=quote,
                        char_start=0,
                        char_end=len(quote),
                        bbox_json=(coords[0], coords[1], coords[2], coords[3]),
                        rrf_score=0.0,
                    )
                )
        return cls(tuple(hits))

    def evidence_by_chunk(self) -> dict[str, ClauseEvidence]:
        evidence: dict[str, ClauseEvidence] = {}
        for hit in self._hits:
            evidence[hit.chunk_id] = ClauseEvidence(
                pdf_id=hit.pdf_id,
                doc_type=hit.doc_type,
                entity_id=hit.entity_id,
                clause_id=hit.clause_id,
                page_number=hit.page_number,
                bbox_json=hit.bbox_json,
                page_text=hit.content,
                bbox_text=hit.content,
            )
        return evidence

    def __call__(
        self,
        query: str,
        *,
        top_k: int = 5,
        doc_types: Sequence[DocType] | None = None,
        entity_ids: Sequence[str] | None = None,
        conn: Any = None,
        database_url: str | None = None,
    ) -> RetrievalResult:
        del conn, database_url
        tokens = {token for token in query.lower().split() if len(token) > 2}
        scored: list[tuple[float, RetrievalHit]] = []
        for hit in self._hits:
            if doc_types and hit.doc_type not in doc_types:
                continue
            if entity_ids and hit.entity_id not in entity_ids:
                continue
            haystack = " ".join(
                (
                    hit.clause_id,
                    hit.section_title,
                    hit.entity_id,
                    hit.content,
                )
            ).lower()
            overlap = sum(1 for token in tokens if token in haystack)
            if overlap == 0:
                continue
            scored.append((float(overlap), hit))
        scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
        ranked: list[RetrievalHit] = []
        for rank, (_score, hit) in enumerate(scored[:top_k], start=1):
            ranked.append(
                hit.model_copy(
                    update={
                        "bm25_rank": rank,
                        "bm25_score": _score,
                        "rrf_score": 1.0 / (60.0 + rank),
                    }
                )
            )
        return RetrievalResult(
            query=query,
            hits=tuple(ranked),
            bm25_candidate_count=len(scored),
            vector_candidate_count=0,
        )


def _upstream_anchor_from_state(
    state: Mapping[str, Any],
    runtime: ApiRuntime,
    incident_id: str,
) -> dict[str, Any]:
    # Upstream slices are treated as immutable after rehydration, so a
    # shallow dict copy avoids recursively duplicating ~100 KB of JSON per run.
    anchor = dict(state)
    for key in DOWNSTREAM_FORK_RESET_KEYS:
        anchor.pop(key, None)
    anchor.pop("available_unlocks", None)
    anchor["incident_id"] = incident_id
    anchor["pdf_dir"] = str(runtime.pdf_dir.resolve())
    anchor["evidence_joined"] = True
    counts = anchor.get("node_execution_counts") or {}
    if isinstance(counts, Mapping):
        anchor["node_execution_counts"] = {
            str(key): int(value)
            for key, value in counts.items()
            if str(key) in _UPSTREAM_COUNT_NODES
        }
    log = anchor.get("execution_log") or []
    if isinstance(log, Sequence) and not isinstance(log, str | bytes):
        anchor["execution_log"] = [
            item
            for item in log
            if isinstance(item, Mapping)
            and str(item.get("node") or "") in _UPSTREAM_COUNT_NODES
        ]
    return anchor


def _clone_record_payload(value: Any) -> Any:
    """Clone JSON-serializable trace payloads faster than recursive deepcopy."""
    return json.loads(json.dumps(value, ensure_ascii=False))


def _apply_recorded_events_to_state(
    state: dict[str, Any],
    trace: ReplayTrace,
) -> None:
    """Reconstruct downstream state slices from recorded SSE event payloads."""
    plan_by_id: dict[str, Any] = {}

    def _remember_plans(frontier: Any) -> None:
        if not isinstance(frontier, Mapping):
            return
        plans = frontier.get("plans") or ()
        if not isinstance(plans, Sequence) or isinstance(plans, str | bytes):
            return
        for plan in plans:
            if isinstance(plan, Mapping) and plan.get("plan_id"):
                plan_by_id[str(plan["plan_id"])] = plan

    for record in trace.events:
        data = record.data
        if record.event == "pareto_ready":
            frontier = data.get("pareto_frontier")
            if isinstance(frontier, Mapping):
                frontier_copy = _clone_record_payload(dict(frontier))
                state["pareto_frontier"] = frontier_copy
                _remember_plans(frontier_copy)
            if data.get("sensitivity_report") is not None:
                state["sensitivity_report"] = _clone_record_payload(
                    data.get("sensitivity_report")
                )
            selected_id = data.get("selected_plan_id")
            selected = plan_by_id.get(str(selected_id)) if selected_id else None
            selected_copy = (
                _clone_record_payload(dict(selected))
                if isinstance(selected, Mapping)
                else None
            )
            state["selected_plan"] = selected_copy
            state["baseline_plan"] = selected_copy
            state["plan"] = selected_copy
        elif record.event == "unlock_moves_ready":
            moves = _clone_record_payload(data.get("unlock_moves") or [])
            state["unlock_moves"] = moves
            if "available_unlocks" not in state:
                state["available_unlocks"] = moves
        elif record.event == "interrupt_waiting":
            payload = data.get("payload")
            if not isinstance(payload, Mapping):
                continue
            payload_map = cast(Mapping[str, Any], payload)
            payload_copy = _clone_record_payload(dict(payload_map))
            state["hitl_payload"] = payload_copy
            for key in (
                "pareto_frontier",
                "selected_plan",
                "unlock_moves",
                "sensitivity_report",
                "verifier_guardrail",
                "legal_notice_packet",
                "dry_run_diff",
                "telemetry_proofs",
            ):
                value = payload_copy.get(key)
                if value is not None:
                    state[key] = value
            frontier = payload_copy.get("pareto_frontier")
            _remember_plans(frontier)
            selected = payload_copy.get("selected_plan")
            if isinstance(selected, Mapping):
                state["selected_plan"] = selected
                state["baseline_plan"] = selected
                state["plan"] = selected
            if state.get("unlock_moves") is not None:
                state.setdefault("available_unlocks", state["unlock_moves"])
        elif record.event == "erp_committed":
            receipt = data.get("receipt")
            if isinstance(receipt, Mapping):
                state["erp_execution"] = _clone_record_payload(dict(receipt))
    if state.get("unlock_moves") is not None and "available_unlocks" not in state:
        state["available_unlocks"] = state["unlock_moves"]


def _rehydrate_baseline_state(
    trace: ReplayTrace,
    runtime: ApiRuntime,
    incident_id: str,
    thread_id: str,
    branch_id: str,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    state = copy.deepcopy(dict(trace.meta.state))
    if not state:
        raise ReplayTraceError(f"Replay trace {trace.path} has no recorded state")
    _apply_recorded_events_to_state(state, trace)
    incident = runtime.get_incident(incident_id)
    state.setdefault("incident", incident.model_dump(mode="json"))
    state["incident_id"] = incident_id
    state["thread_id"] = thread_id
    state["branch_id"] = branch_id
    state["parent_branch_id"] = None
    state["branch_kind"] = "baseline"
    state["fork_reason"] = None
    state["pdf_dir"] = str(runtime.pdf_dir.resolve())
    if not isinstance(state.get("base_solver_problem"), Mapping):
        from control_tower.evals.runner import build_incident_problem

        problem = build_incident_problem(runtime.dataset, incident)
        state["base_solver_problem"] = problem.model_dump(mode="json")
    if not isinstance(state.get("force_majeure_evaluations"), list):
        from control_tower.evals.runner import build_force_majeure_evaluations

        evaluations = build_force_majeure_evaluations(runtime.dataset, incident)
        state["force_majeure_evaluations"] = [
            item.model_dump(mode="json") for item in evaluations
        ]
    baseline_unlock_checks = [
        dict(item)
        for item in (state.get("unlock_checks") or [])
        if isinstance(item, Mapping)
    ]
    anchor = _upstream_anchor_from_state(state, runtime, incident_id)
    # Rebuild the dry-run artifacts so thread identity and hashes stay coherent.
    try:
        request = runtime.build_dry_run_request(cast(ControlTowerState, state))
        if request is not None:
            result = dry_run_diff_node(
                request,
                database_url=runtime.database_url,
                snapshot_dir=runtime.snapshot_dir,
            )
            state["dry_run_request"] = request.model_dump(mode="json")
            state["dry_run_diff"] = result.model_dump(mode="json")
            state["legal_notice_packet"] = result.legal_packet.model_dump(mode="json")
    except Exception as exc:
        logger.warning(
            "Replay baseline dry-run refresh failed for %s: %s", incident_id, exc
        )
    existing_payload = state.get("hitl_payload")
    if isinstance(existing_payload, Mapping) and not isinstance(
        state.get("dry_run_request"), Mapping
    ):
        state["hitl_payload"] = dict(cast(Mapping[str, Any], existing_payload))
    else:
        state["hitl_payload"] = build_hitl_payload(cast(ControlTowerState, state))
    return state, anchor, baseline_unlock_checks


def _recorded_event(
    factory: _ReplayEventFactory,
    name: str,
    data: Mapping[str, Any],
) -> SSEEvent:
    event_cls = _EVENT_TYPES.get(name)
    if event_cls is None:
        raise ReplayTraceError(f"Unknown recorded SSE event type: {name!r}")
    payload = {**dict(data), **factory.base()}
    payload["event"] = name
    return cast(SSEEvent, event_cls.model_validate(payload))


def _baseline_events(
    trace: ReplayTrace,
    factory: _ReplayEventFactory,
    branch: ReplayBranch,
    incident_id: str,
) -> list[SSEEvent]:
    events: list[SSEEvent] = []
    names = {record.event for record in trace.events}
    if "run_started" not in names:
        events.append(
            RunStartedEvent(
                **factory.base(),
                mode="run",
                parent_branch_id=None,
                branch_kind="baseline",
            )
        )
    for record in trace.events:
        data = dict(record.data)
        if record.event == "interrupt_waiting":
            if branch.pending_payload is not None:
                data["payload"] = branch.pending_payload
        elif record.event == "run_completed":
            data["checkpoint_id"] = branch.checkpoint_id
        events.append(_recorded_event(factory, record.event, data))
    if "run_completed" not in names:
        outcome: Literal["interrupted", "completed"] = (
            "interrupted" if branch.pending_payload is not None else "completed"
        )
        frontier = branch.state.get("pareto_frontier") or {}
        status = (
            str(frontier.get("status"))
            if isinstance(frontier, Mapping) and frontier.get("status")
            else None
        )
        selected = branch.state.get("selected_plan") or {}
        plan_id = (
            str(selected.get("plan_id"))
            if isinstance(selected, Mapping) and selected.get("plan_id")
            else None
        )
        events.append(
            RunCompletedEvent(
                **factory.base(),
                outcome=outcome,
                interrupt=branch.pending_payload is not None,
                plan_status=status,
                selected_plan_id=plan_id,
                checkpoint_id=branch.checkpoint_id,
            )
        )
    return events


class ReplayEngine:
    """Trace index + in-memory Replay sessions and live fork computation."""

    def __init__(
        self,
        replay_dir: Path,
        *,
        max_sessions: int = 64,
        max_solver_cache_entries: int = 32,
    ) -> None:
        """Create a Replay engine rooted at ``replay_dir``."""
        if max_sessions < 1 or max_solver_cache_entries < 1:
            raise ValueError("Replay cache and session bounds must be positive")
        self.replay_dir = replay_dir
        self.traces = ReplayTraceStore(replay_dir)
        self._lock = threading.RLock()
        self._sessions: dict[str, ReplaySession] = {}
        self._solver_lock = threading.Lock()
        # Serialize OR-Tools solves: concurrent SCIP instances contend and
        # roughly double each fork's latency instead of overlapping usefully.
        # Interactive forks jump ahead of queued background Unlock pre-warm solves.
        self._compute_cond = threading.Condition()
        self._solver_busy = False
        self._waiting_interactive = 0
        self._solver_cache: dict[
            str,
            Future[
                tuple[
                    ParetoFrontierResult,
                    SensitivityReport | None,
                    SolutionPlan | None,
                ]
            ],
        ] = {}
        self.max_sessions = max_sessions
        self.max_solver_cache_entries = max_solver_cache_entries

    @staticmethod
    def _solver_key(problem: SolverProblem) -> str:
        # Pydantic's Rust serializer keeps field order deterministic and is an
        # order of magnitude faster than json.dumps(sort_keys=True) on fork keys.
        canonical = problem.model_dump_json()
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _acquire_compute(self, *, interactive: bool) -> None:
        with self._compute_cond:
            if interactive:
                self._waiting_interactive += 1
            try:
                while self._solver_busy or (
                    not interactive and self._waiting_interactive > 0
                ):
                    self._compute_cond.wait()
                self._solver_busy = True
            finally:
                if interactive:
                    self._waiting_interactive -= 1
                    if self._solver_busy:
                        self._compute_cond.notify_all()

    def _release_compute(self) -> None:
        with self._compute_cond:
            self._solver_busy = False
            self._compute_cond.notify_all()

    def _solve_into_future(
        self,
        key: str,
        future: Future[
            tuple[
                ParetoFrontierResult,
                SensitivityReport | None,
                SolutionPlan | None,
            ]
        ],
        problem: SolverProblem,
        *,
        interactive: bool,
        warm_start: SolutionPlan | None = None,
        warm_starts: Sequence[SolutionPlan] = (),
    ) -> None:
        try:
            self._acquire_compute(interactive=interactive)
            try:
                result = _solve_frontier_and_sensitivity(
                    problem,
                    warm_start=warm_start,
                    warm_starts=warm_starts,
                )
            finally:
                self._release_compute()
        except Exception as exc:
            with self._solver_lock:
                if self._solver_cache.get(key) is future:
                    self._solver_cache.pop(key, None)
            future.set_exception(exc)
            return
        future.set_result(result)
        with self._solver_lock:
            self._prune_solver_cache_locked(protect=key)

    def _touch_solver_entry_locked(
        self,
        key: str,
    ) -> (
        Future[
            tuple[
                ParetoFrontierResult,
                SensitivityReport | None,
                SolutionPlan | None,
            ]
        ]
        | None
    ):
        future = self._solver_cache.pop(key, None)
        if future is not None:
            self._solver_cache[key] = future
        return future

    def _prune_solver_cache_locked(self, *, protect: str | None = None) -> None:
        while len(self._solver_cache) > self.max_solver_cache_entries:
            evict_key = next(
                (
                    key
                    for key, future in self._solver_cache.items()
                    if key != protect and future.done()
                ),
                None,
            )
            if evict_key is None:
                break
            self._solver_cache.pop(evict_key, None)

    def solve_problem(
        self,
        problem: SolverProblem,
        *,
        warm_start: SolutionPlan | None = None,
        warm_starts: Sequence[SolutionPlan] = (),
    ) -> tuple[ParetoFrontierResult, SensitivityReport | None, SolutionPlan | None]:
        """Solve a live MILP frontier+sensitivity, deduplicated by problem hash.

        Identical effective problems (for example an Unlock Move pre-warmed on
        session open) share one live deterministic OR-Tools computation.
        """
        key = self._solver_key(problem)
        with self._solver_lock:
            future = self._touch_solver_entry_locked(key)
            if future is None:
                future = Future()
                self._solver_cache[key] = future
                thread = threading.Thread(
                    target=self._solve_into_future,
                    args=(key, future, problem),
                    kwargs={
                        "interactive": True,
                        "warm_start": warm_start,
                        "warm_starts": warm_starts,
                    },
                    name="replay-solver",
                    daemon=True,
                )
                thread.start()
            self._prune_solver_cache_locked(protect=key)
        return future.result()

    def warm_unlock_variants(
        self,
        base_problem: SolverProblem,
        unlock_moves: Sequence[Mapping[str, Any]],
    ) -> list[_SolverFuture]:
        """Start background live solves for recorded Unlock Moves."""
        futures: list[_SolverFuture] = []
        for raw in unlock_moves:
            if not isinstance(raw, Mapping):
                continue
            waiver_doc = raw.get("waiver")
            if not isinstance(waiver_doc, Mapping):
                continue
            try:
                waiver = WaiverRelaxation.model_validate(waiver_doc)
                effective = _merge_problem_with_branch_inputs(
                    base_problem,
                    (),
                    (waiver,),
                )
                key = self._solver_key(effective)
                with self._solver_lock:
                    existing = self._touch_solver_entry_locked(key)
                    if existing is not None:
                        futures.append(existing)
                        continue
                    future: _SolverFuture = Future()
                    self._solver_cache[key] = future
                    self._prune_solver_cache_locked(protect=key)
                    thread = threading.Thread(
                        target=self._solve_into_future,
                        args=(key, future, effective),
                        kwargs={"interactive": False},
                        name="replay-warm-solver",
                        daemon=True,
                    )
                    futures.append(future)
                    thread.start()
            except Exception as exc:  # pragma: no cover - defensive warmup
                logger.debug("Skipping replay unlock warmup: %s", exc)
        return futures

    def get_trace(
        self,
        incident_id: str,
        scenario_code: str | None = None,
    ) -> ReplayTrace | None:
        """Return a matching replay trace if present."""
        return self.traces.get(incident_id, scenario_code)

    def trace_evidence_state(self, trace: ReplayTrace) -> dict[str, Any]:
        """Rehydrate downstream solver evidence from recorded SSE events.

        Watchdog recommendations read this read-only evidence snapshot to build
        typed cards without executing SQL/RAG or touching the database.
        """
        state = copy.deepcopy(dict(trace.meta.state))
        _apply_recorded_events_to_state(state, trace)
        for record in reversed(trace.events):
            if record.event != "unlock_moves_ready":
                continue
            raw_moves = record.data.get("unlock_moves")
            if isinstance(raw_moves, Sequence) and not isinstance(
                raw_moves, str | bytes
            ):
                moves = [
                    copy.deepcopy(dict(item))
                    for item in raw_moves
                    if isinstance(item, Mapping)
                ]
                state["unlock_moves"] = moves
                state["available_unlocks"] = copy.deepcopy(moves)
            break
        return state

    def list_traces(self) -> tuple[ReplayTrace, ...]:
        """Return all indexed replay traces."""
        return self.traces.all()

    def session_exists(self, thread_id: str) -> bool:
        """Return whether a Replay session exists for ``thread_id``."""
        with self._lock:
            return self._touch_session_locked(thread_id) is not None

    def _touch_session_locked(self, thread_id: str) -> ReplaySession | None:
        session = self._sessions.pop(thread_id, None)
        if session is not None:
            self._sessions[thread_id] = session
        return session

    def _prune_sessions_locked(self, *, protect: str | None = None) -> None:
        while len(self._sessions) > self.max_sessions:
            evict_id = next(
                (tid for tid in self._sessions if tid != protect),
                None,
            )
            if evict_id is None:
                break
            self._sessions.pop(evict_id, None)

    def prepare_baseline(
        self,
        runtime: ApiRuntime,
        trace: ReplayTrace,
        incident_id: str,
        thread_id: str,
        request: RunIncidentRequest,
    ) -> tuple[ReplaySession, list[SSEEvent]]:
        """Rehydrate a replay session + baseline event stream."""
        factory = _ReplayEventFactory(incident_id, thread_id, request.branch_id)
        state, anchor, unlock_checks = _rehydrate_baseline_state(
            trace,
            runtime,
            incident_id,
            thread_id,
            request.branch_id,
        )
        checkpoint_id = f"replay-{thread_id}-{request.branch_id}-cp1"
        has_interrupt = any(item.event == "interrupt_waiting" for item in trace.events)
        pending_payload: dict[str, Any] | None = None
        if has_interrupt and not state.get("hitl_decision"):
            payload = state.get("hitl_payload")
            pending_payload = (
                dict(cast(Mapping[str, Any], payload))
                if isinstance(payload, Mapping)
                else build_hitl_payload(cast(ControlTowerState, state))
            )
        branch = ReplayBranch(
            thread_id=thread_id,
            branch_id=request.branch_id,
            parent_branch_id=None,
            branch_kind="baseline",
            fork_reason=None,
            checkpoint_id=checkpoint_id,
            parent_checkpoint_id=None,
            state=state,
            pending_payload=pending_payload,
        )
        _branch_warm_plans(branch)
        session = ReplaySession(
            incident_id=incident_id,
            scenario_code=trace.meta.scenario_code,
            trace=trace,
            thread_id=thread_id,
            anchor_state=anchor,
            baseline_unlock_checks=unlock_checks,
        )
        session.branches[branch.branch_id] = branch
        session.order.append(branch.branch_id)
        with self._lock:
            if thread_id in self._sessions:
                raise ReplayTraceError(f"Replay thread {thread_id!r} already exists")
            self._sessions[thread_id] = session
            self._prune_sessions_locked(protect=thread_id)
        raw_base = anchor.get("base_solver_problem")
        warm_futures: list[_SolverFuture] = []
        if isinstance(raw_base, Mapping):
            try:
                base_problem = SolverProblem.model_validate(raw_base)
                # Recorded interrupt payloads can overwrite ``unlock_moves`` with
                # an empty list while ``available_unlocks`` retains the moves.
                warm_moves: list[Mapping[str, Any]] = []
                for pool_key in ("unlock_moves", "available_unlocks"):
                    pool = state.get(pool_key) or []
                    if isinstance(pool, Sequence) and not isinstance(pool, str | bytes):
                        warm_moves.extend(
                            item for item in pool if isinstance(item, Mapping)
                        )
                if warm_moves:
                    warm_futures = self.warm_unlock_variants(base_problem, warm_moves)
            except Exception as exc:  # pragma: no cover - defensive warmup
                logger.debug("Replay baseline warmup skipped: %s", exc)
        events = _baseline_events(trace, factory, branch, incident_id)
        for future in warm_futures:
            try:
                future.result()
            except Exception as exc:  # pragma: no cover - defensive warmup
                logger.debug("Replay baseline warmup solve failed: %s", exc)
        runtime.remember_incident_memory(state, source="replay_baseline")
        return session, events

    def get_session(self, thread_id: str) -> ReplaySession:
        """Return the replay session or raise ``LookupError``."""
        with self._lock:
            session = self._touch_session_locked(thread_id)
        if session is None:
            raise LookupError(f"Replay thread {thread_id!r} not found")
        return session

    def branch_ids(
        self,
        thread_id: str,
        *,
        expected_incident_id: str | None = None,
    ) -> tuple[str, ...]:
        """Return existing branch ids without materializing full branch state."""
        session = self.get_session(thread_id)
        if (
            expected_incident_id is not None
            and session.incident_id != expected_incident_id
        ):
            raise LookupError(
                f"Thread {thread_id!r} belongs to incident "
                f"{session.incident_id!r}, not {expected_incident_id!r}"
            )
        with self._lock:
            return tuple(session.order)

    def branch_records(self, thread_id: str) -> tuple[BranchRecord, ...]:
        """Return immutable branch records for a replay thread."""
        session = self.get_session(thread_id)
        records: list[BranchRecord] = []
        with self._lock:
            branches = [session.branches[bid] for bid in session.order]
            for branch in branches:
                frontier = branch.state.get("pareto_frontier") or {}
                selected = branch.state.get("selected_plan") or {}
                metrics = (
                    selected.get("metrics") if isinstance(selected, Mapping) else None
                )
                counts = branch.state.get("node_execution_counts") or {}
                records.append(
                    BranchRecord(
                        thread_id=thread_id,
                        branch_id=branch.branch_id,
                        parent_branch_id=branch.parent_branch_id,
                        branch_kind=branch.branch_kind,
                        checkpoint_id=branch.checkpoint_id,
                        parent_checkpoint_id=branch.parent_checkpoint_id,
                        next_nodes=(
                            ("hitl_approval",)
                            if branch.pending_payload is not None
                            else ()
                        ),
                        fork_reason=branch.fork_reason,
                        status=(
                            str(frontier.get("status"))
                            if isinstance(frontier, Mapping)
                            and frontier.get("status") is not None
                            else None
                        ),
                        total_cost_eur=(
                            float(metrics["total_cost_eur"])
                            if isinstance(metrics, Mapping)
                            and "total_cost_eur" in metrics
                            else None
                        ),
                        total_delay_hours=(
                            float(metrics["total_delay_hours"])
                            if isinstance(metrics, Mapping)
                            and "total_delay_hours" in metrics
                            else None
                        ),
                        total_co2_t=(
                            float(metrics["total_co2_t"])
                            if isinstance(metrics, Mapping) and "total_co2_t" in metrics
                            else None
                        ),
                        sql_executions=(
                            int(counts.get("impact_sql_agent", 0))
                            if isinstance(counts, Mapping)
                            else 0
                        ),
                        rag_executions=(
                            int(counts.get("contracts_rag_agent", 0))
                            if isinstance(counts, Mapping)
                            else 0
                        ),
                    )
                )
        return tuple(records)

    def inspect_thread_state(
        self,
        thread_id: str,
        *,
        branch_id: str | None = None,
        expected_incident_id: str | None = None,
    ) -> ThreadStateResponse:
        """Return checkpoint-like state view for a replay branch."""
        session = self.get_session(thread_id)
        with self._lock:
            target_id = branch_id
            if target_id is None:
                if not session.order:
                    raise LookupError(f"Replay thread {thread_id!r} has no branches")
                target_id = session.order[-1]
            branch = session.branches.get(target_id)
        if branch is None:
            raise LookupError(
                f"Branch {target_id!r} not found for thread {thread_id!r}"
            )
        if (
            expected_incident_id is not None
            and session.incident_id != expected_incident_id
        ):
            raise LookupError(
                f"Thread {thread_id!r} belongs to incident "
                f"{session.incident_id!r}, not {expected_incident_id!r}"
            )
        pending: tuple[dict[str, Any], ...] = ()
        if branch.pending_payload is not None:
            pending = (
                {
                    "interrupt_id": f"replay-{branch.branch_id}-hitl",
                    "value": copy.deepcopy(branch.pending_payload),
                },
            )
        return ThreadStateResponse(
            incident_id=session.incident_id,
            thread_id=thread_id,
            branch_id=branch.branch_id,
            checkpoint_id=branch.checkpoint_id,
            next_nodes=("hitl_approval",) if pending else (),
            pending_interrupts=pending,
            branches=self.branch_records(thread_id),
            state=copy.deepcopy(branch.state),
        )

    def pending_hitl(
        self,
        incident_id: str,
        thread_id: str,
        *,
        branch_id: str | None = None,
    ) -> HitlPayloadResponse:
        """Return the pending replay interrupt payload or raise."""
        session = self.get_session(thread_id)
        if session.incident_id != incident_id:
            raise LookupError(
                f"Thread {thread_id!r} belongs to incident "
                f"{session.incident_id!r}, not {incident_id!r}"
            )
        with self._lock:
            target_id = branch_id
            if target_id is None:
                if not session.order:
                    raise LookupError(f"Replay thread {thread_id!r} not found")
                target_id = session.order[-1]
            branch = session.branches.get(target_id)
        if branch is None:
            raise LookupError(
                f"Branch {target_id!r} not found for thread {thread_id!r}"
            )
        if branch.pending_payload is None:
            raise ValueError(f"Thread {thread_id!r} has no pending HITL interrupt")
        return HitlPayloadResponse(
            incident_id=incident_id,
            thread_id=thread_id,
            branch_id=branch.branch_id,
            checkpoint_id=branch.checkpoint_id,
            next_nodes=("hitl_approval",),
            payload=copy.deepcopy(branch.pending_payload),
        )

    def _prepare_fork_state(
        self,
        session: ReplaySession,
        parent_branch: ReplayBranch,
        branch_id: str,
        request: TimeTravelRequest,
    ) -> dict[str, Any]:
        # Anchor slices are copy-on-write: every fork mutation below replaces
        # top-level keys, so a shallow copy keeps isolation without paying a
        # multi-millisecond recursive deepcopy inside the 300 ms SLA.
        state = dict(session.anchor_state)
        for key in DOWNSTREAM_FORK_RESET_KEYS:
            state[key] = [] if key in _LIST_RESET_KEYS else None
        merged_unlocks: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        pools = (
            parent_branch.state.get("available_unlocks") or (),
            parent_branch.state.get("unlock_moves") or (),
        )
        for pool in pools:
            if not isinstance(pool, Sequence) or isinstance(pool, str | bytes):
                continue
            for item in pool:
                if not isinstance(item, Mapping):
                    continue
                candidate = dict(cast(Mapping[str, Any], item))
                uid = str(candidate.get("unlock_id") or "")
                if uid and uid not in seen_ids:
                    merged_unlocks.append(candidate)
                    seen_ids.add(uid)
        structured = (
            request.structured_unlock_action.model_dump(mode="json")
            if request.structured_unlock_action is not None
            else None
        )
        branch_kind: Literal["nl_constraint", "unlock_move"] = (
            "unlock_move" if structured is not None else "nl_constraint"
        )
        nl_items = [
            item.strip()
            for item in request.pending_nl_constraints
            if isinstance(item, str) and item.strip()
        ]
        if request.inherit_nl_constraints and not nl_items:
            prior_nl = parent_branch.state.get("pending_nl_constraints") or ()
            if isinstance(prior_nl, Sequence) and not isinstance(prior_nl, str | bytes):
                nl_items = [
                    item.strip()
                    for item in prior_nl
                    if isinstance(item, str) and item.strip()
                ]
        if not nl_items and structured is None:
            raise ReplayTraceError(
                "Time-Travel fork requires pending_nl_constraints, "
                "structured_unlock_action or inherited parent constraints"
            )
        state.update(
            {
                "incident_id": session.incident_id,
                "thread_id": session.thread_id,
                "branch_id": branch_id,
                "parent_branch_id": request.parent_branch_id,
                "branch_kind": branch_kind,
                "fork_reason": request.fork_reason or branch_kind,
                "evidence_join_checkpoint_id": session.anchor_state.get(
                    "evidence_join_checkpoint_id"
                )
                or f"replay-{session.thread_id}-evidence-join",
                "pending_nl_constraints": nl_items,
                "nl_command": "; ".join(nl_items) if nl_items else None,
                "structured_unlock_action": structured,
                "available_unlocks": merged_unlocks,
                "unlock_moves": [],
                "unlock_actions": [],
                "operator_constraints": [],
                "applied_waivers": [],
                "evidence_joined": True,
                "pdf_dir": str(state.get("pdf_dir") or ""),
            }
        )
        return state

    def compute_fork(
        self,
        runtime: ApiRuntime,
        session: ReplaySession,
        parent_branch: ReplayBranch,
        branch_id: str,
        request: TimeTravelRequest,
        factory: _ReplayEventFactory,
        *,
        source_checkpoint_id: str,
        fork_checkpoint_id: str,
    ) -> ForkComputation:
        """Execute the live Replay fork pipeline (no LLM, no SQL/RAG nodes)."""
        state = self._prepare_fork_state(session, parent_branch, branch_id, request)
        events: list[SSEEvent] = []
        upstream_counts = state.get("node_execution_counts") or {}
        sql_executions = (
            int(upstream_counts.get("impact_sql_agent", 0))
            if isinstance(upstream_counts, Mapping)
            else 0
        )
        rag_executions = (
            int(upstream_counts.get("contracts_rag_agent", 0))
            if isinstance(upstream_counts, Mapping)
            else 0
        )
        branch_kind: Literal["nl_constraint", "unlock_move"] = (
            "unlock_move"
            if request.structured_unlock_action is not None
            else "nl_constraint"
        )
        events.append(
            ForkCreatedEvent(
                **factory.base(),
                parent_branch_id=request.parent_branch_id,
                branch_kind=branch_kind,
                fork_reason=request.fork_reason
                or state.get("fork_reason")
                or branch_kind,
                source_checkpoint_id=source_checkpoint_id,
                fork_checkpoint_id=fork_checkpoint_id,
                zero_recompute=True,
                sql_executions=sql_executions,
                rag_executions=rag_executions,
            )
        )
        deterministic = DeterministicDecisionEngine()

        # --- constraint_parser -------------------------------------------
        started = time.perf_counter()
        events.append(NodeStartedEvent(**factory.base(), node="constraint_parser"))
        parser_updates = constraint_parser_node(
            state,
            engine=deterministic,
            confidence_threshold=AUTO_APPLY_CONFIDENCE,
        )
        state.update(parser_updates)
        state.update(
            _increment_node_count(
                state,
                "constraint_parser",
                detail=(
                    f"{len(parser_updates.get('operator_constraints') or [])} "
                    "constraint(s), "
                    f"{len(parser_updates.get('unlock_actions') or [])} unlock action(s)"
                ),
            )
        )
        events.append(
            NodeCompletedEvent(
                **factory.base(),
                node="constraint_parser",
                status="completed",
                duration_ms=_duration_ms(started),
                output_keys=tuple(sorted(str(key) for key in parser_updates)),
            )
        )

        # --- optimizer (live OR-Tools MILP + sensitivity) -----------------
        started = time.perf_counter()
        events.append(NodeStartedEvent(**factory.base(), node="optimizer"))
        raw_base = state.get("base_solver_problem")
        if not isinstance(raw_base, Mapping):
            from control_tower.evals.runner import build_incident_problem

            incident = runtime.get_incident(session.incident_id)
            raw_base = build_incident_problem(runtime.dataset, incident).model_dump(
                mode="json"
            )
        base_problem = SolverProblem.model_validate(raw_base)
        raw_constraints = state.get("operator_constraints") or []
        parsed_constraints = tuple(
            OperatorConstraint.model_validate(item)
            for item in raw_constraints
            if isinstance(item, Mapping)
        )
        selected_waivers = _resolve_selected_waivers(state)
        effective_problem = _merge_problem_with_branch_inputs(
            base_problem, parsed_constraints, selected_waivers
        )
        warm_start, warm_starts = _branch_warm_plans(parent_branch)
        frontier, sensitivity, selected = runtime.replay.solve_problem(
            effective_problem,
            warm_start=warm_start,
            warm_starts=warm_starts,
        )
        if sensitivity is None:
            sensitivity = analyze_sensitivity(
                effective_problem,
                selected,
                verify_degeneracy=False,
            )
        exposure: float | None = (
            float(state["infeasible_exposure_eur"])
            if state.get("infeasible_exposure_eur") is not None
            else None
        )
        if exposure is None:
            sql_impact = state.get("sql_impact") or {}
            total_exposure = (
                sql_impact.get("total_exposure_eur")
                if isinstance(sql_impact, Mapping)
                else None
            )
            if isinstance(total_exposure, int | float) and total_exposure > 0:
                exposure = float(total_exposure)
        optimizer_updates: dict[str, Any] = {
            "base_solver_problem": base_problem.model_dump(mode="json"),
            "solver_problem": effective_problem.model_dump(mode="json"),
            "applied_waivers": [w.model_dump(mode="json") for w in selected_waivers],
            "pareto_frontier": frontier.model_dump(mode="json"),
            "baseline_plan": selected.model_dump(mode="json") if selected else None,
            "selected_plan": selected.model_dump(mode="json") if selected else None,
            "plan": selected.model_dump(mode="json") if selected else None,
            "sensitivity_report": sensitivity.model_dump(mode="json"),
            "infeasible_exposure_eur": exposure,
        }
        state.update(optimizer_updates)
        state.update(
            _increment_node_count(
                state,
                "optimizer",
                detail=(
                    f"status={frontier.status}, plans={len(frontier.plans)}, "
                    f"waivers={len(selected_waivers)}"
                ),
            )
        )
        events.append(
            NodeCompletedEvent(
                **factory.base(),
                node="optimizer",
                status="completed",
                duration_ms=_duration_ms(started),
                output_keys=tuple(sorted(optimizer_updates)),
            )
        )
        events.append(
            ParetoReadyEvent(
                **factory.base(),
                pareto_frontier=frontier,
                sensitivity_report=sensitivity,
                selected_plan_id=selected.plan_id if selected else None,
                plan_status=frontier.status,
            )
        )

        # --- waiver_arbitrage (live waiver apply + recorded unlock cache) --
        started = time.perf_counter()
        events.append(NodeStartedEvent(**factory.base(), node="waiver_arbitrage"))
        carried: list[UnlockMove] = []
        for raw in state.get("available_unlocks") or ():
            if isinstance(raw, Mapping):
                carried.append(UnlockMove.model_validate(raw))
        if carried:
            baseline_cost = (
                selected.metrics.total_cost_eur if selected is not None else None
            )
            arbitrage_result = WaiverArbitrageResult(
                incident_id=effective_problem.incident_id,
                baseline_status="FEASIBLE" if selected is not None else "INFEASIBLE",
                baseline_plan_id=selected.plan_id if selected is not None else None,
                baseline_cost_eur=baseline_cost,
                unlock_moves=tuple(carried),
                total_solve_time_ms=0.0,
                arbitrage_time_ms=0.0,
                re_solve_count=0,
            )
        else:
            retriever = _TraceRetriever.from_state(state)
            fm_evaluations = tuple(
                ForceMajeureEvaluation.model_validate(item)
                for item in (state.get("force_majeure_evaluations") or ())
                if isinstance(item, Mapping)
            )
            arbitrage_result = run_waiver_arbitrage(
                problem=effective_problem,
                baseline_plan=selected,
                sensitivity=sensitivity,
                force_majeure_evaluations=fm_evaluations,
                infeasible_exposure_eur=exposure,
                retriever=retriever,
                clause_evidence_by_chunk=retriever.evidence_by_chunk(),
                config=runtime.arbitrage_config,
            )
            carried = list(arbitrage_result.unlock_moves)
        if not state.get("unlock_checks"):
            state["unlock_checks"] = copy.deepcopy(session.baseline_unlock_checks)
        waiver_updates: dict[str, Any] = {
            "waiver_arbitrage": arbitrage_result.model_dump(mode="json"),
            "unlock_moves": [move.model_dump(mode="json") for move in carried],
        }
        state.update(waiver_updates)
        state.update(
            _increment_node_count(
                state,
                "waiver_arbitrage",
                detail=f"{len(carried)} unlock move(s)",
            )
        )
        events.append(
            NodeCompletedEvent(
                **factory.base(),
                node="waiver_arbitrage",
                status="completed",
                duration_ms=_duration_ms(started),
                output_keys=tuple(sorted(waiver_updates)),
            )
        )
        events.append(
            UnlockMovesReadyEvent(**factory.base(), unlock_moves=tuple(carried))
        )

        # --- verifier_guardrail + dry_run_diff (independent, run together) --
        # Replay forks verify the selected plan + citations (the solver already
        # produced every frontier plan) to stay inside the 300 ms live budget.
        verifier_state = dict(state)
        verifier_state.pop("pareto_frontier", None)
        verifier_started = time.perf_counter()
        dry_started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as pool:
            verifier_future = pool.submit(
                verifier_guardrail_node,
                verifier_state,
                engine=deterministic,
                settings=runtime.settings,
                citation_require_evidence=True,
            )
            dry_future = pool.submit(
                _compute_dry_run_updates,
                runtime,
                state,
                selected.plan_id if selected is not None else None,
                branch_id,
            )
            verifier_wait_started = time.perf_counter()
            guardrail_updates = verifier_future.result()
            verifier_ms = round(
                max(
                    _duration_ms(verifier_started),
                    _duration_ms(verifier_wait_started),
                ),
                3,
            )
            dry_wait_started = time.perf_counter()
            dry_updates, dry_status, dry_detail = dry_future.result()
            dry_ms = round(
                max(_duration_ms(dry_started), _duration_ms(dry_wait_started)),
                3,
            )
        events.append(NodeStartedEvent(**factory.base(), node="verifier_guardrail"))
        state.update(guardrail_updates)
        guardrail = guardrail_updates.get("verifier_guardrail") or {}
        state.update(
            _increment_node_count(
                state,
                "verifier_guardrail",
                detail=(
                    f"tier={guardrail.get('escalation_tier') if isinstance(guardrail, Mapping) else None}, "
                    f"valid={guardrail.get('deterministic_valid') if isinstance(guardrail, Mapping) else None}"
                ),
            )
        )
        events.append(
            NodeCompletedEvent(
                **factory.base(),
                node="verifier_guardrail",
                status="completed",
                duration_ms=verifier_ms,
                output_keys=tuple(sorted(guardrail_updates)),
            )
        )

        events.append(NodeStartedEvent(**factory.base(), node="dry_run_diff"))
        state.update(dry_updates)
        state.update(
            _increment_node_count(
                state,
                "dry_run_diff",
                status=cast(
                    Literal["completed", "skipped", "interrupted", "failed"],
                    dry_status,
                ),
                detail=dry_detail,
            )
        )
        events.append(
            NodeCompletedEvent(
                **factory.base(),
                node="dry_run_diff",
                status=cast(
                    Literal[
                        "completed",
                        "skipped",
                        "interrupted",
                        "failed",
                    ],
                    dry_status,
                ),
                duration_ms=dry_ms,
                output_keys=tuple(sorted(dry_updates)),
            )
        )

        # --- hitl_approval (interrupt) ------------------------------------
        started = time.perf_counter()
        events.append(NodeStartedEvent(**factory.base(), node="hitl_approval"))
        payload = build_hitl_payload(cast(ControlTowerState, state))
        state["hitl_payload"] = payload
        state["hitl_decision"] = None
        events.append(
            NodeCompletedEvent(
                **factory.base(),
                node="hitl_approval",
                status="interrupted",
                duration_ms=_duration_ms(started),
            )
        )
        events.append(InterruptWaitingEvent(**factory.base(), payload=payload))
        events.append(
            RunCompletedEvent(
                **factory.base(),
                outcome="interrupted",
                interrupt=True,
                plan_status=frontier.status,
                selected_plan_id=selected.plan_id if selected else None,
                checkpoint_id=fork_checkpoint_id,
            )
        )
        branch = ReplayBranch(
            thread_id=session.thread_id,
            branch_id=branch_id,
            parent_branch_id=request.parent_branch_id,
            branch_kind=branch_kind,
            fork_reason=request.fork_reason or str(state.get("fork_reason")),
            checkpoint_id=fork_checkpoint_id,
            parent_checkpoint_id=source_checkpoint_id,
            state=state,
            pending_payload=payload,
            audit_events=tuple(events),
        )
        return ForkComputation(branch=branch, events=tuple(events))

    def commit_branch(self, thread_id: str, branch: ReplayBranch) -> None:
        """Store a freshly computed fork branch in the replay session."""
        with self._lock:
            session = self._sessions.get(thread_id)
            if session is None:
                raise LookupError(f"Replay thread {thread_id!r} not found")
            if branch.branch_id in session.branches:
                raise FileExistsError(
                    f"Branch {branch.branch_id!r} already exists for thread {thread_id!r}"
                )
            session.branches[branch.branch_id] = branch
            session.order.append(branch.branch_id)

    def discard_branch(self, thread_id: str, branch_id: str) -> bool:
        """Remove a committed branch (used to compensate failed approvals)."""
        with self._lock:
            session = self._sessions.get(thread_id)
            if session is None:
                return False
            if branch_id not in session.branches:
                return False
            session.branches.pop(branch_id, None)
            with contextlib.suppress(ValueError):
                session.order.remove(branch_id)
            return True

    def compute_resume(
        self,
        runtime: ApiRuntime,
        session: ReplaySession,
        branch: ReplayBranch,
        request: HitlResumeRequest,
        factory: _ReplayEventFactory,
        incident_id: str,
    ) -> ResumeComputation:
        """Apply an operator HITL decision and (optionally) commit to ERP."""
        state = copy.deepcopy(branch.state)
        events: list[SSEEvent] = []
        decision_doc: dict[str, Any] = {
            "decision": request.decision,
            "actor": request.actor,
            "notes": request.notes,
            "selected_plan_id": request.selected_plan_id,
            "idempotency_key_override": request.idempotency_key_override,
        }
        started = time.perf_counter()
        events.append(NodeStartedEvent(**factory.base(), node="hitl_approval"))
        state["hitl_decision"] = decision_doc
        state.update(
            _increment_node_count(
                state,
                "hitl_approval",
                detail=f"{request.decision} by {request.actor}",
            )
        )
        events.append(
            NodeCompletedEvent(
                **factory.base(),
                node="hitl_approval",
                status="completed",
                duration_ms=_duration_ms(started),
                output_keys=("hitl_decision", "hitl_payload"),
            )
        )
        frontier = state.get("pareto_frontier") or {}
        status = (
            str(frontier.get("status") or "").upper()
            if isinstance(frontier, Mapping)
            else ""
        )
        selected_plan = state.get("selected_plan") or {}
        selected_plan_id = (
            str(selected_plan.get("plan_id"))
            if isinstance(selected_plan, Mapping) and selected_plan.get("plan_id")
            else None
        )
        outcome: Literal["rejected", "committed", "approved_no_commit"]
        if request.decision == "REJECTED":
            outcome = "rejected"
        else:
            dry_run = state.get("dry_run_diff") or {}
            dry_run_req = state.get("dry_run_request") or {}
            dry_map = dry_run if isinstance(dry_run, Mapping) else {}
            req_map = dry_run_req if isinstance(dry_run_req, Mapping) else {}
            mutations = dry_map.get("mutations") or []
            dry_run_plan_id = str(
                dry_map.get("plan_id")
                or (
                    selected_plan.get("plan_id")
                    if isinstance(selected_plan, Mapping)
                    else None
                )
                or "PLAN"
            )
            if (
                request.selected_plan_id is not None
                and request.selected_plan_id.strip() != dry_run_plan_id
            ):
                raise ValueError(
                    f"Approved selected_plan_id={request.selected_plan_id!r} does not "
                    f"match dry-run plan_id={dry_run_plan_id!r}; rebuild dry-run diff "
                    "before committing"
                )
            can_commit = (
                status in {"OPTIMAL", "FEASIBLE"}
                and bool(mutations)
                and bool(dry_map.get("diff_sha256"))
                and bool(dry_map.get("legal_notice_sha256"))
            )
            if not can_commit:
                outcome = "approved_no_commit"
            else:
                started = time.perf_counter()
                events.append(NodeStartedEvent(**factory.base(), node="erp_executor"))
                raw_effective = req_map.get("effective_at")
                effective_at = (
                    datetime.fromisoformat(str(raw_effective).replace("Z", "+00:00"))
                    if raw_effective
                    else datetime.now(tz=UTC)
                )
                exec_request = ErpExecutionRequest(
                    incident_id=str(state["incident_id"]),
                    thread_id=str(state.get("thread_id") or session.thread_id),
                    branch_id=str(state.get("branch_id") or branch.branch_id),
                    plan_id=dry_run_plan_id,
                    selected_plan=dry_run_plan_id,
                    idempotency_key=(
                        request.idempotency_key_override
                        or dry_map.get("idempotency_key")
                    ),
                    diff_sha256=str(dry_map["diff_sha256"]),
                    legal_notice_sha256=str(dry_map["legal_notice_sha256"]),
                    executed_by=request.actor,
                    effective_at=effective_at,
                    mutations=tuple(req_map.get("mutations") or ()),
                )
                receipt = erp_executor_node(
                    exec_request,
                    database_url=runtime.database_url,
                )
                state["erp_execution"] = receipt.model_dump(mode="json")
                state.update(
                    _increment_node_count(
                        state,
                        "erp_executor",
                        detail=(
                            f"applied={receipt.applied}, "
                            f"already_executed={receipt.already_executed}, "
                            f"rows={receipt.rows_affected}"
                        ),
                    )
                )
                events.append(
                    NodeCompletedEvent(
                        **factory.base(),
                        node="erp_executor",
                        status="completed",
                        duration_ms=_duration_ms(started),
                        output_keys=("erp_execution",),
                    )
                )
                events.append(ErpCommittedEvent(**factory.base(), receipt=receipt))
                outcome = "committed"
        checkpoint_id = (
            f"replay-{session.thread_id}-{branch.branch_id}-cp"
            f"{len(state.get('execution_log') or []) + 1}"
        )
        updated_branch = ReplayBranch(
            thread_id=branch.thread_id,
            branch_id=branch.branch_id,
            parent_branch_id=branch.parent_branch_id,
            branch_kind=branch.branch_kind,
            fork_reason=branch.fork_reason,
            checkpoint_id=checkpoint_id,
            parent_checkpoint_id=branch.parent_checkpoint_id,
            state=state,
            pending_payload=None,
            audit_events=tuple(events),
        )
        events.append(
            RunCompletedEvent(
                **factory.base(),
                outcome=outcome,
                interrupt=False,
                plan_status=status or None,
                selected_plan_id=selected_plan_id,
                checkpoint_id=checkpoint_id,
            )
        )
        return ResumeComputation(branch=updated_branch, events=tuple(events))

    def replace_branch(self, thread_id: str, branch: ReplayBranch) -> None:
        """Replace an existing branch state after HITL resume."""
        with self._lock:
            session = self._sessions.get(thread_id)
            if session is None:
                raise LookupError(f"Replay thread {thread_id!r} not found")
            if branch.branch_id not in session.branches:
                raise LookupError(
                    f"Branch {branch.branch_id!r} not found for thread {thread_id!r}"
                )
            session.branches[branch.branch_id] = branch


async def _wrap_event_stream(
    *,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    stream: AsyncIterator[SSEEvent],
) -> AsyncIterator[str]:
    last_event: SSEEvent | None = None
    try:
        async for event in stream:
            last_event = event
            yield format_sse_event(event)
    except Exception as exc:
        logger.exception("Replay SSE stream failed for thread %s", thread_id)
        factory = _ReplayEventFactory(incident_id, thread_id, branch_id)
        if last_event is None:
            error = ErrorEvent(
                **factory.base(),
                message=str(exc),
                error_type=type(exc).__name__,
                stage="replay",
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
                stage="replay",
                recoverable=False,
            )
            completed = RunCompletedEvent(
                seq=last_event.seq + 2,
                **base,
                outcome="error",
            )
        yield format_sse_event(error)
        yield format_sse_event(completed)


def stream_replay_incident_run(
    runtime: ApiRuntime,
    trace: ReplayTrace,
    incident_id: str,
    thread_id: str,
    request: RunIncidentRequest,
) -> AsyncIterator[str]:
    """Stream a recorded baseline trace with zero LLM calls."""

    async def _events() -> AsyncIterator[SSEEvent]:
        _session, events = await run_in_threadpool(
            runtime.replay.prepare_baseline,
            runtime,
            trace,
            incident_id,
            thread_id,
            request,
        )
        for event in events:
            yield event

    return _wrap_event_stream(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=request.branch_id,
        stream=_events(),
    )


def stream_replay_time_travel(
    runtime: ApiRuntime,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    request: TimeTravelRequest,
    *,
    on_branch_committed: Callable[[], None] | None = None,
) -> AsyncIterator[str]:
    """Fork a replay branch live (constraint_parser + MILP + diff).

    When ``on_branch_committed`` is supplied it runs only after the fork branch
    is materialized; a failure discards the branch and propagates the error so
    callers can keep approval decisions atomic with branch creation.
    """

    async def _events() -> AsyncIterator[SSEEvent]:
        session = runtime.replay.get_session(thread_id)
        if session.incident_id != incident_id:
            raise LookupError(
                f"Thread {thread_id!r} belongs to incident "
                f"{session.incident_id!r}, not {incident_id!r}"
            )
        parent = session.branches.get(request.parent_branch_id)
        if parent is None:
            raise LookupError(
                f"Parent branch {request.parent_branch_id!r} not found for "
                f"thread {thread_id!r}"
            )
        branch_kind: Literal["nl_constraint", "unlock_move"] = (
            "unlock_move"
            if request.structured_unlock_action is not None
            else "nl_constraint"
        )
        factory = _ReplayEventFactory(incident_id, thread_id, branch_id)
        source_checkpoint_id = parent.checkpoint_id
        fork_checkpoint_id = f"replay-{thread_id}-{branch_id}-cp-{uuid.uuid4().hex[:8]}"
        yield RunStartedEvent(
            **factory.base(),
            mode="fork",
            parent_branch_id=request.parent_branch_id,
            branch_kind=branch_kind,
        )
        computation = await run_in_threadpool(
            runtime.replay.compute_fork,
            runtime,
            session,
            parent,
            branch_id,
            request,
            factory,
            source_checkpoint_id=source_checkpoint_id,
            fork_checkpoint_id=fork_checkpoint_id,
        )
        runtime.replay.commit_branch(thread_id, computation.branch)
        if on_branch_committed is not None:
            try:
                await run_in_threadpool(on_branch_committed)
            except BaseException:
                runtime.replay.discard_branch(thread_id, branch_id)
                raise
        for event in computation.events:
            yield event

    return _wrap_event_stream(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=branch_id,
        stream=_events(),
    )


def stream_replay_resume(
    runtime: ApiRuntime,
    incident_id: str,
    thread_id: str,
    request: HitlResumeRequest,
) -> AsyncIterator[str]:
    """Apply a replay HITL decision/commit over SSE."""

    async def _events() -> AsyncIterator[SSEEvent]:
        session = runtime.replay.get_session(thread_id)
        if session.incident_id != incident_id:
            raise LookupError(
                f"Thread {thread_id!r} belongs to incident "
                f"{session.incident_id!r}, not {incident_id!r}"
            )
        branch_id = request.branch_id or (
            session.order[-1] if session.order else DEFAULT_BRANCH_ID
        )
        branch = session.branches.get(branch_id)
        if branch is None:
            raise LookupError(
                f"Branch {branch_id!r} not found for thread {thread_id!r}"
            )
        if branch.pending_payload is None:
            raise ValueError(f"Thread {thread_id!r} has no pending HITL interrupt")
        factory = _ReplayEventFactory(incident_id, thread_id, branch_id)
        yield RunStartedEvent(**factory.base(), mode="resume")
        computation = await run_in_threadpool(
            runtime.replay.compute_resume,
            runtime,
            session,
            branch,
            request,
            factory,
            incident_id,
        )
        runtime.replay.replace_branch(thread_id, computation.branch)
        for event in computation.events:
            yield event

    branch_label = request.branch_id or "latest"
    return _wrap_event_stream(
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=branch_label,
        stream=_events(),
    )


__all__ = [
    "ForkComputation",
    "RecordedSSEEvent",
    "ReplayBranch",
    "ReplayEngine",
    "ReplaySession",
    "ReplayTrace",
    "ReplayTraceError",
    "ReplayTraceMeta",
    "ResumeComputation",
    "stream_replay_incident_run",
    "stream_replay_resume",
    "stream_replay_time_travel",
    "write_replay_trace",
]
