"""Typed Recommendation Cards synthesized from solver-verified evidence.

Pure deterministic domain builder for the Proactive Watchdog -> Approve &
Fork flow (D23). Every number comes from the OR-Tools solver/sensitivity
output or a bbox-grounded contract citation; no LLM may invent financial or
legal claims here.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal, TypeGuard

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models import SolutionPlan, SolverStatus
from .sensitivity import BindingBottleneck, SensitivityReport
from .watchdog import WatchdogAlert, canonical_json_sha256

_FROZEN = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
MoveType = Literal["APPLY_WAIVER", "INVOKE_FORCE_MAJEURE", "SPOT_CHARTER"]
DocType = Literal["MSA", "ADDENDUM", "CARRIER_TARIFF", "ADR_ESG_CHARTER"]

_REQUIRED_HASH_LENGTH = 64


class RecommendationBuildError(ValueError):
    """Raised when evidence is not solver-verified or fails closed."""


class UnlockMoveEvidence(BaseModel):
    """Pure projection of a solver-verified Unlock Move used by the synthesizer."""

    model_config = ConfigDict(frozen=True, extra="ignore", allow_inf_nan=False)

    unlock_id: str = Field(min_length=1)
    move_type: MoveType
    pdf_id: str = Field(min_length=1)
    doc_type: DocType
    entity_id: str = Field(min_length=1)
    clause_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    bbox_json: tuple[float, float, float, float]
    verbatim_quote: str = Field(min_length=1)
    source_bottleneck_ids: tuple[str, ...] = ()
    fee_eur: float = Field(ge=0.0)
    baseline_cost_eur: float = Field(ge=0.0)
    counterfactual_cost_eur: float = Field(ge=0.0)
    gross_savings_eur: float
    net_roi_eur: float
    roi_ratio: float | None = None
    unmet_avoided_tonnes: float = Field(default=0.0, ge=0.0)
    telemetry_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    verified: bool = True
    roi_verified: bool = True
    citation_verified_independently: bool = False
    verification_issues: tuple[str, ...] = ()
    counterfactual_plan_id: str = Field(min_length=1)
    counterfactual_status: SolverStatus
    solve_time_ms: float = Field(ge=0.0)

    @field_validator("bbox_json")
    @classmethod
    def _valid_bbox(
        cls,
        value: tuple[float, float, float, float],
    ) -> tuple[float, float, float, float]:
        if len(value) != 4 or not all(math.isfinite(item) for item in value):
            raise ValueError("bbox_json must contain four finite floats")
        x0, y0, x1, y1 = value
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise ValueError("bbox_json must be normalized with positive area")
        return value


class RecommendationAction(BaseModel):
    """Structured fork input the operator approves in one click."""

    model_config = _FROZEN

    move_type: MoveType
    unlock_id: str = Field(min_length=1)
    clause_id: str = Field(min_length=1)
    fork_reason: str = Field(min_length=1)


class ExpectedImpact(BaseModel):
    """Solver-proven expected impact of approving the recommended move."""

    model_config = _FROZEN

    baseline_cost_eur: float = Field(ge=0.0)
    expected_cost_eur: float = Field(ge=0.0)
    expected_cost_delta_eur: float
    expected_savings_eur: float = Field(ge=0.0)
    fee_eur: float = Field(ge=0.0)
    expected_delay_hours: float = Field(ge=0.0)
    expected_scope3_tco2e: float = Field(ge=0.0)
    unmet_avoided_tonnes: float = Field(ge=0.0)
    solver_status: SolverStatus
    counterfactual_plan_id: str = Field(min_length=1)
    counterfactual_status: SolverStatus


class CausalShadowPrice(BaseModel):
    """Binding bottleneck shadow price causally linked to the move."""

    model_config = _FROZEN

    constraint_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    shadow_price_eur_per_unit: float = Field(gt=0.0)
    unit: Literal["tonne", "lot"]
    edge_id: str | None = None
    node_id: str | None = None
    sku_id: str | None = None
    mode: str | None = None
    bucket_index: int | None = Field(default=None, ge=0)
    bucket_label: str | None = None
    source_constraint_id: str | None = None
    current_rhs: float
    slack: float = 0.0
    description: str = ""
    matched_unlock_source_ids: tuple[str, ...] = ()


class RecommendationCitation(BaseModel):
    """Verbatim PDF clause citation with normalized bbox coordinates."""

    model_config = _FROZEN

    pdf_id: str = Field(min_length=1)
    doc_type: DocType
    entity_id: str = Field(min_length=1)
    clause_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    bbox_json: tuple[float, float, float, float]
    verbatim_quote: str = Field(min_length=1)

    @field_validator("bbox_json")
    @classmethod
    def _valid_bbox(
        cls,
        value: tuple[float, float, float, float],
    ) -> tuple[float, float, float, float]:
        if len(value) != 4 or not all(math.isfinite(item) for item in value):
            raise ValueError("bbox_json must contain four finite floats")
        x0, y0, x1, y1 = value
        if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
            raise ValueError("bbox_json must be normalized with positive area")
        return value


class RecommendationHashes(BaseModel):
    """Deterministic SHA-256 evidence hashes carried by the card."""

    model_config = _FROZEN

    alert_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    trigger_evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    solver_evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    citation_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    telemetry_proof_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    dry_run_diff_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    legal_notice_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RecommendationCard(BaseModel):
    """Typed operator Recommendation Card ready for Approve & Fork."""

    model_config = _FROZEN

    recommendation_id: str = Field(min_length=1)
    dedupe_key: str = Field(min_length=1)
    incident_id: str = Field(min_length=1)
    scenario_code: str | None = None
    thread_id: str = Field(min_length=1)
    source_branch_id: str = Field(min_length=1)
    trigger: WatchdogAlert
    action: RecommendationAction
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    expected_impact: ExpectedImpact
    net_roi_eur: float
    roi_ratio: float | None = None
    shadow_price: CausalShadowPrice
    citation: RecommendationCitation
    evidence_hashes: RecommendationHashes
    created_at: datetime
    card_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("created_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


def _is_sha256(value: object) -> TypeGuard[str]:
    """Return whether ``value`` is a lowercase 64-character hex digest."""
    if not isinstance(value, str) or len(value) != _REQUIRED_HASH_LENGTH:
        return False
    return all(char in "0123456789abcdef" for char in value)


def _select_causal_bottleneck(
    sensitivity: SensitivityReport,
    move: UnlockMoveEvidence,
) -> tuple[BindingBottleneck, tuple[str, ...]]:
    """Select the highest-signal binding bottleneck linked to the move."""
    candidates = [
        bottleneck
        for bottleneck in sensitivity.binding_bottlenecks
        if bottleneck.is_binding and bottleneck.shadow_price_eur_per_unit > 0.0
    ]
    if not candidates:
        raise RecommendationBuildError(
            "Sensitivity report has no positive binding shadow price"
        )
    source_ids = tuple(item for item in move.source_bottleneck_ids if item)
    for bottleneck in candidates:
        matched = tuple(
            source_id
            for source_id in source_ids
            if bottleneck.constraint_id == source_id
            or (bottleneck.node_id is not None and bottleneck.node_id == source_id)
            or (bottleneck.edge_id is not None and bottleneck.edge_id == source_id)
            or source_id in bottleneck.constraint_id
            or bottleneck.constraint_id in source_id
        )
        if matched:
            return bottleneck, matched
    return candidates[0], ()


def _validate_unlock_move(move: UnlockMoveEvidence) -> None:
    """Fail closed unless the Unlock Move carries verified solver/legal evidence."""
    if not move.verified:
        raise RecommendationBuildError(
            f"Unlock Move {move.unlock_id!r} is not verified"
        )
    if not move.roi_verified:
        raise RecommendationBuildError(
            f"Unlock Move {move.unlock_id!r} ROI is not solver-verified"
        )
    if not move.citation_verified_independently:
        raise RecommendationBuildError(
            f"Unlock Move {move.unlock_id!r} citation was not verified "
            "independently against the PDF"
        )
    if move.verification_issues:
        raise RecommendationBuildError(
            "Unlock Move has verification issues: "
            + ", ".join(move.verification_issues)
        )
    expected_net = move.gross_savings_eur - move.fee_eur
    if abs(move.net_roi_eur - expected_net) > max(0.05, 1e-6 * abs(expected_net)):
        raise RecommendationBuildError(
            f"Unlock Move {move.unlock_id!r} net ROI {move.net_roi_eur} does not "
            f"equal gross {move.gross_savings_eur} - fee {move.fee_eur}"
        )
    if move.net_roi_eur <= 0.0:
        raise RecommendationBuildError(
            f"Unlock Move {move.unlock_id!r} has non-positive net ROI"
        )
    if not move.verbatim_quote.strip():
        raise RecommendationBuildError("Citation verbatim quote must be non-empty")


def _positive_shadow_payload(
    bottleneck: BindingBottleneck,
    matched_sources: tuple[str, ...],
) -> CausalShadowPrice:
    """Project a ``BindingBottleneck`` into the card shadow-price block."""
    return CausalShadowPrice(
        constraint_id=bottleneck.constraint_id,
        category=bottleneck.category,
        shadow_price_eur_per_unit=bottleneck.shadow_price_eur_per_unit,
        unit=bottleneck.unit,
        edge_id=bottleneck.edge_id,
        node_id=bottleneck.node_id,
        sku_id=bottleneck.sku_id,
        mode=bottleneck.mode,
        bucket_index=bottleneck.bucket_index,
        bucket_label=bottleneck.bucket_label,
        source_constraint_id=bottleneck.source_constraint_id,
        current_rhs=bottleneck.current_rhs,
        slack=bottleneck.slack,
        description=bottleneck.description,
        matched_unlock_source_ids=matched_sources,
    )


def compute_card_sha256(card: RecommendationCard) -> str:
    """Return the canonical card digest excluding the ``card_sha256`` field."""
    payload = card.model_dump(mode="json")
    payload.pop("card_sha256", None)
    return canonical_json_sha256(payload)


def build_recommendation_card(
    *,
    recommendation_id: str,
    alert: WatchdogAlert,
    incident_id: str,
    scenario_code: str | None,
    thread_id: str,
    source_branch_id: str,
    selected_plan: SolutionPlan,
    sensitivity: SensitivityReport,
    unlock_move: UnlockMoveEvidence,
    dry_run_diff: Mapping[str, object] | None,
    legal_notice_packet: Mapping[str, object] | None,
    created_at: datetime,
) -> RecommendationCard:
    """Synthesize a fail-closed Recommendation Card from solver evidence.

    Args:
        recommendation_id: Persistent recommendation identifier.
        alert: Triggering watchdog alert.
        incident_id: Incident whose solver evidence backs this recommendation.
        scenario_code: Optional headline scenario code.
        thread_id: Thread id that Approve & Fork will rehydrate/fork.
        source_branch_id: Anchor branch id (``v1`` / evidence_join).
        selected_plan: Solver-selected baseline plan.
        sensitivity: Sensitivity report carrying causal shadow prices.
        unlock_move: Verified Unlock Move with independent bbox citation.
        dry_run_diff: Optional recorded dry-run hash envelope.
        legal_notice_packet: Optional recorded legal packet envelope.
        created_at: Alert scan timestamp.

    Returns:
        Immutable typed Recommendation Card.

    Raises:
        RecommendationBuildError: If evidence is unverified or inconsistent.
    """
    if selected_plan.status not in {"OPTIMAL", "FEASIBLE"}:
        raise RecommendationBuildError(
            f"Selected plan {selected_plan.plan_id!r} is not feasible "
            f"(status={selected_plan.status!r})"
        )
    _validate_unlock_move(unlock_move)
    bottleneck, matched_sources = _select_causal_bottleneck(sensitivity, unlock_move)

    action = RecommendationAction(
        move_type=unlock_move.move_type,
        unlock_id=unlock_move.unlock_id,
        clause_id=unlock_move.clause_id,
        fork_reason=(
            f"watchdog:{alert.source}:{alert.metric}:"
            f"{alert.breach_kind}:{unlock_move.unlock_id}"
        ),
    )
    citation = RecommendationCitation(
        pdf_id=unlock_move.pdf_id,
        doc_type=unlock_move.doc_type,
        entity_id=unlock_move.entity_id,
        clause_id=unlock_move.clause_id,
        page_number=unlock_move.page_number,
        bbox_json=unlock_move.bbox_json,
        verbatim_quote=unlock_move.verbatim_quote,
    )
    shadow_price = _positive_shadow_payload(bottleneck, matched_sources)
    expected_impact = ExpectedImpact(
        baseline_cost_eur=unlock_move.baseline_cost_eur,
        expected_cost_eur=unlock_move.counterfactual_cost_eur,
        expected_cost_delta_eur=round(
            unlock_move.counterfactual_cost_eur - unlock_move.baseline_cost_eur,
            6,
        ),
        expected_savings_eur=unlock_move.gross_savings_eur,
        fee_eur=unlock_move.fee_eur,
        expected_delay_hours=selected_plan.metrics.total_delay_hours,
        expected_scope3_tco2e=selected_plan.metrics.scope3_tco2e,
        unmet_avoided_tonnes=unlock_move.unmet_avoided_tonnes,
        solver_status=selected_plan.status,
        counterfactual_plan_id=unlock_move.counterfactual_plan_id,
        counterfactual_status=unlock_move.counterfactual_status,
    )

    dry_map = dict(dry_run_diff or {})
    legal_map = dict(legal_notice_packet or {})
    raw_dry_sha = dry_map.get("diff_sha256")
    raw_legal_sha = legal_map.get(
        "legal_notice_sha256",
        dry_map.get("legal_notice_sha256"),
    )
    dry_sha = raw_dry_sha if _is_sha256(raw_dry_sha) else None
    legal_sha = raw_legal_sha if _is_sha256(raw_legal_sha) else None
    alert_digest = canonical_json_sha256(alert.model_dump(mode="json"))
    solver_payload = {
        "incident_id": incident_id,
        "plan_id": selected_plan.plan_id,
        "plan_status": selected_plan.status,
        "metrics": selected_plan.metrics.model_dump(mode="json"),
        "sensitivity": sensitivity.model_dump(mode="json"),
        "unlock_move": unlock_move.model_dump(mode="json"),
    }
    solver_digest = canonical_json_sha256(solver_payload)
    citation_digest = canonical_json_sha256(citation.model_dump(mode="json"))
    evidence_digest = canonical_json_sha256(
        {
            "alert": alert.model_dump(mode="json"),
            "alert_sha256": alert_digest,
            "trigger_evidence_sha256": alert.telemetry_sha256,
            "solver_evidence_sha256": solver_digest,
            "citation_sha256": citation_digest,
            "telemetry_proof_sha256": unlock_move.telemetry_sha256,
            "dry_run_diff_sha256": dry_sha,
            "legal_notice_sha256": legal_sha,
        }
    )
    hashes = RecommendationHashes(
        alert_sha256=alert_digest,
        trigger_evidence_sha256=alert.telemetry_sha256,
        solver_evidence_sha256=solver_digest,
        citation_sha256=citation_digest,
        telemetry_proof_sha256=unlock_move.telemetry_sha256,
        dry_run_diff_sha256=dry_sha,
        legal_notice_sha256=legal_sha,
        evidence_sha256=evidence_digest,
    )
    title = (
        f"{unlock_move.move_type.replace('_', ' ').title()} :: "
        f"{alert.source} ({alert.metric})"
    )
    summary = (
        f"{alert.metric}={alert.value:g}{(' ' + alert.unit) if alert.unit else ''} "
        f"breached {alert.comparison} {alert.threshold:g} "
        f"via {alert.breach_kind}; recommend {unlock_move.move_type} "
        f"clause {unlock_move.clause_id} for solver-verified net ROI "
        f"EUR {unlock_move.net_roi_eur:,.2f} and causal shadow price "
        f"EUR {bottleneck.shadow_price_eur_per_unit:,.2f}/{bottleneck.unit} "
        f"on {bottleneck.constraint_id}."
    )
    core = {
        "recommendation_id": recommendation_id,
        "dedupe_key": alert.dedupe_key,
        "incident_id": incident_id,
        "scenario_code": scenario_code,
        "thread_id": thread_id,
        "source_branch_id": source_branch_id,
        "trigger": alert,
        "action": action,
        "title": title,
        "summary": summary,
        "expected_impact": expected_impact,
        "net_roi_eur": unlock_move.net_roi_eur,
        "roi_ratio": unlock_move.roi_ratio,
        "shadow_price": shadow_price,
        "citation": citation,
        "evidence_hashes": hashes,
        "created_at": created_at,
    }
    provisional = RecommendationCard.model_validate(
        {**core, "card_sha256": "0" * _REQUIRED_HASH_LENGTH}
    )
    digest = compute_card_sha256(provisional)
    return provisional.model_copy(update={"card_sha256": digest})


__all__ = [
    "CausalShadowPrice",
    "DocType",
    "ExpectedImpact",
    "MoveType",
    "RecommendationAction",
    "RecommendationBuildError",
    "RecommendationCard",
    "RecommendationCitation",
    "RecommendationHashes",
    "UnlockMoveEvidence",
    "build_recommendation_card",
    "compute_card_sha256",
]
