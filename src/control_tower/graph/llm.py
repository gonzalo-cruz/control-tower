"""Thin OpenAI-compatible LLM adapter and deterministic ``FakeLLM`` (D4).

Default provider is DeepSeek (``deepseek-chat``), swappable via a single set of
environment variables (``LLM_PROVIDER``, ``LLM_BASE_URL``, ``LLM_MODEL``,
``LLM_API_KEY``). Every structured response is validated against a caller-supplied
Pydantic schema. ``FakeLLM`` keeps CI, Replay and tests strictly offline and
records every call for assertions.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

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


class LLMError(RuntimeError):
    """Raised when an LLM call fails or returns invalid structured output."""


class LLMMessage(BaseModel):
    """Single chat message passed to an OpenAI-compatible completion client."""

    model_config = _FROZEN

    role: str = Field(min_length=1)
    content: str


class LLMResponse(BaseModel):
    """Completion payload with token, latency and estimated cost telemetry."""

    model_config = _FROZEN

    content: str
    model: str
    provider: str
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    estimated_cost_eur: float = Field(default=0.0, ge=0.0)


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


def estimate_cost_eur(prompt_tokens: int, completion_tokens: int) -> float:
    """Return the estimated blended EUR cost for one completion."""
    return estimate_cost_breakdown_eur(prompt_tokens, completion_tokens)[2]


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


class OpenAICompatibleLLM:
    """Thin HTTP client for DeepSeek, OpenAI, vLLM or Databricks Model APIs."""

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Store adapter configuration and optional mockable ``httpx`` transport."""
        self._config = config
        self._timeout_seconds = timeout_seconds
        self._transport = transport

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
    ) -> LLMResponse:
        """Send one chat completion request via ``httpx``."""
        api_key = self._config.api_key
        if api_key is None:
            raise LLMError(
                f"LLM provider {self._config.provider!r} requires LLM_API_KEY"
            )
        normalized = _normalize_messages(messages)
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
            },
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
            record_llm_usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_eur=total_cost,
                input_cost_eur=input_cost,
                output_cost_eur=output_cost,
                latency_ms=latency_ms,
                model=model_name,
                provider=self._config.provider,
                span=span,
            )
            return LLMResponse(
                content=content,
                model=model_name,
                provider=self._config.provider,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
                estimated_cost_eur=total_cost,
            )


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
    ) -> LLMResponse:
        """Record the prompt and return the next deterministic completion."""
        _ = temperature
        normalized = _normalize_messages(messages)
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
            attributes={"model": self._model, "provider": self._provider},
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
            )


def resolve_llm_client(
    settings: Settings | None = None,
    *,
    fallback_to_fake: bool = False,
) -> LLMClient:
    """Resolve the configured OpenAI-compatible client, failing closed by default."""
    resolved = settings if settings is not None else Settings()
    adapter = resolved.llm_adapter
    if adapter.configured:
        return OpenAICompatibleLLM(adapter)
    if fallback_to_fake:
        logger.debug("No LLM_API_KEY configured; using deterministic FakeLLM")
        return FakeLLM()
    raise LLMError("LLM_API_KEY is required when fallback_to_fake=False")


__all__ = [
    "FakeLLM",
    "FakeLLMHandler",
    "LLMClient",
    "LLMError",
    "LLMMessage",
    "LLMResponse",
    "OpenAICompatibleLLM",
    "estimate_cost_breakdown_eur",
    "estimate_cost_eur",
    "generate_structured",
    "resolve_llm_client",
]
