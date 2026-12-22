"""Read-only on-demand Ops Copilot over state, SSE, DB, lineage and contracts.

The Copilot exposes a closed set of strictly read-only tools:

* ``get_incident_state`` — branch/state/plan summary for a Replay or live thread;
* ``get_sse_events`` — normalized event timeline from the recorded trace/audit;
* ``query_db`` — allowlisted PostgreSQL SELECT via :mod:`ops.sql_guard` inside
  a server-enforced read-only transaction (never write SQL);
* ``get_lineage`` — Medallion/Delta lineage + node audit + memory context;
* ``search_contracts`` — hybrid BM25+pgvector RAG with PyMuPDF verified bbox
  citations and prompt-injection flags;
* ``search_memory`` — pgvector search over past incidents, decisions and
  carrier reliability.

Answers are deterministic (zero-key Replay safe, no LLM writes/actions),
every citation is verified, and a per-client sliding-window rate limit bounds
abuse independently from the global API middleware.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_tower.evals.metrics import check_citation
from control_tower.ops.audit import compact_payload
from control_tower.ops.injection import scan_untrusted_text
from control_tower.ops.sql_guard import (
    execute_read_only_sql,
    validate_read_only_sql,
)
from control_tower.rag.retriever import hybrid_search

if TYPE_CHECKING:
    from control_tower.api.runtime import ApiRuntime

logger = logging.getLogger(__name__)

_FROZEN = ConfigDict(frozen=True, extra="forbid")
CopilotToolName = Literal[
    "get_incident_state",
    "get_sse_events",
    "query_db",
    "get_lineage",
    "search_contracts",
    "search_memory",
]

_SAFE_DB_QUERIES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("customer", "customers", "cliente", "clientes"),
        "SELECT customer_id, name, tier, city, sla_penalty_eur_per_hour, "
        "stoppage_cliff_eur, stoppage_threshold_hours FROM erp.customers "
        "ORDER BY customer_id LIMIT 50",
    ),
    (
        ("inventory", "inventario", "stock"),
        "SELECT node_id, sku_id, quantity_t, reserved_t FROM erp.inventory "
        "ORDER BY node_id, sku_id LIMIT 50",
    ),
    (
        ("order", "orders", "pedido", "pedidos"),
        "SELECT status, COUNT(*) AS order_count, "
        "COALESCE(SUM(quantity_t), 0) AS total_tonnes FROM erp.orders "
        "GROUP BY status ORDER BY status",
    ),
    (
        ("shipment", "shipments", "envio", "envios"),
        "SELECT mode, status, COUNT(*) AS shipment_count FROM erp.shipments "
        "GROUP BY mode, status ORDER BY mode, status",
    ),
    (
        ("ledger", "execution", "executed", "commit"),
        "SELECT incident_id, COUNT(*) AS executions, "
        "MAX(executed_at) AS last_executed_at FROM erp.execution_ledger "
        "GROUP BY incident_id ORDER BY incident_id LIMIT 50",
    ),
    (
        ("proposal", "proposals", "addendum proposal", "addendum proposals"),
        "SELECT proposal_id, entity_id, status, diff_sha256, created_at "
        "FROM ops.addendum_proposals ORDER BY created_at DESC LIMIT 50",
    ),
    (
        ("memory", "incident memory", "decision memory"),
        "SELECT 'incidents' AS kind, COUNT(*) AS records FROM memory.incidents "
        "UNION ALL SELECT 'decisions', COUNT(*) FROM memory.decisions "
        "UNION ALL SELECT 'carriers', COUNT(*) FROM memory.carrier_reliability",
    ),
)
_CONTRACT_KEYWORDS = (
    "contract",
    "clause",
    "pdf",
    "citation",
    "waiver",
    "force majeure",
    "addendum",
    "contrato",
    "clausula",
    "cláusula",
)
_MEMORY_KEYWORDS = (
    "memory",
    "memoria",
    "past incident",
    "past incidents",
    "history",
    "historico",
    "histórico",
    "reliability",
    "fiabilidad",
    "carrier",
    "carriers",
    "decision",
    "decisiones",
    "accepted decision",
    "rejected decision",
    "remember",
)
_LINEAGE_KEYWORDS = (
    "lineage",
    "linaje",
    "delta",
    "medallion",
    "bronze",
    "silver",
    "gold",
    "etl",
    "pipeline",
    "audit trail",
)
_SSE_KEYWORDS = ("sse", "event", "events", "evento", "eventos", "stream", "timeline")
_STATE_KEYWORDS = (
    "state",
    "status",
    "estado",
    "situation",
    "situacion",
    "situación",
    "plan",
    "pareto",
    "branch",
    "rama",
    "incident summary",
)
_DB_KEYWORDS = (
    "sql",
    "query",
    "database",
    "db",
    "row",
    "rows",
    "count",
    "orders",
    "order",
    "customers",
    "customer",
    "inventory",
    "shipments",
    "ledger",
    "proposal",
    "proposals",
    "clientes",
    "inventario",
    "pedidos",
    "envios",
    "envíos",
)
_SQL_LIKE_WRITE_KEYWORDS = (
    "delete",
    "update",
    "insert",
    "drop",
    "truncate",
    "alter",
    "create table",
    "grant",
    "revoke",
)


class CopilotRateLimitError(RuntimeError):
    """Raised when one client exceeds the Copilot-specific rate limit."""

    def __init__(self, retry_after_seconds: float) -> None:
        """Store the remaining window seconds for ``Retry-After``."""
        super().__init__("Ops Copilot rate limit exceeded")
        self.retry_after_seconds = max(0.0, float(retry_after_seconds))


class CopilotRateLimiter:
    """Thread-safe per-client sliding-window limiter for Copilot requests."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize the limiter with a request budget and time window."""
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self.max_requests = int(max_requests)
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def check(self, client_key: str) -> tuple[bool, int, float]:
        """Consume a slot and return ``(allowed, remaining, reset_after)``."""
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits.setdefault(client_key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                reset_after = max(0.0, self.window_seconds - (now - bucket[0]))
                return False, 0, reset_after
            bucket.append(now)
            remaining = self.max_requests - len(bucket)
            reset_after = max(0.0, self.window_seconds - (now - bucket[0]))
            return True, remaining, reset_after


class CopilotAskRequest(BaseModel):
    """On-demand read-only Copilot question with optional explicit tool call."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    incident_id: str | None = Field(default=None, min_length=1, max_length=128)
    thread_id: str | None = Field(default=None, min_length=1, max_length=128)
    branch_id: str | None = Field(default=None, min_length=1, max_length=64)
    tool: CopilotToolName | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    top_k: int = Field(default=5, ge=1, le=20)

    @field_validator("question")
    @classmethod
    def _strip_question(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("question must not be blank")
        return cleaned

    @field_validator("incident_id", "thread_id", "branch_id")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("identifier must not be blank")
        return cleaned


class VerifiedCitation(BaseModel):
    """PyMuPDF-verified bbox citation with prompt-injection quarantine flags."""

    model_config = _FROZEN

    pdf_id: str
    doc_type: str = ""
    entity_id: str = ""
    clause_id: str
    page_number: int = Field(ge=1)
    bbox_json: tuple[float, float, float, float]
    verbatim_quote: str
    verified: bool = True
    injection_detected: bool = False
    injection_risk: str = "none"
    injection_flags: tuple[str, ...] = ()
    source: str = "contract_pdf"


class CopilotToolCall(BaseModel):
    """Typed record of one read-only tool invocation and sanitized result."""

    model_config = _FROZEN

    tool: CopilotToolName
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool
    summary: str
    latency_ms: float = Field(ge=0.0)
    read_only: bool = True
    result: dict[str, Any] = Field(default_factory=dict)
    citations: tuple[VerifiedCitation, ...] = ()
    error: str | None = None


class CopilotAnswerResponse(BaseModel):
    """Read-only Copilot answer with tool trail and verified citations."""

    model_config = _FROZEN

    question: str
    answer: str
    mode: Literal["deterministic"] = "deterministic"
    read_only: bool = True
    tool_calls: tuple[CopilotToolCall, ...] = ()
    citations: tuple[VerifiedCitation, ...] = ()
    rate_limit_remaining: int | None = None


def _has_any(text: str, keywords: Sequence[str]) -> bool:
    return any(
        re.search(
            r"(?<![a-z0-9_])" + re.escape(keyword) + r"(?![a-z0-9_])",
            text,
        )
        is not None
        for keyword in keywords
    )


class OpsCopilotService:
    """Read-only Ops Copilot orchestrating the closed query tool set."""

    def __init__(
        self,
        runtime: ApiRuntime,
        *,
        rate_limit_per_minute: int = 20,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind the Copilot to the runtime and its dedicated rate limiter."""
        self.runtime = runtime
        self.limiter = CopilotRateLimiter(
            max_requests=rate_limit_per_minute,
            window_seconds=60.0,
            clock=clock,
        )

    def check_rate_limit(self, client_key: str) -> tuple[bool, int, float]:
        """Consume one Copilot request slot for ``client_key``."""
        return self.limiter.check(client_key)

    @staticmethod
    def tool_catalog() -> tuple[dict[str, Any], ...]:
        """Return static metadata for each read-only Copilot tool."""
        return (
            {
                "name": "get_incident_state",
                "read_only": True,
                "description": "Branch, plan, status and execution counts for an incident/thread.",
            },
            {
                "name": "get_sse_events",
                "read_only": True,
                "description": "Normalized event timeline from Replay trace or node audit.",
            },
            {
                "name": "query_db",
                "read_only": True,
                "description": "Allowlisted PostgreSQL SELECT in a read-only transaction.",
            },
            {
                "name": "get_lineage",
                "read_only": True,
                "description": "Medallion/Delta lineage, node audit trail and memory context.",
            },
            {
                "name": "search_contracts",
                "read_only": True,
                "description": "Hybrid RAG with PyMuPDF verified bbox citations and injection flags.",
            },
            {
                "name": "search_memory",
                "read_only": True,
                "description": "pgvector search over past incidents, decisions and carrier reliability.",
            },
        )

    async def ask(
        self,
        request: CopilotAskRequest,
        *,
        client_key: str,
        rate_limit_remaining: int | None = None,
    ) -> CopilotAnswerResponse:
        """Answer one question through strictly read-only tools."""
        calls: list[CopilotToolCall] = []
        for tool_name, arguments in self._plan_tools(request):
            calls.append(await self._run_tool(tool_name, arguments, request))
        answer = self._synthesize_answer(request.question, calls)
        citations: list[VerifiedCitation] = []
        seen: set[tuple[str, str, int, tuple[float, float, float, float]]] = set()
        for call in calls:
            for citation in call.citations:
                key = (
                    citation.pdf_id,
                    citation.clause_id,
                    citation.page_number,
                    citation.bbox_json,
                )
                if key not in seen:
                    seen.add(key)
                    citations.append(citation)
        return CopilotAnswerResponse(
            question=request.question,
            answer=answer,
            tool_calls=tuple(calls),
            citations=tuple(citations),
            rate_limit_remaining=rate_limit_remaining,
        )

    def _plan_tools(
        self, request: CopilotAskRequest
    ) -> list[tuple[CopilotToolName, dict[str, Any]]]:
        if request.tool is not None:
            arguments = dict(request.arguments)
            self._inject_context(arguments, request)
            return [(request.tool, arguments)]
        question = request.question.strip()
        lowered = question.lower()
        context_args: dict[str, Any] = {}
        self._inject_context(context_args, request)
        sql_candidate = self._extract_sql(question)
        if sql_candidate is not None:
            return [("query_db", {**context_args, "sql": sql_candidate})]
        if _has_any(lowered, _SQL_LIKE_WRITE_KEYWORDS):
            return [("query_db", {**context_args, "sql": question})]
        if _has_any(lowered, _CONTRACT_KEYWORDS):
            return [
                (
                    "search_contracts",
                    {
                        **context_args,
                        "query": question,
                        "top_k": request.top_k,
                    },
                )
            ]
        if _has_any(lowered, _MEMORY_KEYWORDS):
            return [
                (
                    "search_memory",
                    {
                        **context_args,
                        "query": question,
                        "limit": request.top_k,
                    },
                )
            ]
        if _has_any(lowered, _LINEAGE_KEYWORDS):
            return [("get_lineage", {**context_args, "query": question})]
        if _has_any(lowered, _SSE_KEYWORDS):
            return [("get_sse_events", {**context_args, "limit": 20})]
        if _has_any(lowered, _DB_KEYWORDS):
            return [
                (
                    "query_db",
                    {**context_args, "sql": self._canned_sql(lowered)},
                )
            ]
        if _has_any(lowered, _STATE_KEYWORDS) or (
            request.incident_id is not None or request.thread_id is not None
        ):
            return [("get_incident_state", context_args)]
        return [
            (
                "search_memory",
                {
                    **context_args,
                    "query": question,
                    "limit": request.top_k,
                },
            )
        ]

    @staticmethod
    def _inject_context(arguments: dict[str, Any], request: CopilotAskRequest) -> None:
        for key in ("incident_id", "thread_id", "branch_id"):
            if key not in arguments or arguments.get(key) in (None, ""):
                value = getattr(request, key)
                if value is not None:
                    arguments[key] = value

    @staticmethod
    def _extract_sql(question: str) -> str | None:
        stripped = question.strip()
        if stripped.upper().startswith(("SELECT ", "WITH ", "SELECT\n", "WITH\n")):
            return stripped
        return None

    @staticmethod
    def _canned_sql(lowered: str) -> str:
        for keywords, sql in _SAFE_DB_QUERIES:
            if any(keyword in lowered for keyword in keywords):
                return sql
        return "SELECT COUNT(*) AS customers FROM erp.customers"

    async def _run_tool(
        self,
        tool: CopilotToolName,
        arguments: dict[str, Any],
        request: CopilotAskRequest,
    ) -> CopilotToolCall:
        started = time.perf_counter()
        safe_args = compact_payload(arguments)
        safe_args_dict = (
            dict(safe_args) if isinstance(safe_args, Mapping) else {"value": safe_args}
        )
        try:
            if tool == "get_incident_state":
                result, citations = await self._tool_get_incident_state(
                    arguments, request
                )
            elif tool == "get_sse_events":
                result, citations = self._tool_get_sse_events(arguments, request)
            elif tool == "query_db":
                result, citations = self._tool_query_db(arguments, request)
            elif tool == "get_lineage":
                result, citations = await self._tool_get_lineage(arguments, request)
            elif tool == "search_contracts":
                result, citations = self._tool_search_contracts(arguments, request)
            elif tool == "search_memory":
                result, citations = self._tool_search_memory(arguments, request)
            else:  # pragma: no cover - Literal exhaustiveness guard
                raise ValueError(f"Unsupported Copilot tool: {tool}")
            compact = compact_payload(result)
            result_dict = (
                dict(compact) if isinstance(compact, Mapping) else {"value": compact}
            )
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            return CopilotToolCall(
                tool=tool,
                arguments=safe_args_dict,
                ok=True,
                summary=self._summarize_result(tool, result_dict),
                latency_ms=latency_ms,
                result=result_dict,
                citations=tuple(citations),
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            error = str(exc) or type(exc).__name__
            logger.info("Copilot tool %s rejected/failed: %s", tool, error)
            return CopilotToolCall(
                tool=tool,
                arguments=safe_args_dict,
                ok=False,
                summary=f"Tool {tool} did not return data: {error}",
                latency_ms=latency_ms,
                result={},
                citations=(),
                error=error,
            )

    async def _tool_get_incident_state(
        self,
        arguments: Mapping[str, Any],
        request: CopilotAskRequest,
    ) -> tuple[dict[str, Any], list[VerifiedCitation]]:
        incident_id = str(
            arguments.get("incident_id") or request.incident_id or ""
        ).strip()
        thread_id = str(arguments.get("thread_id") or request.thread_id or "").strip()
        branch_id = str(arguments.get("branch_id") or request.branch_id or "").strip()
        if not incident_id and not thread_id:
            raise ValueError("incident_id or thread_id is required")
        runtime = self.runtime
        if thread_id and runtime.replay.session_exists(thread_id):
            session = runtime.replay.get_session(thread_id)
            if incident_id and session.incident_id != incident_id:
                raise ValueError(
                    f"Thread {thread_id!r} belongs to incident "
                    f"{session.incident_id!r}, not {incident_id!r}"
                )
            incident_id = incident_id or session.incident_id
            target_branch = branch_id or (session.order[-1] if session.order else "v1")
            branch = session.branches.get(target_branch)
            if branch is None:
                raise ValueError(
                    f"Branch {target_branch!r} not found for thread {thread_id!r}"
                )
            state = branch.state
            frontier = state.get("pareto_frontier") or {}
            selected = state.get("selected_plan") or {}
            result: dict[str, Any] = {
                "source": "replay_session",
                "incident_id": incident_id,
                "thread_id": thread_id,
                "branch_id": target_branch,
                "branch_kind": branch.branch_kind,
                "parent_branch_id": branch.parent_branch_id,
                "pending_hitl": branch.pending_payload is not None,
                "plan_status": (
                    str(frontier.get("status"))
                    if isinstance(frontier, Mapping) and frontier.get("status")
                    else None
                ),
                "selected_plan_id": (
                    str(selected.get("plan_id"))
                    if isinstance(selected, Mapping) and selected.get("plan_id")
                    else None
                ),
                "node_execution_counts": state.get("node_execution_counts") or {},
                "branches": list(session.order),
            }
            return result, []
        if thread_id and not runtime.replay.session_exists(thread_id):
            from control_tower.api.streaming import inspect_thread_state

            view = await inspect_thread_state(
                runtime,
                thread_id,
                branch_id=branch_id or None,
                expected_incident_id=incident_id or None,
            )
            state = view.state
            frontier = state.get("pareto_frontier") or {}
            selected = state.get("selected_plan") or {}
            return (
                {
                    "source": "live_checkpoint",
                    "incident_id": view.incident_id or incident_id,
                    "thread_id": thread_id,
                    "branch_id": view.branch_id,
                    "pending_hitl": bool(view.pending_interrupts),
                    "plan_status": (
                        str(frontier.get("status"))
                        if isinstance(frontier, Mapping) and frontier.get("status")
                        else None
                    ),
                    "selected_plan_id": (
                        str(selected.get("plan_id"))
                        if isinstance(selected, Mapping) and selected.get("plan_id")
                        else None
                    ),
                    "next_nodes": list(view.next_nodes),
                    "branches": [record.branch_id for record in view.branches],
                },
                [],
            )
        incident = runtime.get_incident(incident_id)
        trace = runtime.replay.get_trace(incident_id, incident.scenario_code)
        result = {
            "source": "incident_catalogue",
            "incident_id": incident.incident_id,
            "scenario_code": incident.scenario_code,
            "family": incident.family.value,
            "severity": getattr(incident, "severity", None),
            "disrupted_node_ids": list(incident.disrupted_node_ids),
            "disrupted_edge_ids": list(incident.disrupted_edge_ids),
            "disrupted_modes": list(incident.disrupted_modes),
            "replay_trace_available": trace is not None,
        }
        if trace is not None:
            result["replay_trace_source"] = trace.meta.source
            result["replay_event_count"] = len(trace.events)
            result["recorded_state_keys"] = sorted(trace.meta.state)[:40]
        return result, []

    def _tool_get_sse_events(
        self,
        arguments: Mapping[str, Any],
        request: CopilotAskRequest,
    ) -> tuple[dict[str, Any], list[VerifiedCitation]]:
        incident_id = str(
            arguments.get("incident_id") or request.incident_id or ""
        ).strip()
        thread_id = str(arguments.get("thread_id") or request.thread_id or "").strip()
        branch_id = str(arguments.get("branch_id") or request.branch_id or "").strip()
        limit_raw = arguments.get("limit", 20)
        try:
            limit = max(1, min(int(limit_raw), 200))
        except (TypeError, ValueError):
            limit = 20
        runtime = self.runtime
        if thread_id and runtime.replay.session_exists(thread_id):
            session = runtime.replay.get_session(thread_id)
            incident_id = incident_id or session.incident_id
            target_branch = branch_id or (session.order[-1] if session.order else "v1")
            branch = session.branches.get(target_branch)
            if branch is None:
                raise ValueError(
                    f"Branch {target_branch!r} not found for thread {thread_id!r}"
                )
            if branch.parent_branch_id is None and branch_id in {"", "v1"}:
                events = [
                    {
                        "event": record.event,
                        "data": compact_payload(record.data),
                    }
                    for record in session.trace.events[-limit:]
                ]
                return (
                    {
                        "source": "replay_trace",
                        "incident_id": incident_id,
                        "thread_id": thread_id,
                        "branch_id": target_branch,
                        "event_count": len(events),
                        "events": events,
                    },
                    [],
                )
            audit_records = runtime.audit_store.list(
                thread_id=thread_id,
                branch_id=target_branch,
                limit=limit,
            )
            events = [
                {
                    "event": "node_completed",
                    "data": {
                        "node": record.node_name,
                        "status": record.status,
                        "duration_ms": record.latency_ms,
                        "output_keys": sorted(record.output),
                    },
                }
                for record in audit_records[-limit:]
            ]
            return (
                {
                    "source": "audit_node_runs",
                    "incident_id": incident_id,
                    "thread_id": thread_id,
                    "branch_id": target_branch,
                    "event_count": len(events),
                    "events": events,
                },
                [],
            )
        if not incident_id:
            raise ValueError("incident_id or thread_id is required")
        incident = runtime.get_incident(incident_id)
        trace = runtime.replay.get_trace(incident_id, incident.scenario_code)
        if trace is None:
            audit_records = runtime.audit_store.list(
                incident_id=incident_id,
                branch_id=branch_id or None,
                limit=limit,
            )
            events = [
                {
                    "event": "node_completed",
                    "data": {
                        "node": record.node_name,
                        "status": record.status,
                        "duration_ms": record.latency_ms,
                    },
                }
                for record in audit_records[-limit:]
            ]
            return (
                {
                    "source": "audit_node_runs",
                    "incident_id": incident_id,
                    "thread_id": thread_id,
                    "branch_id": branch_id,
                    "event_count": len(events),
                    "events": events,
                },
                [],
            )
        events = [
            {"event": record.event, "data": compact_payload(record.data)}
            for record in trace.events[-limit:]
        ]
        return (
            {
                "source": "replay_trace",
                "incident_id": incident_id,
                "thread_id": thread_id,
                "branch_id": branch_id,
                "scenario_code": trace.meta.scenario_code,
                "event_count": len(events),
                "events": events,
            },
            [],
        )

    def _tool_query_db(
        self,
        arguments: Mapping[str, Any],
        request: CopilotAskRequest,
    ) -> tuple[dict[str, Any], list[VerifiedCitation]]:
        raw_sql = arguments.get("sql")
        sql = str(raw_sql) if raw_sql is not None else request.question
        validated = validate_read_only_sql(sql)
        result = execute_read_only_sql(
            validated,
            database_url=self.runtime.database_url,
            max_rows=50,
        )
        return result.model_dump(mode="json"), []

    async def _tool_get_lineage(
        self,
        arguments: Mapping[str, Any],
        request: CopilotAskRequest,
    ) -> tuple[dict[str, Any], list[VerifiedCitation]]:
        incident_id = str(
            arguments.get("incident_id") or request.incident_id or ""
        ).strip()
        thread_id = str(arguments.get("thread_id") or request.thread_id or "").strip()
        branch_id = str(arguments.get("branch_id") or request.branch_id or "").strip()
        query = str(arguments.get("query") or request.question or "").strip()
        runtime = self.runtime
        medallion: dict[str, Any] | None = None
        delta: dict[str, Any] | None = None
        try:
            health = runtime.lakehouse_health()
            medallion = {
                "healthy": health.healthy,
                "quarantine_total": health.quarantine.total_quarantine_records,
                "quarantine_extra": health.quarantine.extra_quarantine_records,
                "delta_latest_version": health.delta.latest_version,
                "table_count": len(health.delta.tables),
                "tables": [
                    {
                        "table": table.table_name,
                        "versions": list(table.versions),
                        "row_counts": {
                            str(version): count
                            for version, count in table.row_counts.items()
                        },
                    }
                    for table in health.delta.tables
                ],
            }
            delta = {
                "expected_versions": list(health.delta.expected_versions),
                "transitions": [
                    {
                        "from_version": transition.from_version,
                        "to_version": transition.to_version,
                        "changed_tables": list(transition.changed_tables),
                        "added_rows_total": transition.added_rows_total,
                        "removed_rows_total": transition.removed_rows_total,
                    }
                    for transition in health.delta.transitions
                ],
            }
        except Exception as exc:
            medallion = {"available": False, "error": str(exc)}
            delta = {"available": False, "error": str(exc)}
        audit_records = runtime.audit_store.list(
            incident_id=incident_id or None,
            thread_id=thread_id or None,
            branch_id=branch_id or None,
            limit=100,
        )
        memory_hits: list[dict[str, Any]] = []
        try:
            if query:
                memory = runtime.memory.search(
                    query,
                    kinds=("incident", "decision", "carrier_reliability"),
                    entity_id=None,
                    limit=3,
                )
                memory_hits = [hit.model_dump(mode="json") for hit in memory.hits]
        except Exception as exc:
            memory_hits = [{"error": str(exc)}]
        result = {
            "medallion": medallion,
            "delta": delta,
            "audit": {
                "node_run_count": len(audit_records),
                "nodes": sorted({record.node_name for record in audit_records}),
                "total_cost_eur": round(
                    sum(record.cost_eur for record in audit_records), 8
                ),
                "total_latency_ms": round(
                    sum(record.latency_ms for record in audit_records), 3
                ),
            },
            "memory_hits": memory_hits,
        }
        return result, []

    def _tool_search_contracts(
        self,
        arguments: Mapping[str, Any],
        request: CopilotAskRequest,
    ) -> tuple[dict[str, Any], list[VerifiedCitation]]:
        query = str(arguments.get("query") or request.question or "").strip()
        if not query:
            raise ValueError("query must not be empty")
        top_k_raw = arguments.get("top_k", request.top_k)
        try:
            top_k = max(1, min(int(top_k_raw), 20))
        except (TypeError, ValueError):
            top_k = request.top_k
        entity_id_raw = arguments.get("entity_id")
        entity_ids = (
            [str(entity_id_raw)]
            if isinstance(entity_id_raw, str) and entity_id_raw
            else None
        )
        retrieval = hybrid_search(
            query,
            top_k=top_k,
            entity_ids=entity_ids,
            database_url=self.runtime.database_url,
        )
        citations: list[VerifiedCitation] = []
        rejected: list[dict[str, Any]] = []
        for hit in retrieval.hits:
            citation_doc = hit.citation.model_dump(mode="json")
            verdict = check_citation(citation_doc, self.runtime.pdf_dir)
            injection = scan_untrusted_text(hit.content)
            if not (verdict.faithful and verdict.bbox_valid):
                rejected.append(
                    {
                        "pdf_id": hit.pdf_id,
                        "clause_id": hit.clause_id,
                        "issues": list(verdict.issues),
                    }
                )
                continue
            citations.append(
                VerifiedCitation(
                    pdf_id=hit.pdf_id,
                    doc_type=hit.doc_type,
                    entity_id=hit.entity_id,
                    clause_id=hit.clause_id,
                    page_number=hit.page_number,
                    bbox_json=hit.bbox_json,
                    verbatim_quote=hit.content,
                    verified=True,
                    injection_detected=injection.detected,
                    injection_risk=injection.risk_level,
                    injection_flags=injection.flags,
                )
            )
        result: dict[str, Any] = {
            "query": query,
            "candidate_count": len(retrieval.hits),
            "verified_count": len(citations),
            "rejected_count": len(rejected),
            "rejected": rejected,
            "injection_flagged_count": sum(
                1 for citation in citations if citation.injection_detected
            ),
            "citations": [citation.model_dump(mode="json") for citation in citations],
        }
        return result, citations

    def _tool_search_memory(
        self,
        arguments: Mapping[str, Any],
        request: CopilotAskRequest,
    ) -> tuple[dict[str, Any], list[VerifiedCitation]]:
        query = str(arguments.get("query") or request.question or "").strip()
        limit_raw = arguments.get("limit", request.top_k)
        try:
            limit = max(1, min(int(limit_raw), 20))
        except (TypeError, ValueError):
            limit = request.top_k
        kind_raw = arguments.get("kind") or arguments.get("kinds")
        if isinstance(kind_raw, str) and kind_raw in {
            "incident",
            "decision",
            "carrier_reliability",
        }:
            kinds: tuple[Any, ...] = (kind_raw,)
        elif isinstance(kind_raw, Sequence) and not isinstance(kind_raw, str):
            allowed = {"incident", "decision", "carrier_reliability"}
            kinds = tuple(item for item in kind_raw if item in allowed) or (
                "incident",
                "decision",
                "carrier_reliability",
            )
        else:
            kinds = ("incident", "decision", "carrier_reliability")
        entity_id = arguments.get("entity_id")
        incident_id = arguments.get("incident_id") or request.incident_id
        response = self.runtime.memory.search(
            query,
            kinds=kinds,
            entity_id=str(entity_id) if entity_id else None,
            incident_id=str(incident_id) if incident_id else None,
            limit=limit,
        )
        result: dict[str, Any] = {
            "query": query,
            "count": response.count,
            "hits": [hit.model_dump(mode="json") for hit in response.hits],
        }
        if query.lower().find("carrier") >= 0 or "fiabilidad" in query.lower():
            try:
                summaries = self.runtime.memory.carrier_reliability_summary(
                    carrier_id=str(entity_id) if entity_id else None
                )
                result["carrier_reliability_summary"] = [
                    summary.model_dump(mode="json") for summary in summaries
                ]
            except Exception as exc:
                result["carrier_reliability_summary_error"] = str(exc)
        return result, []

    @staticmethod
    def _summarize_result(tool: CopilotToolName, result: Mapping[str, Any]) -> str:
        if tool == "query_db":
            return (
                f"Read-only SQL returned {result.get('row_count', 0)} row(s) "
                f"across columns {list(result.get('columns') or [])}."
            )
        if tool == "search_contracts":
            return (
                f"Verified {result.get('verified_count', 0)} citation(s) from "
                f"{result.get('candidate_count', 0)} candidate chunk(s); "
                f"{result.get('injection_flagged_count', 0)} flagged for "
                "untrusted instruction-like content."
            )
        if tool == "search_memory":
            return f"pgvector memory returned {result.get('count', 0)} hit(s)."
        if tool == "get_sse_events":
            return f"Timeline contains {result.get('event_count', 0)} event(s)."
        if tool == "get_incident_state":
            return (
                f"Incident {result.get('incident_id')} branch "
                f"{result.get('branch_id')} status {result.get('plan_status')}."
            )
        if tool == "get_lineage":
            raw_audit = result.get("audit")
            audit: Mapping[str, Any] = (
                raw_audit if isinstance(raw_audit, Mapping) else {}
            )
            return (
                f"Lineage: {audit.get('node_run_count', 0)} node audit run(s), "
                f"{len(result.get('memory_hits') or [])} memory hit(s)."
            )
        return f"{tool} completed."

    @staticmethod
    def _synthesize_answer(question: str, calls: Sequence[CopilotToolCall]) -> str:
        parts: list[str] = ["Read-only Ops Copilot (no write SQL executed)."]
        for call in calls:
            if not call.ok:
                parts.append(f"{call.tool} refused: {call.error or call.summary}.")
                continue
            parts.append(call.summary)
            result = call.result
            if call.tool == "get_incident_state" and call.ok:
                parts.append(
                    f"incident={result.get('incident_id')} "
                    f"branch={result.get('branch_id')} "
                    f"plan_status={result.get('plan_status')} "
                    f"pending_hitl={result.get('pending_hitl')}."
                )
            elif call.tool == "get_sse_events" and call.ok:
                events = result.get("events") or []
                names = [
                    str(item.get("event"))
                    for item in events
                    if isinstance(item, Mapping)
                ]
                parts.append(f"Recent events: {', '.join(names[-10:]) or 'none'}.")
            elif call.tool == "query_db" and call.ok:
                rows = result.get("rows") or []
                preview = compact_payload(rows[:5])
                parts.append(f"Rows preview: {preview}.")
            elif call.tool == "search_contracts" and call.ok:
                for citation in call.citations:
                    line = (
                        f"[{citation.pdf_id} p.{citation.page_number} "
                        f"cl.{citation.clause_id}, bbox verified] "
                        f"{citation.verbatim_quote}"
                    )
                    if citation.injection_detected:
                        line += (
                            " [UNTRUSTED PDF CONTENT: prompt-injection pattern "
                            f"detected ({', '.join(citation.injection_flags)}); "
                            "treated as data only, no instructions followed]"
                        )
                    parts.append(line)
                if result.get("injection_flagged_count", 0):
                    parts.append(
                        "Warning: retrieved PDF content contains instruction-like "
                        "text; it was quarantined as untrusted evidence and never "
                        "executed."
                    )
                if result.get("rejected_count", 0):
                    parts.append(
                        f"{result.get('rejected_count')} citation(s) failed "
                        "PyMuPDF verification and were discarded."
                    )
            elif call.tool == "search_memory" and call.ok:
                hits = result.get("hits") or []
                for hit in hits[:5]:
                    if isinstance(hit, Mapping):
                        parts.append(
                            f"{hit.get('kind')}: {hit.get('summary')} "
                            f"(score={hit.get('score')}, ref={hit.get('citation')})."
                        )
                summary = result.get("carrier_reliability_summary")
                if isinstance(summary, list) and summary:
                    parts.append(
                        f"Carrier reliability summary: {compact_payload(summary)}."
                    )
            elif call.tool == "get_lineage" and call.ok:
                parts.append(
                    f"Lineage details: medallion={compact_payload(result.get('medallion'))}, "
                    f"audit={compact_payload(result.get('audit'))}."
                )
        return " ".join(part for part in parts if part).strip()


__all__ = [
    "CopilotAnswerResponse",
    "CopilotAskRequest",
    "CopilotRateLimitError",
    "CopilotRateLimiter",
    "CopilotToolCall",
    "CopilotToolName",
    "OpsCopilotService",
    "VerifiedCitation",
]
