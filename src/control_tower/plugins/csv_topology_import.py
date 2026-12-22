"""CSV topology import plugin: proves the solver is not hardcoded to Iberia."""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from typing import Any, Literal, cast

from pydantic import Field, ValidationError, model_validator

from control_tower.domain.models import DomainEdge, DomainNode

from .protocol import (
    BasePlugin,
    PluginConfig,
    PluginExecutionError,
    PluginRequest,
    PluginResult,
)


class CsvTopologyConfig(PluginConfig):
    """CSV parsing limits and coordinate bounds for external topologies."""

    delimiter: str = ","
    max_rows: int = Field(default=5000, ge=1, le=100_000)
    min_latitude: float = Field(default=-90.0, ge=-90.0, le=90.0)
    max_latitude: float = Field(default=90.0, ge=-90.0, le=90.0)
    min_longitude: float = Field(default=-180.0, ge=-180.0, le=180.0)
    max_longitude: float = Field(default=180.0, ge=-180.0, le=180.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> CsvTopologyConfig:
        if len(self.delimiter) != 1:
            raise ValueError("delimiter must be a single character")
        if self.min_latitude >= self.max_latitude:
            raise ValueError("min_latitude must be below max_latitude")
        if self.min_longitude >= self.max_longitude:
            raise ValueError("min_longitude must be below max_longitude")
        return self


class CsvTopologyRequest(PluginRequest):
    """CSV document containing mixed ``node`` and ``edge`` records."""

    csv_text: str = Field(min_length=1)


class CsvTopologyResult(PluginResult):
    """Validated topology nodes and edges ready for the solver adapter."""

    plugin: Literal["csv_topology_import"] = "csv_topology_import"
    nodes: tuple[DomainNode, ...] = ()
    edges: tuple[DomainEdge, ...] = ()
    node_count: int = Field(ge=0)
    edge_count: int = Field(ge=0)


def _required(row: dict[str, str], field: str, row_number: int) -> str:
    value = (row.get(field) or "").strip()
    if not value:
        raise PluginExecutionError(
            f"row {row_number}: missing required field {field!r}"
        )
    return value


def _optional_float(
    row: dict[str, str],
    field: str,
    *,
    default: float | None,
    row_number: int,
) -> float | None:
    raw = (row.get(field) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise PluginExecutionError(
            f"row {row_number}: field {field!r} must be a number, got {raw!r}"
        ) from exc


def _required_float(row: dict[str, str], field: str, row_number: int) -> float:
    value = _optional_float(row, field, default=None, row_number=row_number)
    if value is None:
        raise PluginExecutionError(
            f"row {row_number}: missing required numeric field {field!r}"
        )
    return value


class CsvTopologyImportPlugin(BasePlugin):
    """Import an external multi-modal supply topology from CSV."""

    name: Literal["csv_topology_import"] = "csv_topology_import"
    version = "1.0.0"
    description = "Import external supply topology (nodes and edges) from CSV."
    config_model = CsvTopologyConfig
    request_model = CsvTopologyRequest
    result_model = CsvTopologyResult

    def validate_config(
        self, raw: Mapping[str, Any] | None = None
    ) -> CsvTopologyConfig:
        """Validate CSV plugin config into :class:`CsvTopologyConfig`."""
        return cast(CsvTopologyConfig, super().validate_config(raw))

    def execute(
        self,
        request: PluginRequest,
        config: PluginConfig | None = None,
    ) -> CsvTopologyResult:
        """Parse mixed node/edge CSV rows into validated domain models."""
        if not isinstance(request, CsvTopologyRequest):
            raise PluginExecutionError("csv_topology_import expects CsvTopologyRequest")
        resolved = self.resolve_config(config, CsvTopologyConfig)
        reader = csv.DictReader(
            io.StringIO(request.csv_text), delimiter=resolved.delimiter
        )
        if not reader.fieldnames or "record_type" not in reader.fieldnames:
            raise PluginExecutionError("CSV header must include a 'record_type' column")
        nodes: list[DomainNode] = []
        edges: list[DomainEdge] = []
        node_ids: set[str] = set()
        edge_ids: set[str] = set()
        rows_seen = 0
        try:
            for row_number, raw_row in enumerate(reader, start=2):
                row = {
                    key: (value or "").strip()
                    for key, value in raw_row.items()
                    if key is not None
                }
                if not any(row.values()):
                    continue
                rows_seen += 1
                if rows_seen > resolved.max_rows:
                    raise PluginExecutionError(
                        f"CSV exceeds max_rows={resolved.max_rows}"
                    )
                record_type = _required(row, "record_type", row_number).lower()
                if record_type == "node":
                    node = self._parse_node(row, row_number, resolved)
                    if node.node_id in node_ids:
                        raise PluginExecutionError(
                            f"row {row_number}: duplicate node_id {node.node_id!r}"
                        )
                    node_ids.add(node.node_id)
                    nodes.append(node)
                elif record_type == "edge":
                    edge = self._parse_edge(row, row_number)
                    if edge.edge_id in edge_ids:
                        raise PluginExecutionError(
                            f"row {row_number}: duplicate edge_id {edge.edge_id!r}"
                        )
                    edge_ids.add(edge.edge_id)
                    edges.append(edge)
                else:
                    raise PluginExecutionError(
                        f"row {row_number}: unknown record_type {record_type!r}"
                    )
        except csv.Error as exc:
            raise PluginExecutionError(f"invalid CSV: {exc}") from exc
        if not nodes:
            raise PluginExecutionError("CSV must contain at least one node")
        for edge in edges:
            if edge.source_node_id not in node_ids:
                raise PluginExecutionError(
                    f"edge {edge.edge_id!r} references unknown source node "
                    f"{edge.source_node_id!r}"
                )
            if edge.target_node_id not in node_ids:
                raise PluginExecutionError(
                    f"edge {edge.edge_id!r} references unknown target node "
                    f"{edge.target_node_id!r}"
                )
        return CsvTopologyResult(
            plugin=self.name,
            nodes=tuple(nodes),
            edges=tuple(edges),
            node_count=len(nodes),
            edge_count=len(edges),
            dry_run=True,
        )

    def _parse_node(
        self,
        row: dict[str, str],
        row_number: int,
        config: CsvTopologyConfig,
    ) -> DomainNode:
        node_type = _required(row, "node_type", row_number).lower()
        if node_type not in {"terminal", "hub", "customer"}:
            raise PluginExecutionError(
                f"row {row_number}: unsupported node_type {node_type!r}"
            )
        latitude = _required_float(row, "latitude", row_number)
        longitude = _required_float(row, "longitude", row_number)
        if not config.min_latitude <= latitude <= config.max_latitude:
            raise PluginExecutionError(
                f"row {row_number}: latitude {latitude} outside configured bounds"
            )
        if not config.min_longitude <= longitude <= config.max_longitude:
            raise PluginExecutionError(
                f"row {row_number}: longitude {longitude} outside configured bounds"
            )
        tier_raw = row.get("tier", "").strip().upper()
        tier = tier_raw or None
        if tier is not None and tier not in {"VIP", "STANDARD", "SPOT"}:
            raise PluginExecutionError(
                f"row {row_number}: unsupported customer tier {tier_raw!r}"
            )
        threshold_raw = row.get("stoppage_threshold_hours", "").strip()
        try:
            threshold = int(threshold_raw) if threshold_raw else 72
            node = DomainNode(
                node_id=_required(row, "node_id", row_number),
                node_type=node_type,  # type: ignore[arg-type]
                city=row.get("city", ""),
                province=row.get("province", ""),
                latitude=latitude,
                longitude=longitude,
                tier=tier,  # type: ignore[arg-type]
                sla_penalty_eur_per_hour=_optional_float(
                    row,
                    "sla_penalty_eur_per_hour",
                    default=0.0,
                    row_number=row_number,
                )
                or 0.0,
                stoppage_cliff_eur=_optional_float(
                    row,
                    "stoppage_cliff_eur",
                    default=0.0,
                    row_number=row_number,
                )
                or 0.0,
                stoppage_threshold_hours=threshold,
                served_sku_ids=tuple(
                    sku
                    for sku in (
                        part.strip()
                        for part in row.get("served_sku_ids", "").split("|")
                    )
                    if sku
                ),
            )
        except (ValidationError, ValueError) as exc:
            raise PluginExecutionError(
                f"row {row_number}: invalid node record: {exc}"
            ) from exc
        return node

    def _parse_edge(
        self,
        row: dict[str, str],
        row_number: int,
    ) -> DomainEdge:
        try:
            return DomainEdge(
                edge_id=_required(row, "edge_id", row_number),
                source_node_id=_required(row, "source_node_id", row_number),
                target_node_id=_required(row, "target_node_id", row_number),
                mode=_required(row, "mode", row_number).upper(),  # type: ignore[arg-type]
                distance_km=_required_float(row, "distance_km", row_number),
                transit_hours=_required_float(row, "transit_hours", row_number),
                capacity_t_per_day=_required_float(
                    row, "capacity_t_per_day", row_number
                ),
                cost_eur_per_tonne=_required_float(
                    row, "cost_eur_per_tonne", row_number
                ),
                co2_kg_per_tonne=_required_float(row, "co2_kg_per_tonne", row_number),
                min_lot_tonnes=_optional_float(
                    row, "min_lot_tonnes", default=None, row_number=row_number
                ),
            )
        except (ValidationError, ValueError) as exc:
            raise PluginExecutionError(
                f"row {row_number}: invalid edge record: {exc}"
            ) from exc
