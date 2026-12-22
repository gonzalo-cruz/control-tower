"""Structured ``pgvector`` incident memory for Ops Copilot (D25).

Three typed memory streams share deterministic 384-d embeddings over
``pgvector`` HNSW cosine indexes:

* past incident summaries (outcome, branch, scenario, metrics);
* accepted/rejected operator decisions with actor, notes and action payload;
* historical carrier reliability observations (on-time, delayed, disrupted).

Writes are internal service calls (HITL decisions, watchdog decisions, replay
baseline materialization); the public API only exposes read-only search and
carrier aggregation. Every query uses parameterized SQL and cosine distance.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_tower.db.postgres import connect
from control_tower.rag.embeddings import embed_text, embedding_literal

logger = logging.getLogger(__name__)

_FROZEN = ConfigDict(frozen=True, extra="forbid")
MemoryKind = Literal["incident", "decision", "carrier_reliability"]


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _json_dumps(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _memory_text(*parts: str) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip())


def _memory_id(prefix: str, payload: Mapping[str, Any]) -> str:
    digest = hashlib.sha256(_json_dumps(payload).encode("utf-8")).hexdigest()
    return f"{prefix}:{digest[:32]}"


class MemoryHit(BaseModel):
    """One pgvector memory match with structured payload and similarity score."""

    model_config = _FROZEN

    kind: MemoryKind
    record_id: str
    entity_id: str
    incident_id: str
    summary: str
    score: float = Field(ge=0.0, le=1.0)
    structured: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    citation: str

    @field_validator("created_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return _normalize_utc(value)


class MemorySearchResponse(BaseModel):
    """Deterministic pgvector memory search result envelope."""

    model_config = _FROZEN

    query: str
    count: int = Field(ge=0)
    hits: tuple[MemoryHit, ...] = ()


class MemorySearchRequest(BaseModel):
    """Read-only pgvector memory search request."""

    model_config = ConfigDict(extra="forbid")

    query: str = ""
    kinds: tuple[MemoryKind, ...] = (
        "incident",
        "decision",
        "carrier_reliability",
    )
    entity_id: str | None = None
    incident_id: str | None = None
    limit: int = Field(default=5, ge=1, le=50)


class CarrierReliabilitySummary(BaseModel):
    """Aggregated historical carrier reliability from ``memory`` records."""

    model_config = _FROZEN

    carrier_id: str
    mode: str = "ALL"
    observations: int = Field(ge=0)
    total_shipments: int = Field(ge=0)
    on_time_shipments: int = Field(ge=0)
    delayed_shipments: int = Field(ge=0)
    disrupted_shipments: int = Field(ge=0)
    mean_reliability_score: float = Field(ge=0.0, le=1.0)
    weighted_reliability_score: float = Field(ge=0.0, le=1.0)


class CarrierReliabilityResponse(BaseModel):
    """Aggregated carrier reliability rows."""

    model_config = _FROZEN

    count: int = Field(ge=0)
    carriers: tuple[CarrierReliabilitySummary, ...] = ()


class IncidentMemoryStore:
    """PostgreSQL + pgvector store for structured operational memory."""

    def __init__(self, database_url: str) -> None:
        """Bind the store to a PostgreSQL connection URL."""
        self.database_url = database_url

    def remember_incident(
        self,
        *,
        incident_id: str,
        thread_id: str,
        branch_id: str,
        outcome: str,
        summary: str,
        scenario_code: str = "",
        entity_id: str = "",
        payload: Mapping[str, Any] | None = None,
    ) -> MemoryHit:
        """Upsert one past-incident memory row with a pgvector embedding."""
        memory_id = _memory_id(
            "incident",
            {
                "incident_id": incident_id,
                "thread_id": thread_id,
                "branch_id": branch_id,
            },
        )
        payload_doc = dict(payload or {})
        text = _memory_text(
            f"incident {incident_id} scenario {scenario_code} branch {branch_id}",
            outcome,
            summary,
            _json_dumps(payload_doc)[:800],
        )
        vector = embedding_literal(embed_text(text))
        with connect(self.database_url) as conn:
            row = conn.execute(
                """
                INSERT INTO memory.incidents (
                    memory_id, incident_id, scenario_code, thread_id, branch_id,
                    entity_id, outcome, summary, payload_json, embedding
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::vector)
                ON CONFLICT (memory_id) DO UPDATE SET
                    scenario_code = EXCLUDED.scenario_code,
                    entity_id = EXCLUDED.entity_id,
                    outcome = EXCLUDED.outcome,
                    summary = EXCLUDED.summary,
                    payload_json = EXCLUDED.payload_json,
                    embedding = EXCLUDED.embedding,
                    created_at = now()
                RETURNING memory_id, incident_id, entity_id, summary, payload_json,
                          outcome, created_at
                """,
                (
                    memory_id,
                    incident_id,
                    scenario_code,
                    thread_id,
                    branch_id,
                    entity_id,
                    outcome,
                    summary,
                    _json_dumps(payload_doc),
                    vector,
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("INSERT memory.incidents returned no row")
        return MemoryHit(
            kind="incident",
            record_id=str(row[0]),
            incident_id=str(row[1]),
            entity_id=str(row[2]),
            summary=str(row[3]),
            score=1.0,
            structured={
                "outcome": str(row[5]),
                "payload": dict(row[4]) if isinstance(row[4], Mapping) else {},
            },
            created_at=row[6],
            citation=f"memory://incident/{row[0]}",
        )

    def remember_decision(
        self,
        *,
        incident_id: str,
        thread_id: str,
        branch_id: str,
        decision: Literal["APPROVED", "REJECTED"],
        actor: str,
        notes: str = "",
        entity_id: str = "",
        idempotency_key: str | None = None,
        summary: str | None = None,
        action: Mapping[str, Any] | None = None,
    ) -> MemoryHit:
        """Upsert one accepted/rejected operator decision memory row."""
        action_doc = dict(action or {})
        resolved_summary = summary or (
            f"{decision} decision on {incident_id} branch {branch_id} by {actor}"
            + (f": {notes}" if notes else "")
        )
        memory_id = _memory_id(
            "decision",
            {
                "incident_id": incident_id,
                "thread_id": thread_id,
                "branch_id": branch_id,
                "decision": decision,
                "idempotency_key": idempotency_key or "",
                "actor": actor,
                "summary": resolved_summary,
            },
        )
        text = _memory_text(
            f"decision {decision} incident {incident_id} branch {branch_id}",
            resolved_summary,
            notes,
            _json_dumps(action_doc)[:800],
        )
        vector = embedding_literal(embed_text(text))
        with connect(self.database_url) as conn:
            row = conn.execute(
                """
                INSERT INTO memory.decisions (
                    memory_id, incident_id, thread_id, branch_id, decision, actor,
                    entity_id, idempotency_key, summary, action_json, embedding
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s::jsonb, %s::vector
                )
                ON CONFLICT (memory_id) DO UPDATE SET
                    summary = EXCLUDED.summary,
                    action_json = EXCLUDED.action_json,
                    embedding = EXCLUDED.embedding,
                    created_at = now()
                RETURNING memory_id, incident_id, entity_id, summary, decision,
                          actor, created_at
                """,
                (
                    memory_id,
                    incident_id,
                    thread_id,
                    branch_id,
                    decision,
                    actor,
                    entity_id,
                    idempotency_key,
                    resolved_summary,
                    _json_dumps(action_doc),
                    vector,
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("INSERT memory.decisions returned no row")
        return MemoryHit(
            kind="decision",
            record_id=str(row[0]),
            incident_id=str(row[1]),
            entity_id=str(row[2]),
            summary=str(row[3]),
            score=1.0,
            structured={
                "decision": str(row[4]),
                "actor": str(row[5]),
                "action": action_doc,
            },
            created_at=row[6],
            citation=f"memory://decision/{row[0]}",
        )

    def remember_carrier_reliability(
        self,
        *,
        carrier_id: str,
        total_shipments: int,
        on_time_shipments: int,
        delayed_shipments: int = 0,
        disrupted_shipments: int = 0,
        reliability_score: float | None = None,
        carrier_name: str = "",
        mode: str = "ALL",
        incident_id: str = "",
        entity_id: str = "",
        summary: str | None = None,
        details: Mapping[str, Any] | None = None,
        observed_at: datetime | None = None,
    ) -> MemoryHit:
        """Store one structured carrier reliability observation."""
        if (
            total_shipments < 0
            or min(on_time_shipments, delayed_shipments, disrupted_shipments) < 0
        ):
            raise ValueError("carrier shipment counts must be non-negative")
        if (
            on_time_shipments + delayed_shipments + disrupted_shipments
            > total_shipments
        ):
            raise ValueError(
                "on_time + delayed + disrupted shipments exceed total_shipments"
            )
        computed_score = (
            float(reliability_score)
            if reliability_score is not None
            else (
                (on_time_shipments + 0.5 * delayed_shipments) / total_shipments
                if total_shipments > 0
                else 0.0
            )
        )
        computed_score = max(0.0, min(1.0, computed_score))
        observed = _normalize_utc(observed_at or datetime.now(tz=UTC))
        details_doc = dict(details or {})
        resolved_summary = summary or (
            f"carrier {carrier_id} reliability {computed_score:.2f} on mode {mode}: "
            f"{on_time_shipments}/{total_shipments} on time, "
            f"{delayed_shipments} delayed, {disrupted_shipments} disrupted"
        )
        memory_id = _memory_id(
            "carrier",
            {
                "carrier_id": carrier_id,
                "mode": mode,
                "incident_id": incident_id,
                "observed_at": observed.isoformat(),
                "counts": [
                    total_shipments,
                    on_time_shipments,
                    delayed_shipments,
                    disrupted_shipments,
                ],
            },
        )
        text = _memory_text(
            f"carrier {carrier_id} {carrier_name} mode {mode}",
            resolved_summary,
            _json_dumps(details_doc)[:800],
        )
        vector = embedding_literal(embed_text(text))
        with connect(self.database_url) as conn:
            row = conn.execute(
                """
                INSERT INTO memory.carrier_reliability (
                    memory_id, carrier_id, carrier_name, mode, incident_id,
                    entity_id, total_shipments, on_time_shipments,
                    delayed_shipments, disrupted_shipments, reliability_score,
                    summary, details_json, embedding, observed_at
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s::jsonb, %s::vector, %s
                )
                ON CONFLICT (memory_id) DO UPDATE SET
                    reliability_score = EXCLUDED.reliability_score,
                    summary = EXCLUDED.summary,
                    details_json = EXCLUDED.details_json,
                    embedding = EXCLUDED.embedding,
                    created_at = now()
                RETURNING memory_id, carrier_id, entity_id, summary,
                          reliability_score, observed_at
                """,
                (
                    memory_id,
                    carrier_id,
                    carrier_name,
                    mode,
                    incident_id,
                    entity_id or carrier_id,
                    total_shipments,
                    on_time_shipments,
                    delayed_shipments,
                    disrupted_shipments,
                    computed_score,
                    resolved_summary,
                    _json_dumps(details_doc),
                    vector,
                    observed,
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("INSERT memory.carrier_reliability returned no row")
        return MemoryHit(
            kind="carrier_reliability",
            record_id=str(row[0]),
            incident_id=incident_id,
            entity_id=str(row[2]),
            summary=str(row[3]),
            score=1.0,
            structured={
                "carrier_id": str(row[1]),
                "carrier_name": carrier_name,
                "mode": mode,
                "total_shipments": total_shipments,
                "on_time_shipments": on_time_shipments,
                "delayed_shipments": delayed_shipments,
                "disrupted_shipments": disrupted_shipments,
                "reliability_score": float(row[4]),
                "details": details_doc,
            },
            created_at=row[5],
            citation=f"memory://carrier/{row[0]}",
        )

    def search(
        self,
        query: str,
        *,
        kinds: Sequence[MemoryKind] = ("incident", "decision", "carrier_reliability"),
        entity_id: str | None = None,
        incident_id: str | None = None,
        limit: int = 5,
    ) -> MemorySearchResponse:
        """Search structured memory with pgvector cosine ranking."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        resolved_limit = max(1, min(limit, 50))
        requested = set(kinds)
        hits: list[MemoryHit] = []
        query_text = query.strip()
        vector = embedding_literal(embed_text(query_text)) if query_text else None
        with connect(self.database_url) as conn:
            if "incident" in requested:
                hits.extend(
                    self._search_incidents(
                        conn,
                        vector=vector,
                        query_text=query_text,
                        entity_id=entity_id,
                        incident_id=incident_id,
                        limit=resolved_limit,
                    )
                )
            if "decision" in requested:
                hits.extend(
                    self._search_decisions(
                        conn,
                        vector=vector,
                        query_text=query_text,
                        entity_id=entity_id,
                        incident_id=incident_id,
                        limit=resolved_limit,
                    )
                )
            if "carrier_reliability" in requested:
                hits.extend(
                    self._search_carriers(
                        conn,
                        vector=vector,
                        query_text=query_text,
                        entity_id=entity_id,
                        limit=resolved_limit,
                    )
                )
        kind_order = {
            "incident": 0,
            "decision": 1,
            "carrier_reliability": 2,
        }
        hits.sort(
            key=lambda hit: (
                -hit.score,
                kind_order[hit.kind],
                hit.record_id,
            )
        )
        selected = tuple(hits[:resolved_limit])
        return MemorySearchResponse(
            query=query,
            count=len(selected),
            hits=selected,
        )

    def _search_incidents(
        self,
        conn: Any,
        *,
        vector: str | None,
        query_text: str,
        entity_id: str | None,
        incident_id: str | None,
        limit: int,
    ) -> list[MemoryHit]:
        clauses: list[str] = []
        params: list[Any] = []
        if entity_id:
            clauses.append("entity_id = %s")
            params.append(entity_id)
        if incident_id:
            clauses.append("incident_id = %s")
            params.append(incident_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        if vector is not None:
            score_expr = "GREATEST(0.0, LEAST(1.0, 1 - (embedding <=> %s::vector)))"
            order = "embedding <=> %s::vector"
            params = [vector, *params, vector, limit]
        else:
            score_expr = "0.0"
            order = "created_at DESC"
            params = [*params, limit]
        query = (
            f"SELECT memory_id, incident_id, entity_id, summary, payload_json, "  # noqa: S608
            f"outcome, created_at, {score_expr} AS score "
            f"FROM memory.incidents{where} ORDER BY {order} LIMIT %s"
        )
        rows = conn.execute(query, params).fetchall()
        return [
            MemoryHit(
                kind="incident",
                record_id=str(row[0]),
                incident_id=str(row[1]),
                entity_id=str(row[2]),
                summary=str(row[3]),
                structured={
                    "outcome": str(row[5]),
                    "payload": dict(row[4]) if isinstance(row[4], Mapping) else {},
                },
                created_at=row[6],
                score=float(row[7]),
                citation=f"memory://incident/{row[0]}",
            )
            for row in rows
        ]

    def _search_decisions(
        self,
        conn: Any,
        *,
        vector: str | None,
        query_text: str,
        entity_id: str | None,
        incident_id: str | None,
        limit: int,
    ) -> list[MemoryHit]:
        clauses: list[str] = []
        params: list[Any] = []
        if entity_id:
            clauses.append("entity_id = %s")
            params.append(entity_id)
        if incident_id:
            clauses.append("incident_id = %s")
            params.append(incident_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        if vector is not None:
            score_expr = "GREATEST(0.0, LEAST(1.0, 1 - (embedding <=> %s::vector)))"
            order = "embedding <=> %s::vector"
            params = [vector, *params, vector, limit]
        else:
            score_expr = "0.0"
            order = "created_at DESC"
            params = [*params, limit]
        query = (
            f"SELECT memory_id, incident_id, entity_id, summary, action_json, "  # noqa: S608
            f"decision, actor, created_at, {score_expr} AS score "
            f"FROM memory.decisions{where} ORDER BY {order} LIMIT %s"
        )
        rows = conn.execute(query, params).fetchall()
        return [
            MemoryHit(
                kind="decision",
                record_id=str(row[0]),
                incident_id=str(row[1]),
                entity_id=str(row[2]),
                summary=str(row[3]),
                structured={
                    "decision": str(row[5]),
                    "actor": str(row[6]),
                    "action": dict(row[4]) if isinstance(row[4], Mapping) else {},
                },
                created_at=row[7],
                score=float(row[8]),
                citation=f"memory://decision/{row[0]}",
            )
            for row in rows
        ]

    def _search_carriers(
        self,
        conn: Any,
        *,
        vector: str | None,
        query_text: str,
        entity_id: str | None,
        limit: int,
    ) -> list[MemoryHit]:
        clauses: list[str] = []
        params: list[Any] = []
        if entity_id:
            clauses.append("(entity_id = %s OR carrier_id = %s)")
            params.extend([entity_id, entity_id])
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        if vector is not None:
            score_expr = "GREATEST(0.0, LEAST(1.0, 1 - (embedding <=> %s::vector)))"
            order = "embedding <=> %s::vector"
            params = [vector, *params, vector, limit]
        else:
            score_expr = "0.0"
            order = "observed_at DESC"
            params = [*params, limit]
        query = (
            f"SELECT memory_id, carrier_id, carrier_name, mode, incident_id, "  # noqa: S608
            f"summary, reliability_score, details_json, observed_at, "
            f"{score_expr} AS score "
            f"FROM memory.carrier_reliability{where} ORDER BY {order} LIMIT %s"
        )
        rows = conn.execute(query, params).fetchall()
        hits: list[MemoryHit] = []
        for row in rows:
            details = row[7] if isinstance(row[7], Mapping) else {}
            hits.append(
                MemoryHit(
                    kind="carrier_reliability",
                    record_id=str(row[0]),
                    incident_id=str(row[4]),
                    entity_id=str(row[1]),
                    summary=str(row[5]),
                    structured={
                        "carrier_id": str(row[1]),
                        "carrier_name": str(row[2]),
                        "mode": str(row[3]),
                        "reliability_score": float(row[6]),
                        "details": dict(details),
                    },
                    created_at=row[8],
                    score=float(row[9]),
                    citation=f"memory://carrier/{row[0]}",
                )
            )
        return hits

    def carrier_reliability_summary(
        self,
        *,
        carrier_id: str | None = None,
    ) -> tuple[CarrierReliabilitySummary, ...]:
        """Aggregate carrier reliability rows by carrier and transport mode."""
        params: list[Any] = []
        where = ""
        if carrier_id:
            where = " WHERE carrier_id = %s"
            params.append(carrier_id)
        with connect(self.database_url) as conn:
            query = (
                "SELECT carrier_id, mode, count(*) AS observations, "  # noqa: S608
                "sum(total_shipments), sum(on_time_shipments), "
                "sum(delayed_shipments), sum(disrupted_shipments), "
                "avg(reliability_score), "
                "CASE WHEN sum(total_shipments) > 0 THEN "
                "sum(on_time_shipments * reliability_score) "
                "/ sum(total_shipments) ELSE 0.0 END AS weighted_score "
                f"FROM memory.carrier_reliability{where} "
                "GROUP BY carrier_id, mode ORDER BY carrier_id, mode"
            )
            rows = conn.execute(query, params).fetchall()
        return tuple(
            CarrierReliabilitySummary(
                carrier_id=str(row[0]),
                mode=str(row[1]),
                observations=int(row[2]),
                total_shipments=int(row[3] or 0),
                on_time_shipments=int(row[4] or 0),
                delayed_shipments=int(row[5] or 0),
                disrupted_shipments=int(row[6] or 0),
                mean_reliability_score=max(0.0, min(1.0, float(row[7] or 0.0))),
                weighted_reliability_score=max(0.0, min(1.0, float(row[8] or 0.0))),
            )
            for row in rows
        )


__all__ = [
    "CarrierReliabilityResponse",
    "CarrierReliabilitySummary",
    "IncidentMemoryStore",
    "MemoryHit",
    "MemoryKind",
    "MemorySearchRequest",
    "MemorySearchResponse",
]
