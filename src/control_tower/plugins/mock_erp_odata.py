"""Mock ERP OData adapter plugin: typed reads plus HITL write proposals."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .protocol import (
    BasePlugin,
    PluginConfig,
    PluginExecutionError,
    PluginRequest,
    PluginResult,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

EntitySet = Literal["customers", "orders", "shipments", "allocations", "inventory"]
Scalar = str | int | float | bool | None


class MockErpODataConfig(PluginConfig):
    """Service root and optional JSON dataset path for the mock adapter."""

    service_root: str = "mock://erp/v1"
    dataset_path: Path | None = None
    default_page_size: int = Field(default=50, ge=1, le=1000)


class MockErpDataset(BaseModel):
    """In-memory OData-like dataset grouped by ERP entity set."""

    model_config = _FROZEN

    customers: tuple[dict[str, Scalar], ...] = ()
    orders: tuple[dict[str, Scalar], ...] = ()
    shipments: tuple[dict[str, Scalar], ...] = ()
    allocations: tuple[dict[str, Scalar], ...] = ()
    inventory: tuple[dict[str, Scalar], ...] = ()

    def rows_for(self, entity_set: EntitySet) -> tuple[dict[str, Scalar], ...]:
        """Return the immutable rows for one entity set."""
        if entity_set == "customers":
            return self.customers
        if entity_set == "orders":
            return self.orders
        if entity_set == "shipments":
            return self.shipments
        if entity_set == "allocations":
            return self.allocations
        return self.inventory


class MockErpODataRequest(PluginRequest):
    """Typed query or write-proposal request against the mock ERP adapter."""

    operation: Literal["query", "propose_write"]
    entity_set: EntitySet
    filter: dict[str, Scalar] = Field(default_factory=dict)
    top: int | None = Field(default=None, ge=1, le=1000)
    record: dict[str, Scalar] = Field(default_factory=dict)
    requested_by: str = "plugin"
    idempotency_key: str | None = None

    @model_validator(mode="after")
    def _validate_operation_payload(self) -> Self:
        if self.operation == "propose_write":
            if not self.record:
                raise ValueError("propose_write requires a non-empty record")
        elif self.record:
            raise ValueError("query must not carry a write record")
        if self.requested_by.strip() == "":
            raise ValueError("requested_by must not be blank")
        return self


class MockErpWriteProposal(BaseModel):
    """Deterministic dry-run ERP write proposal that always awaits HITL."""

    model_config = _FROZEN

    proposal_id: str
    entity_set: EntitySet
    operation: Literal["upsert"] = "upsert"
    record: dict[str, Scalar]
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: str
    requires_hitl: bool = True
    applied: bool = False


class MockErpODataResult(PluginResult):
    """Typed query rows or an unapplied write proposal."""

    plugin: Literal["mock_erp_odata"] = "mock_erp_odata"
    operation: Literal["query", "propose_write"]
    entity_set: EntitySet
    service_root: str
    rows: tuple[dict[str, Scalar], ...] = ()
    row_count: int = Field(ge=0)
    proposal: MockErpWriteProposal | None = None


def _canonical_json(payload: Any) -> str:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def _load_dataset(path: Path | None) -> MockErpDataset:
    if path is None:
        return MockErpDataset()
    expanded = path.expanduser()
    if not expanded.is_file():
        raise PluginExecutionError(f"dataset file not found: {expanded}")
    try:
        raw: Any = json.loads(expanded.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PluginExecutionError(f"invalid dataset JSON {expanded}: {exc}") from exc
    try:
        return MockErpDataset.model_validate(raw)
    except ValidationError as exc:
        raise PluginExecutionError(
            f"invalid mock ERP dataset {expanded}: {exc}"
        ) from exc


class MockErpODataPlugin(BasePlugin):
    """Read from a mock OData dataset and emit HITL-gated write proposals."""

    name: Literal["mock_erp_odata"] = "mock_erp_odata"
    version = "1.0.0"
    description = "Mock ERP OData adapter with typed reads and write proposals."
    config_model = MockErpODataConfig
    request_model = MockErpODataRequest
    result_model = MockErpODataResult

    def validate_config(
        self, raw: Mapping[str, Any] | None = None
    ) -> MockErpODataConfig:
        """Validate adapter config into :class:`MockErpODataConfig`."""
        return cast(MockErpODataConfig, super().validate_config(raw))

    def execute(
        self,
        request: PluginRequest,
        config: PluginConfig | None = None,
    ) -> MockErpODataResult:
        """Run a filtered read or produce a deterministic write proposal."""
        if not isinstance(request, MockErpODataRequest):
            raise PluginExecutionError("mock_erp_odata expects MockErpODataRequest")
        resolved = self.resolve_config(config, MockErpODataConfig)
        dataset = _load_dataset(resolved.dataset_path)
        if request.operation == "query":
            rows = tuple(
                row
                for row in dataset.rows_for(request.entity_set)
                if all(
                    key in row and row[key] == value
                    for key, value in request.filter.items()
                )
            )
            limit = request.top or resolved.default_page_size
            selected = rows[:limit]
            return MockErpODataResult(
                plugin=self.name,
                operation="query",
                entity_set=request.entity_set,
                service_root=resolved.service_root,
                rows=selected,
                row_count=len(selected),
                dry_run=True,
            )
        payload = {
            "entity_set": request.entity_set,
            "record": request.record,
            "requested_by": request.requested_by,
        }
        payload_sha256 = hashlib.sha256(
            _canonical_json(payload).encode("utf-8")
        ).hexdigest()
        proposal = MockErpWriteProposal(
            proposal_id=f"prop-{payload_sha256[:16]}",
            entity_set=request.entity_set,
            record=dict(request.record),
            payload_sha256=payload_sha256,
            idempotency_key=request.idempotency_key
            or f"mock-erp-{request.entity_set}-{payload_sha256[:16]}",
        )
        return MockErpODataResult(
            plugin=self.name,
            operation="propose_write",
            entity_set=request.entity_set,
            service_root=resolved.service_root,
            row_count=0,
            proposal=proposal,
            dry_run=True,
        )
