"""Typed webhook event ingestion plugin for stochastic disruptions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, cast

from pydantic import Field

from control_tower.domain.events import (
    StochasticEvent,
    compute_events_sha256,
    verify_event_telemetry_proof,
)

from .protocol import (
    BasePlugin,
    PluginConfig,
    PluginExecutionError,
    PluginRequest,
    PluginResult,
)


class WebhookEventsConfig(PluginConfig):
    """Batch limits and proof verification policy for webhook ingestion."""

    max_events_per_batch: int = Field(default=50, ge=1, le=120)
    require_valid_telemetry_proof: bool = True


class WebhookEventsRequest(PluginRequest):
    """Typed event batch posted by an external webhook source."""

    source: str = Field(min_length=1)
    events: tuple[StochasticEvent, ...] = Field(min_length=1)


class WebhookEventsResult(PluginResult):
    """Deduplicated, proof-verified event batch receipt."""

    plugin: Literal["webhook_events"] = "webhook_events"
    source: str
    accepted_event_ids: tuple[str, ...] = ()
    duplicate_event_ids: tuple[str, ...] = ()
    rejected_event_ids: tuple[str, ...] = ()
    rejection_reasons: tuple[str, ...] = ()
    events_sha256: str = Field(min_length=64, max_length=64)


class WebhookEventsPlugin(BasePlugin):
    """Validate, verify and deduplicate typed webhook disruption events."""

    name: Literal["webhook_events"] = "webhook_events"
    version = "1.0.0"
    description = "Ingest typed stochastic disruption events from a webhook."
    config_model = WebhookEventsConfig
    request_model = WebhookEventsRequest
    result_model = WebhookEventsResult

    def validate_config(
        self, raw: Mapping[str, Any] | None = None
    ) -> WebhookEventsConfig:
        """Validate webhook plugin config into :class:`WebhookEventsConfig`."""
        return cast(WebhookEventsConfig, super().validate_config(raw))

    def execute(
        self,
        request: PluginRequest,
        config: PluginConfig | None = None,
    ) -> WebhookEventsResult:
        """Validate proof hashes and deduplicate events by ``event_id``."""
        if not isinstance(request, WebhookEventsRequest):
            raise PluginExecutionError("webhook_events expects WebhookEventsRequest")
        resolved = self.resolve_config(config, WebhookEventsConfig)
        if len(request.events) > resolved.max_events_per_batch:
            raise PluginExecutionError(
                f"batch has {len(request.events)} events, exceeds "
                f"max_events_per_batch={resolved.max_events_per_batch}"
            )
        accepted: list[StochasticEvent] = []
        accepted_ids: list[str] = []
        duplicate_ids: list[str] = []
        rejected_ids: list[str] = []
        rejection_reasons: list[str] = []
        seen: set[str] = set()
        for event in request.events:
            if event.event_id in seen:
                duplicate_ids.append(event.event_id)
                continue
            seen.add(event.event_id)
            if resolved.require_valid_telemetry_proof and not (
                verify_event_telemetry_proof(event)
            ):
                rejected_ids.append(event.event_id)
                rejection_reasons.append(
                    f"{event.event_id}: telemetry_proof_sha256 mismatch"
                )
                continue
            accepted.append(event)
            accepted_ids.append(event.event_id)
        return WebhookEventsResult(
            plugin=self.name,
            source=request.source,
            accepted_event_ids=tuple(accepted_ids),
            duplicate_event_ids=tuple(duplicate_ids),
            rejected_event_ids=tuple(rejected_ids),
            rejection_reasons=tuple(rejection_reasons),
            events_sha256=compute_events_sha256(accepted),
            dry_run=True,
        )
