"""Intake node: normalizes incident state, provenance hashes and trace metadata.

``intake_node`` is the entry point of the closed-loop graph before the parallel
``impact_sql_agent`` + ``contracts_rag_agent`` super-step. It never touches LLMs
or mutates external databases.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from control_tower.graph.nodes.dry_run_diff import (
    TelemetryProof,
    load_default_telemetry_proofs,
)
from control_tower.graph.state import (
    DEFAULT_BRANCH_ID,
    ControlTowerState,
    increment_node_count,
)

logger = logging.getLogger(__name__)

_DEFAULT_SNAPSHOT_DIR = Path("data/external/snapshots")
_DEFAULT_REFERENCE_TIME = datetime(2026, 3, 15, 8, 0, tzinfo=UTC)


def _extract_incident(state: Mapping[str, Any]) -> dict[str, Any]:
    raw_incident = state.get("incident")
    if isinstance(raw_incident, Mapping):
        incident = dict(raw_incident)
    elif "incident_id" in state:
        incident = {
            key: value
            for key, value in state.items()
            if key
            in {
                "incident_id",
                "scenario_id",
                "affected_node_id",
                "affected_edge_id",
                "disruption_type",
                "severity",
                "start_bucket",
                "end_bucket",
                "capacity_multiplier",
                "start_time",
                "description",
                "summary",
            }
        }
    else:
        raise ValueError("intake_node state must include 'incident' or 'incident_id'")

    incident_id = incident.get("incident_id") or state.get("incident_id")
    if not isinstance(incident_id, str) or not incident_id.strip():
        raise ValueError("intake_node requires a non-empty 'incident_id'")
    incident["incident_id"] = incident_id.strip()
    return incident


def _resolve_telemetry_proofs(
    state: Mapping[str, Any],
    snapshot_dir: Path | None,
) -> list[dict[str, Any]]:
    existing = state.get("telemetry_proofs")
    if isinstance(existing, Sequence) and not isinstance(existing, str | bytes):
        proofs = [
            TelemetryProof.model_validate(item).model_dump(mode="json")
            for item in existing
        ]
        if proofs:
            return proofs
    if snapshot_dir is None or not snapshot_dir.is_dir():
        return []
    try:
        loaded = load_default_telemetry_proofs(snapshot_dir)
    except (FileNotFoundError, OSError, ValueError) as exc:
        logger.debug(
            "Default telemetry proofs unavailable at %s: %s", snapshot_dir, exc
        )
        return []
    return [proof.model_dump(mode="json") for proof in loaded]


def _resolve_reference_time(
    state: Mapping[str, Any],
    incident: Mapping[str, Any],
) -> str:
    candidate = state.get("reference_time") or incident.get("start_time")
    if isinstance(candidate, datetime):
        dt = (
            candidate if candidate.tzinfo is not None else candidate.replace(tzinfo=UTC)
        )
        return dt.astimezone(UTC).isoformat()
    if isinstance(candidate, str) and candidate.strip():
        return candidate.strip()
    return _DEFAULT_REFERENCE_TIME.isoformat()


def intake_node(
    state: ControlTowerState,
    *,
    snapshot_dir: Path | None = _DEFAULT_SNAPSHOT_DIR,
) -> dict[str, Any]:
    """Normalize incident input, default branch lineage and telemetry SHA-256s.

    Args:
        state: Incoming graph state containing ``incident`` (or ``incident_id``).
        snapshot_dir: Directory containing SHA-256 cached external snapshots.

    Returns:
        JSON-serializable state patch feeding the parallel SQL + RAG fan-out.
    """
    incident = _extract_incident(state)
    incident_id = str(incident["incident_id"])
    branch_id = str(state.get("branch_id") or DEFAULT_BRANCH_ID)
    thread_id = str(state.get("thread_id") or f"thread-{incident_id}")
    branch_kind = state.get("branch_kind") or "baseline"
    reference_time = _resolve_reference_time(state, incident)
    telemetry_proofs = _resolve_telemetry_proofs(state, snapshot_dir)
    telemetry_hashes = {
        str(proof["feed"]): str(proof["sha256"]) for proof in telemetry_proofs
    }

    mlflow_trace: dict[str, Any] = dict(state.get("mlflow_trace") or {})
    mlflow_trace.setdefault("incident_id", incident_id)
    mlflow_trace.setdefault("thread_id", thread_id)
    mlflow_trace["branch_id"] = branch_id
    mlflow_trace["telemetry_sha256"] = telemetry_hashes
    mlflow_trace["started_at"] = datetime.now(tz=UTC).isoformat()

    updates: dict[str, Any] = {
        "incident": incident,
        "incident_id": incident_id,
        "thread_id": thread_id,
        "branch_id": branch_id,
        "parent_branch_id": state.get("parent_branch_id"),
        "branch_kind": branch_kind,
        "reference_time": reference_time,
        "telemetry_proofs": telemetry_proofs,
        "mlflow_trace": mlflow_trace,
        "evidence_joined": False,
        "error": None,
    }
    if "base_solver_problem" not in state and isinstance(
        state.get("solver_problem"), Mapping
    ):
        updates["base_solver_problem"] = dict(state["solver_problem"])
    updates.update(
        increment_node_count(
            state,
            "intake",
            detail=f"normalized {incident_id} on {branch_id}",
        )
    )
    return updates


__all__ = ["intake_node"]
