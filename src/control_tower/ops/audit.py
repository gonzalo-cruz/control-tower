"""Per-node replay/audit trail: input, output, cost, latency and prompt hash.

Every LangGraph node execution is captured through a context-scoped audit sink
wired in :mod:`control_tower.graph.tracing` and persisted to
``audit.node_runs``. Recorded Replay branches derive deterministic audit rows
from their normalized SSE events (latency from ``node_completed``, zero LLM
cost in Replay, deterministic prompt hash). The read API serves both sources
from one typed response.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_tower.db.postgres import connect

logger = logging.getLogger(__name__)

_FROZEN = ConfigDict(frozen=True, extra="forbid")
NodeAuditStatus = Literal["completed", "skipped", "interrupted", "failed"]

_SELECT_COLUMNS = (
    "run_id, incident_id, thread_id, branch_id, node_name, status, "
    "input_json, output_json, input_sha256, output_sha256, prompt_hash, "
    "cost_eur, latency_ms, llm_calls, cache_hits, fallback_used, role, "
    "subgraph, source, created_at"
)


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def canonical_sha256(payload: Any) -> str:
    """Return deterministic SHA-256 over canonical JSON-serializable data."""
    rendered = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _json_default(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes | bytearray):
        return bytes(value).hex()
    if isinstance(value, set | frozenset | tuple):
        return list(value)
    return str(value)


def compact_payload(
    value: Any,
    *,
    max_depth: int = 5,
    max_items: int = 20,
    max_string: int = 280,
) -> Any:
    """Return a bounded JSON-safe copy of ``value`` for audit storage."""
    return _compact(
        value, depth=0, max_depth=max_depth, max_items=max_items, max_string=max_string
    )


def _compact(
    value: Any,
    *,
    depth: int,
    max_depth: int,
    max_items: int,
    max_string: int,
) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        if len(value) <= max_string:
            return value
        return value[:max_string] + f"...<sha256:{canonical_sha256(value)[:16]}>"
    if isinstance(value, BaseModel):
        return _compact(
            value.model_dump(mode="json"),
            depth=depth,
            max_depth=max_depth,
            max_items=max_items,
            max_string=max_string,
        )
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        raw = bytes(value)
        return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    if isinstance(value, Mapping):
        if depth >= max_depth:
            return {"_digest": canonical_sha256(dict(value))[:32], "_truncated": True}
        return {
            str(key): _compact(
                item,
                depth=depth + 1,
                max_depth=max_depth,
                max_items=max_items,
                max_string=max_string,
            )
            for key, item in list(value.items())[:max_items]
        }
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        if depth >= max_depth:
            return {"_count": len(value), "_digest": canonical_sha256(list(value))[:32]}
        return [
            _compact(
                item,
                depth=depth + 1,
                max_depth=max_depth,
                max_items=max_items,
                max_string=max_string,
            )
            for item in list(value)[:max_items]
        ]
    return str(value)


class NodeAuditRecord(BaseModel):
    """One node execution audit record with cost, latency and prompt hash."""

    model_config = _FROZEN

    run_id: str = Field(min_length=1)
    incident_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    branch_id: str = Field(min_length=1)
    node_name: str = Field(min_length=1)
    status: NodeAuditStatus = "completed"
    input: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] = Field(default_factory=dict)
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    output_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    prompt_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    cost_eur: float = Field(default=0.0, ge=0.0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    llm_calls: int = Field(default=0, ge=0)
    cache_hits: int = Field(default=0, ge=0)
    fallback_used: bool = False
    role: str = ""
    subgraph: str = ""
    source: str = "live"
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))

    @field_validator("created_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)


class NodeAuditResponse(BaseModel):
    """Filtered per-node audit trail with aggregate cost/latency."""

    model_config = _FROZEN

    count: int = Field(ge=0)
    total_cost_eur: float = Field(ge=0.0)
    total_latency_ms: float = Field(ge=0.0)
    runs: tuple[NodeAuditRecord, ...] = ()


def build_node_audit_record(
    *,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    node_name: str,
    status: NodeAuditStatus,
    input_payload: Mapping[str, Any] | Any,
    output_payload: Mapping[str, Any] | Any,
    prompt_hash: str | None = None,
    cost_eur: float = 0.0,
    latency_ms: float = 0.0,
    llm_calls: int = 0,
    cache_hits: int = 0,
    fallback_used: bool = False,
    role: str = "",
    subgraph: str = "",
    source: str = "live",
    created_at: datetime | None = None,
) -> NodeAuditRecord:
    """Create a validated audit record with deterministic fallback hashes."""
    input_doc = (
        compact_payload(dict(input_payload))
        if isinstance(input_payload, Mapping)
        else {"value": compact_payload(input_payload)}
    )
    output_doc = (
        compact_payload(dict(output_payload))
        if isinstance(output_payload, Mapping)
        else {"value": compact_payload(output_payload)}
    )
    input_hash = canonical_sha256(input_payload)
    output_hash = canonical_sha256(output_payload)
    resolved_prompt_hash = (
        prompt_hash
        if prompt_hash and len(prompt_hash) == 64
        else canonical_sha256(
            {
                "node": node_name,
                "role": role,
                "subgraph": subgraph,
                "input_sha256": input_hash,
            }
        )
    )
    return NodeAuditRecord(
        run_id=uuid4().hex,
        incident_id=incident_id or "unknown",
        thread_id=thread_id or "unknown",
        branch_id=branch_id or "v1",
        node_name=node_name,
        status=status,
        input=input_doc if isinstance(input_doc, dict) else {"value": input_doc},
        output=output_doc if isinstance(output_doc, dict) else {"value": output_doc},
        input_sha256=input_hash,
        output_sha256=output_hash,
        prompt_hash=resolved_prompt_hash,
        cost_eur=max(0.0, float(cost_eur)),
        latency_ms=max(0.0, float(latency_ms)),
        llm_calls=max(0, int(llm_calls)),
        cache_hits=max(0, int(cache_hits)),
        fallback_used=bool(fallback_used),
        role=role,
        subgraph=subgraph,
        source=source,
        created_at=created_at or datetime.now(tz=UTC),
    )


def _event_name_and_data(event: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(event, BaseModel):
        payload = event.model_dump(mode="json")
        name = str(payload.get("event") or payload.get("kind") or "")
        data = (
            payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
        )
        return name, dict(data) if isinstance(data, Mapping) else {}
    if isinstance(event, Mapping):
        raw = dict(event)
        name = str(raw.get("event") or raw.get("kind") or "")
        data_raw = raw.get("data")
        if isinstance(data_raw, Mapping):
            return name, dict(data_raw)
        return name, raw
    return "", {}


def _output_keys_from_event(data: Mapping[str, Any]) -> list[str]:
    output_keys_raw = data.get("output_keys") or ()
    if not isinstance(output_keys_raw, Sequence) or isinstance(
        output_keys_raw, str | bytes
    ):
        return []
    return [str(item) for item in output_keys_raw if isinstance(item, str)]


def derive_records_from_sse(
    *,
    incident_id: str,
    thread_id: str,
    branch_id: str,
    state: Mapping[str, Any],
    events: Sequence[Any],
    source: str = "replay",
    cost_eur: float = 0.0,
) -> tuple[NodeAuditRecord, ...]:
    """Derive per-node audit records with progressive entry-state snapshots."""
    parsed_events: list[tuple[str, dict[str, Any]]] = [
        _event_name_and_data(event) for event in events
    ]
    produced_keys: set[str] = set()
    for name, data in parsed_events:
        if name == "node_completed":
            produced_keys.update(_output_keys_from_event(data))
    available_state: dict[str, Any] = {
        key: value for key, value in state.items() if key not in produced_keys
    }
    records: list[NodeAuditRecord] = []
    pending_inputs: dict[str, dict[str, Any]] = {}
    for name, data in parsed_events:
        node = data.get("node")
        if not isinstance(node, str) or not node:
            continue
        if name == "node_started":
            pending_inputs[node] = dict(available_state)
            continue
        if name != "node_completed":
            continue
        raw_status = str(data.get("status") or "completed")
        status: NodeAuditStatus = (
            cast(NodeAuditStatus, raw_status)
            if raw_status in {"completed", "skipped", "interrupted", "failed"}
            else "completed"
        )
        output_keys = _output_keys_from_event(data)
        output_values = {key: state.get(key) for key in output_keys if key in state}
        output_payload: dict[str, Any] = {
            "output_keys": output_keys,
            "values": output_values,
        }
        if "duration_ms" in data:
            output_payload["duration_ms"] = data["duration_ms"]
        input_payload = pending_inputs.pop(node, dict(available_state))
        for key in output_keys:
            if key in state:
                available_state[key] = state[key]
        latency_ms = float(data.get("duration_ms") or 0.0)
        prompt_hash = canonical_sha256(
            {
                "source": source,
                "node": node,
                "branch_id": branch_id,
                "incident_id": incident_id,
                "output_keys": output_keys,
            }
        )
        records.append(
            build_node_audit_record(
                incident_id=incident_id,
                thread_id=thread_id,
                branch_id=branch_id,
                node_name=node,
                status=status,
                input_payload=input_payload,
                output_payload=output_payload,
                prompt_hash=prompt_hash,
                cost_eur=cost_eur
                if node in {"impact_sql_agent", "legal_drafting"}
                else 0.0,
                latency_ms=latency_ms,
                source=source,
            )
        )
    return tuple(records)


class NodeAuditStore:
    """PostgreSQL-backed store for per-node audit records."""

    def __init__(self, database_url: str) -> None:
        """Bind the store to a PostgreSQL connection URL."""
        self.database_url = database_url

    def record(self, record: NodeAuditRecord) -> None:
        """Persist one node audit record (idempotent by ``run_id``)."""
        input_json = json.dumps(
            record.input, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        output_json = json.dumps(
            record.output, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        with connect(self.database_url) as conn:
            conn.execute(
                """
                INSERT INTO audit.node_runs (
                    run_id, incident_id, thread_id, branch_id, node_name, status,
                    input_json, output_json, input_sha256, output_sha256,
                    prompt_hash, cost_eur, latency_ms, llm_calls, cache_hits,
                    fallback_used, role, subgraph, source, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
                ON CONFLICT (run_id) DO NOTHING
                """,
                (
                    record.run_id,
                    record.incident_id,
                    record.thread_id,
                    record.branch_id,
                    record.node_name,
                    record.status,
                    input_json,
                    output_json,
                    record.input_sha256,
                    record.output_sha256,
                    record.prompt_hash,
                    record.cost_eur,
                    record.latency_ms,
                    record.llm_calls,
                    record.cache_hits,
                    record.fallback_used,
                    record.role,
                    record.subgraph,
                    record.source,
                    record.created_at,
                ),
            )

    def record_many(self, records: Sequence[NodeAuditRecord]) -> int:
        """Persist records idempotently and return the number attempted."""
        if not records:
            return 0
        input_docs = [
            json.dumps(
                record.input, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            for record in records
        ]
        output_docs = [
            json.dumps(
                record.output, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            for record in records
        ]
        with connect(self.database_url) as conn, conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO audit.node_runs (
                    run_id, incident_id, thread_id, branch_id, node_name, status,
                    input_json, output_json, input_sha256, output_sha256,
                    prompt_hash, cost_eur, latency_ms, llm_calls, cache_hits,
                    fallback_used, role, subgraph, source, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
                ON CONFLICT (run_id) DO NOTHING
                """,
                [
                    (
                        record.run_id,
                        record.incident_id,
                        record.thread_id,
                        record.branch_id,
                        record.node_name,
                        record.status,
                        input_docs[index],
                        output_docs[index],
                        record.input_sha256,
                        record.output_sha256,
                        record.prompt_hash,
                        record.cost_eur,
                        record.latency_ms,
                        record.llm_calls,
                        record.cache_hits,
                        record.fallback_used,
                        record.role,
                        record.subgraph,
                        record.source,
                        record.created_at,
                    )
                    for index, record in enumerate(records)
                ],
            )
        return len(records)

    def list(
        self,
        *,
        incident_id: str | None = None,
        thread_id: str | None = None,
        branch_id: str | None = None,
        node_name: str | None = None,
        source: str | None = None,
        limit: int = 200,
    ) -> tuple[NodeAuditRecord, ...]:
        """Return audit rows filtered by identity, newest-first bounded by limit."""
        clauses: list[str] = []
        params: list[Any] = []
        if incident_id:
            clauses.append("incident_id = %s")
            params.append(incident_id)
        if thread_id:
            clauses.append("thread_id = %s")
            params.append(thread_id)
        if branch_id:
            clauses.append("branch_id = %s")
            params.append(branch_id)
        if node_name:
            clauses.append("node_name = %s")
            params.append(node_name)
        if source:
            clauses.append("source = %s")
            params.append(source)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        resolved_limit = max(1, min(int(limit), 2000))
        params.append(resolved_limit)
        query = (
            f"SELECT {_SELECT_COLUMNS} FROM audit.node_runs{where} "  # noqa: S608
            "ORDER BY created_at DESC, run_id DESC LIMIT %s"
        )
        with connect(self.database_url) as conn:
            rows = conn.execute(query, params).fetchall()
        records: list[NodeAuditRecord] = []
        for row in rows:
            input_raw = row[6] if isinstance(row[6], Mapping) else {}
            output_raw = row[7] if isinstance(row[7], Mapping) else {}
            records.append(
                NodeAuditRecord(
                    run_id=str(row[0]),
                    incident_id=str(row[1]),
                    thread_id=str(row[2]),
                    branch_id=str(row[3]),
                    node_name=str(row[4]),
                    status=str(row[5]),  # type: ignore[arg-type]
                    input=dict(input_raw),
                    output=dict(output_raw),
                    input_sha256=str(row[8]),
                    output_sha256=str(row[9]),
                    prompt_hash=str(row[10]),
                    cost_eur=float(row[11]),
                    latency_ms=float(row[12]),
                    llm_calls=int(row[13]),
                    cache_hits=int(row[14]),
                    fallback_used=bool(row[15]),
                    role=str(row[16]),
                    subgraph=str(row[17]),
                    source=str(row[18]),
                    created_at=row[19],
                )
            )
        return tuple(records)


__all__ = [
    "NodeAuditRecord",
    "NodeAuditResponse",
    "NodeAuditStatus",
    "NodeAuditStore",
    "build_node_audit_record",
    "canonical_sha256",
    "compact_payload",
    "derive_records_from_sse",
]
