"""Thin OpenAI-compatible LLM adapter, Budget Guard & content-addressed cache (D4, D24).

Default provider is DeepSeek (``deepseek-chat``), swappable via a single set of
environment variables (``LLM_PROVIDER``, ``LLM_BASE_URL``, ``LLM_MODEL``,
``LLM_API_KEY``). Every live call passes through:

1. Content-addressed cache keyed by ``(role, prompt_version, model, input_hash)``.
   Cache hits return ``estimated_cost_eur = 0.0`` with zero HTTP calls.
2. Budget Guard enforcing ``APP_MODE=replay`` (EUR 0.00), ``LLM_DISABLED=true``,
   ``LLM_MAX_CALLS_PER_RUN``, ``LLM_MAX_COST_PER_RUN_EUR`` (default ``0.05``)
   and ``LLM_DAILY_BUDGET_EUR`` (default ``1.00``). Breaches trigger explicit,
   MLflow-traced deterministic fallbacks with ``fallback_reason``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from control_tower.config import OpenAICompatibleConfig, Settings
from control_tower.graph.tracing import record_llm_usage, trace_llm_call

logger = logging.getLogger(__name__)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

# Approximate published USD/EUR blended pricing fallback for trace accounting
# when providers omit cost fields; never used for optimization math.
_DEFAULT_COST_EUR_PER_1K_INPUT = 0.00025
_DEFAULT_COST_EUR_PER_1K_OUTPUT = 0.0010

BudgetGuardAction = Literal["allow", "cache_hit", "fallback", "blocked"]

_DAILY_SPEND_LOCK = threading.Lock()
_DAILY_SPEND_EUR: dict[str, float] = {}


class LLMError(RuntimeError):
    """Raised when an LLM call fails or returns invalid structured output."""


class LLMBudgetBreachError(LLMError):
    """Raised when the Budget Guard blocks a live LLM call."""

    def __init__(self, reason: str, detail: str | None = None) -> None:
        """Store the canonical ``reason`` tag for tracing and deterministic fallback."""
        self.reason = reason
        super().__init__(detail or f"LLM budget guard blocked call: {reason}")


class LLMBudgetPolicy(BaseModel):
    """Immutable Budget Guard & cache policy attached to a run or client."""

    model_config = _FROZEN

    app_mode: Literal["replay", "live"] = "live"
    disabled: bool = False
    max_calls_per_run: int = Field(default=6, ge=0, le=1000)
    max_cost_per_run_eur: float = Field(default=0.05, ge=0.0, le=100.0)
    daily_budget_eur: float = Field(default=1.0, ge=0.0, le=1000.0)
    cache_enabled: bool = True
    cache_dir: Path = Path("data/cache/llm")

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> LLMBudgetPolicy:
        """Build a policy from validated application ``Settings``."""
        resolved = settings if settings is not None else Settings()
        return cls(
            app_mode=resolved.app_mode,
            disabled=resolved.llm_disabled,
            max_calls_per_run=resolved.llm_max_calls_per_run,
            max_cost_per_run_eur=resolved.llm_max_cost_per_run_eur,
            daily_budget_eur=resolved.llm_daily_budget_eur,
            cache_enabled=resolved.llm_cache_enabled,
            cache_dir=resolved.llm_cache_dir,
        )


def _utc_day_key(now: datetime | None = None) -> str:
    dt = now if now is not None else datetime.now(tz=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%d")


def get_daily_llm_spend_eur(day: str | None = None) -> float:
    """Return cumulative EUR spend tracked in-process for ``day`` (UTC)."""
    key = day or _utc_day_key()
    with _DAILY_SPEND_LOCK:
        return round(_DAILY_SPEND_EUR.get(key, 0.0), 8)


def record_daily_llm_spend_eur(cost_eur: float, *, day: str | None = None) -> float:
    """Add ``cost_eur`` to the process-wide UTC daily spend ledger."""
    key = day or _utc_day_key()
    with _DAILY_SPEND_LOCK:
        updated = _DAILY_SPEND_EUR.get(key, 0.0) + max(0.0, float(cost_eur))
        _DAILY_SPEND_EUR[key] = updated
        return round(updated, 8)


def reset_daily_llm_spend() -> None:
    """Clear the in-process daily spend ledger (intended for tests)."""
    with _DAILY_SPEND_LOCK:
        _DAILY_SPEND_EUR.clear()


class LLMMessage(BaseModel):
    """Single chat message passed to an OpenAI-compatible completion client."""

    model_config = _FROZEN

    role: str = Field(min_length=1)
    content: str


class LLMResponse(BaseModel):
    """Completion payload with token, latency, cost, cache and fallback telemetry."""

    model_config = _FROZEN

    content: str
    model: str
    provider: str
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    estimated_cost_eur: float = Field(default=0.0, ge=0.0)
    role: str = ""
    prompt_version: str = ""
    cache_hit: bool = False
    cache_key: str | None = None
    fallback_used: bool = False
    fallback_reason: str | None = None
    budget_guard_action: BudgetGuardAction = "allow"


class LLMRunBudget:
    """Thread-safe per-run Budget Guard accumulator bound via ``ContextVar``."""

    def __init__(self, policy: LLMBudgetPolicy) -> None:
        """Initialize counters under ``policy``."""
        self.policy = policy
        self._lock = threading.Lock()
        self.calls: int = 0
        self.cost_eur: float = 0.0
        self.cache_hits: int = 0
        self.fallback_count: int = 0
        self.fallback_reasons: list[str] = []

    def check_before_call(self, *, estimated_cost_eur: float = 0.0) -> str | None:
        """Return a breach reason string if a live call must be blocked, else ``None``."""
        if self.policy.app_mode == "replay":
            return "replay_mode_no_llm"
        if self.policy.disabled:
            return "llm_disabled"
        with self._lock:
            if self.calls >= self.policy.max_calls_per_run:
                return "max_calls_per_run_exceeded"
            projected_run = self.cost_eur + max(0.0, float(estimated_cost_eur))
            if self.cost_eur >= self.policy.max_cost_per_run_eur or (
                estimated_cost_eur > 0.0
                and projected_run > self.policy.max_cost_per_run_eur
            ):
                return "max_cost_per_run_exceeded"
        daily_spend = get_daily_llm_spend_eur()
        projected_daily = daily_spend + max(0.0, float(estimated_cost_eur))
        if daily_spend >= self.policy.daily_budget_eur or (
            estimated_cost_eur > 0.0 and projected_daily > self.policy.daily_budget_eur
        ):
            return "daily_budget_exceeded"
        return None

    def record_live_call(self, cost_eur: float) -> None:
        """Charge one completed live call against run and daily budgets."""
        cost = max(0.0, float(cost_eur))
        with self._lock:
            self.calls += 1
            self.cost_eur += cost
        record_daily_llm_spend_eur(cost)

    def record_cache_hit(self) -> None:
        """Increment the cache-hit counter without charging spend."""
        with self._lock:
            self.cache_hits += 1

    def record_fallback(self, reason: str) -> None:
        """Record a budget-guard or provider fallback event."""
        with self._lock:
            self.fallback_count += 1
            if reason and reason not in self.fallback_reasons:
                self.fallback_reasons.append(reason)


_ACTIVE_BUDGET: ContextVar[LLMRunBudget | None] = ContextVar(
    "ct_llm_run_budget", default=None
)


def get_active_llm_budget() -> LLMRunBudget | None:
    """Return the active run's :class:`LLMRunBudget`, if scoped."""
    return _ACTIVE_BUDGET.get()


@contextmanager
def llm_budget_scope(
    policy: LLMBudgetPolicy | Settings | None = None,
) -> Iterator[LLMRunBudget]:
    """Bind a fresh per-run :class:`LLMRunBudget` for the duration of a graph run."""
    resolved = (
        policy
        if isinstance(policy, LLMBudgetPolicy)
        else LLMBudgetPolicy.from_settings(policy)
    )
    budget = LLMRunBudget(resolved)
    token = _ACTIVE_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE_BUDGET.reset(token)


def compute_llm_input_hash(payload: Any) -> str:
    """Return SHA-256 hex digest of canonical JSON-serialized prompt input."""
    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_llm_cache_key(
    *,
    role: str,
    prompt_version: str,
    model: str,
    input_hash: str,
) -> str:
    """Return content-addressed cache key for ``(role, prompt_version, model, input_hash)``."""
    envelope = json.dumps(
        {
            "role": role,
            "prompt_version": prompt_version,
            "model": model,
            "input_hash": input_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(envelope.encode("utf-8")).hexdigest()


class ContentAddressedLLMCache:
    """Persistent atomic JSON cache keyed by ``(role, prompt_version, model, input_hash)``."""

    def __init__(self, cache_dir: Path) -> None:
        """Store cache directory path without creating it until first write."""
        self._cache_dir = cache_dir

    def _entry_path(self, cache_key: str) -> Path:
        safe = "".join(ch for ch in cache_key if ch.isalnum())
        if not safe:
            raise ValueError("Invalid empty LLM cache key")
        return self._cache_dir / f"{safe}.json"

    def get(self, cache_key: str) -> LLMResponse | None:
        """Load a cached :class:`LLMResponse` as a zero-cost hit, or ``None``."""
        path = self._entry_path(cache_key)
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            cached = LLMResponse.model_validate(raw)
        except (OSError, ValueError, ValidationError) as exc:
            logger.debug("LLM cache read failed for %s: %s", cache_key[:12], exc)
            return None
        return cached.model_copy(
            update={
                "estimated_cost_eur": 0.0,
                "latency_ms": 0.0,
                "cache_hit": True,
                "cache_key": cache_key,
                "fallback_used": False,
                "fallback_reason": None,
                "budget_guard_action": "cache_hit",
            }
        )

    def put(self, cache_key: str, response: LLMResponse) -> Path:
        """Atomically persist a live completion under ``cache_key``."""
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._entry_path(cache_key)
        payload = response.model_copy(
            update={
                "cache_key": cache_key,
                "cache_hit": False,
            }
        ).model_dump_json(indent=2)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self._cache_dir,
            prefix=f".{path.stem}-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
        tmp_path.replace(path)
        return path


def _resolve_effective_budget(
    explicit_policy: LLMBudgetPolicy | None,
) -> LLMRunBudget | None:
    active = _ACTIVE_BUDGET.get()
    if active is not None:
        return active
    if explicit_policy is not None:
        return LLMRunBudget(explicit_policy)
    return None


@runtime_checkable
class LLMClient(Protocol):
    """Minimal chat-completion interface shared by live and fake adapters."""

    @property
    def model(self) -> str:
        """Return the configured model identifier."""
        ...

    @property
    def provider(self) -> str:
        """Return the configured provider identifier."""
        ...

    def complete(
        self,
        messages: Sequence[Mapping[str, str] | LLMMessage],
        *,
        temperature: float = 0.0,
        response_format_json: bool = False,
    ) -> LLMResponse:
        """Execute a single chat completion and return text + telemetry."""
        ...


def _normalize_messages(
    messages: Sequence[Mapping[str, str] | LLMMessage],
) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    for message in messages:
        if isinstance(message, LLMMessage):
            normalized.append({"role": message.role, "content": message.content})
        else:
            role = message.get("role", "")
            content = message.get("content", "")
            if not role:
                raise LLMError("Chat message is missing a non-empty 'role'")
            normalized.append({"role": str(role), "content": str(content)})
    if not normalized:
        raise LLMError("Chat completion requires at least one message")
    return normalized


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def estimate_cost_breakdown_eur(
    prompt_tokens: int, completion_tokens: int
) -> tuple[float, float, float]:
    """Return ``(input_cost_eur, output_cost_eur, total_cost_eur)`` estimate."""
    input_cost = round(
        (prompt_tokens / 1000.0) * _DEFAULT_COST_EUR_PER_1K_INPUT,
        8,
    )
    output_cost = round(
        (completion_tokens / 1000.0) * _DEFAULT_COST_EUR_PER_1K_OUTPUT,
        8,
    )
    return input_cost, output_cost, round(input_cost + output_cost, 8)


def generate_structured[ModelT: BaseModel](
    client: LLMClient,
    messages: Sequence[Mapping[str, str] | LLMMessage],
    schema: type[ModelT],
    *,
    temperature: float = 0.0,
) -> tuple[ModelT, LLMResponse]:
    """Call ``client.complete`` and validate the JSON response against ``schema``."""
    response = client.complete(
        messages,
        temperature=temperature,
        response_format_json=True,
    )
    cleaned = _strip_json_fences(response.content)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise LLMError(
            f"LLM returned invalid JSON for {schema.__name__}: {exc}"
        ) from exc
    try:
        validated = schema.model_validate(parsed)
    except ValidationError as exc:
        raise LLMError(f"LLM JSON failed {schema.__name__} validation: {exc}") from exc
    return validated, response


def _record_fallback_span(
    *,
    span_name: str,
    model: str,
    provider: str,
    role: str,
    subgraph: str | None,
    prompt_version: str,
    reason: str,
    cache_key: str | None = None,
) -> None:
    attrs: dict[str, Any] = {
        "model": model,
        "provider": provider,
        "budget_guard_action": "fallback",
        "fallback_used": True,
        "fallback_reason": reason,
    }
    if cache_key:
        attrs["cache_key"] = cache_key
    with trace_llm_call(
        span_name,
        attributes=attrs,
        role=role or None,
        subgraph=subgraph,
        prompt_version=prompt_version or None,
    ) as span:
        record_llm_usage(
            prompt_tokens=0,
            completion_tokens=0,
            cost_eur=0.0,
            input_cost_eur=0.0,
            output_cost_eur=0.0,
            latency_ms=0.0,
            model=model,
            provider=provider,
            role=role or None,
            subgraph=subgraph,
            prompt_version=prompt_version or None,
            cache_hit=False,
            fallback_used=True,
            fallback_reason=reason,
            budget_guard_action="fallback",
            span=span,
        )


def check_live_call_budget(
    *,
    policy: LLMBudgetPolicy | None,
    model: str,
    provider: str,
    role: str = "",
    subgraph: str | None = None,
    prompt_version: str = "",
    estimated_cost_eur: float = 0.0,
    span_name: str = "llm.complete",
) -> str | None:
    """Evaluate active/explicit Budget Guard before a live call; return reason if blocked."""
    budget = _resolve_effective_budget(policy)
    if budget is None:
        return None
    reason = budget.check_before_call(estimated_cost_eur=estimated_cost_eur)
    if reason is None:
        return None
    budget.record_fallback(reason)
    _record_fallback_span(
        span_name=span_name,
        model=model,
        provider=provider,
        role=role,
        subgraph=subgraph,
        prompt_version=prompt_version,
        reason=reason,
    )
    return reason


class OpenAICompatibleLLM:
    """Thin HTTP client for DeepSeek, OpenAI, vLLM or Databricks Model APIs."""

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        budget_policy: LLMBudgetPolicy | None = None,
    ) -> None:
        """Store adapter configuration, optional mock transport, and budget policy."""
        self._config = config
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._budget_policy = budget_policy

    @property
    def model(self) -> str:
        """Return the configured model name."""
        return self._config.model

    @property
    def provider(self) -> str:
        """Return the configured provider name."""
        return self._config.provider

    def complete(
        self,
        messages: Sequence[Mapping[str, str] | LLMMessage],
        *,
        temperature: float = 0.0,
        response_format_json: bool = False,
        role: str = "generic",
        prompt_version: str = "v1",
        subgraph: str | None = None,
        fallback_fn: Callable[[], str] | None = None,
    ) -> LLMResponse:
        """Send one chat completion request guarded by cache and Budget Guard."""
        normalized = _normalize_messages(messages)
        prompt_hash = compute_llm_input_hash(normalized)
        budget = _resolve_effective_budget(self._budget_policy)
        policy = budget.policy if budget is not None else self._budget_policy

        input_hash = compute_llm_input_hash(
            {
                "messages": normalized,
                "temperature": temperature,
                "response_format_json": response_format_json,
            }
        )
        cache_key = compute_llm_cache_key(
            role=role,
            prompt_version=prompt_version,
            model=self._config.model,
            input_hash=input_hash,
        )
        cache: ContentAddressedLLMCache | None = (
            ContentAddressedLLMCache(policy.cache_dir)
            if policy is not None and policy.cache_enabled
            else None
        )

        if cache is not None:
            cached = cache.get(cache_key)
            if cached is not None:
                if budget is not None:
                    budget.record_cache_hit()
                with trace_llm_call(
                    "llm.complete",
                    attributes={
                        "model": cached.model,
                        "provider": cached.provider,
                        "cache_hit": True,
                        "cache_key": cache_key,
                        "budget_guard_action": "cache_hit",
                    },
                    role=role,
                    subgraph=subgraph,
                    prompt_version=prompt_version,
                ) as span:
                    record_llm_usage(
                        prompt_tokens=cached.prompt_tokens,
                        completion_tokens=cached.completion_tokens,
                        cost_eur=0.0,
                        input_cost_eur=0.0,
                        output_cost_eur=0.0,
                        latency_ms=0.0,
                        model=cached.model,
                        provider=cached.provider,
                        role=role,
                        subgraph=subgraph,
                        prompt_version=prompt_version,
                        cache_hit=True,
                        fallback_used=False,
                        budget_guard_action="cache_hit",
                        prompt_hash=prompt_hash,
                        span=span,
                    )
                return cached

        breach_reason = budget.check_before_call() if budget is not None else None
        if breach_reason is not None:
            if budget is not None:
                budget.record_fallback(breach_reason)
            _record_fallback_span(
                span_name="llm.complete",
                model=self._config.model,
                provider=self._config.provider,
                role=role,
                subgraph=subgraph,
                prompt_version=prompt_version,
                reason=breach_reason,
                cache_key=cache_key,
            )
            if fallback_fn is not None:
                return LLMResponse(
                    content=fallback_fn(),
                    model="deterministic-fallback",
                    provider="deterministic",
                    prompt_tokens=0,
                    completion_tokens=0,
                    latency_ms=0.0,
                    estimated_cost_eur=0.0,
                    role=role,
                    prompt_version=prompt_version,
                    cache_hit=False,
                    cache_key=cache_key,
                    fallback_used=True,
                    fallback_reason=breach_reason,
                    budget_guard_action="fallback",
                )
            raise LLMBudgetBreachError(breach_reason)

        api_key = self._config.api_key
        if api_key is None:
            raise LLMError(
                f"LLM provider {self._config.provider!r} requires LLM_API_KEY"
            )
        payload: dict[str, Any] = {
            "model": self._config.model,
            "temperature": temperature,
            "messages": normalized,
        }
        if response_format_json:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"
        started = time.perf_counter()
        with trace_llm_call(
            "llm.complete",
            attributes={
                "model": self._config.model,
                "provider": self._config.provider,
                "cache_hit": False,
                "cache_key": cache_key,
                "budget_guard_action": "allow",
            },
            role=role,
            subgraph=subgraph,
            prompt_version=prompt_version,
        ) as span:
            try:
                with httpx.Client(
                    timeout=self._timeout_seconds,
                    transport=self._transport,
                ) as client:
                    response = client.post(url, json=payload, headers=headers)
                    response.raise_for_status()
                    body = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise LLMError(f"LLM completion failed: {exc}") from exc
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            try:
                content = body["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMError(
                    "LLM response missing choices[0].message.content"
                ) from exc
            if not isinstance(content, str):
                raise LLMError("LLM response content must be a string")
            usage = body.get("usage") if isinstance(body, Mapping) else None
            prompt_tokens = (
                int(usage.get("prompt_tokens", 0)) if isinstance(usage, Mapping) else 0
            )
            completion_tokens = (
                int(usage.get("completion_tokens", 0))
                if isinstance(usage, Mapping)
                else 0
            )
            prompt_tokens = max(0, prompt_tokens)
            completion_tokens = max(0, completion_tokens)
            input_cost, output_cost, total_cost = estimate_cost_breakdown_eur(
                prompt_tokens, completion_tokens
            )
            model_name = str(body.get("model") or self._config.model)
            if budget is not None:
                budget.record_live_call(total_cost)
            record_llm_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_eur=total_cost,
                input_cost_eur=input_cost,
                output_cost_eur=output_cost,
                latency_ms=latency_ms,
                model=model_name,
                provider=self._config.provider,
                role=role,
                subgraph=subgraph,
                prompt_version=prompt_version,
                cache_hit=False,
                fallback_used=False,
                budget_guard_action="allow",
                prompt_hash=prompt_hash,
                span=span,
            )
            llm_response = LLMResponse(
                content=content,
                model=model_name,
                provider=self._config.provider,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
                estimated_cost_eur=total_cost,
                role=role,
                prompt_version=prompt_version,
                cache_hit=False,
                cache_key=cache_key,
                fallback_used=False,
                fallback_reason=None,
                budget_guard_action="allow",
            )
            if cache is not None:
                cache.put(cache_key, llm_response)
            return llm_response


FakeLLMHandler = Callable[[list[dict[str, str]], bool], str | Mapping[str, Any]]


class FakeLLM:
    """Deterministic offline LLM for CI, Replay and E2E tests.

    Records every call in ``self.calls`` so tests can assert exact call counts
    (for example proving zero extra LLM invocations after a Time-Travel fork).
    """

    def __init__(
        self,
        responses: Sequence[str | Mapping[str, Any]] | None = None,
        *,
        handler: FakeLLMHandler | None = None,
        default_response: str | Mapping[str, Any] = "{}",
        model: str = "fake-deepseek-chat",
        provider: str = "fake",
    ) -> None:
        """Initialize with scripted FIFO responses, a handler callable, or a default."""
        self._responses = list(responses) if responses is not None else []
        self._handler = handler
        self._default_response = default_response
        self._model = model
        self._provider = provider
        self.calls: list[list[dict[str, str]]] = []

    @property
    def model(self) -> str:
        """Return the fake model identifier."""
        return self._model

    @property
    def provider(self) -> str:
        """Return the fake provider identifier."""
        return self._provider

    @property
    def call_count(self) -> int:
        """Return how many completions have been executed."""
        return len(self.calls)

    def complete(
        self,
        messages: Sequence[Mapping[str, str] | LLMMessage],
        *,
        temperature: float = 0.0,
        response_format_json: bool = False,
        role: str = "generic",
        prompt_version: str = "v1",
        subgraph: str | None = None,
        fallback_fn: Callable[[], str] | None = None,
    ) -> LLMResponse:
        """Record the prompt and return the next deterministic completion."""
        _ = (temperature, fallback_fn)
        normalized = _normalize_messages(messages)
        prompt_hash = compute_llm_input_hash(normalized)
        self.calls.append(normalized)
        raw: str | Mapping[str, Any]
        if self._handler is not None:
            raw = self._handler(normalized, response_format_json)
        elif self._responses:
            raw = self._responses.pop(0)
        else:
            raw = self._default_response
        content = raw if isinstance(raw, str) else json.dumps(dict(raw), sort_keys=True)
        prompt_tokens = sum(len(item["content"].split()) for item in normalized)
        completion_tokens = len(content.split())
        with trace_llm_call(
            "llm.complete",
            attributes={
                "model": self._model,
                "provider": self._provider,
                "cache_hit": False,
                "budget_guard_action": "allow",
            },
            role=role,
            subgraph=subgraph,
            prompt_version=prompt_version,
        ) as span:
            record_llm_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_eur=0.0,
                input_cost_eur=0.0,
                output_cost_eur=0.0,
                latency_ms=0.2,
                model=self._model,
                provider=self._provider,
                role=role,
                subgraph=subgraph,
                prompt_version=prompt_version,
                cache_hit=False,
                fallback_used=False,
                budget_guard_action="allow",
                prompt_hash=prompt_hash,
                span=span,
            )
            return LLMResponse(
                content=content,
                model=self._model,
                provider=self._provider,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=0.2,
                estimated_cost_eur=0.0,
                role=role,
                prompt_version=prompt_version,
                cache_hit=False,
                fallback_used=False,
                budget_guard_action="allow",
            )


def resolve_llm_client(
    settings: Settings | None = None,
    *,
    fallback_to_fake: bool = False,
) -> LLMClient:
    """Resolve the configured OpenAI-compatible client, guarded by Budget Guard."""
    resolved = settings if settings is not None else Settings()
    adapter = resolved.llm_adapter
    if adapter.configured:
        return OpenAICompatibleLLM(
            adapter,
            budget_policy=LLMBudgetPolicy.from_settings(resolved),
        )
    if fallback_to_fake:
        logger.debug("No LLM_API_KEY configured; using deterministic FakeLLM")
        return FakeLLM()
    raise LLMError("LLM_API_KEY is required when fallback_to_fake=False")


__all__ = [
    "BudgetGuardAction",
    "ContentAddressedLLMCache",
    "FakeLLM",
    "FakeLLMHandler",
    "LLMBudgetBreachError",
    "LLMBudgetPolicy",
    "LLMClient",
    "LLMError",
    "LLMMessage",
    "LLMResponse",
    "LLMRunBudget",
    "OpenAICompatibleLLM",
    "check_live_call_budget",
    "compute_llm_cache_key",
    "compute_llm_input_hash",
    "estimate_cost_breakdown_eur",
    "generate_structured",
    "get_active_llm_budget",
    "get_daily_llm_spend_eur",
    "llm_budget_scope",
    "record_daily_llm_spend_eur",
    "reset_daily_llm_spend",
    "resolve_llm_client",
]
