"""System One decision-engine adapter with automatic offline fallbacks (D15).

The control tower routes two calibrated decision gates through one thin
:class:`DecisionEngine` protocol:

* ``constraint_parser``: parallel ``Choice`` classifications for Time-Travel
  NL bans and Unlock actions.
* ``verifier_guardrail``: parallel ``Noul`` (semantic contradiction),
  ``Choice`` (escalation tier) and ``Score`` (1-10 operational risk).

Three interchangeable backends implement the protocol:

* :class:`JevDecisionEngine` calls ``typesafe-sdk`` (``Choice``/``Noul``/
  ``Score``) when ``TYPESAFE_API_KEY`` is configured.
* :class:`LLMDecisionEngine` uses the OpenAI-compatible DeepSeek adapter with
  strict JSON validation.
* :class:`DeterministicDecisionEngine` encodes the Replay/CI rule set and is
  also the automatic fallback whenever a provider key is missing or an online
  call fails validation. Fallbacks are always explicit in the returned
  :class:`DecisionResult` (``fallback_used`` + ``fallback_reason``).
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from collections.abc import Mapping
from typing import Any, Literal, Protocol, Self, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typesafe_sdk import Choice, Noul, NoulCriteria, Score, TypeSafeClient

from control_tower.config import OpenAICompatibleConfig, Settings
from control_tower.graph.llm import (
    LLMBudgetPolicy,
    check_live_call_budget,
    estimate_cost_breakdown_eur,
    get_active_llm_budget,
)
from control_tower.graph.tracing import record_llm_usage, trace_llm_call

logger = logging.getLogger(__name__)

EngineName = Literal["jev", "llm", "deterministic"]
ChoiceKind = Literal[
    "ban_node",
    "ban_edge",
    "ban_mode",
    "APPLY_WAIVER",
    "INVOKE_FORCE_MAJEURE",
    "SPOT_CHARTER",
    "NOOP",
    "CLARIFY",
]
EscalationTier = Literal["AUTO_SAFE", "HUMAN_REVIEW", "CRITICAL_BLOCK"]

CONSTRAINT_GATE = "constraint_parser"
GUARDRAIL_GATE = "verifier_guardrail"

_FROZEN = ConfigDict(frozen=True, extra="forbid")
_CLAUSE_RE = re.compile(r"\b(\d+(?:\.\d+)+)\b")
_STOPWORDS_RE = re.compile(r"[^a-z0-9]+")

# Canonical Iberian network aliases used by both the deterministic register and
# the state payload handed to Jev / LLM for semantic disambiguation.
DEFAULT_NODE_ALIASES: dict[str, str] = {
    "cartagena": "TERM-CAR",
    "term-car": "TERM-CAR",
    "tarragona": "TERM-TAR",
    "term-tar": "TERM-TAR",
    "huelva": "TERM-HUE",
    "term-hue": "TERM-HUE",
    "puertollano": "TERM-PUE",
    "term-pue": "TERM-PUE",
    "bilbao": "TERM-BIL",
    "term-bil": "TERM-BIL",
    "madrid": "HUB-MAD",
    "coslada": "HUB-MAD",
    "hub-mad": "HUB-MAD",
    "almacen de madrid": "HUB-MAD",
    "valencia": "HUB-VAL",
    "valencia-sagunto": "HUB-VAL",
    "sagunto": "HUB-VAL",
    "hub-val": "HUB-VAL",
    "almacen de valencia": "HUB-VAL",
    "zaragoza": "HUB-ZAR",
    "plaza": "HUB-ZAR",
    "hub-zar": "HUB-ZAR",
    "almacen de zaragoza": "HUB-ZAR",
}
DEFAULT_MODE_ALIASES: dict[str, str] = {
    "ferrocarril": "RAIL",
    "rail": "RAIL",
    "tren": "RAIL",
    "ferrea": "RAIL",
    "ferroviario": "RAIL",
    "carretera": "TRUCK",
    "truck": "TRUCK",
    "camion": "TRUCK",
    "camiones": "TRUCK",
    "por carretera": "TRUCK",
    "cabotaje": "SEA",
    "cabotaje maritimo": "SEA",
    "maritimo": "SEA",
    "maritime": "SEA",
    "sea": "SEA",
    "barco": "SEA",
    "buque": "SEA",
}
_UNLOCK_PATTERNS: tuple[tuple[ChoiceKind, tuple[str, ...]], ...] = (
    (
        "INVOKE_FORCE_MAJEURE",
        ("fuerza mayor", "force majeure", "invoke force", "invocar fuerza"),
    ),
    (
        "APPLY_WAIVER",
        (
            "apply waiver",
            "aplica waiver",
            "aplicar waiver",
            "waiver",
            "exencion",
            "renuncia",
        ),
    ),
    (
        "SPOT_CHARTER",
        ("spot charter", "fletamento", "charter"),
    ),
)
_NEGATION_RE = re.compile(
    r"\b(?:"
    r"no\s+(?:uses?|utilices?|usar|utilizar|apliques?|aplicar|invoques?|"
    r"invocar|actives?|activar|emplees?|emplear|waiver|fuerza mayor|"
    r"force majeure|charter)"
    r"|prohibido|bloquea(?:r)?|ban(?:ned|s|ning)?|avoid"
    r"|do\s+not\s+use|don't\s+use|never\s+use"
    r"|sin\s+(?:usar|utilizar|aplicar|invocar|waiver|fuerza|force|charter)"
    r"|without\s+using"
    r")\b"
)
_SEA_CONTEXT_RE = re.compile(
    r"(?:\b(?:mode|freight|transport|route|cargo|shipping|use|uses|using|"
    r"ban|bans|avoid|via|by|por|transporte|usar|usa|utiliza)\s+sea\b"
    r"|\bsea\s+(?:mode|freight|transport|route|cabotage|shipping)\b)"
)
_DEFAULT_PROBABILITY_EPS = 1e-6


class DecisionQuestionError(ValueError):
    """Raised when a decision question payload violates its contract."""


class DecisionResponseError(ValueError):
    """Raised when a backend returns a malformed or out-of-contract response."""


class ChoiceQuestion(BaseModel):
    """A ``Choice`` question requesting one option plus calibrated probabilities."""

    model_config = _FROZEN

    kind: Literal["choice"] = "choice"
    instructions: str = Field(min_length=1)
    options: tuple[str, ...] = Field(min_length=1)
    criteria: dict[str, str | None] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_choice(self) -> Self:
        if len(set(self.options)) != len(self.options):
            raise ValueError("Choice options must be unique")
        unknown = set(self.criteria) - set(self.options)
        if unknown:
            raise ValueError(f"Choice criteria reference unknown options: {unknown}")
        return self


class NoulQuestion(BaseModel):
    """A ``Noul`` question requesting the probability of a binary proposition."""

    model_config = _FROZEN

    kind: Literal["noul"] = "noul"
    instructions: str = Field(min_length=1)
    true_criteria: str | None = None
    false_criteria: str | None = None


class ScoreQuestion(BaseModel):
    """A ``Score`` question over 1-10 ordered rubric levels."""

    model_config = _FROZEN

    kind: Literal["score"] = "score"
    instructions: str = Field(min_length=1)
    levels: tuple[str, ...] = Field(min_length=2, max_length=10)
    min_value: float = 1.0
    max_value: float = 10.0

    @model_validator(mode="after")
    def _validate_score(self) -> Self:
        if self.max_value <= self.min_value:
            raise ValueError("Score max_value must exceed min_value")
        if len(set(self.levels)) != len(self.levels):
            raise ValueError("Score levels must be unique")
        return self


DecisionQuestion = ChoiceQuestion | NoulQuestion | ScoreQuestion


class ChoiceAnswer(BaseModel):
    """Calibrated answer to a :class:`ChoiceQuestion`."""

    model_config = _FROZEN

    choice: str
    confidence: float = Field(ge=0.0, le=1.0)
    probabilities: dict[str, float] = Field(default_factory=dict)


class NoulAnswer(BaseModel):
    """Probability answer to a :class:`NoulQuestion`."""

    model_config = _FROZEN

    probability: float = Field(ge=0.0, le=1.0)


class ScoreAnswer(BaseModel):
    """Numeric answer to a :class:`ScoreQuestion` in its declared value range."""

    model_config = _FROZEN

    score: float
    confidence: float = Field(ge=0.0, le=1.0)
    min_value: float
    max_value: float
    probabilities: dict[str, float] = Field(default_factory=dict)


class DecisionResult(BaseModel):
    """One batch result with audit metadata for fallback and calibration."""

    model_config = _FROZEN

    requested_engine: EngineName
    engine: EngineName
    model: str | None = None
    fallback_used: bool = False
    fallback_reason: str | None = None
    latency_ms: float = Field(ge=0.0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cost_eur: float = Field(default=0.0, ge=0.0)
    choices: dict[str, ChoiceAnswer] = Field(default_factory=dict)
    nouls: dict[str, NoulAnswer] = Field(default_factory=dict)
    scores: dict[str, ScoreAnswer] = Field(default_factory=dict)

    def choice(self, question_id: str) -> ChoiceAnswer:
        """Return the answer for ``question_id`` or raise ``KeyError``."""
        return self.choices[question_id]

    def noul(self, question_id: str) -> NoulAnswer:
        """Return the answer for ``question_id`` or raise ``KeyError``."""
        return self.nouls[question_id]

    def score(self, question_id: str) -> ScoreAnswer:
        """Return the answer for ``question_id`` or raise ``KeyError``."""
        return self.scores[question_id]


class DecisionEngine(Protocol):
    """Thin adapter protocol implemented by Jev, LLM and deterministic engines."""

    @property
    def requested_engine(self) -> EngineName:
        """Backend identity requested by configuration."""

    def decide(
        self,
        state: Any,
        questions: Mapping[str, DecisionQuestion],
    ) -> DecisionResult:
        """Answer all questions in one batch within one latency budget."""


def normalize_text(value: str) -> str:
    """Lowercase, strip accents and collapse whitespace for NL matching."""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(ascii_text.lower().split())


def has_negation(text: str) -> bool:
    """Return whether an operator instruction negates a ban or Unlock action."""
    return _NEGATION_RE.search(normalize_text(text)) is not None


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 3)


def _validate_questions(
    questions: Mapping[str, DecisionQuestion],
) -> None:
    for question_id, question in questions.items():
        if not question_id:
            raise DecisionQuestionError("Question IDs must be non-empty")
        if not isinstance(question, (ChoiceQuestion, NoulQuestion, ScoreQuestion)):
            raise DecisionQuestionError(
                f"Question {question_id!r} has unsupported type "
                f"{type(question).__name__}"
            )


def _distribution(
    options: tuple[str, ...],
    winner: str,
    confidence: float,
) -> dict[str, float]:
    """Build a normalized probability map peaked on ``winner``."""
    if winner not in options:
        raise DecisionResponseError(f"Winner {winner!r} is not a valid option")
    if len(options) == 1:
        return {options[0]: 1.0}
    clamped = min(1.0, max(0.0, confidence))
    remainder = (1.0 - clamped) / (len(options) - 1)
    probabilities = {
        option: clamped if option == winner else remainder for option in options
    }
    total = sum(probabilities.values())
    if total <= _DEFAULT_PROBABILITY_EPS:
        uniform = 1.0 / len(options)
        return dict.fromkeys(options, uniform)
    return {option: round(value / total, 6) for option, value in probabilities.items()}


def _normalize_probabilities(
    raw: Mapping[str, Any],
    options: tuple[str, ...],
) -> dict[str, float]:
    """Validate and normalize provider probabilities over declared options."""
    if not raw:
        raise DecisionResponseError("Probabilities map cannot be empty")
    values: dict[str, float] = {}
    for option in options:
        if option not in raw:
            values[option] = 0.0
            continue
        candidate = raw[option]
        if isinstance(candidate, bool) or not isinstance(candidate, int | float):
            raise DecisionResponseError(f"Probability for {option!r} is not numeric")
        values[option] = float(candidate)
    unknown = set(raw) - set(options)
    if unknown:
        raise DecisionResponseError(f"Unknown probability options: {unknown}")
    if any(value < 0.0 for value in values.values()):
        raise DecisionResponseError("Probabilities must be non-negative")
    total = sum(values.values())
    if total <= _DEFAULT_PROBABILITY_EPS:
        raise DecisionResponseError("Probabilities sum to zero")
    return {option: round(value / total, 6) for option, value in values.items()}


def _max_probability_option(probabilities: Mapping[str, float]) -> str:
    return max(probabilities, key=lambda option: probabilities[option])


def _clip_unit(value: Any, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise DecisionResponseError(f"{name} must be numeric")
    number = float(value)
    if number != number:  # NaN guard without importing math-only helpers
        raise DecisionResponseError(f"{name} must be finite")
    if not 0.0 <= number <= 1.0:
        raise DecisionResponseError(f"{name} must be within [0, 1]")
    return number


def _choice_answer(
    question: ChoiceQuestion,
    choice: str,
    confidence: float,
    probabilities: Mapping[str, float] | None = None,
) -> ChoiceAnswer:
    resolved = (
        dict(probabilities)
        if probabilities is not None
        else _distribution(question.options, choice, confidence)
    )
    return ChoiceAnswer(
        choice=choice,
        confidence=round(min(1.0, max(0.0, confidence)), 4),
        probabilities=resolved,
    )


def _score_answer(
    question: ScoreQuestion,
    score: float,
    confidence: float,
    probabilities: Mapping[str, float] | None = None,
) -> ScoreAnswer:
    if not question.min_value <= score <= question.max_value:
        raise DecisionResponseError(
            f"Score {score} outside [{question.min_value}, {question.max_value}]"
        )
    resolved_probs = dict(probabilities) if probabilities is not None else {}
    return ScoreAnswer(
        score=round(score, 4),
        confidence=round(min(1.0, max(0.0, confidence)), 4),
        min_value=question.min_value,
        max_value=question.max_value,
        probabilities=resolved_probs,
    )


def _score_level_probabilities(
    question: ScoreQuestion,
    score: float,
    confidence: float,
) -> dict[str, float]:
    """Peak a score-level distribution on the nearest rubric level."""
    span = question.max_value - question.min_value
    position = (score - question.min_value) / span if span > 0 else 0.0
    index = round(position * (len(question.levels) - 1))
    index = min(len(question.levels) - 1, max(0, index))
    winner = question.levels[index]
    return _distribution(question.levels, winner, confidence)


def _empty_result(
    *,
    requested_engine: EngineName,
    engine: EngineName,
    start: float,
    model: str | None = None,
) -> DecisionResult:
    return DecisionResult(
        requested_engine=requested_engine,
        engine=engine,
        model=model,
        latency_ms=_elapsed_ms(start),
    )


def _fallback_result(
    *,
    requested_engine: EngineName,
    fallback: DecisionEngine,
    state: Any,
    questions: Mapping[str, DecisionQuestion],
    reason: str,
    start: float,
) -> DecisionResult:
    result = fallback.decide(state, questions)
    return result.model_copy(
        update={
            "requested_engine": requested_engine,
            "fallback_used": True,
            "fallback_reason": reason,
            "latency_ms": _elapsed_ms(start),
        }
    )


def _state_str(state: Any, key: str) -> str:
    if isinstance(state, Mapping):
        mapping = cast(Mapping[str, Any], state)
        value = mapping.get(key, "")
        return value if isinstance(value, str) else str(value)
    return ""


def _state_list(state: Any, key: str) -> list[Any]:
    if isinstance(state, Mapping):
        mapping = cast(Mapping[str, Any], state)
        value = mapping.get(key, ())
        if isinstance(value, list | tuple):
            return list(value)
        return []
    return []


def _alias_mapping(
    state: Any,
    key: str,
    defaults: Mapping[str, str],
) -> dict[str, str]:
    merged = {normalize_text(alias): target for alias, target in defaults.items()}
    if isinstance(state, Mapping):
        mapping = cast(Mapping[str, Any], state)
        raw = mapping.get(key)
        if isinstance(raw, Mapping):
            for alias, target in raw.items():
                if isinstance(alias, str) and isinstance(target, str):
                    merged[normalize_text(alias)] = target
    return merged


def _match_alias(text: str, aliases: Mapping[str, str]) -> str | None:
    normalized = normalize_text(text)
    tokens = set(_STOPWORDS_RE.split(normalized))
    best: tuple[int, str] | None = None
    for alias, target in aliases.items():
        if not alias:
            continue
        if alias == "sea" and not _SEA_CONTEXT_RE.search(normalized):
            continue
        if len(alias) <= 4 and " " not in alias:
            if alias not in tokens:
                continue
        elif alias not in normalized:
            continue
        if best is None or len(alias) > best[0]:
            best = (len(alias), target)
    return best[1] if best is not None else None


def _extract_clause_id(text: str) -> str | None:
    match = _CLAUSE_RE.search(text)
    return match.group(1) if match is not None else None


def _parse_segment(
    state: Any,
    segment: Mapping[str, Any],
) -> tuple[ChoiceKind, str, float]:
    """Deterministic register for one Time-Travel / Unlock segment."""
    raw_text = str(segment.get("text", ""))
    normalized = normalize_text(raw_text)
    structured = segment.get("structured_action")
    if not isinstance(structured, Mapping) and not raw_text:
        state_action = (
            state.get("structured_action") if isinstance(state, Mapping) else None
        )
        structured = state_action if isinstance(state_action, Mapping) else None
    if isinstance(structured, Mapping):
        mapping = cast(Mapping[str, Any], structured)
        move_type = mapping.get("move_type", mapping.get("action_type", ""))
        if isinstance(move_type, str) and move_type in {
            "APPLY_WAIVER",
            "INVOKE_FORCE_MAJEURE",
            "SPOT_CHARTER",
        }:
            clause_value = mapping.get("clause_id", mapping.get("target_id"))
            clause = (
                clause_value if isinstance(clause_value, str) and clause_value else None
            )
            if clause is None:
                clause = _extract_clause_id(raw_text)
            if clause is None:
                unlock_id = mapping.get("unlock_id")
                clause = (
                    unlock_id if isinstance(unlock_id, str) and unlock_id else "UNKNOWN"
                )
            return cast(ChoiceKind, move_type), clause, 0.97
    negated_value = segment.get("negated")
    negated = (
        negated_value if isinstance(negated_value, bool) else has_negation(raw_text)
    )
    for kind, needles in _UNLOCK_PATTERNS:
        if any(needle in normalized for needle in needles):
            if negated:
                return "NOOP", "UNKNOWN", 0.95
            clause = _extract_clause_id(raw_text)
            if clause is None:
                for unlock in _state_list(state, "available_unlocks"):
                    if not isinstance(unlock, Mapping):
                        continue
                    unlock_map = cast(Mapping[str, Any], unlock)
                    unlock_id = str(unlock_map.get("unlock_id", ""))
                    if unlock_id and normalize_text(unlock_id) in normalized:
                        candidate = unlock_map.get("clause_id")
                        if isinstance(candidate, str) and candidate:
                            clause = candidate
                        break
            if clause is not None:
                return kind, clause, 0.97
            return kind, "UNKNOWN", 0.72
    node_aliases = _alias_mapping(state, "node_aliases", DEFAULT_NODE_ALIASES)
    mode_aliases = _alias_mapping(state, "mode_aliases", DEFAULT_MODE_ALIASES)
    edge_aliases: dict[str, str] = {}
    if isinstance(state, Mapping):
        raw_edges = cast(Mapping[str, Any], state).get("edge_aliases")
        if isinstance(raw_edges, Mapping):
            for alias, target in raw_edges.items():
                if isinstance(alias, str) and isinstance(target, str):
                    edge_aliases[normalize_text(alias)] = target
    node = _match_alias(raw_text, node_aliases)
    if node is not None:
        if not negated:
            return "NOOP", "UNKNOWN", 0.6
        return "ban_node", node, 0.97
    mode = _match_alias(raw_text, mode_aliases)
    if mode is not None:
        if not negated:
            return "NOOP", "UNKNOWN", 0.6
        return "ban_mode", mode, 0.97
    edge = _match_alias(raw_text, edge_aliases)
    if edge is not None:
        if not negated:
            return "NOOP", "UNKNOWN", 0.6
        return "ban_edge", edge, 0.97
    if not normalized:
        return "NOOP", "UNKNOWN", 0.35
    return "CLARIFY", "UNKNOWN", 0.4


def _constraint_deterministic(
    state: Any,
    questions: Mapping[str, DecisionQuestion],
) -> tuple[dict[str, ChoiceAnswer], dict[str, NoulAnswer], dict[str, ScoreAnswer]]:
    choices: dict[str, ChoiceAnswer] = {}
    segments = _state_list(state, "segments")
    if not segments and isinstance(state, Mapping):
        mapping = cast(Mapping[str, Any], state)
        raw_segments = mapping.get("segments")
        if isinstance(raw_segments, Mapping):
            segments = [
                {"text": str(value), "index": key}
                for key, value in raw_segments.items()
            ]
    for index, raw_segment in enumerate(segments):
        segment = (
            cast(Mapping[str, Any], raw_segment)
            if isinstance(raw_segment, Mapping)
            else {"text": str(raw_segment)}
        )
        if "text" not in segment and isinstance(segment.get("segment_text"), str):
            segment = {"text": segment["segment_text"]}
        kind, target, confidence = _parse_segment(state, segment)
        kind_id = str(segment.get("kind_question_id", f"seg{index}_kind"))
        target_id = str(segment.get("target_question_id", f"seg{index}_target"))
        kind_question = questions.get(kind_id)
        if isinstance(kind_question, ChoiceQuestion):
            chosen_kind = kind if kind in kind_question.options else "CLARIFY"
            choices[kind_id] = _choice_answer(
                kind_question, chosen_kind, confidence if chosen_kind == kind else 0.4
            )
        target_question = questions.get(target_id)
        if isinstance(target_question, ChoiceQuestion):
            chosen_target = target if target in target_question.options else "UNKNOWN"
            choices[target_id] = _choice_answer(
                target_question,
                chosen_target,
                confidence if chosen_target == target else 0.4,
            )
    return choices, {}, {}


def _guardrail_deterministic(
    state: Any,
    questions: Mapping[str, DecisionQuestion],
) -> tuple[dict[str, ChoiceAnswer], dict[str, NoulAnswer], dict[str, ScoreAnswer]]:
    deterministic: Mapping[str, Any] = {}
    if isinstance(state, Mapping):
        raw = cast(Mapping[str, Any], state).get("deterministic")
        if isinstance(raw, Mapping):
            deterministic = raw
    raw_issues = deterministic.get("issues", ())
    issues = list(raw_issues) if isinstance(raw_issues, list | tuple) else []
    contradictions = _state_list(state, "contradictions")
    severity_rank = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
    max_severity = "NONE"
    max_rank = 0
    requires_escalation = False
    for raw_contradiction in contradictions:
        if not isinstance(raw_contradiction, Mapping):
            continue
        contradiction = cast(Mapping[str, Any], raw_contradiction)
        severity = str(contradiction.get("severity", "LOW")).upper()
        rank = severity_rank.get(severity, 0)
        if rank > max_rank:
            max_rank = rank
            max_severity = severity
        if bool(contradiction.get("requires_escalation", False)):
            requires_escalation = True
    noul_probability = {
        "CRITICAL": 0.97,
        "HIGH": 0.91,
        "MEDIUM": 0.68,
        "LOW": 0.42,
        "NONE": 0.02,
    }.get(max_severity, 0.02)
    if issues:
        tier: EscalationTier = "CRITICAL_BLOCK"
        tier_confidence = 0.97
    elif max_severity == "CRITICAL" and requires_escalation:
        tier = "CRITICAL_BLOCK"
        tier_confidence = 0.96
    elif max_rank >= 2 or requires_escalation:
        tier = "HUMAN_REVIEW"
        tier_confidence = 0.76 if max_severity != "HIGH" else 0.84
    elif noul_probability >= 0.5:
        tier = "HUMAN_REVIEW"
        tier_confidence = 0.7
    else:
        tier = "AUTO_SAFE"
        tier_confidence = 0.94
    risk = 1.0
    if issues:
        risk = max(risk, 9.0)
    risk += {"CRITICAL": 7.0, "HIGH": 4.0, "MEDIUM": 2.0, "LOW": 1.0}.get(
        max_severity, 0.0
    )
    if len(contradictions) >= 2:
        risk += 1.0
    if deterministic.get("unlock_checks", 0) and not deterministic.get(
        "roi_valid", True
    ):
        risk = max(risk, 10.0)
    risk = min(10.0, max(1.0, risk))
    choices: dict[str, ChoiceAnswer] = {}
    nouls: dict[str, NoulAnswer] = {}
    scores: dict[str, ScoreAnswer] = {}
    for question_id, question in questions.items():
        if isinstance(question, NoulQuestion):
            nouls[question_id] = NoulAnswer(probability=round(noul_probability, 4))
        elif isinstance(question, ChoiceQuestion):
            options = question.options
            if "escalation_tier" in question_id or tier in options:
                chosen = tier if tier in options else options[0]
                confidence = tier_confidence if chosen == tier else 0.4
                choices[question_id] = _choice_answer(question, chosen, confidence)
            else:
                choices[question_id] = _choice_answer(question, options[0], 0.5)
        elif isinstance(question, ScoreQuestion):
            score_value = min(question.max_value, max(question.min_value, risk))
            score_confidence = 0.9 if max_severity != "NONE" or issues else 0.93
            scores[question_id] = _score_answer(
                question,
                score_value,
                score_confidence,
                _score_level_probabilities(question, score_value, score_confidence),
            )
    return choices, nouls, scores


class DeterministicDecisionEngine:
    """Pure deterministic rule set for Replay/CI and automatic fallbacks."""

    _NAME: EngineName = "deterministic"
    _MODEL = "deterministic-ruleset-v1"

    @property
    def requested_engine(self) -> EngineName:
        """Return the deterministic backend identity."""
        return self._NAME

    def decide(
        self,
        state: Any,
        questions: Mapping[str, DecisionQuestion],
    ) -> DecisionResult:
        """Answer constraint and guardrail questions with calibrated rules."""
        _validate_questions(questions)
        start = time.perf_counter()
        gate = _state_str(state, "gate")
        if gate == CONSTRAINT_GATE:
            choices, nouls, scores = _constraint_deterministic(state, questions)
        elif gate == GUARDRAIL_GATE:
            choices, nouls, scores = _guardrail_deterministic(state, questions)
        else:
            choices, nouls, scores = self._generic_defaults(questions)
        return DecisionResult(
            requested_engine=self._NAME,
            engine=self._NAME,
            model=self._MODEL,
            latency_ms=_elapsed_ms(start),
            choices=choices,
            nouls=nouls,
            scores=scores,
        )

    def _generic_defaults(
        self,
        questions: Mapping[str, DecisionQuestion],
    ) -> tuple[dict[str, ChoiceAnswer], dict[str, NoulAnswer], dict[str, ScoreAnswer]]:
        choices: dict[str, ChoiceAnswer] = {}
        nouls: dict[str, NoulAnswer] = {}
        scores: dict[str, ScoreAnswer] = {}
        for question_id, question in questions.items():
            if isinstance(question, ChoiceQuestion):
                choices[question_id] = _choice_answer(
                    question, question.options[0], 0.0
                )
            elif isinstance(question, NoulQuestion):
                nouls[question_id] = NoulAnswer(probability=0.5)
            elif isinstance(question, ScoreQuestion):
                midpoint = (question.min_value + question.max_value) / 2.0
                scores[question_id] = _score_answer(question, midpoint, 0.0)
        return choices, nouls, scores


def _to_sdk_question(question: DecisionQuestion) -> Any:
    if isinstance(question, ChoiceQuestion):
        criteria: dict[str, str | None] = {
            option: question.criteria.get(option) for option in question.options
        }
        return Choice(instructions=question.instructions, criteria=criteria)
    if isinstance(question, NoulQuestion):
        criteria_obj: NoulCriteria | None = None
        if question.true_criteria is not None or question.false_criteria is not None:
            criteria_obj = NoulCriteria(
                true=question.true_criteria,
                false=question.false_criteria,
            )
        return Noul(instructions=question.instructions, criteria=criteria_obj)
    return Score(
        instructions=question.instructions,
        criteria=list(question.levels),
    )


def _collection(response: Any, attribute: str) -> Mapping[str, Any]:
    value = getattr(response, attribute, None)
    if isinstance(value, Mapping):
        return cast(Mapping[str, Any], value)
    return {}


def _parse_jev_response(
    response: Any,
    questions: Mapping[str, DecisionQuestion],
) -> tuple[dict[str, ChoiceAnswer], dict[str, NoulAnswer], dict[str, ScoreAnswer]]:
    choice_answers = _collection(response, "choices")
    noul_answers = _collection(response, "nouls")
    score_answers = _collection(response, "scores")
    choices: dict[str, ChoiceAnswer] = {}
    nouls: dict[str, NoulAnswer] = {}
    scores: dict[str, ScoreAnswer] = {}
    for question_id, question in questions.items():
        if isinstance(question, ChoiceQuestion):
            answer = choice_answers.get(question_id)
            if answer is None:
                raise DecisionResponseError(
                    f"Missing Jev choice answer for {question_id!r}"
                )
            choice = str(getattr(answer, "choice", ""))
            if choice not in question.options:
                raise DecisionResponseError(
                    f"Jev choice {choice!r} not in declared options for {question_id!r}"
                )
            raw_probs = getattr(answer, "probabilities", None)
            probabilities = (
                _normalize_probabilities(
                    cast(Mapping[str, Any], raw_probs), question.options
                )
                if isinstance(raw_probs, Mapping)
                else _distribution(
                    question.options,
                    choice,
                    _clip_unit(
                        getattr(answer, "confidence", 0.0),
                        name=f"{question_id}.confidence",
                    ),
                )
            )
            confidence = _clip_unit(
                getattr(answer, "confidence", probabilities.get(choice, 0.0)),
                name=f"{question_id}.confidence",
            )
            choices[question_id] = ChoiceAnswer(
                choice=choice,
                confidence=round(confidence, 4),
                probabilities=probabilities,
            )
        elif isinstance(question, NoulQuestion):
            answer = noul_answers.get(question_id)
            if answer is None:
                raise DecisionResponseError(
                    f"Missing Jev noul answer for {question_id!r}"
                )
            probability = _clip_unit(
                getattr(answer, "noul", None), name=f"{question_id}.noul"
            )
            nouls[question_id] = NoulAnswer(probability=round(probability, 4))
        else:
            answer = score_answers.get(question_id)
            if answer is None:
                raise DecisionResponseError(
                    f"Missing Jev score answer for {question_id!r}"
                )
            raw_score = getattr(answer, "score", None)
            if isinstance(raw_score, bool) or not isinstance(raw_score, int | float):
                raise DecisionResponseError(f"{question_id}.score must be numeric")
            levels = len(question.levels)
            raw_index = float(raw_score)
            if not 0.0 <= raw_index <= levels - 1:
                raise DecisionResponseError(
                    f"{question_id}.score raw level {raw_index} outside rubric"
                )
            span = question.max_value - question.min_value
            mapped = question.min_value + raw_index * span / (levels - 1)
            confidence = _clip_unit(
                getattr(answer, "confidence", 0.0),
                name=f"{question_id}.confidence",
            )
            raw_probs = getattr(answer, "probabilities", None)
            level_probs: dict[str, float] = {}
            if isinstance(raw_probs, Mapping):
                mapped_probs: dict[str, Any] = {}
                for key, value in raw_probs.items():
                    try:
                        level_index = int(str(key))
                    except ValueError as exc:
                        raise DecisionResponseError(
                            f"{question_id}.probabilities key {key!r} invalid"
                        ) from exc
                    if not 0 <= level_index < levels:
                        raise DecisionResponseError(
                            f"{question_id}.probabilities level {level_index} invalid"
                        )
                    mapped_probs[question.levels[level_index]] = value
                level_probs = _normalize_probabilities(mapped_probs, question.levels)
            else:
                level_probs = _score_level_probabilities(question, mapped, confidence)
            scores[question_id] = ScoreAnswer(
                score=round(mapped, 4),
                confidence=round(confidence, 4),
                min_value=question.min_value,
                max_value=question.max_value,
                probabilities=level_probs,
            )
    return choices, nouls, scores


class JevDecisionEngine:
    """TypeSafe Jev System One backend with deterministic automatic fallback."""

    _NAME: EngineName = "jev"

    def __init__(
        self,
        *,
        api_key: Any = None,
        client: Any = None,
        model: str | None = None,
        fallback: DecisionEngine | None = None,
    ) -> None:
        """Configure Jev credentials/client and the fallback engine."""
        self._api_key = self._extract_key(api_key)
        self._client = client
        self._model = model
        self._fallback: DecisionEngine = (
            fallback if fallback is not None else DeterministicDecisionEngine()
        )

    @staticmethod
    def _extract_key(api_key: Any) -> str | None:
        if api_key is None:
            return None
        if hasattr(api_key, "get_secret_value"):
            raw = str(api_key.get_secret_value())
        else:
            raw = str(api_key)
        stripped = raw.strip()
        return stripped or None

    @property
    def requested_engine(self) -> EngineName:
        """Return the Jev backend identity."""
        return self._NAME

    def _resolve_client(self) -> Any:
        if self._client is None:
            if self._api_key is None:
                raise RuntimeError("TYPESAFE_API_KEY is not configured")
            self._client = TypeSafeClient(api_key=self._api_key, model=self._model)
        return self._client

    def decide(
        self,
        state: Any,
        questions: Mapping[str, DecisionQuestion],
    ) -> DecisionResult:
        """Call ``system_one`` with parallel Choice/Noul/Score questions."""
        _validate_questions(questions)
        start = time.perf_counter()
        active_budget = get_active_llm_budget()
        if active_budget is not None:
            breach = check_live_call_budget(
                policy=active_budget.policy,
                model=self._model or "typesafe-jev",
                provider="typesafe",
                prompt_version="jev_decision.v1",
                span_name="llm.jev_decision_engine",
            )
            if breach is not None:
                return _fallback_result(
                    requested_engine=self._NAME,
                    fallback=self._fallback,
                    state=state,
                    questions=questions,
                    reason=breach,
                    start=start,
                )
        if self._client is None and self._api_key is None:
            return _fallback_result(
                requested_engine=self._NAME,
                fallback=self._fallback,
                state=state,
                questions=questions,
                reason="missing TYPESAFE_API_KEY",
                start=start,
            )
        try:
            client = self._resolve_client()
            sdk_questions = {
                question_id: _to_sdk_question(question)
                for question_id, question in questions.items()
            }
            response = client.system_one(state, sdk_questions)
            choices, nouls, scores = _parse_jev_response(response, questions)
            model = getattr(response, "model", self._model)
            raw_cost: Any = getattr(response, "cost_eur", None)
            if raw_cost is None:
                raw_cost = getattr(response, "total_cost", 0.0)
            cost_eur = (
                float(raw_cost)
                if isinstance(raw_cost, int | float)
                and not isinstance(raw_cost, bool)
                and raw_cost >= 0.0
                else 0.0
            )
            return DecisionResult(
                requested_engine=self._NAME,
                engine=self._NAME,
                model=str(model) if model is not None else None,
                latency_ms=_elapsed_ms(start),
                cost_eur=round(cost_eur, 8),
                choices=choices,
                nouls=nouls,
                scores=scores,
            )
        except Exception as exc:
            logger.warning("Jev decision call failed; using fallback: %s", exc)
            return _fallback_result(
                requested_engine=self._NAME,
                fallback=self._fallback,
                state=state,
                questions=questions,
                reason=f"jev error: {type(exc).__name__}: {exc}",
                start=start,
            )


_LLM_SYSTEM_PROMPT = (
    "You are a calibrated System One decision classifier for an industrial supply "
    "chain control tower. Answer every question in the batch as strict JSON with "
    "top-level objects 'choices', 'nouls' and 'scores', each keyed by the exact "
    "question_id from the input (never arrays). For each choice return "
    '{"choice": <allowed option>, "confidence": 0..1, "probabilities": '
    "{<option>: prob}, ...} with probabilities summing to 1. For each noul return "
    '{"probability": 0..1}. For each score return {"score": <min..max number>, '
    '"confidence": 0..1, "probabilities": {<0-based level index>: prob, ...}} '
    "where the score probabilities use 0-based rubric indices 0..N-1. Never add "
    "options or levels that were not declared in the questions. Return JSON only."
)


class LLMDecisionEngine:
    """OpenAI-compatible (DeepSeek) decision backend with validated JSON."""

    _NAME: EngineName = "llm"

    def __init__(
        self,
        config: OpenAICompatibleConfig,
        *,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        fallback: DecisionEngine | None = None,
        budget_policy: LLMBudgetPolicy | None = None,
    ) -> None:
        """Configure the LLM adapter, timeout, fallback and budget policy."""
        self._config = config
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._budget_policy = budget_policy
        self._fallback: DecisionEngine = (
            fallback if fallback is not None else DeterministicDecisionEngine()
        )

    @property
    def requested_engine(self) -> EngineName:
        """Return the LLM backend identity."""
        return self._NAME

    def build_messages(
        self,
        state: Any,
        questions: Mapping[str, DecisionQuestion],
    ) -> list[dict[str, str]]:
        """Build deterministic chat messages embedding state and question schemas."""
        payload = {
            "state": state,
            "questions": {
                question_id: question.model_dump(mode="json")
                for question_id, question in questions.items()
            },
        }
        return [
            {"role": "system", "content": _LLM_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(payload, sort_keys=True, separators=(",", ":")),
            },
        ]

    @staticmethod
    def _answer_map(
        raw: Any,
        questions: Mapping[str, DecisionQuestion],
        *,
        expected_type: type[DecisionQuestion],
        label: str,
    ) -> Mapping[str, Any]:
        """Accept a question-id mapping or an ordered answer list from the LLM."""
        if raw is None:
            return {}
        if isinstance(raw, Mapping):
            return cast(Mapping[str, Any], raw)
        if isinstance(raw, list):
            if not raw:
                return {}
            # The prompt payload is serialized with ``sort_keys=True`` so the
            # provider sees question IDs in sorted order, not dict insertion
            # order. Zip positional answers against that same sorted order.
            ordered_ids = sorted(
                question_id
                for question_id, question in questions.items()
                if isinstance(question, expected_type)
            )
            if len(raw) == len(ordered_ids) and all(
                isinstance(item, Mapping) for item in raw
            ):
                return {
                    question_id: cast(Mapping[str, Any], item)
                    for question_id, item in zip(ordered_ids, raw, strict=True)
                }
        raise DecisionResponseError(
            f"{label} must be objects keyed by question_id or an ordered answer list"
        )

    @staticmethod
    def _score_level_probabilities(
        *,
        question_id: str,
        question: ScoreQuestion,
        raw_probs: Mapping[str, Any],
        score_value: float | None = None,
    ) -> dict[str, float]:
        """Normalize score-level probabilities from 0-based or 1-based keys."""
        level_count = len(question.levels)
        parsed: list[tuple[int, Any]] = []
        for key, value in raw_probs.items():
            try:
                level_index = int(str(key))
            except ValueError as exc:
                raise DecisionResponseError(
                    f"{question_id} probability key {key!r} invalid"
                ) from exc
            parsed.append((level_index, value))
        keys = {index for index, _ in parsed}
        if keys and all(0 <= index < level_count for index in keys):
            normalized_indices = dict(parsed)
        elif keys and all(1 <= index <= level_count for index in keys):
            # DeepSeek mirrors the 1..10 score range as probability keys 1..10
            # instead of 0-based rubric indices; map them onto the levels.
            normalized_indices = {index - 1: value for index, value in parsed}
        elif keys == set(range(0, level_count + 1)):
            # Some completions emit both endpoints (0..N); drop the spurious
            # endpoint with the lower probability mass to recover N contiguous
            # levels. Tie-break against the reported score's rubric level.
            values_by_index = dict(parsed)

            def _weight(value: Any) -> float:
                if isinstance(value, bool) or not isinstance(value, int | float):
                    return 0.0
                return float(value)

            zero_based = {
                index: value for index, value in parsed if index < level_count
            }
            one_based = {index - 1: value for index, value in parsed if index >= 1}
            endpoint_zero = _weight(values_by_index[0])
            endpoint_n = _weight(values_by_index[level_count])
            if endpoint_zero > endpoint_n:
                normalized_indices = zero_based
            elif endpoint_n > endpoint_zero:
                normalized_indices = one_based
            else:
                expected_index: int | None = None
                if score_value is not None:
                    span = question.max_value - question.min_value
                    if span > 0:
                        ratio = (score_value - question.min_value) / span
                        expected_index = min(
                            level_count - 1, max(0, round(ratio * (level_count - 1)))
                        )
                if expected_index is not None:
                    zero_at = _weight(values_by_index.get(expected_index, 0.0))
                    one_at = _weight(values_by_index.get(expected_index + 1, 0.0))
                    normalized_indices = one_based if one_at > zero_at else zero_based
                else:
                    normalized_indices = zero_based
        else:
            invalid = next(
                (index for index, _ in parsed if not 0 <= index < level_count),
                parsed[0][0] if parsed else -1,
            )
            raise DecisionResponseError(
                f"{question_id} probability level {invalid} invalid"
            )
        mapped = {
            question.levels[index]: value for index, value in normalized_indices.items()
        }
        return _normalize_probabilities(mapped, question.levels)

    def _parse_content(
        self,
        content: str,
        questions: Mapping[str, DecisionQuestion],
    ) -> tuple[dict[str, ChoiceAnswer], dict[str, NoulAnswer], dict[str, ScoreAnswer]]:
        stripped = content.strip()
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            stripped = "\n".join(lines).strip()
        try:
            body = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise DecisionResponseError(
                f"LLM response is not valid JSON: {exc}"
            ) from exc
        if not isinstance(body, Mapping):
            raise DecisionResponseError("LLM response must be a JSON object")
        choices_map = self._answer_map(
            body.get("choices", {}),
            questions,
            expected_type=ChoiceQuestion,
            label="choices",
        )
        nouls_map = self._answer_map(
            body.get("nouls", {}),
            questions,
            expected_type=NoulQuestion,
            label="nouls",
        )
        scores_map = self._answer_map(
            body.get("scores", {}),
            questions,
            expected_type=ScoreQuestion,
            label="scores",
        )
        choices: dict[str, ChoiceAnswer] = {}
        nouls: dict[str, NoulAnswer] = {}
        scores: dict[str, ScoreAnswer] = {}
        for question_id, question in questions.items():
            if isinstance(question, ChoiceQuestion):
                answer = choices_map.get(question_id)
                if not isinstance(answer, Mapping):
                    raise DecisionResponseError(
                        f"Missing LLM choice answer for {question_id!r}"
                    )
                answer_map = cast(Mapping[str, Any], answer)
                choice = answer_map.get("choice")
                if not isinstance(choice, str) or choice not in question.options:
                    raise DecisionResponseError(
                        f"Invalid LLM choice {choice!r} for {question_id!r}"
                    )
                confidence = _clip_unit(
                    answer_map.get("confidence", 0.0),
                    name=f"{question_id}.confidence",
                )
                raw_probs = answer_map.get("probabilities")
                probabilities = (
                    _normalize_probabilities(
                        cast(Mapping[str, Any], raw_probs), question.options
                    )
                    if isinstance(raw_probs, Mapping)
                    else _distribution(question.options, choice, confidence)
                )
                choices[question_id] = ChoiceAnswer(
                    choice=choice,
                    confidence=round(confidence, 4),
                    probabilities=probabilities,
                )
            elif isinstance(question, NoulQuestion):
                answer = nouls_map.get(question_id)
                if not isinstance(answer, Mapping):
                    raise DecisionResponseError(
                        f"Missing LLM noul answer for {question_id!r}"
                    )
                answer_map = cast(Mapping[str, Any], answer)
                probability = _clip_unit(
                    answer_map.get("probability"),
                    name=f"{question_id}.probability",
                )
                nouls[question_id] = NoulAnswer(probability=round(probability, 4))
            else:
                answer = scores_map.get(question_id)
                if not isinstance(answer, Mapping):
                    raise DecisionResponseError(
                        f"Missing LLM score answer for {question_id!r}"
                    )
                answer_map = cast(Mapping[str, Any], answer)
                raw_score = answer_map.get("score")
                if isinstance(raw_score, bool) or not isinstance(
                    raw_score, int | float
                ):
                    raise DecisionResponseError(f"{question_id}.score must be numeric")
                score_value = float(raw_score)
                if not question.min_value <= score_value <= question.max_value:
                    raise DecisionResponseError(
                        f"{question_id}.score outside declared range"
                    )
                confidence = _clip_unit(
                    answer_map.get("confidence", 0.0),
                    name=f"{question_id}.confidence",
                )
                raw_probs = answer_map.get("probabilities")
                level_probs: dict[str, float] = {}
                if isinstance(raw_probs, Mapping):
                    level_probs = self._score_level_probabilities(
                        question_id=question_id,
                        question=question,
                        raw_probs=cast(Mapping[str, Any], raw_probs),
                        score_value=score_value,
                    )
                else:
                    level_probs = _score_level_probabilities(
                        question, score_value, confidence
                    )
                scores[question_id] = ScoreAnswer(
                    score=round(score_value, 4),
                    confidence=round(confidence, 4),
                    min_value=question.min_value,
                    max_value=question.max_value,
                    probabilities=level_probs,
                )
        return choices, nouls, scores

    def decide(
        self,
        state: Any,
        questions: Mapping[str, DecisionQuestion],
    ) -> DecisionResult:
        """Call the configured chat endpoint and validate its JSON response."""
        _validate_questions(questions)
        start = time.perf_counter()
        api_key = self._config.api_key
        if api_key is None:
            return _fallback_result(
                requested_engine=self._NAME,
                fallback=self._fallback,
                state=state,
                questions=questions,
                reason="missing LLM_API_KEY",
                start=start,
            )
        breach = check_live_call_budget(
            policy=self._budget_policy,
            model=self._config.model,
            provider=self._config.provider,
            prompt_version="llm_decision.v1",
            span_name="llm.decision_engine",
        )
        if breach is not None:
            return _fallback_result(
                requested_engine=self._NAME,
                fallback=self._fallback,
                state=state,
                questions=questions,
                reason=breach,
                start=start,
            )
        payload = {
            "model": self._config.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": self.build_messages(state, questions),
        }
        headers = {
            "Authorization": f"Bearer {api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        url = f"{self._config.base_url.rstrip('/')}/chat/completions"
        try:
            with trace_llm_call(
                "llm.decision_engine",
                attributes={
                    "model": self._config.model,
                    "provider": self._config.provider,
                },
            ) as span:
                with httpx.Client(
                    timeout=self._timeout_seconds,
                    transport=self._transport,
                ) as client:
                    response = client.post(url, json=payload, headers=headers)
                    response.raise_for_status()
                    body = response.json()
                content = body["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise DecisionResponseError(
                        "LLM returned an empty decision response"
                    )
                usage = body.get("usage") if isinstance(body, Mapping) else None
                prompt_tokens = (
                    max(0, int(usage.get("prompt_tokens", 0)))
                    if isinstance(usage, Mapping)
                    else 0
                )
                completion_tokens = (
                    max(0, int(usage.get("completion_tokens", 0)))
                    if isinstance(usage, Mapping)
                    else 0
                )
                input_cost, output_cost, total_cost = estimate_cost_breakdown_eur(
                    prompt_tokens, completion_tokens
                )
                active_budget = get_active_llm_budget()
                if active_budget is not None:
                    active_budget.record_live_call(total_cost)
                record_llm_usage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_eur=total_cost,
                    input_cost_eur=input_cost,
                    output_cost_eur=output_cost,
                    latency_ms=_elapsed_ms(start),
                    model=str(body.get("model") or self._config.model),
                    provider=self._config.provider,
                    prompt_version="llm_decision.v1",
                    budget_guard_action="allow",
                    span=span,
                )
                choices, nouls, scores = self._parse_content(content, questions)
                return DecisionResult(
                    requested_engine=self._NAME,
                    engine=self._NAME,
                    model=self._config.model,
                    latency_ms=_elapsed_ms(start),
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_eur=total_cost,
                    choices=choices,
                    nouls=nouls,
                    scores=scores,
                )
        except Exception as exc:
            logger.warning("LLM decision call failed; using fallback: %s", exc)
            return _fallback_result(
                requested_engine=self._NAME,
                fallback=self._fallback,
                state=state,
                questions=questions,
                reason=f"llm error: {type(exc).__name__}: {exc}",
                start=start,
            )


def resolve_decision_engine(settings: Settings | None = None) -> DecisionEngine:
    """Build the configured backend with an automatic deterministic fallback.

    Selecting ``jev`` or ``llm`` without provider credentials does not fail
    construction: the concrete engine advertises ``fallback_used=True`` and
    ``fallback_reason`` on each decision result so Replay/CI keep working.
    """
    resolved = settings if settings is not None else Settings()
    fallback = DeterministicDecisionEngine()
    if resolved.decision_engine == "jev":
        return JevDecisionEngine(
            api_key=resolved.typesafe_api_key,
            fallback=fallback,
        )
    if resolved.decision_engine == "llm":
        return LLMDecisionEngine(
            resolved.llm_adapter,
            fallback=fallback,
            budget_policy=LLMBudgetPolicy.from_settings(resolved),
        )
    return fallback


def coerce_decision_question(value: Any) -> DecisionQuestion:
    """Normalize a mapping/BaseModel into a typed decision question."""
    if isinstance(value, (ChoiceQuestion, NoulQuestion, ScoreQuestion)):
        return value
    if isinstance(value, BaseModel):
        raw = value.model_dump(mode="python")
    elif isinstance(value, Mapping):
        raw = dict(cast(Mapping[str, Any], value))
    else:
        raise DecisionQuestionError(
            f"Unsupported decision question type: {type(value).__name__}"
        )
    kind = raw.get("kind")
    if kind == "choice":
        return ChoiceQuestion.model_validate(raw)
    if kind == "noul":
        return NoulQuestion.model_validate(raw)
    if kind == "score":
        return ScoreQuestion.model_validate(raw)
    raise DecisionQuestionError(f"Unsupported question kind: {kind!r}")
