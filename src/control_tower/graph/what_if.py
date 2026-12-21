"""Natural-language -> Pydantic What-If DSL parsing (D22, D25).

Reuses the calibrated ``constraint_parser`` pipeline (System 1 Jev/LLM with
deterministic fallback, but deterministic by default for What-If so Replay and
CI stay at EUR 0.00) and projects parsed operator restrictions into the strict
:class:`~control_tower.domain.what_if.WhatIfDsl` contract.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from control_tower.config import Settings
from control_tower.domain.models import SolverProblem
from control_tower.domain.what_if import WhatIfConstraint, WhatIfDsl
from control_tower.graph.constraint_parser import run_constraint_parser
from control_tower.graph.decision_engine import (
    DecisionEngine,
    DeterministicDecisionEngine,
)


def network_context_for_problem(problem: SolverProblem) -> dict[str, Any]:
    """Build the alias/context payload consumed by ``constraint_parser``.

    Only canonical node/edge identifiers are exposed so customer city names
    never override the curated default Iberian aliases (e.g. Valencia -> HUB-VAL).
    """
    return {
        "nodes": [{"node_id": node.node_id} for node in problem.nodes],
        "edges": [{"edge_id": edge.edge_id} for edge in problem.edges],
    }


def parse_what_if_nl(
    nl_text: str | Sequence[str] | None,
    *,
    engine: DecisionEngine | None = None,
    settings: Settings | None = None,
    network_context: Mapping[str, Any] | None = None,
    incident_id: str | None = None,
) -> WhatIfDsl:
    """Parse one or more NL restriction commands into a validated DSL.

    Args:
        nl_text: Single compound command or sequence of commands.
        engine: Optional decision engine; deterministic by default.
        settings: Optional settings used when resolving a default engine.
        network_context: Optional topology aliases for node/mode/edge matching.
        incident_id: Optional incident identifier for audit metadata.

    Returns:
        A strict :class:`WhatIfDsl` with parsed restrictions and warnings.
    """
    resolved_engine = engine if engine is not None else DeterministicDecisionEngine()
    parsed = run_constraint_parser(
        nl_text,
        engine=resolved_engine,
        settings=settings,
        network_context=network_context,
        incident_id=incident_id,
    )
    constraints = tuple(
        WhatIfConstraint(
            kind=constraint.kind,
            target_id=constraint.target_id,
            nl_text=constraint.nl_text,
            constraint_id=constraint.constraint_id,
        )
        for constraint in parsed.operator_constraints
    )
    warnings = list(parsed.warnings)
    if parsed.unlock_actions:
        warnings.append(
            f"{len(parsed.unlock_actions)} unlock action(s) ignored by What-If "
            "restriction DSL"
        )
    return WhatIfDsl(
        raw_text=parsed.raw_text,
        constraints=constraints,
        warnings=tuple(warnings),
        confidence=parsed.confidence,
        requires_review=parsed.requires_review or bool(warnings),
        source="nl",
    )


__all__ = ["network_context_for_problem", "parse_what_if_nl"]
