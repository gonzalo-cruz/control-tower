"""Pure Pydantic What-If DSL for multi-constraint operator scenarios (D22, D25).

Natural-language commands are parsed into this strict, frozen DSL before any
solver work. The DSL only contains deterministic restriction primitives that
map directly onto ``SolverProblem.operator_constraints`` (``ban_node``,
``ban_edge``, ``ban_mode``), so What-If requests never reach an LLM or mutate
state and remain 100% reproducible for CI and Replay.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import OperatorConstraint, SolverProblem

_FROZEN = ConfigDict(frozen=True, extra="forbid")

WhatIfConstraintKind = Literal["ban_node", "ban_edge", "ban_mode"]
WhatIfSource = Literal["nl", "structured", "mixed"]

_KIND_SUFFIX: dict[WhatIfConstraintKind, str] = {
    "ban_node": "NODE",
    "ban_edge": "EDGE",
    "ban_mode": "MODE",
}


class WhatIfConstraint(BaseModel):
    """One validated What-If restriction from NL or the constraint editor."""

    model_config = _FROZEN

    kind: WhatIfConstraintKind
    target_id: str = Field(min_length=1)
    nl_text: str = ""
    constraint_id: str | None = Field(default=None, min_length=1)

    def to_operator_constraint(self) -> OperatorConstraint:
        """Convert this DSL item to a domain ``OperatorConstraint``."""
        constraint_id = (
            self.constraint_id or f"OP-BAN-{_KIND_SUFFIX[self.kind]}-{self.target_id}"
        )
        return OperatorConstraint(
            constraint_id=constraint_id,
            kind=self.kind,
            target_id=self.target_id,
            nl_text=self.nl_text,
        )


class WhatIfDsl(BaseModel):
    """Strict multi-restriction DSL produced from NL and/or structured input."""

    model_config = _FROZEN

    raw_text: str | None = None
    constraints: tuple[WhatIfConstraint, ...] = ()
    warnings: tuple[str, ...] = ()
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    requires_review: bool = False
    source: WhatIfSource = "nl"

    @model_validator(mode="after")
    def _normalize(self) -> Self:
        seen: set[tuple[str, str]] = set()
        deduped: list[WhatIfConstraint] = []
        for item in self.constraints:
            identity = (item.kind, item.target_id)
            if identity in seen:
                continue
            seen.add(identity)
            deduped.append(item)
        if len(deduped) != len(self.constraints):
            return self.model_copy(update={"constraints": tuple(deduped)})
        return self

    def to_operator_constraints(self) -> tuple[OperatorConstraint, ...]:
        """Return deduplicated ``OperatorConstraint`` objects in DSL order."""
        result: list[OperatorConstraint] = []
        seen_ids: set[str] = set()
        for item in self.constraints:
            constraint = item.to_operator_constraint()
            if constraint.constraint_id in seen_ids:
                continue
            seen_ids.add(constraint.constraint_id)
            result.append(constraint)
        return tuple(result)

    def apply_to_problem(self, problem: SolverProblem) -> SolverProblem:
        """Return ``problem`` with this DSL's restrictions merged in."""
        existing_ids = {c.constraint_id for c in problem.operator_constraints}
        merged = list(problem.operator_constraints)
        for constraint in self.to_operator_constraints():
            if constraint.constraint_id in existing_ids:
                continue
            existing_ids.add(constraint.constraint_id)
            merged.append(constraint)
        return problem.model_copy(update={"operator_constraints": tuple(merged)})


def merge_what_if_dsl(
    *,
    nl_dsl: WhatIfDsl | None = None,
    structured_constraints: tuple[WhatIfConstraint, ...] = (),
    raw_text: str | None = None,
) -> WhatIfDsl:
    """Merge NL-parsed and structured-editor constraints deterministically."""
    constraints: list[WhatIfConstraint] = []
    seen: set[tuple[str, str]] = set()
    for item in (nl_dsl.constraints if nl_dsl is not None else ()) + tuple(
        structured_constraints
    ):
        identity = (item.kind, item.target_id)
        if identity in seen:
            continue
        seen.add(identity)
        constraints.append(item)
    warnings: list[str] = list(nl_dsl.warnings if nl_dsl is not None else ())
    if nl_dsl is not None and nl_dsl.constraints and structured_constraints:
        source: WhatIfSource = "mixed"
    elif structured_constraints:
        source = "structured"
    else:
        source = "nl"
    confidence = nl_dsl.confidence if nl_dsl is not None else 1.0
    requires_review = (
        (nl_dsl.requires_review if nl_dsl is not None else False)
        or bool(warnings)
        or not constraints
    )
    return WhatIfDsl(
        raw_text=raw_text
        if raw_text is not None
        else (nl_dsl.raw_text if nl_dsl else None),
        constraints=tuple(constraints),
        warnings=tuple(warnings),
        confidence=confidence,
        requires_review=requires_review,
        source=source,
    )


def validate_what_if_dsl(dsl: WhatIfDsl, problem: SolverProblem) -> WhatIfDsl:
    """Validate DSL targets against the incident problem topology.

    Raises:
        ValueError: If a structured restriction references an unknown node,
            edge or transport mode.
    """
    node_ids = {node.node_id for node in problem.nodes}
    edge_ids = {edge.edge_id for edge in problem.edges}
    mode_ids = {"TRUCK", "RAIL", "SEA"}
    for item in dsl.constraints:
        if item.kind == "ban_node" and item.target_id not in node_ids:
            raise ValueError(
                f"Unknown node target for What-If ban_node: {item.target_id!r}"
            )
        if item.kind == "ban_edge" and item.target_id not in edge_ids:
            raise ValueError(
                f"Unknown edge target for What-If ban_edge: {item.target_id!r}"
            )
        if item.kind == "ban_mode" and item.target_id not in mode_ids:
            raise ValueError(
                f"Unknown mode target for What-If ban_mode: {item.target_id!r}"
            )
    return dsl


__all__ = [
    "WhatIfConstraint",
    "WhatIfConstraintKind",
    "WhatIfDsl",
    "WhatIfSource",
    "merge_what_if_dsl",
    "validate_what_if_dsl",
]
