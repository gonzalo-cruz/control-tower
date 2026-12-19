"""Time-Travel NL and Unlock-action parser behind ``DecisionEngine`` (D15).

Maps operator instructions such as ``"No uses el almacen de Valencia"`` or
``"aplica waiver 4.1"`` to validated :class:`OperatorConstraint` objects and
typed Unlock actions. Classification runs through the configured
:class:`DecisionEngine` (Jev Choice / DeepSeek LLM / deterministic Replay) and
carries calibrated per-item confidence plus an explicit review flag when the
provider fell back or the confidence is below threshold.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from control_tower.config import Settings
from control_tower.domain.models import OperatorConstraint
from control_tower.graph.decision_engine import (
    CONSTRAINT_GATE,
    DEFAULT_MODE_ALIASES,
    DEFAULT_NODE_ALIASES,
    ChoiceAnswer,
    ChoiceKind,
    ChoiceQuestion,
    DecisionEngine,
    DecisionResult,
    has_negation,
    normalize_text,
    resolve_decision_engine,
)

AUTO_APPLY_CONFIDENCE = 0.65
MoveType = Literal["APPLY_WAIVER", "INVOKE_FORCE_MAJEURE", "SPOT_CHARTER"]

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_SEGMENT_SPLIT_RE = re.compile(
    r"(\s+ni\s+|\s+and\s+|\s+y\s+|\s+e\s+|[,;]\s*)", re.IGNORECASE
)
_CLAUSE_ID_RE = re.compile(r"^\d+(?:\.\d+)+$")

_KIND_OPTIONS: tuple[ChoiceKind, ...] = (
    "ban_node",
    "ban_edge",
    "ban_mode",
    "APPLY_WAIVER",
    "INVOKE_FORCE_MAJEURE",
    "SPOT_CHARTER",
    "NOOP",
    "CLARIFY",
)
_KIND_CRITERIA: dict[str, str | None] = {
    "ban_node": "Operator bans a warehouse, terminal, hub, city or customer node",
    "ban_edge": "Operator bans a specific lane/edge identifier",
    "ban_mode": "Operator bans a transport mode (RAIL, TRUCK or SEA)",
    "APPLY_WAIVER": "Operator invokes a paid contractual waiver clause",
    "INVOKE_FORCE_MAJEURE": "Operator invokes a telemetry-verified Force Majeure clause",
    "SPOT_CHARTER": "Operator activates an emergency spot charter clause",
    "NOOP": "Instruction requests no change, negates an unlock, or only uses a resource",
    "CLARIFY": (
        "Instruction is ambiguous, unsupported, or a positive non-ban statement"
    ),
}
_BAN_KINDS: tuple[ChoiceKind, ...] = ("ban_node", "ban_edge", "ban_mode")
_UNLOCK_KINDS: tuple[ChoiceKind, ...] = (
    "APPLY_WAIVER",
    "INVOKE_FORCE_MAJEURE",
    "SPOT_CHARTER",
)


class ConstraintParserError(ValueError):
    """Raised when the constraint parser receives an unusable payload."""


class ParsedUnlockAction(BaseModel):
    """Typed Unlock Move selection parsed from NL or a structured action."""

    model_config = _FROZEN

    move_type: MoveType
    clause_id: str | None = None
    unlock_id: str | None = None
    segment_text: str = ""
    confidence: float = Field(ge=0.0, le=1.0)
    kind_probabilities: dict[str, float] = Field(default_factory=dict)
    target_probabilities: dict[str, float] = Field(default_factory=dict)


class ConstraintParseResult(BaseModel):
    """Validated output of the ``constraint_parser`` gate."""

    model_config = _FROZEN

    incident_id: str | None = None
    branch_id: str | None = None
    raw_text: str | None = None
    operator_constraints: tuple[OperatorConstraint, ...] = ()
    unlock_actions: tuple[ParsedUnlockAction, ...] = ()
    warnings: tuple[str, ...] = ()
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    confidence_threshold: float = Field(default=AUTO_APPLY_CONFIDENCE, ge=0.0, le=1.0)
    requires_review: bool = True
    requested_engine: str = "deterministic"
    engine: str = "deterministic"
    fallback_used: bool = False
    fallback_reason: str | None = None
    decision_latency_ms: float = Field(default=0.0, ge=0.0)
    decision: DecisionResult

    @property
    def unlock_action(self) -> ParsedUnlockAction | None:
        """Return the first parsed Unlock action, if any."""
        return self.unlock_actions[0] if self.unlock_actions else None


def _as_text_commands(
    nl_text: str | Sequence[str] | None,
) -> list[str]:
    if nl_text is None:
        return []
    if isinstance(nl_text, str):
        text = nl_text.strip()
        return [text] if text else []
    commands: list[str] = []
    for item in nl_text:
        if not isinstance(item, str):
            raise ConstraintParserError(
                f"NL commands must be strings, got {type(item).__name__}"
            )
        stripped = item.strip()
        if stripped:
            commands.append(stripped)
    return commands


def _split_segment_entries(text: str) -> tuple[tuple[str, bool], ...]:
    """Split a compound command and track inherited ``ni`` negation polarity."""
    parts = _SEGMENT_SPLIT_RE.split(text.strip())
    entries: list[tuple[str, bool]] = []
    previous_negated = False
    for index in range(0, len(parts), 2):
        part = parts[index].strip()
        if not part:
            continue
        separator = parts[index - 1] if index > 0 else ""
        inherited = bool(
            re.search(r"\bni\b", normalize_text(separator)) and previous_negated
        )
        negated = has_negation(part) or inherited
        entries.append((part, negated))
        previous_negated = negated
    return tuple(entries)


def split_constraint_segments(text: str) -> tuple[str, ...]:
    """Split a compound Spanish/English command on ``ni``/``and``/``y``."""
    return tuple(part for part, _ in _split_segment_entries(text))


def _coerce_mapping(value: Any, *, label: str) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="python")
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, Any], value))
    raise ConstraintParserError(f"{label} must be a mapping or BaseModel")


def _structured_move_type(structured: Mapping[str, Any]) -> str | None:
    raw = structured.get("move_type", structured.get("action_type"))
    return raw if isinstance(raw, str) and raw else None


def _normalize_available_unlocks(
    available_unlocks: Sequence[Mapping[str, Any] | BaseModel],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in available_unlocks:
        raw = _coerce_mapping(item, label="available_unlock")
        unlock_id = raw.get("unlock_id")
        move_type = raw.get("move_type")
        clause_id = raw.get("clause_id")
        doc: dict[str, Any] = {}
        if isinstance(unlock_id, str) and unlock_id:
            doc["unlock_id"] = unlock_id
        if isinstance(move_type, str) and move_type:
            doc["move_type"] = move_type
        if isinstance(clause_id, str) and clause_id:
            doc["clause_id"] = clause_id
        normalized.append(doc)
    return normalized


def _build_question_state(
    *,
    segments: list[dict[str, Any]],
    full_text: str,
    network_context: Mapping[str, Any] | None,
    available_unlocks: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    context = (
        _coerce_mapping(network_context, label="network_context")
        if network_context is not None
        else {}
    )
    node_aliases: dict[str, str] = dict(DEFAULT_NODE_ALIASES)
    mode_aliases: dict[str, str] = dict(DEFAULT_MODE_ALIASES)
    edge_aliases: dict[str, str] = {}
    for key, target in _coerce_mapping(
        context.get("node_aliases", {}), label="node_aliases"
    ).items():
        if isinstance(key, str) and isinstance(target, str):
            node_aliases[key] = target
    for key, target in _coerce_mapping(
        context.get("mode_aliases", {}), label="mode_aliases"
    ).items():
        if isinstance(key, str) and isinstance(target, str):
            mode_aliases[key] = target
    for key, target in _coerce_mapping(
        context.get("edge_aliases", {}), label="edge_aliases"
    ).items():
        if isinstance(key, str) and isinstance(target, str):
            edge_aliases[key] = target
    context_nodes = context.get("nodes")
    if isinstance(context_nodes, Sequence) and not isinstance(context_nodes, str):
        for raw_node in context_nodes:
            if isinstance(raw_node, Mapping):
                node_map = cast(Mapping[str, Any], raw_node)
                node_id = node_map.get("node_id")
                if not isinstance(node_id, str) or not node_id:
                    continue
                node_aliases[node_id] = node_id
                city = node_map.get("city")
                if isinstance(city, str) and city:
                    node_aliases[normalize_text(city)] = node_id
                aliases = node_map.get("aliases")
                if isinstance(aliases, Sequence) and not isinstance(aliases, str):
                    for alias in aliases:
                        if isinstance(alias, str) and alias:
                            node_aliases[normalize_text(alias)] = node_id
    context_edges = context.get("edges")
    if isinstance(context_edges, Sequence) and not isinstance(context_edges, str):
        for raw_edge in context_edges:
            if isinstance(raw_edge, Mapping):
                edge_map = cast(Mapping[str, Any], raw_edge)
                edge_id = edge_map.get("edge_id")
                if isinstance(edge_id, str) and edge_id:
                    edge_aliases[edge_id] = edge_id
    target_options: list[str] = []
    for target in (
        *node_aliases.values(),
        *mode_aliases.values(),
        *edge_aliases.values(),
    ):
        if target not in target_options:
            target_options.append(target)
    for segment in segments:
        clause_id = segment.get("clause_id")
        if isinstance(clause_id, str) and clause_id and clause_id not in target_options:
            target_options.append(clause_id)
        for unlock in available_unlocks:
            for field in ("clause_id", "unlock_id"):
                value = unlock.get(field)
                if isinstance(value, str) and value and value not in target_options:
                    target_options.append(value)
    # Include clause IDs mentioned verbatim in the text so Choice options can
    # always represent the operator's requested clause.
    for match in re.finditer(r"\b\d+(?:\.\d+)+\b", full_text):
        clause_id = match.group(0)
        if clause_id not in target_options:
            target_options.append(clause_id)
    target_options.append("UNKNOWN")
    state: dict[str, Any] = {
        "gate": CONSTRAINT_GATE,
        "full_text": full_text,
        "segments": segments,
        "node_aliases": node_aliases,
        "mode_aliases": mode_aliases,
        "edge_aliases": edge_aliases,
        "available_unlocks": available_unlocks,
    }
    return state, {
        "node_ids": set(node_aliases.values()),
        "mode_ids": set(mode_aliases.values()),
        "edge_ids": set(edge_aliases.values()),
        "target_options": tuple(target_options),
    }


def _build_questions(
    segments: list[dict[str, Any]],
    target_options: tuple[str, ...],
) -> dict[str, ChoiceQuestion]:
    questions: dict[str, ChoiceQuestion] = {}
    for index, segment in enumerate(segments):
        segment_text = str(segment.get("text", ""))
        kind_id = str(segment.get("kind_question_id", f"seg{index}_kind"))
        target_id = str(segment.get("target_question_id", f"seg{index}_target"))
        negated = bool(segment.get("negated", False))
        questions[kind_id] = ChoiceQuestion(
            instructions=(
                f"Classify segment {index} of a Spanish/English Time-Travel "
                f"operator command: {segment_text!r} (negated={negated}). "
                "Only negated logistics resources map to ban_node, ban_edge or "
                "ban_mode. Affirmative unlock requests map to APPLY_WAIVER, "
                "INVOKE_FORCE_MAJEURE or SPOT_CHARTER. Positive use statements "
                "and negated unlock requests must map to NOOP or CLARIFY."
            ),
            options=_KIND_OPTIONS,
            criteria=_KIND_CRITERIA,
        )
        questions[target_id] = ChoiceQuestion(
            instructions=(
                f"Select the exact target identifier for segment {index}: "
                f"{segment_text!r}. Nodes use node IDs, transport modes use "
                "RAIL/TRUCK/SEA, and Unlock clauses use their clause ID "
                "(for example 4.1 or 11.3)."
            ),
            options=target_options,
            criteria={
                "UNKNOWN": "No declared target matches this segment",
            },
        )
    return questions


def _confidence_for(
    kind_answer: ChoiceAnswer,
    target_answer: ChoiceAnswer,
) -> float:
    return round(min(kind_answer.confidence, target_answer.confidence), 4)


def _parse_result(
    *,
    command_texts: list[str],
    segments: list[dict[str, Any]],
    decision: DecisionResult,
    context_info: Mapping[str, Any],
    available_unlocks: list[dict[str, Any]],
    incident_id: str | None,
    branch_id: str | None,
    confidence_threshold: float,
) -> ConstraintParseResult:
    node_ids = cast(set[str], context_info["node_ids"])
    mode_ids = cast(set[str], context_info["mode_ids"])
    edge_ids = cast(set[str], context_info["edge_ids"])
    constraints: list[OperatorConstraint] = []
    seen_constraints: set[str] = set()
    unlock_actions: list[ParsedUnlockAction] = []
    confidences: list[float] = []
    warnings: list[str] = []
    for index, segment in enumerate(segments):
        segment_text = str(segment.get("text", ""))
        kind_id = str(segment.get("kind_question_id", f"seg{index}_kind"))
        target_id = str(segment.get("target_question_id", f"seg{index}_target"))
        kind_answer = decision.choices.get(kind_id)
        target_answer = decision.choices.get(target_id)
        if kind_answer is None or target_answer is None:
            warnings.append(f"segment {index}: decision engine omitted choice answer")
            continue
        kind = kind_answer.choice
        target = target_answer.choice
        confidence = _confidence_for(kind_answer, target_answer)
        negated = bool(segment.get("negated", False))
        if kind in _BAN_KINDS and not negated:
            warnings.append(
                f"segment {index}: ban action requires explicit negation; ignored"
            )
            confidences.append(round(min(confidence, 0.35), 4))
            continue
        if kind in _UNLOCK_KINDS and negated:
            warnings.append(f"segment {index}: negated unlock action ignored")
            confidences.append(round(min(confidence, 0.35), 4))
            continue
        if kind in _BAN_KINDS:
            if kind == "ban_node" and target not in node_ids:
                warnings.append(f"segment {index}: unknown node target {target!r}")
                confidences.append(round(min(confidence, 0.35), 4))
                continue
            if kind == "ban_mode" and target not in mode_ids:
                warnings.append(f"segment {index}: unknown mode target {target!r}")
                confidences.append(round(min(confidence, 0.35), 4))
                continue
            if kind == "ban_edge" and target not in edge_ids:
                warnings.append(f"segment {index}: unknown edge target {target!r}")
                confidences.append(round(min(confidence, 0.35), 4))
                continue
            suffix = {"ban_node": "NODE", "ban_edge": "EDGE", "ban_mode": "MODE"}[kind]
            constraint_id = f"OP-BAN-{suffix}-{target}"
            if constraint_id in seen_constraints:
                continue
            seen_constraints.add(constraint_id)
            constraints.append(
                OperatorConstraint(
                    constraint_id=constraint_id,
                    kind=cast(Literal["ban_node", "ban_edge", "ban_mode"], kind),
                    target_id=target,
                    nl_text=segment_text,
                )
            )
            confidences.append(confidence)
        elif kind in _UNLOCK_KINDS:
            move_type = cast(MoveType, kind)
            clause_id: str | None = target if _CLAUSE_ID_RE.fullmatch(target) else None
            unlock_id: str | None = None
            for unlock in available_unlocks:
                if unlock.get("unlock_id") == target:
                    unlock_id = target
                    candidate_clause = unlock.get("clause_id")
                    if clause_id is None and isinstance(candidate_clause, str):
                        clause_id = candidate_clause
                    break
            if clause_id is not None and unlock_id is None:
                matches = [
                    unlock
                    for unlock in available_unlocks
                    if unlock.get("clause_id") == clause_id
                    and unlock.get("move_type") == move_type
                ]
                if len(matches) == 1:
                    matched_id = matches[0].get("unlock_id")
                    unlock_id = matched_id if isinstance(matched_id, str) else None
            if clause_id is None and unlock_id is None:
                warnings.append(f"segment {index}: unlock action lacks a clause ID")
                confidences.append(round(min(confidence, 0.4), 4))
                continue
            unlock_actions.append(
                ParsedUnlockAction(
                    move_type=move_type,
                    clause_id=clause_id,
                    unlock_id=unlock_id,
                    segment_text=segment_text,
                    confidence=confidence,
                    kind_probabilities=kind_answer.probabilities,
                    target_probabilities=target_answer.probabilities,
                )
            )
            confidences.append(confidence)
        elif kind == "NOOP":
            warnings.append(f"segment {index}: no operator action requested")
            confidences.append(round(min(confidence, 0.35), 4))
        else:
            warnings.append(f"segment {index}: ambiguous command (CLARIFY)")
            confidences.append(round(min(confidence, 0.35), 4))
    overall_confidence = round(min(confidences), 4) if confidences else 0.0
    has_items = bool(constraints or unlock_actions)
    if decision.fallback_used:
        warnings.append(
            f"decision engine fallback used: {decision.fallback_reason or 'unknown'}"
        )
    requires_review = (
        not has_items
        or overall_confidence < confidence_threshold
        or bool(warnings)
        or decision.fallback_used
    )
    return ConstraintParseResult(
        incident_id=incident_id,
        branch_id=branch_id,
        raw_text=" | ".join(command_texts) if command_texts else None,
        operator_constraints=tuple(constraints),
        unlock_actions=tuple(unlock_actions),
        warnings=tuple(warnings),
        confidence=overall_confidence,
        confidence_threshold=confidence_threshold,
        requires_review=requires_review,
        requested_engine=decision.requested_engine,
        engine=decision.engine,
        fallback_used=decision.fallback_used,
        fallback_reason=decision.fallback_reason,
        decision_latency_ms=decision.latency_ms,
        decision=decision,
    )


def run_constraint_parser(
    nl_text: str | Sequence[str] | None = None,
    *,
    structured_action: Mapping[str, Any] | BaseModel | None = None,
    engine: DecisionEngine | None = None,
    settings: Settings | None = None,
    network_context: Mapping[str, Any] | None = None,
    available_unlocks: Sequence[Mapping[str, Any] | BaseModel] = (),
    incident_id: str | None = None,
    branch_id: str | None = None,
    confidence_threshold: float = AUTO_APPLY_CONFIDENCE,
) -> ConstraintParseResult:
    """Parse NL Time-Travel instructions and/or a structured Unlock action."""
    if not 0.0 <= confidence_threshold <= 1.0:
        raise ConstraintParserError("confidence_threshold must be within [0, 1]")
    resolved_engine = (
        engine if engine is not None else resolve_decision_engine(settings)
    )
    command_texts = _as_text_commands(nl_text)
    segments: list[dict[str, Any]] = []
    if structured_action is not None:
        structured = _coerce_mapping(structured_action, label="structured_action")
        move_type = _structured_move_type(structured)
        clause_value = structured.get("clause_id", structured.get("target_id"))
        clause_id = (
            clause_value
            if isinstance(clause_value, str) and clause_value.strip()
            else None
        )
        unlock_value = structured.get("unlock_id")
        unlock_id = (
            unlock_value
            if isinstance(unlock_value, str) and unlock_value.strip()
            else None
        )
        if move_type is None:
            raise ConstraintParserError(
                "structured_action requires move_type or action_type"
            )
        structured_segment: dict[str, Any] = {
            "index": len(segments),
            "text": (f"{move_type} {clause_id or unlock_id or ''}".strip()),
            "clause_id": clause_id or unlock_id,
            "negated": False,
            "structured_action": {
                "move_type": move_type,
                "clause_id": clause_id,
                "unlock_id": unlock_id,
            },
        }
        segments.append(structured_segment)
    for command in command_texts:
        for part, negated in _split_segment_entries(command):
            segments.append(
                {
                    "index": len(segments),
                    "text": part,
                    "negated": negated,
                    "kind_question_id": f"seg{len(segments)}_kind",
                    "target_question_id": f"seg{len(segments)}_target",
                }
            )
    normalized_unlocks = _normalize_available_unlocks(available_unlocks)
    state, context_info = _build_question_state(
        segments=segments,
        full_text=" | ".join(command_texts),
        network_context=network_context,
        available_unlocks=normalized_unlocks,
    )
    target_options = cast(tuple[str, ...], context_info["target_options"])
    questions = _build_questions(segments, target_options)
    decision = resolved_engine.decide(state, questions)
    return _parse_result(
        command_texts=command_texts,
        segments=segments,
        decision=decision,
        context_info=context_info,
        available_unlocks=normalized_unlocks,
        incident_id=incident_id,
        branch_id=branch_id,
        confidence_threshold=confidence_threshold,
    )


def parse_constraint(
    nl_text: str | Sequence[str] | None = None,
    **kwargs: Any,
) -> ConstraintParseResult:
    """Convenience alias for :func:`run_constraint_parser`."""
    return run_constraint_parser(nl_text, **kwargs)


def _state_optional_string(state: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _state_nl_commands(state: Mapping[str, Any]) -> str | Sequence[str] | None:
    pending = state.get("pending_nl_constraints")
    if isinstance(pending, str):
        return pending
    if isinstance(pending, Sequence) and not isinstance(pending, bytes):
        return [str(item) for item in pending]
    nl_command = state.get("nl_command")
    if isinstance(nl_command, str):
        return nl_command
    nl_text = state.get("nl_text")
    if isinstance(nl_text, str):
        return nl_text
    return None


def _state_structured_action(state: Mapping[str, Any]) -> Any:
    for key in ("structured_unlock_action", "pending_unlock_action"):
        value = state.get(key)
        if isinstance(value, (Mapping, BaseModel)):
            return value
    return None


def constraint_parser_node(
    state: Mapping[str, Any],
    *,
    engine: DecisionEngine | None = None,
    settings: Settings | None = None,
    network_context: Mapping[str, Any] | None = None,
    available_unlocks: Sequence[Mapping[str, Any] | BaseModel] | None = None,
    confidence_threshold: float = AUTO_APPLY_CONFIDENCE,
) -> dict[str, Any]:
    """LangGraph node returning JSON-serializable constraint-parser updates."""
    if not isinstance(state, Mapping):
        raise ConstraintParserError("constraint_parser_node state must be a mapping")
    nl_commands = _state_nl_commands(state)
    structured = _state_structured_action(state)
    if nl_commands is None and structured is None:
        raise ConstraintParserError(
            "constraint_parser_node requires pending_nl_constraints, nl_command "
            "or structured_unlock_action state"
        )
    resolved_context = network_context
    if resolved_context is None:
        candidate_context = state.get("network_context")
        if isinstance(candidate_context, Mapping):
            resolved_context = cast(Mapping[str, Any], candidate_context)
    resolved_unlocks: Sequence[Mapping[str, Any] | BaseModel] = ()
    if available_unlocks is not None:
        resolved_unlocks = available_unlocks
    else:
        raw_unlocks = state.get("available_unlocks")
        if raw_unlocks is None:
            raw_unlocks = state.get("unlock_moves")
        if isinstance(raw_unlocks, Sequence) and not isinstance(raw_unlocks, str):
            resolved_unlocks = [
                item for item in raw_unlocks if isinstance(item, (Mapping, BaseModel))
            ]
    incident_id = _state_optional_string(state, "incident_id")
    if incident_id is None:
        incident_payload = state.get("incident")
        if isinstance(incident_payload, Mapping):
            candidate = cast(Mapping[str, Any], incident_payload).get("incident_id")
            if isinstance(candidate, str):
                incident_id = candidate
    branch_id = _state_optional_string(state, "branch_id")
    result = run_constraint_parser(
        nl_commands,
        structured_action=structured,
        engine=engine,
        settings=settings,
        network_context=resolved_context,
        available_unlocks=resolved_unlocks,
        incident_id=incident_id,
        branch_id=branch_id,
        confidence_threshold=confidence_threshold,
    )
    return {
        "operator_constraints": [
            constraint.model_dump(mode="json")
            for constraint in result.operator_constraints
        ],
        "unlock_actions": [
            action.model_dump(mode="json") for action in result.unlock_actions
        ],
        "constraint_parse": result.model_dump(mode="json"),
    }


__all__ = [
    "AUTO_APPLY_CONFIDENCE",
    "ConstraintParseResult",
    "ConstraintParserError",
    "ParsedUnlockAction",
    "constraint_parser_node",
    "parse_constraint",
    "run_constraint_parser",
    "split_constraint_segments",
]
