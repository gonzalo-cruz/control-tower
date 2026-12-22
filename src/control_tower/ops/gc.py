"""Garbage collection for old Time-Travel branches (Replay and Postgres).

Replay sessions hold immutable in-memory branches; live runs hold LangGraph
checkpoints in PostgreSQL. GC always protects the baseline branch and any
explicitly requested branch ids, keeps the newest ``keep_latest`` fork branches
and only removes the remainder (optionally limited to branches older than
``max_age_seconds``). The operation is dry-run capable and never touches a
protected branch.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from control_tower.db.postgres import connect

if TYPE_CHECKING:
    from control_tower.api.runtime import ApiRuntime

logger = logging.getLogger(__name__)

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class BranchGCRequest(BaseModel):
    """Request body for ``POST /ops/branches/gc``."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str | None = Field(default=None, min_length=1, max_length=128)
    incident_id: str | None = Field(default=None, min_length=1, max_length=128)
    keep_branches: tuple[str, ...] = ()
    keep_latest: int = Field(default=1, ge=0, le=100)
    max_age_seconds: float | None = Field(default=None, ge=0.0)
    dry_run: bool = False


class BranchGCResult(BaseModel):
    """Outcome of one branch garbage-collection pass."""

    model_config = _FROZEN

    thread_id: str
    dry_run: bool = False
    source: str = "replay"
    kept_branches: tuple[str, ...] = ()
    removed_branches: tuple[str, ...] = ()
    removed_checkpoints: int = Field(default=0, ge=0)
    removed_writes: int = Field(default=0, ge=0)
    removed_blobs: int = Field(default=0, ge=0)


class BranchGCResponse(BaseModel):
    """Aggregate response for one or more GC thread passes."""

    model_config = _FROZEN

    count: int = Field(ge=0)
    results: tuple[BranchGCResult, ...] = ()


def _is_baseline(
    branch_id: str, parent_branch_id: str | None, branch_kind: str
) -> bool:
    return (
        branch_kind == "baseline"
        or (parent_branch_id is None and branch_id == "v1")
        or branch_id == "v1"
    )


def _parse_checkpoint_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def gc_replay_branches(
    runtime: ApiRuntime,
    thread_id: str,
    *,
    keep_branches: Sequence[str] = (),
    keep_latest: int = 1,
    max_age_seconds: float | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> BranchGCResult:
    """Collect old in-memory Replay branches for one thread."""
    if keep_latest < 0:
        raise ValueError("keep_latest must be >= 0")
    if max_age_seconds is not None and max_age_seconds < 0:
        raise ValueError("max_age_seconds must be >= 0")
    replay = runtime.replay
    if not replay.session_exists(thread_id):
        raise LookupError(f"Replay thread {thread_id!r} not found")
    session = replay.get_session(thread_id)
    reference_now = (now or datetime.now(tz=UTC)).astimezone(UTC)
    explicit_keep = set(keep_branches)
    with replay._lock:
        branches = session.branches
        order = list(session.order)
        baseline_ids = {
            branch_id
            for branch_id in order
            if branch_id in branches
            and _is_baseline(
                branch_id,
                branches[branch_id].parent_branch_id,
                branches[branch_id].branch_kind,
            )
        }
        protected = baseline_ids | (explicit_keep & set(branches))
        non_baseline = [
            branch_id
            for branch_id in order
            if branch_id in branches and branch_id not in protected
        ]
        latest_keep = set(non_baseline[-keep_latest:]) if keep_latest > 0 else set()
        protected |= latest_keep
        candidates = [
            branch_id
            for branch_id in order
            if branch_id in branches and branch_id not in protected
        ]
        if max_age_seconds is not None:
            cutoff = reference_now - timedelta(seconds=max_age_seconds)
            candidates = [
                branch_id
                for branch_id in candidates
                if getattr(branches[branch_id], "created_at", reference_now) < cutoff
            ]
        removed = tuple(candidates)
        if not dry_run:
            for branch_id in removed:
                branches.pop(branch_id, None)
                if branch_id in session.order:
                    session.order.remove(branch_id)
        kept = tuple(branch_id for branch_id in order if branch_id in branches)
    return BranchGCResult(
        thread_id=thread_id,
        dry_run=dry_run,
        source="replay",
        kept_branches=kept,
        removed_branches=removed,
        removed_checkpoints=0,
    )


def gc_postgres_branches(
    database_url: str,
    thread_id: str,
    *,
    keep_branches: Sequence[str] = (),
    keep_latest: int = 1,
    max_age_seconds: float | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> BranchGCResult:
    """Collect old LangGraph checkpoints (root + subgraph + blobs) by branch."""
    if keep_latest < 0:
        raise ValueError("keep_latest must be >= 0")
    if max_age_seconds is not None and max_age_seconds < 0:
        raise ValueError("max_age_seconds must be >= 0")
    reference_now = (now or datetime.now(tz=UTC)).astimezone(UTC)
    with connect(database_url) as conn:
        rows = conn.execute(
            "SELECT checkpoint_id, "
            "COALESCE(checkpoint->'channel_values'->>'branch_id', 'v1') AS branch_id, "
            "COALESCE(checkpoint->'channel_values'->>'branch_kind', 'baseline') "
            "AS branch_kind, "
            "COALESCE(checkpoint->'channel_values'->>'parent_branch_id', '') "
            "AS parent_branch_id, "
            "COALESCE(checkpoint->>'ts', '') AS ts_text "
            "FROM checkpoints WHERE thread_id = %s AND checkpoint_ns = '' "
            "ORDER BY checkpoint_id ASC",
            (thread_id,),
        ).fetchall()
        if not rows:
            raise LookupError(f"No checkpoints found for thread {thread_id!r}")
        order: list[str] = []
        latest_checkpoint: dict[str, str] = {}
        latest_ts: dict[str, datetime | None] = {}
        baseline_ids: set[str] = set()
        for row in rows:
            checkpoint_id = str(row[0])
            branch_id = str(row[1])
            branch_kind = str(row[2] or "")
            parent_branch_id = str(row[3] or "")
            parsed_ts = _parse_checkpoint_ts(row[4])
            if branch_id not in latest_checkpoint:
                order.append(branch_id)
            latest_checkpoint[branch_id] = checkpoint_id
            if parsed_ts is not None:
                previous_ts = latest_ts.get(branch_id)
                if previous_ts is None or parsed_ts > previous_ts:
                    latest_ts[branch_id] = parsed_ts
            if _is_baseline(branch_id, parent_branch_id or None, branch_kind):
                baseline_ids.add(branch_id)
        protected = baseline_ids | set(keep_branches)
        non_baseline = [branch_id for branch_id in order if branch_id not in protected]
        if keep_latest > 0:
            protected |= set(non_baseline[-keep_latest:])
        candidates = [branch_id for branch_id in order if branch_id not in protected]
        if max_age_seconds is not None:
            cutoff = reference_now - timedelta(seconds=max_age_seconds)
            aged: list[str] = []
            for branch_id in candidates:
                branch_ts = latest_ts.get(branch_id)
                if branch_ts is not None and branch_ts < cutoff:
                    aged.append(branch_id)
            candidates = aged
        removed_branches = tuple(candidates)
        removed_set = set(removed_branches)
        kept_branches = tuple(
            branch_id for branch_id in order if branch_id not in removed_set
        )
        removed_root_ids = [str(row[0]) for row in rows if str(row[1]) in removed_set]
        removed_ns: list[str] = []
        if removed_root_ids:
            ns_rows = conn.execute(
                "SELECT DISTINCT checkpoint_ns FROM checkpoints "
                "WHERE thread_id = %s AND checkpoint_ns <> '' AND ("
                "  COALESCE(checkpoint->'channel_values'->>'branch_id', '') "
                "      = ANY(%s::text[]) "
                "  OR COALESCE(metadata->'parents'->>'', '') = ANY(%s::text[])"
                ")",
                (thread_id, list(removed_branches), removed_root_ids),
            ).fetchall()
            removed_ns = sorted(str(row[0]) for row in ns_rows)
        if not removed_root_ids and not removed_ns:
            return BranchGCResult(
                thread_id=thread_id,
                dry_run=dry_run,
                source="postgres_checkpoints",
                kept_branches=kept_branches,
                removed_branches=removed_branches,
            )
        if dry_run:
            checkpoint_count_row = conn.execute(
                "SELECT count(*) FROM checkpoints WHERE thread_id = %s AND ("
                "checkpoint_ns = ANY(%s::text[]) OR ("
                "  checkpoint_ns = '' AND checkpoint_id = ANY(%s::text[])"
                ") )",
                (thread_id, removed_ns, removed_root_ids),
            ).fetchone()
            write_count_row = conn.execute(
                "SELECT count(*) FROM checkpoint_writes WHERE thread_id = %s AND ("
                "checkpoint_ns = ANY(%s::text[]) OR ("
                "  checkpoint_ns = '' AND checkpoint_id = ANY(%s::text[])"
                ") )",
                (thread_id, removed_ns, removed_root_ids),
            ).fetchone()
            blob_count_row = conn.execute(
                "SELECT count(*) FROM checkpoint_blobs b "
                "WHERE b.thread_id = %s AND ("
                "  b.checkpoint_ns = ANY(%s::text[]) "
                "  OR ("
                "    b.checkpoint_ns = '' AND NOT EXISTS ("
                "      SELECT 1 FROM checkpoints c "
                "      WHERE c.thread_id = b.thread_id AND c.checkpoint_ns = '' "
                "        AND NOT (c.checkpoint_id = ANY(%s::text[])) "
                "        AND c.checkpoint->'channel_versions'->>b.channel = b.version"
                "    )"
                "  )"
                ")",
                (thread_id, removed_ns, removed_root_ids),
            ).fetchone()
            removed_checkpoints = (
                int(checkpoint_count_row[0] or 0) if checkpoint_count_row else 0
            )
            removed_writes = int(write_count_row[0] or 0) if write_count_row else 0
            removed_blobs = int(blob_count_row[0] or 0) if blob_count_row else 0
        else:
            with conn.transaction():
                writes_cursor = conn.execute(
                    "DELETE FROM checkpoint_writes WHERE thread_id = %s AND ("
                    "checkpoint_ns = ANY(%s::text[]) OR ("
                    "  checkpoint_ns = '' AND checkpoint_id = ANY(%s::text[])"
                    ") )",
                    (thread_id, removed_ns, removed_root_ids),
                )
                checkpoints_cursor = conn.execute(
                    "DELETE FROM checkpoints WHERE thread_id = %s AND ("
                    "checkpoint_ns = ANY(%s::text[]) OR ("
                    "  checkpoint_ns = '' AND checkpoint_id = ANY(%s::text[])"
                    ") )",
                    (thread_id, removed_ns, removed_root_ids),
                )
                ns_blobs_cursor = conn.execute(
                    "DELETE FROM checkpoint_blobs "
                    "WHERE thread_id = %s AND checkpoint_ns = ANY(%s::text[])",
                    (thread_id, removed_ns),
                )
                root_blobs_cursor = conn.execute(
                    "DELETE FROM checkpoint_blobs b "
                    "WHERE b.thread_id = %s AND b.checkpoint_ns = '' "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM checkpoints c "
                    "  WHERE c.thread_id = b.thread_id AND c.checkpoint_ns = '' "
                    "    AND c.checkpoint->'channel_versions'->>b.channel = b.version"
                    ")",
                    (thread_id,),
                )
                removed_writes = max(int(writes_cursor.rowcount), 0)
                removed_checkpoints = max(int(checkpoints_cursor.rowcount), 0)
                removed_blobs = max(int(ns_blobs_cursor.rowcount), 0) + max(
                    int(root_blobs_cursor.rowcount), 0
                )
    return BranchGCResult(
        thread_id=thread_id,
        dry_run=dry_run,
        source="postgres_checkpoints",
        kept_branches=kept_branches,
        removed_branches=removed_branches,
        removed_checkpoints=removed_checkpoints,
        removed_writes=removed_writes,
        removed_blobs=removed_blobs,
    )


def gc_thread_branches(
    runtime: ApiRuntime,
    thread_id: str,
    *,
    keep_branches: Sequence[str] = (),
    keep_latest: int = 1,
    max_age_seconds: float | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> BranchGCResult:
    """GC a thread from Replay memory when present, else Postgres checkpoints."""
    if runtime.replay.session_exists(thread_id):
        return gc_replay_branches(
            runtime,
            thread_id,
            keep_branches=keep_branches,
            keep_latest=keep_latest,
            max_age_seconds=max_age_seconds,
            dry_run=dry_run,
            now=now,
        )
    return gc_postgres_branches(
        runtime.database_url,
        thread_id,
        keep_branches=keep_branches,
        keep_latest=keep_latest,
        max_age_seconds=max_age_seconds,
        dry_run=dry_run,
        now=now,
    )


def replay_sessions_for_incident(
    runtime: ApiRuntime, incident_id: str
) -> tuple[str, ...]:
    """Return Replay session thread ids currently held for an incident."""
    replay = runtime.replay
    with replay._lock:
        return tuple(
            thread_id
            for thread_id, session in replay._sessions.items()
            if session.incident_id == incident_id
        )


__all__ = [
    "BranchGCRequest",
    "BranchGCResponse",
    "BranchGCResult",
    "gc_postgres_branches",
    "gc_replay_branches",
    "gc_thread_branches",
    "replay_sessions_for_incident",
]
