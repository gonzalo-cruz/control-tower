"""Lightweight Pydantic models for the Chaos Harness JSON report.

Kept separate from :mod:`control_tower.evals.chaos` so the FastAPI router can
declare its ``/chaos`` response schema without importing DuckDB, LangGraph or
MLflow at application startup (cold-start budget on Replay deploys).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"

StoredStatus = Literal["PASS", "FAIL"]

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ChaosScenarioResult(BaseModel):
    """Result of one injected chaos scenario, ready for the Workbench UI."""

    model_config = _FROZEN

    scenario_id: str = Field(pattern=r"^CH-0[1-6]$")
    title: str
    fault_injected: str
    acceptance: str
    status: StoredStatus
    passed: bool
    duration_ms: float = Field(ge=0.0)
    summary: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class ChaosReport(BaseModel):
    """Complete 6-scenario chaos report persisted for the FastAPI ``/chaos`` route."""

    model_config = _FROZEN

    schema_version: str = SCHEMA_VERSION
    generated_at: datetime
    seed: int
    requested_mode: str = "isolated_snapshot_and_deterministic"
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    all_passed: bool
    duration_ms: float = Field(ge=0.0)
    scenarios: tuple[ChaosScenarioResult, ...]


__all__ = [
    "SCHEMA_VERSION",
    "ChaosReport",
    "ChaosScenarioResult",
    "StoredStatus",
]
