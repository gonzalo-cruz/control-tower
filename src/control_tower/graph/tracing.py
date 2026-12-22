"""MLflow 3 tracing instrumentation for the Control Tower graph (D7).

``mlflow.langchain.autolog()`` traces every LangGraph graph execution, node and
time-travel fork. On top of that automatic layer this module adds:

* one root ``WORKFLOW`` span per graph invocation named
  ``incident:{incident_id}:{branch_id}`` so ``v1``, ``fork-1`` and ``fork-2``
  are distinct navigable branches sharing ``session_id = thread_id``;
* per-node span attributes ``latency_ms``, ``prompt_tokens``,
  ``completion_tokens``, ``cost_eur``, ``branch_id`` and ``unlock_roi_eur``;
* leaf ``LLM`` spans with standard MLflow token-usage and cost attributes.

Tracing never breaks an incident run: when the configured MLflow tracking
server is unreachable the instrumentation degrades to a no-op.
"""

from __future__ import annotations

import hashlib
import logging
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from control_tower.config import Settings
from control_tower.ops.audit import NodeAuditRecord, build_node_audit_record

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.graph.state import CompiledStateGraph
    from mlflow.entities.span import LiveSpan

logger = logging.getLogger(__name__)

EXPERIMENT_NAME = "control-tower"
_HEALTH_TIMEOUT_SECONDS = 1.0
_DEFAULT_BRANCH_ID = "v1"

# Canonical 4-subgraph / 5-role topology + 0-EUR deterministic nodes (D24).
SUBGRAPH_NAMES: tuple[str, ...] = (
    "data_graph",
    "contracts_graph",
    "decision_graph",
    "action_graph",
)
COGNITIVE_ROLES: tuple[str, ...] = (
    "event_triage",
    "sql_impact",
    "contracts_contradiction",
    "independent_critic",
    "legal_drafting",
)
DETERMINISTIC_NODES: tuple[str, ...] = (
    "watchdog",
    "risk_monte_carlo",
    "recommendation_synthesizer",
    "post_mortem_pdf",
    "optimizer",
    "waiver_arbitrage",
    "intake",
    "evidence_join",
    "dry_run_diff",
    "hitl_approval",
    "erp_executor",
)
SUBGRAPH_FOR_NODE: dict[str, str] = {
    "event_triage": "data_graph",
    "impact_sql_agent": "data_graph",
    "contracts_rag_agent": "contracts_graph",
    "constraint_parser": "decision_graph",
    "optimizer": "decision_graph",
    "waiver_arbitrage": "decision_graph",
    "verifier_guardrail": "decision_graph",
    "recommendation_synthesizer": "decision_graph",
    "dry_run_diff": "action_graph",
    "legal_drafting": "action_graph",
    "hitl_approval": "action_graph",
    "erp_executor": "action_graph",
}
ROLE_FOR_NODE: dict[str, str] = {
    "event_triage": "event_triage",
    "impact_sql_agent": "sql_impact",
    "contracts_rag_agent": "contracts_contradiction",
    "verifier_guardrail": "independent_critic",
    "legal_drafting": "legal_drafting",
}

_CONFIG_LOCK = threading.Lock()
_CONFIGURED_URI: str | None = None
_TRACING_ENABLED = False


@dataclass(slots=True)
class _UsageAccumulator:
    """Token, EUR cost, cache and fallback totals for one node execution."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    input_cost_eur: float = 0.0
    output_cost_eur: float = 0.0
    cost_eur: float = 0.0
    llm_calls: int = 0
    cache_hits: int = 0
    fallback_count: int = 0
    fallback_reasons: list[str] = field(default_factory=list)
    prompt_hash: str | None = None

    def add(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        cost_eur: float,
        input_cost_eur: float,
        output_cost_eur: float,
        cache_hit: bool = False,
        fallback_used: bool = False,
        fallback_reason: str | None = None,
        prompt_hash: str | None = None,
    ) -> None:
        self.prompt_tokens += max(0, int(prompt_tokens))
        self.completion_tokens += max(0, int(completion_tokens))
        self.cost_eur += max(0.0, float(cost_eur))
        self.input_cost_eur += max(0.0, float(input_cost_eur))
        self.output_cost_eur += max(0.0, float(output_cost_eur))
        self.llm_calls += 1
        if cache_hit:
            self.cache_hits += 1
        if fallback_used:
            self.fallback_count += 1
            if fallback_reason and fallback_reason not in self.fallback_reasons:
                self.fallback_reasons.append(fallback_reason)
        if prompt_hash:
            if self.prompt_hash is None:
                self.prompt_hash = prompt_hash
            else:
                self.prompt_hash = hashlib.sha256(
                    f"{self.prompt_hash}:{prompt_hash}".encode()
                ).hexdigest()


@dataclass(slots=True)
class _SubgraphTracker:
    """Aggregated telemetry and MLflow span handle for one subgraph."""

    name: str
    span: LiveSpan | None
    started_at: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    input_cost_eur: float = 0.0
    output_cost_eur: float = 0.0
    cost_eur: float = 0.0
    llm_calls: int = 0
    cache_hits: int = 0
    fallback_count: int = 0
    fallback_reasons: list[str] = field(default_factory=list)
    nodes_executed: int = 0
    roles: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _InvocationTrace:
    """Mutable state of the active traced graph invocation (one branch run)."""

    span: LiveSpan | None
    incident_id: str = ""
    thread_id: str = ""
    branch_id: str = ""
    parent_branch_id: str = ""
    branch_kind: str = ""
    unlock_roi_eur: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    input_cost_eur: float = 0.0
    output_cost_eur: float = 0.0
    cost_eur: float = 0.0
    llm_calls: int = 0
    cache_hits: int = 0
    fallback_count: int = 0
    fallback_reasons: list[str] = field(default_factory=list)
    nodes_executed: int = 0
    outcome: str = "ok"
    lock: threading.Lock = field(default_factory=threading.Lock)
    subgraphs: dict[str, _SubgraphTracker] = field(default_factory=dict)


_ACTIVE_USAGE: ContextVar[_UsageAccumulator | None] = ContextVar(
    "ct_mlflow_usage", default=None
)
_ACTIVE_INVOCATION: ContextVar[_InvocationTrace | None] = ContextVar(
    "ct_mlflow_invocation", default=None
)
_ACTIVE_SUBGRAPH: ContextVar[str | None] = ContextVar(
    "ct_mlflow_subgraph", default=None
)
_ACTIVE_ROLE: ContextVar[str | None] = ContextVar("ct_mlflow_role", default=None)
_ACTIVE_NODE_AUDIT_SINK: ContextVar[Callable[[NodeAuditRecord], None] | None] = (
    ContextVar("ct_node_audit_sink", default=None)
)


@contextmanager
def node_audit_scope(
    sink: Callable[[NodeAuditRecord], None] | None,
) -> Iterator[None]:
    """Bind a per-node audit sink for the active graph invocation."""
    token = _ACTIVE_NODE_AUDIT_SINK.set(sink)
    try:
        yield
    finally:
        _ACTIVE_NODE_AUDIT_SINK.reset(token)


def _emit_node_audit(
    *,
    node_name: str,
    state: Mapping[str, Any],
    result: Any,
    status: str,
    latency_ms: float,
    accumulator: _UsageAccumulator,
    identity: Mapping[str, str],
    role: str | None,
    subgraph: str | None,
) -> None:
    sink = _ACTIVE_NODE_AUDIT_SINK.get()
    if sink is None:
        return
    invocation = _ACTIVE_INVOCATION.get()
    incident_id = identity.get("incident_id") or (
        invocation.incident_id if invocation is not None else ""
    )
    thread_id = identity.get("thread_id") or (
        invocation.thread_id if invocation is not None else ""
    )
    branch_id = identity.get("branch_id") or (
        invocation.branch_id if invocation is not None else ""
    )
    resolved_status = (
        status
        if status in {"completed", "skipped", "interrupted", "failed"}
        else "completed"
    )
    try:
        record = build_node_audit_record(
            incident_id=incident_id or "unknown",
            thread_id=thread_id or "unknown",
            branch_id=branch_id or _DEFAULT_BRANCH_ID,
            node_name=node_name,
            status=resolved_status,  # type: ignore[arg-type]
            input_payload=state,
            output_payload=result if isinstance(result, Mapping) else {},
            prompt_hash=accumulator.prompt_hash,
            cost_eur=accumulator.cost_eur,
            latency_ms=latency_ms,
            llm_calls=accumulator.llm_calls,
            cache_hits=accumulator.cache_hits,
            fallback_used=accumulator.fallback_count > 0,
            role=role or "",
            subgraph=subgraph or "",
            source="live",
        )
        sink(record)
    except Exception as exc:  # pragma: no cover - audit must never break runs
        logger.debug("Node audit sink failed for %s: %s", node_name, exc)


def is_mlflow_tracing_active() -> bool:
    """Return whether MLflow tracing is configured and enabled in this process."""
    return _TRACING_ENABLED


def _tracking_server_reachable(uri: str) -> bool:
    if not uri.startswith(("http://", "https://")):
        return True
    try:
        with httpx.Client(
            timeout=_HEALTH_TIMEOUT_SECONDS, follow_redirects=True
        ) as client:
            response = client.get(f"{uri.rstrip('/')}/health")
            return response.status_code < 400
    except httpx.HTTPError:
        return False


def configure_mlflow_tracing(
    settings: Settings | None = None,
    *,
    force: bool = False,
    autolog: bool = True,
) -> bool:
    """Configure MLflow 3 tracking/autolog for the configured tracking URI.

    Safe to call repeatedly: configuration is cached per tracking URI. If an
    HTTP tracking server is unreachable the instrumentation disables itself
    instead of blocking or failing incident execution.
    """
    global _CONFIGURED_URI, _TRACING_ENABLED
    resolved = settings if settings is not None else Settings()
    uri = resolved.mlflow_tracking_uri
    with _CONFIG_LOCK:
        if not force and uri == _CONFIGURED_URI:
            return _TRACING_ENABLED
        _CONFIGURED_URI = uri
        if not _tracking_server_reachable(uri):
            if _TRACING_ENABLED:
                try:
                    import mlflow

                    mlflow.langchain.autolog(disable=True)
                except Exception as exc:  # pragma: no cover - defensive tracing guard
                    logger.debug("Could not disable MLflow autolog: %s", exc)
            _TRACING_ENABLED = False
            logger.info(
                "MLflow tracking server unreachable at %s; tracing disabled", uri
            )
            return False
        try:
            import mlflow

            mlflow.set_tracking_uri(uri)
            mlflow.set_experiment(experiment_name=EXPERIMENT_NAME)
            if autolog:
                mlflow.langchain.autolog(silent=True, run_tracer_inline=True)
            else:
                mlflow.langchain.autolog(disable=True)
        except Exception as exc:
            _TRACING_ENABLED = False
            logger.warning("MLflow tracing setup failed at %s: %s", uri, exc)
            return False
        _TRACING_ENABLED = True
        logger.info("MLflow 3 tracing enabled at %s (%s)", uri, EXPERIMENT_NAME)
        return True


def _safe_set_attributes(span: LiveSpan | None, attributes: Mapping[str, Any]) -> None:
    if span is None:
        return
    for key, value in attributes.items():
        if value is None:
            continue
        try:
            span.set_attribute(str(key), value)
        except Exception as exc:  # pragma: no cover - defensive tracing guard
            logger.debug("MLflow span attribute %s failed: %s", key, exc)


def _usage_attributes(prompt_tokens: int, completion_tokens: int) -> dict[str, Any]:
    from mlflow.tracing.constant import SpanAttributeKey, TokenUsageKey

    return {
        SpanAttributeKey.CHAT_USAGE: {
            TokenUsageKey.INPUT_TOKENS: int(prompt_tokens),
            TokenUsageKey.OUTPUT_TOKENS: int(completion_tokens),
            TokenUsageKey.TOTAL_TOKENS: int(prompt_tokens + completion_tokens),
        },
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "total_tokens": int(prompt_tokens + completion_tokens),
    }


def _cost_attributes(
    input_cost_eur: float,
    output_cost_eur: float,
    total_cost_eur: float,
) -> dict[str, Any]:
    from mlflow.tracing.constant import CostKey, SpanAttributeKey

    return {
        SpanAttributeKey.LLM_COST: {
            CostKey.INPUT_COST: round(float(input_cost_eur), 8),
            CostKey.OUTPUT_COST: round(float(output_cost_eur), 8),
            CostKey.TOTAL_COST: round(float(total_cost_eur), 8),
        },
        "cost_eur": round(float(total_cost_eur), 8),
    }


def _current_span() -> LiveSpan | None:
    if not _TRACING_ENABLED:
        return None
    try:
        import mlflow

        return mlflow.get_current_active_span()
    except Exception as exc:  # pragma: no cover - defensive tracing guard
        logger.debug("MLflow active span lookup failed: %s", exc)
        return None


@contextmanager
def trace_llm_call(
    name: str,
    *,
    attributes: Mapping[str, Any] | None = None,
    role: str | None = None,
    subgraph: str | None = None,
    prompt_version: str | None = None,
) -> Iterator[LiveSpan | None]:
    """Open an ``LLM`` leaf span only when already inside a traced node."""
    if not _TRACING_ENABLED or _current_span() is None:
        yield None
        return
    try:
        import mlflow
        from mlflow.entities import SpanType

        span_cm = mlflow.start_span(name=name, span_type=SpanType.LLM)
        span = span_cm.__enter__()
    except Exception as exc:  # pragma: no cover - defensive tracing guard
        logger.debug("Could not start MLflow LLM span %s: %s", name, exc)
        yield None
        return
    merged_attrs: dict[str, Any] = dict(attributes or {})
    resolved_role = role or _ACTIVE_ROLE.get()
    resolved_subgraph = subgraph or _ACTIVE_SUBGRAPH.get()
    if resolved_role:
        merged_attrs.setdefault("role", resolved_role)
    if resolved_subgraph:
        merged_attrs.setdefault("subgraph", resolved_subgraph)
    if prompt_version:
        merged_attrs.setdefault("prompt_version", prompt_version)
    if merged_attrs:
        _safe_set_attributes(span, merged_attrs)
    try:
        yield span
    except BaseException:
        exc_info = sys.exc_info()
        try:
            span_cm.__exit__(*exc_info)
        except Exception as exc:  # pragma: no cover - defensive tracing guard
            logger.debug("Could not close MLflow LLM span %s: %s", name, exc)
        raise
    else:
        try:
            span_cm.__exit__(None, None, None)
        except Exception as exc:  # pragma: no cover - defensive tracing guard
            logger.debug("Could not close MLflow LLM span %s: %s", name, exc)


def record_llm_usage(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    cost_eur: float,
    input_cost_eur: float | None = None,
    output_cost_eur: float | None = None,
    latency_ms: float | None = None,
    model: str = "",
    provider: str = "",
    role: str | None = None,
    subgraph: str | None = None,
    prompt_version: str | None = None,
    cache_hit: bool = False,
    fallback_used: bool = False,
    fallback_reason: str | None = None,
    budget_guard_action: str | None = None,
    prompt_hash: str | None = None,
    span: LiveSpan | None = None,
) -> None:
    """Accumulate one LLM call's tokens, cost, cache and fallback telemetry."""
    resolved_input = float(input_cost_eur) if input_cost_eur is not None else 0.0
    resolved_output = (
        float(output_cost_eur)
        if output_cost_eur is not None
        else max(0.0, float(cost_eur) - resolved_input)
    )
    resolved_total = max(float(cost_eur), resolved_input + resolved_output)
    accumulator = _ACTIVE_USAGE.get()
    if accumulator is not None:
        accumulator.add(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_eur=resolved_total,
            input_cost_eur=resolved_input,
            output_cost_eur=resolved_output,
            cache_hit=cache_hit,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            prompt_hash=prompt_hash,
        )
    target = span if span is not None else _current_span()
    if target is None:
        return
    attrs: dict[str, Any] = {
        **_usage_attributes(prompt_tokens, completion_tokens),
        **_cost_attributes(resolved_input, resolved_output, resolved_total),
        "cache_hit": bool(cache_hit),
        "fallback_used": bool(fallback_used),
    }
    if fallback_reason:
        attrs["fallback_reason"] = fallback_reason
    if budget_guard_action:
        attrs["budget_guard_action"] = budget_guard_action
    resolved_role = role or _ACTIVE_ROLE.get()
    resolved_subgraph = subgraph or _ACTIVE_SUBGRAPH.get()
    if resolved_role:
        attrs["role"] = resolved_role
    if resolved_subgraph:
        attrs["subgraph"] = resolved_subgraph
    if prompt_version:
        attrs["prompt_version"] = prompt_version
    if latency_ms is not None:
        attrs["latency_ms"] = round(float(latency_ms), 3)
    if model or provider:
        from mlflow.tracing.constant import SpanAttributeKey

        if model:
            attrs[SpanAttributeKey.MODEL] = model
            attrs["model"] = model
        if provider:
            attrs[SpanAttributeKey.MODEL_PROVIDER] = provider
            attrs["provider"] = provider
    _safe_set_attributes(target, attrs)


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _roi_from_move(item: Any) -> float | None:
    if isinstance(item, Mapping):
        return _numeric(item.get("net_roi_eur"))
    return None


def compute_unlock_roi_eur(state: Mapping[str, Any]) -> float:
    """Resolve the branch's ``unlock_roi_eur`` from applied/available moves."""
    available = state.get("available_unlocks") or []
    proposed = state.get("unlock_moves") or []
    actions = state.get("unlock_actions") or []
    pools: list[Sequence[Any]] = []
    for raw_pool in (available, proposed):
        if isinstance(raw_pool, Sequence) and not isinstance(raw_pool, str | bytes):
            pools.append(list(raw_pool))

    if isinstance(actions, Sequence) and not isinstance(actions, str | bytes):
        for action in actions:
            if not isinstance(action, Mapping):
                continue
            target_uid = action.get("unlock_id")
            target_cid = action.get("clause_id")
            for pool in pools:
                for item in pool:
                    if not isinstance(item, Mapping):
                        continue
                    matched = (target_uid and item.get("unlock_id") == target_uid) or (
                        target_cid and item.get("clause_id") == target_cid
                    )
                    if matched:
                        roi = _roi_from_move(item)
                        if roi is not None:
                            return round(roi, 2)

    values = [
        roi
        for pool in pools
        for item in pool
        if (roi := _roi_from_move(item)) is not None
    ]
    if not values:
        return 0.0
    return round(max(values), 2)


def _state_identity(state: Mapping[str, Any]) -> dict[str, str]:
    incident_payload = state.get("incident")
    incident_id = state.get("incident_id")
    if not isinstance(incident_id, str) and isinstance(incident_payload, Mapping):
        candidate = incident_payload.get("incident_id")
        if isinstance(candidate, str):
            incident_id = candidate

    def _text(key: str) -> str:
        value = state.get(key)
        return value if isinstance(value, str) else ""

    return {
        "incident_id": incident_id if isinstance(incident_id, str) else "",
        "thread_id": _text("thread_id"),
        "branch_id": _text("branch_id") or _DEFAULT_BRANCH_ID,
        "parent_branch_id": _text("parent_branch_id"),
        "branch_kind": _text("branch_kind") or "baseline",
    }


def _trace_tags(invocation: _InvocationTrace) -> dict[str, str]:
    tags = {
        "incident_id": invocation.incident_id,
        "thread_id": invocation.thread_id,
        "branch_id": invocation.branch_id or _DEFAULT_BRANCH_ID,
        "parent_branch_id": invocation.parent_branch_id,
        "branch_kind": invocation.branch_kind or "baseline",
        "unlock_roi_eur": f"{invocation.unlock_roi_eur:.2f}",
        "cost_eur": f"{invocation.cost_eur:.8f}",
        "cache_hits": str(invocation.cache_hits),
        "fallback_count": str(invocation.fallback_count),
    }
    if invocation.fallback_reasons:
        tags["fallback_reason"] = "; ".join(invocation.fallback_reasons)[:250]
    return {key: value for key, value in tags.items() if value}


def _update_trace_context(invocation: _InvocationTrace) -> None:
    if not _TRACING_ENABLED or invocation.span is None:
        return
    tags = _trace_tags(invocation)
    metadata = {
        key: (value[:250] if len(value) > 250 else value) for key, value in tags.items()
    }
    try:
        import mlflow

        mlflow.update_current_trace(
            tags=tags,
            metadata=metadata,
            session_id=invocation.thread_id or None,
        )
    except Exception as exc:  # pragma: no cover - defensive tracing guard
        logger.debug("MLflow trace tag update failed: %s", exc)


def _ensure_subgraph_tracker(
    invocation: _InvocationTrace,
    subgraph_name: str,
    identity: Mapping[str, str],
) -> _SubgraphTracker:
    with invocation.lock:
        existing = invocation.subgraphs.get(subgraph_name)
        if existing is not None:
            return existing
        span: LiveSpan | None = None
        if _TRACING_ENABLED and invocation.span is not None:
            try:
                from mlflow.entities import SpanType
                from mlflow.tracing.fluent import start_span_no_context

                span = start_span_no_context(
                    name=f"subgraph:{subgraph_name}",
                    span_type=SpanType.CHAIN,
                    parent_span=invocation.span,
                    attributes={
                        "subgraph": subgraph_name,
                        "incident_id": identity.get("incident_id", ""),
                        "thread_id": identity.get("thread_id", ""),
                        "branch_id": identity.get("branch_id", _DEFAULT_BRANCH_ID),
                    },
                )
            except Exception as exc:  # pragma: no cover - defensive tracing guard
                logger.debug(
                    "Could not start MLflow subgraph span %s: %s", subgraph_name, exc
                )
        tracker = _SubgraphTracker(
            name=subgraph_name,
            span=span,
            started_at=time.perf_counter(),
        )
        invocation.subgraphs[subgraph_name] = tracker
        return tracker


def _record_subgraph_node(
    invocation: _InvocationTrace,
    subgraph_name: str,
    role_name: str | None,
    accumulator: _UsageAccumulator,
    identity: Mapping[str, str],
) -> None:
    tracker = _ensure_subgraph_tracker(invocation, subgraph_name, identity)
    with invocation.lock:
        tracker.prompt_tokens += accumulator.prompt_tokens
        tracker.completion_tokens += accumulator.completion_tokens
        tracker.input_cost_eur += accumulator.input_cost_eur
        tracker.output_cost_eur += accumulator.output_cost_eur
        tracker.cost_eur += accumulator.cost_eur
        tracker.llm_calls += accumulator.llm_calls
        tracker.cache_hits += accumulator.cache_hits
        tracker.fallback_count += accumulator.fallback_count
        tracker.nodes_executed += 1
        if role_name and role_name not in tracker.roles:
            tracker.roles.append(role_name)
        for reason in accumulator.fallback_reasons:
            if reason not in tracker.fallback_reasons:
                tracker.fallback_reasons.append(reason)
        if tracker.span is not None:
            attrs: dict[str, Any] = {
                "subgraph": subgraph_name,
                "branch_id": identity.get("branch_id", _DEFAULT_BRANCH_ID),
                "incident_id": identity.get("incident_id", ""),
                "prompt_tokens": tracker.prompt_tokens,
                "completion_tokens": tracker.completion_tokens,
                "total_tokens": tracker.prompt_tokens + tracker.completion_tokens,
                "cost_eur": round(tracker.cost_eur, 8),
                "llm_calls": tracker.llm_calls,
                "cache_hits": tracker.cache_hits,
                "fallback_count": tracker.fallback_count,
                "nodes_executed": tracker.nodes_executed,
                "roles": ",".join(tracker.roles),
                **_usage_attributes(tracker.prompt_tokens, tracker.completion_tokens),
                **_cost_attributes(
                    tracker.input_cost_eur,
                    tracker.output_cost_eur,
                    tracker.cost_eur,
                ),
            }
            if tracker.fallback_reasons:
                attrs["fallback_reason"] = "; ".join(tracker.fallback_reasons)
            _safe_set_attributes(tracker.span, attrs)


def _close_subgraph_spans(invocation: _InvocationTrace) -> None:
    with invocation.lock:
        trackers = list(invocation.subgraphs.values())
    for tracker in trackers:
        if tracker.span is None:
            continue
        latency_ms = round((time.perf_counter() - tracker.started_at) * 1000.0, 3)
        attrs: dict[str, Any] = {
            "subgraph": tracker.name,
            "latency_ms": latency_ms,
            "prompt_tokens": tracker.prompt_tokens,
            "completion_tokens": tracker.completion_tokens,
            "total_tokens": tracker.prompt_tokens + tracker.completion_tokens,
            "cost_eur": round(tracker.cost_eur, 8),
            "llm_calls": tracker.llm_calls,
            "cache_hits": tracker.cache_hits,
            "fallback_count": tracker.fallback_count,
            "nodes_executed": tracker.nodes_executed,
            "roles": ",".join(tracker.roles),
        }
        if tracker.fallback_reasons:
            attrs["fallback_reason"] = "; ".join(tracker.fallback_reasons)
        _safe_set_attributes(tracker.span, attrs)
        with suppress(Exception):
            tracker.span.end()


def _refresh_invocation_root(invocation: _InvocationTrace) -> None:
    if invocation.span is None:
        return
    attrs: dict[str, Any] = {
        "incident_id": invocation.incident_id,
        "thread_id": invocation.thread_id,
        "branch_id": invocation.branch_id or _DEFAULT_BRANCH_ID,
        "parent_branch_id": invocation.parent_branch_id,
        "branch_kind": invocation.branch_kind or "baseline",
        "unlock_roi_eur": invocation.unlock_roi_eur,
        "prompt_tokens": invocation.prompt_tokens,
        "completion_tokens": invocation.completion_tokens,
        "total_tokens": invocation.prompt_tokens + invocation.completion_tokens,
        "cost_eur": round(invocation.cost_eur, 8),
        "llm_calls": invocation.llm_calls,
        "cache_hits": invocation.cache_hits,
        "fallback_count": invocation.fallback_count,
        "nodes_executed": invocation.nodes_executed,
    }
    if invocation.fallback_reasons:
        attrs["fallback_reason"] = "; ".join(invocation.fallback_reasons)
    _safe_set_attributes(invocation.span, attrs)
    _safe_set_attributes(
        invocation.span,
        {
            **_usage_attributes(invocation.prompt_tokens, invocation.completion_tokens),
            **_cost_attributes(
                invocation.input_cost_eur,
                invocation.output_cost_eur,
                invocation.cost_eur,
            ),
        },
    )


def _extract_result_fallback(
    node_name: str,
    result: Any,
) -> tuple[bool, str | None]:
    """Extract fallback telemetry surfaced by role/decision node payloads."""
    if not isinstance(result, Mapping):
        return False, None
    key_map = {
        "event_triage": "event_triage",
        "constraint_parser": "constraint_parse",
        "verifier_guardrail": "verifier_guardrail",
        "legal_drafting": "legal_draft",
        "impact_sql_agent": "sql_impact",
        "contracts_rag_agent": "contracts_rag",
    }
    state_key = key_map.get(node_name)
    if state_key is None:
        return False, None
    payload = result.get(state_key)
    if not isinstance(payload, Mapping):
        return False, None
    used = bool(payload.get("fallback_used"))
    raw_reason = payload.get("fallback_reason")
    reason = str(raw_reason) if isinstance(raw_reason, str) and raw_reason else None
    return used, reason


def _resolve_node_status(node_name: str, result: Any) -> str:
    """Resolve a node's reported execution status from its result log."""
    status = "completed"
    log = result.get("execution_log") if isinstance(result, Mapping) else None
    if isinstance(log, Sequence) and not isinstance(log, str | bytes):
        for event in reversed(log):
            if isinstance(event, Mapping) and event.get("node") == node_name:
                raw_status = event.get("status")
                if isinstance(raw_status, str) and raw_status:
                    status = raw_status
                break
    return status


def run_traced_node(
    node_name: str,
    state: Mapping[str, Any],
    execute: Callable[[], dict[str, Any]],
    *,
    subgraph: str | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    """Execute one LangGraph node inside its own annotated MLflow child span."""
    resolved_subgraph = subgraph or SUBGRAPH_FOR_NODE.get(node_name)
    resolved_role = role or ROLE_FOR_NODE.get(node_name)
    if not _TRACING_ENABLED:
        subgraph_token = _ACTIVE_SUBGRAPH.set(resolved_subgraph)
        role_token = _ACTIVE_ROLE.set(resolved_role)
        accumulator = _UsageAccumulator()
        usage_token = _ACTIVE_USAGE.set(accumulator)
        started = time.perf_counter()
        identity = _state_identity(state)
        try:
            result = execute()
        except BaseException:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            interrupted = "interrupt" in type(sys.exc_info()[1]).__name__.lower()
            _emit_node_audit(
                node_name=node_name,
                state=state,
                result={},
                status="interrupted" if interrupted else "failed",
                latency_ms=latency_ms,
                accumulator=accumulator,
                identity=identity,
                role=resolved_role,
                subgraph=resolved_subgraph,
            )
            raise
        else:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            _emit_node_audit(
                node_name=node_name,
                state=state,
                result=result,
                status=_resolve_node_status(node_name, result),
                latency_ms=latency_ms,
                accumulator=accumulator,
                identity=identity,
                role=resolved_role,
                subgraph=resolved_subgraph,
            )
            return result
        finally:
            _ACTIVE_USAGE.reset(usage_token)
            _ACTIVE_SUBGRAPH.reset(subgraph_token)
            _ACTIVE_ROLE.reset(role_token)
    span_cm: Any = None
    span: LiveSpan | None = None
    try:
        import mlflow
        from mlflow.entities import SpanType

        span_cm = mlflow.start_span(name=node_name, span_type=SpanType.CHAIN)
        span = span_cm.__enter__()
    except Exception as exc:  # pragma: no cover - defensive tracing guard
        logger.debug("Could not start MLflow node span %s: %s", node_name, exc)
        span_cm = None
        span = _current_span()
    invocation = _ACTIVE_INVOCATION.get()
    accumulator = _UsageAccumulator()
    usage_token = _ACTIVE_USAGE.set(accumulator)
    subgraph_token = _ACTIVE_SUBGRAPH.set(resolved_subgraph)
    role_token = _ACTIVE_ROLE.set(resolved_role)
    started = time.perf_counter()
    identity = _state_identity(state)
    if invocation is not None:
        with invocation.lock:
            for key, value in identity.items():
                if value:
                    setattr(invocation, key, value)
        if resolved_subgraph:
            _ensure_subgraph_tracker(invocation, resolved_subgraph, identity)
        _refresh_invocation_root(invocation)
    node_meta: dict[str, Any] = {
        "node": node_name,
        **identity,
        "unlock_roi_eur": compute_unlock_roi_eur(state),
    }
    if resolved_subgraph:
        node_meta["subgraph"] = resolved_subgraph
    if resolved_role:
        node_meta["role"] = resolved_role
    _safe_set_attributes(span, node_meta)
    with suppress(Exception):
        if span is not None:
            span.set_inputs(
                {
                    **identity,
                    "node": node_name,
                    "subgraph": resolved_subgraph,
                    "role": resolved_role,
                    "state_keys": sorted(str(key) for key in state),
                }
            )
    try:
        result = execute()
    except BaseException:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        interrupted = "interrupt" in type(sys.exc_info()[1]).__name__.lower()
        status = "interrupted" if interrupted else "failed"
        _emit_node_audit(
            node_name=node_name,
            state=state,
            result={},
            status=status,
            latency_ms=latency_ms,
            accumulator=accumulator,
            identity=identity,
            role=resolved_role,
            subgraph=resolved_subgraph,
        )
        attrs: dict[str, Any] = {
            "latency_ms": latency_ms,
            "prompt_tokens": accumulator.prompt_tokens,
            "completion_tokens": accumulator.completion_tokens,
            "total_tokens": accumulator.prompt_tokens + accumulator.completion_tokens,
            "cost_eur": round(accumulator.cost_eur, 8),
            "cache_hits": accumulator.cache_hits,
            "fallback_count": accumulator.fallback_count,
            "status": status,
            **identity,
        }
        if resolved_subgraph:
            attrs["subgraph"] = resolved_subgraph
        if resolved_role:
            attrs["role"] = resolved_role
        if accumulator.fallback_reasons:
            attrs["fallback_reason"] = "; ".join(accumulator.fallback_reasons)
        _safe_set_attributes(span, attrs)
        if invocation is not None:
            with invocation.lock:
                invocation.prompt_tokens += accumulator.prompt_tokens
                invocation.completion_tokens += accumulator.completion_tokens
                invocation.input_cost_eur += accumulator.input_cost_eur
                invocation.output_cost_eur += accumulator.output_cost_eur
                invocation.cost_eur += accumulator.cost_eur
                invocation.llm_calls += accumulator.llm_calls
                invocation.cache_hits += accumulator.cache_hits
                invocation.fallback_count += accumulator.fallback_count
                for reason in accumulator.fallback_reasons:
                    if reason not in invocation.fallback_reasons:
                        invocation.fallback_reasons.append(reason)
                invocation.nodes_executed += 1
                if interrupted:
                    invocation.outcome = "interrupted"
            if resolved_subgraph:
                _record_subgraph_node(
                    invocation, resolved_subgraph, resolved_role, accumulator, identity
                )
            _refresh_invocation_root(invocation)
            _update_trace_context(invocation)
        _ACTIVE_USAGE.reset(usage_token)
        _ACTIVE_SUBGRAPH.reset(subgraph_token)
        _ACTIVE_ROLE.reset(role_token)
        if span_cm is not None:
            with suppress(Exception):
                if interrupted:
                    # LangGraph interrupt() is normal HITL control flow; do not
                    # attach its large payload as an MLflow exception event.
                    span_cm.__exit__(None, None, None)
                else:
                    span_cm.__exit__(*sys.exc_info())
        raise
    latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
    merged: dict[str, Any] = dict(state)
    if isinstance(result, Mapping):
        merged.update(result)
    result_fallback, result_fallback_reason = _extract_result_fallback(
        node_name, result
    )
    if result_fallback and accumulator.fallback_count == 0:
        accumulator.fallback_count += 1
        if (
            result_fallback_reason
            and result_fallback_reason not in accumulator.fallback_reasons
        ):
            accumulator.fallback_reasons.append(result_fallback_reason)
    status = _resolve_node_status(node_name, result)
    _emit_node_audit(
        node_name=node_name,
        state=state,
        result=result,
        status=status,
        latency_ms=latency_ms,
        accumulator=accumulator,
        identity=identity,
        role=resolved_role,
        subgraph=resolved_subgraph,
    )
    roi = compute_unlock_roi_eur(merged)
    attrs = {
        "node": node_name,
        **identity,
        "latency_ms": latency_ms,
        "prompt_tokens": accumulator.prompt_tokens,
        "completion_tokens": accumulator.completion_tokens,
        "total_tokens": accumulator.prompt_tokens + accumulator.completion_tokens,
        "cost_eur": round(accumulator.cost_eur, 8),
        "llm_calls": accumulator.llm_calls,
        "cache_hits": accumulator.cache_hits,
        "fallback_count": accumulator.fallback_count,
        "fallback_used": accumulator.fallback_count > 0,
        "unlock_roi_eur": roi,
        "status": status,
    }
    if resolved_subgraph:
        attrs["subgraph"] = resolved_subgraph
    if resolved_role:
        attrs["role"] = resolved_role
    if accumulator.fallback_reasons:
        attrs["fallback_reason"] = "; ".join(accumulator.fallback_reasons)
    _safe_set_attributes(span, attrs)
    with suppress(Exception):
        if span is not None:
            span.set_outputs(
                {
                    "node": node_name,
                    "subgraph": resolved_subgraph,
                    "role": resolved_role,
                    "status": status,
                    "updated_keys": sorted(str(key) for key in result)
                    if isinstance(result, Mapping)
                    else [],
                    "latency_ms": latency_ms,
                    "cost_eur": round(accumulator.cost_eur, 8),
                    "cache_hits": accumulator.cache_hits,
                    "fallback_count": accumulator.fallback_count,
                    "unlock_roi_eur": roi,
                }
            )
    if invocation is not None:
        with invocation.lock:
            for key, value in _state_identity(merged).items():
                if value:
                    setattr(invocation, key, value)
            invocation.prompt_tokens += accumulator.prompt_tokens
            invocation.completion_tokens += accumulator.completion_tokens
            invocation.input_cost_eur += accumulator.input_cost_eur
            invocation.output_cost_eur += accumulator.output_cost_eur
            invocation.cost_eur += accumulator.cost_eur
            invocation.llm_calls += accumulator.llm_calls
            invocation.cache_hits += accumulator.cache_hits
            invocation.fallback_count += accumulator.fallback_count
            for reason in accumulator.fallback_reasons:
                if reason not in invocation.fallback_reasons:
                    invocation.fallback_reasons.append(reason)
            invocation.nodes_executed += 1
            if roi > invocation.unlock_roi_eur:
                invocation.unlock_roi_eur = roi
        if resolved_subgraph:
            _record_subgraph_node(
                invocation, resolved_subgraph, resolved_role, accumulator, identity
            )
        _refresh_invocation_root(invocation)
        _update_trace_context(invocation)
    _ACTIVE_USAGE.reset(usage_token)
    _ACTIVE_SUBGRAPH.reset(subgraph_token)
    _ACTIVE_ROLE.reset(role_token)
    if span_cm is not None:
        with suppress(Exception):
            span_cm.__exit__(None, None, None)
    return result


@contextmanager
def _trace_graph_invocation(
    *,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    parent_branch_id: str = "",
    branch_kind: str = "baseline",
    unlock_roi_eur: float = 0.0,
) -> Iterator[_InvocationTrace | None]:
    if not _TRACING_ENABLED:
        yield None
        return
    resolved_branch = branch_id or "run"
    span_name = f"incident:{incident_id or 'unknown'}:{resolved_branch}"
    try:
        import mlflow
        from mlflow.entities import SpanType

        span_cm = mlflow.start_span(
            name=span_name,
            span_type=SpanType.WORKFLOW,
            attributes={
                "incident_id": incident_id,
                "thread_id": thread_id,
                "branch_id": resolved_branch,
                "parent_branch_id": parent_branch_id,
                "branch_kind": branch_kind or "baseline",
                "unlock_roi_eur": unlock_roi_eur,
            },
        )
        span = span_cm.__enter__()
    except Exception as exc:  # pragma: no cover - defensive tracing guard
        logger.debug("Could not start MLflow graph span %s: %s", span_name, exc)
        yield None
        return
    invocation = _InvocationTrace(
        span=span,
        incident_id=incident_id,
        thread_id=thread_id,
        branch_id=resolved_branch,
        parent_branch_id=parent_branch_id,
        branch_kind=branch_kind or "baseline",
        unlock_roi_eur=unlock_roi_eur,
    )
    with suppress(Exception):
        span.set_inputs(
            {
                "incident_id": incident_id,
                "thread_id": thread_id,
                "branch_id": resolved_branch,
                "parent_branch_id": parent_branch_id,
            }
        )
    token = _ACTIVE_INVOCATION.set(invocation)
    _update_trace_context(invocation)
    started = time.perf_counter()
    try:
        yield invocation
    finally:
        _close_subgraph_spans(invocation)
        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        invocation.outcome = invocation.outcome or "ok"
        _safe_set_attributes(
            invocation.span,
            {"latency_ms": latency_ms, "status": invocation.outcome},
        )
        _refresh_invocation_root(invocation)
        _update_trace_context(invocation)
        with suppress(Exception):
            if invocation.span is not None:
                invocation.span.set_outputs(
                    {
                        "incident_id": invocation.incident_id,
                        "branch_id": invocation.branch_id,
                        "status": invocation.outcome,
                        "latency_ms": latency_ms,
                        "cost_eur": round(invocation.cost_eur, 8),
                        "unlock_roi_eur": invocation.unlock_roi_eur,
                    }
                )
        _ACTIVE_INVOCATION.reset(token)
        try:
            span_cm.__exit__(*sys.exc_info())
        except Exception as exc:  # pragma: no cover - defensive tracing guard
            logger.debug("Could not close MLflow graph span: %s", exc)


def _identity_from_payload(
    payload: Any,
    config: Mapping[str, Any] | None,
) -> dict[str, str]:
    identity = {
        "incident_id": "",
        "thread_id": "",
        "branch_id": "",
        "parent_branch_id": "",
        "branch_kind": "",
    }
    if isinstance(payload, Mapping):
        extracted = _state_identity(payload)
        for key, value in extracted.items():
            if value:
                identity[key] = value
    configurable = (config or {}).get("configurable")
    if isinstance(configurable, Mapping) and not identity["thread_id"]:
        thread_id = configurable.get("thread_id")
        if isinstance(thread_id, str):
            identity["thread_id"] = thread_id
    return identity


def _identity_from_state_values(values: Any) -> dict[str, str]:
    if not isinstance(values, Mapping):
        return {
            "incident_id": "",
            "thread_id": "",
            "branch_id": "",
            "parent_branch_id": "",
            "branch_kind": "",
        }
    return _state_identity(values)


class TracedGraph:
    """Duck-typed proxy adding an MLflow root span around graph invocations."""

    def __init__(
        self,
        graph: CompiledStateGraph[Any, Any, Any, Any],
        *,
        run_context_factory: Callable[[], Any] | None = None,
    ) -> None:
        """Wrap a compiled LangGraph while preserving its full public surface."""
        self._graph = graph
        self._run_context_factory = run_context_factory

    def _invoke_with_trace(
        self,
        method: Callable[..., Any],
        payload: Any,
        config: RunnableConfig | None,
        identity: Mapping[str, str],
        kwargs: Mapping[str, Any],
    ) -> Any:
        run_cm = (
            self._run_context_factory()
            if self._run_context_factory is not None
            else nullcontext()
        )
        with (
            run_cm,
            _trace_graph_invocation(
                incident_id=identity.get("incident_id", ""),
                thread_id=identity.get("thread_id", ""),
                branch_id=identity.get("branch_id", ""),
                parent_branch_id=identity.get("parent_branch_id", ""),
                branch_kind=identity.get("branch_kind", "baseline"),
            ) as invocation,
        ):
            result = method(payload, config, **kwargs)
            if invocation is not None:
                interrupted = isinstance(result, Mapping) and "__interrupt__" in result
                invocation.outcome = "interrupted" if interrupted else "ok"
            return result

    def _sync_identity(
        self, payload: Any, config: RunnableConfig | None
    ) -> dict[str, str]:
        identity = _identity_from_payload(payload, config)
        if config is not None and not all(
            identity.get(key) for key in ("incident_id", "branch_id")
        ):
            try:
                snapshot = self._graph.get_state(config)
                state_identity = _identity_from_state_values(snapshot.values)
                for key, value in state_identity.items():
                    if value and not identity.get(key):
                        identity[key] = value
            except Exception as exc:  # pragma: no cover - defensive tracing guard
                logger.debug("Could not inspect graph state for trace: %s", exc)
        return identity

    async def _async_identity(
        self, payload: Any, config: RunnableConfig | None
    ) -> dict[str, str]:
        identity = _identity_from_payload(payload, config)
        if config is not None and not all(
            identity.get(key) for key in ("incident_id", "branch_id")
        ):
            try:
                snapshot = await self._graph.aget_state(config)
                state_identity = _identity_from_state_values(snapshot.values)
                for key, value in state_identity.items():
                    if value and not identity.get(key):
                        identity[key] = value
            except Exception as exc:  # pragma: no cover - defensive tracing guard
                logger.debug("Could not inspect async graph state for trace: %s", exc)
        return identity

    def invoke(
        self,
        input: Any,
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> Any:
        """Invoke the graph inside an MLflow incident/branch root span."""
        identity = self._sync_identity(input, config)
        return self._invoke_with_trace(
            self._graph.invoke, input, config, identity, kwargs
        )

    async def ainvoke(
        self,
        input: Any,
        config: RunnableConfig | None = None,
        **kwargs: Any,
    ) -> Any:
        """Async invoke inside an MLflow incident/branch root span."""
        identity = await self._async_identity(input, config)
        run_cm = (
            self._run_context_factory()
            if self._run_context_factory is not None
            else nullcontext()
        )
        with (
            run_cm,
            _trace_graph_invocation(
                incident_id=identity.get("incident_id", ""),
                thread_id=identity.get("thread_id", ""),
                branch_id=identity.get("branch_id", ""),
                parent_branch_id=identity.get("parent_branch_id", ""),
                branch_kind=identity.get("branch_kind", "baseline"),
            ) as invocation,
        ):
            result = await self._graph.ainvoke(input, config, **kwargs)
            if invocation is not None:
                interrupted = isinstance(result, Mapping) and "__interrupt__" in result
                invocation.outcome = "interrupted" if interrupted else "ok"
            return result

    def __getattr__(self, name: str) -> Any:
        """Delegate compiled-graph attributes not overridden by the proxy."""
        return getattr(self._graph, name)


__all__ = [
    "COGNITIVE_ROLES",
    "DETERMINISTIC_NODES",
    "EXPERIMENT_NAME",
    "ROLE_FOR_NODE",
    "SUBGRAPH_FOR_NODE",
    "SUBGRAPH_NAMES",
    "TracedGraph",
    "compute_unlock_roi_eur",
    "configure_mlflow_tracing",
    "is_mlflow_tracing_active",
    "record_llm_usage",
    "run_traced_node",
    "trace_llm_call",
]
