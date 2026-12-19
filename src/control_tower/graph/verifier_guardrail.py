"""Two-layer verifier guardrail: deterministic invariants + calibrated risk (D15).

Layer 1 runs the pure ``control_tower.domain.verifier`` checks over the real
solver problem/plan/frontier, verbatim bbox citations and solver-backed Unlock
Move ROI. Layer 2 asks the configured :class:`DecisionEngine` for a parallel
``Noul`` (semantic contradiction confirmation), ``Choice`` (escalation tier)
and ``Score`` (1-10 operational risk). Deterministic failures are fail-closed:
they always override the model toward ``CRITICAL_BLOCK`` and cannot be bypassed
by a fallback or provider response.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from control_tower.config import Settings
from control_tower.domain.force_majeure import ForceMajeureEvaluation
from control_tower.domain.models import (
    ParetoFrontierResult,
    SolutionPlan,
    SolverProblem,
)
from control_tower.domain.verifier import (
    CitationClaim,
    ClauseEvidence,
    VerificationIssue,
    VerificationReport,
    WaiverRoiClaim,
    verify_citation,
    verify_pareto_frontier,
    verify_plan,
    verify_unlock_move,
)
from control_tower.graph.decision_engine import (
    GUARDRAIL_GATE,
    ChoiceQuestion,
    DecisionEngine,
    DecisionResult,
    EscalationTier,
    NoulQuestion,
    ScoreQuestion,
    resolve_decision_engine,
)

logger = logging.getLogger(__name__)

SEMANTIC_CONTRADICTION_ID = "semantic_contradiction"
ESCALATION_TIER_ID = "escalation_tier"
OPERATIONAL_RISK_ID = "operational_risk"

SEMANTIC_CONTRADICTION_THRESHOLD = 0.5
REVIEW_CONFIDENCE_THRESHOLD = 0.6
_ROI_TOL = 0.05
_BBOX_TOL = 1e-6
_FROZEN = ConfigDict(frozen=True, extra="forbid")

_TIER_OPTIONS: tuple[EscalationTier, ...] = (
    "AUTO_SAFE",
    "HUMAN_REVIEW",
    "CRITICAL_BLOCK",
)
_RISK_LEVELS: tuple[str, ...] = (
    "1 - Negligible routine risk, plan is verified and no escalation needed",
    "2 - Minor operational noise without financial or legal impact",
    "3 - Low risk needing routine monitoring",
    "4 - Moderate-low risk with limited SLA exposure",
    "5 - Moderate risk with non-critical contractual deviation",
    "6 - Elevated risk requiring operator attention before dispatch",
    "7 - High operational risk with significant EUR or SLA exposure",
    "8 - Severe risk involving material contradiction or unverified evidence",
    "9 - Critical risk with solver/bbox/ROI invariant violation",
    "10 - Catastrophic risk: unsafe to auto-commit, immediate block required",
)


class GuardrailInputError(ValueError):
    """Raised when the guardrail receives an unusable request payload."""


class ContradictionSummary(BaseModel):
    """Compact contradiction view consumed by the semantic risk layer."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    contradiction_id: str = ""
    contradiction_class: str = ""
    severity: str = "LOW"
    requires_escalation: bool = False
    entity_id: str = ""
    pdf_id: str = ""
    clause_id: str = ""
    verbatim_quote: str = ""
    erp_source: str = ""
    erp_record_pk: str = ""
    erp_facts: dict[str, Any] = Field(default_factory=dict)
    contract_facts: dict[str, Any] = Field(default_factory=dict)
    description: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _normalize_severity(cls, value: Any) -> str:
        candidate = str(value).strip().upper()
        if candidate not in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
            raise ValueError(f"Unknown contradiction severity: {value!r}")
        return candidate


class CitationCheck(BaseModel):
    """One bbox-grounded citation claim paired with optional PDF evidence."""

    model_config = _FROZEN

    citation: CitationClaim
    evidence: ClauseEvidence | None = None
    require_evidence: bool = True


class UnlockMoveCheck(BaseModel):
    """One Unlock Move claim with optional counterfactual solver context."""

    model_config = _FROZEN

    claim: WaiverRoiClaim
    clause_evidence: ClauseEvidence | None = None
    force_majeure_evaluation: ForceMajeureEvaluation | None = None
    baseline_problem: SolverProblem | None = None
    baseline_plan: SolutionPlan | None = None
    counterfactual_problem: SolverProblem | None = None
    counterfactual_plan: SolutionPlan | None = None
    require_citation: bool = True

    @property
    def has_solver_context(self) -> bool:
        """Whether all four baseline/counterfactual solver artifacts are present."""
        return all(
            item is not None
            for item in (
                self.baseline_problem,
                self.baseline_plan,
                self.counterfactual_problem,
                self.counterfactual_plan,
            )
        )


class DeterministicLayerReport(BaseModel):
    """Summary booleans/counters emitted by the deterministic verifier layer."""

    model_config = _FROZEN

    physics_checked: bool = False
    physics_valid: bool = True
    citations_checked: int = Field(default=0, ge=0)
    citations_valid: bool = True
    bbox_valid: bool = True
    unlock_checks: int = Field(default=0, ge=0)
    roi_valid: bool = True
    valid: bool = True


class VerifierGuardrailResult(BaseModel):
    """Final guardrail verdict including deterministic and semantic evidence."""

    model_config = _FROZEN

    incident_id: str | None = None
    branch_id: str | None = None
    deterministic: DeterministicLayerReport
    issues: tuple[VerificationIssue, ...] = ()
    contradictions: tuple[ContradictionSummary, ...] = ()
    deterministic_valid: bool = True
    escalation_tier: EscalationTier
    tier_probabilities: dict[str, float] = Field(default_factory=dict)
    semantic_contradiction_probability: float = Field(ge=0.0, le=1.0)
    semantic_contradiction_confirmed: bool = False
    operational_risk_score: float = Field(ge=1.0, le=10.0)
    operational_risk_confidence: float = Field(ge=0.0, le=1.0)
    risk_probabilities: dict[str, float] = Field(default_factory=dict)
    override_reasons: tuple[str, ...] = ()
    requires_escalation: bool = False
    auto_commit_allowed: bool = False
    requested_engine: str = "deterministic"
    engine: str = "deterministic"
    model: str | None = None
    fallback_used: bool = False
    fallback_reason: str | None = None
    decision_latency_ms: float = Field(default=0.0, ge=0.0)
    decision: DecisionResult


def _close(actual: float, expected: float, tolerance: float = _ROI_TOL) -> bool:
    return abs(actual - expected) <= max(tolerance, 1e-6 * abs(expected))


def _bbox_valid(bbox: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = bbox
    if not all(math.isfinite(value) for value in bbox):
        return False
    if not all(0.0 <= value <= 1.0 for value in bbox):
        return False
    return x0 < x1 and y0 < y1


def _citation_structure_issues(claim: CitationClaim) -> list[VerificationIssue]:
    entity = f"{claim.pdf_id}:{claim.clause_id}:p{claim.page_number}"
    issues: list[VerificationIssue] = []
    if not _bbox_valid(claim.bbox_json):
        issues.append(
            VerificationIssue(
                code="citation_bbox_invalid",
                message=(
                    f"bbox {claim.bbox_json} is outside normalized page bounds "
                    "or has non-positive area"
                ),
                entity_id=entity,
            )
        )
    if not claim.verbatim_quote.strip():
        issues.append(
            VerificationIssue(
                code="citation_quote_empty",
                message="Citation verbatim quote is empty",
                entity_id=entity,
            )
        )
    return issues


def _check_citation(
    check: CitationCheck,
    *,
    force_evidence: bool,
) -> list[VerificationIssue]:
    issues = _citation_structure_issues(check.citation)
    if check.evidence is None:
        if check.require_evidence or force_evidence:
            issues.append(
                VerificationIssue(
                    code="citation_evidence_missing",
                    message="No extracted PDF clause evidence supplied for citation",
                    entity_id=(
                        f"{check.citation.pdf_id}:{check.citation.clause_id}:"
                        f"p{check.citation.page_number}"
                    ),
                )
            )
        return issues
    report = verify_citation(check.citation, check.evidence)
    issues.extend(report.issues)
    return issues


def _check_unlock_claim_accounting(check: UnlockMoveCheck) -> list[VerificationIssue]:
    claim = check.claim
    issues: list[VerificationIssue] = []
    if not _close(claim.net_roi_eur, claim.gross_savings_eur - claim.fee_eur):
        issues.append(
            VerificationIssue(
                code="waiver_net_roi_mismatch",
                message=(
                    f"Claim net ROI {claim.net_roi_eur} EUR != gross "
                    f"{claim.gross_savings_eur} EUR - fee {claim.fee_eur} EUR"
                ),
                entity_id=claim.unlock_id,
            )
        )
    computed_net = claim.gross_savings_eur - claim.fee_eur
    if computed_net <= _ROI_TOL:
        issues.append(
            VerificationIssue(
                code="waiver_non_positive_roi",
                message=f"Claim net ROI {computed_net} EUR is not positive",
                entity_id=claim.unlock_id,
            )
        )
    if claim.roi_ratio is not None:
        expected_ratio = (
            claim.gross_savings_eur / claim.fee_eur if claim.fee_eur > _ROI_TOL else 0.0
        )
        if abs(claim.roi_ratio - expected_ratio) > max(
            0.05, 0.05 * abs(expected_ratio)
        ):
            issues.append(
                VerificationIssue(
                    code="waiver_roi_ratio_mismatch",
                    message=(
                        f"Claim ROI ratio {claim.roi_ratio} != expected "
                        f"{expected_ratio}"
                    ),
                    entity_id=claim.unlock_id,
                )
            )
    if check.require_citation:
        if claim.citation is None:
            issues.append(
                VerificationIssue(
                    code="citation_missing",
                    message="Unlock Move must cite a bbox-grounded contract clause",
                    entity_id=claim.unlock_id,
                )
            )
        elif check.clause_evidence is None:
            issues.append(
                VerificationIssue(
                    code="citation_evidence_missing",
                    message="No extracted PDF clause evidence supplied for citation",
                    entity_id=claim.unlock_id,
                )
            )
        else:
            issues.extend(verify_citation(claim.citation, check.clause_evidence).issues)
    if claim.move_type == "INVOKE_FORCE_MAJEURE":
        if check.force_majeure_evaluation is None:
            issues.append(
                VerificationIssue(
                    code="force_majeure_evidence_missing",
                    message=("Force Majeure Unlock Move requires telemetry evaluation"),
                    entity_id=claim.unlock_id,
                )
            )
        elif not check.force_majeure_evaluation.eligible:
            issues.append(
                VerificationIssue(
                    code="force_majeure_not_eligible",
                    message=(
                        "Telemetry evaluation blocks Force Majeure invocation: "
                        + ", ".join(check.force_majeure_evaluation.blocking_reasons)
                    ),
                    entity_id=claim.unlock_id,
                )
            )
    if (
        claim.telemetry_sha256 is not None
        and check.force_majeure_evaluation is not None
        and check.force_majeure_evaluation.telemetry_sha256 is not None
        and claim.telemetry_sha256 != check.force_majeure_evaluation.telemetry_sha256
    ):
        issues.append(
            VerificationIssue(
                code="force_majeure_telemetry_hash_mismatch",
                message="Claim telemetry SHA-256 differs from verified telemetry digest",
                entity_id=claim.unlock_id,
            )
        )
    return issues


def _deterministic_layer(
    *,
    problem: SolverProblem | None,
    plan: SolutionPlan | None,
    frontier: ParetoFrontierResult | None,
    citations: Sequence[CitationCheck],
    unlock_checks: Sequence[UnlockMoveCheck],
    contradictions: Sequence[ContradictionSummary],
    citation_require_evidence: bool,
) -> tuple[DeterministicLayerReport, tuple[VerificationIssue, ...]]:
    issues: list[VerificationIssue] = []
    physics_reports: list[VerificationReport] = []
    if frontier is not None:
        if problem is None:
            issues.append(
                VerificationIssue(
                    code="physics_problem_missing",
                    message="Pareto frontier supplied without SolverProblem",
                )
            )
        else:
            report = verify_pareto_frontier(problem, frontier)
            physics_reports.append(report)
            issues.extend(report.issues)
    if plan is not None:
        if problem is None:
            issues.append(
                VerificationIssue(
                    code="physics_problem_missing",
                    message="Plan supplied without SolverProblem",
                )
            )
        else:
            report = verify_plan(problem, plan)
            physics_reports.append(report)
            issues.extend(report.issues)
    physics_checked = bool(physics_reports)
    physics_valid = physics_checked and all(report.valid for report in physics_reports)
    if not physics_checked:
        issues.append(
            VerificationIssue(
                code="physics_evidence_missing",
                message=(
                    "Guardrail requires a solution plan or Pareto frontier backed "
                    "by SolverProblem for physics verification"
                ),
            )
        )

    for check in citations:
        issues.extend(_check_citation(check, force_evidence=citation_require_evidence))

    for unlock_check in unlock_checks:
        if unlock_check.has_solver_context:
            baseline_problem = unlock_check.baseline_problem
            baseline_plan = unlock_check.baseline_plan
            counterfactual_problem = unlock_check.counterfactual_problem
            counterfactual_plan = unlock_check.counterfactual_plan
            if (
                baseline_problem is None
                or baseline_plan is None
                or counterfactual_problem is None
                or counterfactual_plan is None
            ):
                raise GuardrailInputError(
                    "Unlock check solver context unexpectedly incomplete"
                )
            report = verify_unlock_move(
                baseline_problem=baseline_problem,
                baseline_plan=baseline_plan,
                counterfactual_problem=counterfactual_problem,
                counterfactual_plan=counterfactual_plan,
                claim=unlock_check.claim,
                clause_evidence=unlock_check.clause_evidence,
                force_majeure_evaluation=unlock_check.force_majeure_evaluation,
                require_citation=unlock_check.require_citation,
            )
            issues.extend(report.issues)
        else:
            issues.extend(_check_unlock_claim_accounting(unlock_check))
            issues.append(
                VerificationIssue(
                    code="unlock_solver_context_missing",
                    message=(
                        "Unlock Move ROI requires baseline and counterfactual "
                        "SolverProblem/SolutionPlan artifacts"
                    ),
                    entity_id=unlock_check.claim.unlock_id,
                )
            )
    roi_issue_codes = {
        "waiver_fee_mismatch",
        "counterfactual_fee_not_charged",
        "waiver_gross_savings_mismatch",
        "waiver_net_roi_mismatch",
        "waiver_non_positive_roi",
        "waiver_roi_ratio_mismatch",
        "unlock_solver_context_missing",
    }
    citation_issue_codes = {
        "citation_missing",
        "citation_evidence_missing",
        "citation_pdf_mismatch",
        "citation_clause_mismatch",
        "citation_page_mismatch",
        "citation_entity_mismatch",
        "citation_quote_not_verbatim",
        "citation_bbox_text_mismatch",
        "citation_quote_empty",
    }
    bbox_issue_codes = {
        "citation_bbox_invalid",
        "citation_evidence_bbox_invalid",
        "citation_bbox_mismatch",
    }
    roi_valid = not any(issue.code in roi_issue_codes for issue in issues)
    citations_valid = not any(issue.code in citation_issue_codes for issue in issues)
    bbox_valid = not any(issue.code in bbox_issue_codes for issue in issues)
    report_summary = DeterministicLayerReport(
        physics_checked=physics_checked,
        physics_valid=physics_valid,
        citations_checked=len(citations),
        citations_valid=citations_valid,
        bbox_valid=bbox_valid,
        unlock_checks=len(unlock_checks),
        roi_valid=roi_valid,
        valid=not issues,
    )
    return report_summary, tuple(issues)


def _coerce_citation_check(value: Any) -> CitationCheck:
    if isinstance(value, CitationCheck):
        return value
    if isinstance(value, CitationClaim):
        return CitationCheck(citation=value)
    if isinstance(value, BaseModel):
        raw = value.model_dump(mode="python")
    elif isinstance(value, Mapping):
        raw = dict(cast(Mapping[str, Any], value))
    else:
        raise GuardrailInputError(
            f"Unsupported citation check type: {type(value).__name__}"
        )
    if "citation" in raw or "claim" in raw:
        if "citation" not in raw and "claim" in raw:
            raw["citation"] = raw.pop("claim")
        return CitationCheck.model_validate(raw)
    if "pdf_id" in raw:
        return CitationCheck(citation=CitationClaim.model_validate(raw))
    raise GuardrailInputError("citation check mapping lacks citation/claim fields")


def _coerce_unlock_check(value: Any) -> UnlockMoveCheck:
    if isinstance(value, UnlockMoveCheck):
        return value
    if isinstance(value, WaiverRoiClaim):
        return UnlockMoveCheck(claim=value)
    if isinstance(value, BaseModel):
        raw = value.model_dump(mode="python")
    elif isinstance(value, Mapping):
        raw = dict(cast(Mapping[str, Any], value))
    else:
        raise GuardrailInputError(
            f"Unsupported unlock check type: {type(value).__name__}"
        )
    if "claim" in raw:
        return UnlockMoveCheck.model_validate(raw)
    if "unlock_id" in raw:
        return UnlockMoveCheck(claim=WaiverRoiClaim.model_validate(raw))
    raise GuardrailInputError("unlock check mapping lacks claim/unlock_id fields")


def _coerce_contradiction(value: Any) -> ContradictionSummary:
    if isinstance(value, ContradictionSummary):
        return value
    if isinstance(value, BaseModel):
        raw = value.model_dump(mode="python")
    elif isinstance(value, Mapping):
        raw = dict(cast(Mapping[str, Any], value))
    else:
        raise GuardrailInputError(
            f"Unsupported contradiction type: {type(value).__name__}"
        )
    if "verbatim_quote" not in raw and "citation_quote" in raw:
        raw["verbatim_quote"] = raw["citation_quote"]
    return ContradictionSummary.model_validate(raw)


def _build_decision_state(
    *,
    incident_id: str | None,
    deterministic: DeterministicLayerReport,
    issues: tuple[VerificationIssue, ...],
    contradictions: tuple[ContradictionSummary, ...],
    unlock_checks: Sequence[UnlockMoveCheck],
    plan: SolutionPlan | None,
    frontier: ParetoFrontierResult | None,
) -> dict[str, Any]:
    plan_summary: dict[str, Any] | None = None
    if plan is not None:
        plan_summary = {
            "plan_id": plan.plan_id,
            "anchor": plan.anchor,
            "status": plan.status,
            "total_cost_eur": plan.metrics.total_cost_eur,
            "scope3_tco2e": plan.metrics.scope3_tco2e,
            "vip_cliffs_triggered": list(plan.metrics.vip_cliffs_triggered),
        }
    elif frontier is not None:
        plan_summary = {
            "frontier_status": frontier.status,
            "plan_count": len(frontier.plans),
        }
    return {
        "gate": GUARDRAIL_GATE,
        "incident_id": incident_id,
        "deterministic": {
            "physics_checked": deterministic.physics_checked,
            "physics_valid": deterministic.physics_valid,
            "citations_checked": deterministic.citations_checked,
            "citations_valid": deterministic.citations_valid,
            "bbox_valid": deterministic.bbox_valid,
            "unlock_checks": deterministic.unlock_checks,
            "roi_valid": deterministic.roi_valid,
            "valid": deterministic.valid,
            "issues": [
                {
                    "code": issue.code,
                    "message": issue.message,
                    "entity_id": issue.entity_id,
                    "plan_id": issue.plan_id,
                }
                for issue in issues
            ],
        },
        "contradictions": [
            contradiction.model_dump(mode="json") for contradiction in contradictions
        ],
        "unlock_claims": [
            check.claim.model_dump(mode="json") for check in unlock_checks
        ],
        "plan_summary": plan_summary,
    }


def _build_questions() -> dict[str, ChoiceQuestion | NoulQuestion | ScoreQuestion]:
    return {
        SEMANTIC_CONTRADICTION_ID: NoulQuestion(
            instructions=(
                "Does any contract clause in the state semantically contradict the "
                "ERP facts or telemetry evidence (material conflict in SLA penalty, "
                "stoppage cliff, surcharge, ADR rule, Force Majeure eligibility or "
                "carbon penalty), rather than only differing in wording?"
            ),
            true_criteria=(
                "At least one clause materially contradicts the recorded ERP or "
                "telemetry facts and requires escalation"
            ),
            false_criteria=(
                "No material semantic contradiction is present in the supplied "
                "contradiction evidence"
            ),
        ),
        ESCALATION_TIER_ID: ChoiceQuestion(
            instructions=(
                "Choose the operational escalation tier. Deterministic physics, "
                "bbox/citation or ROI issues always require CRITICAL_BLOCK. A "
                "confirmed material contradiction or unverified critical clause "
                "requires at least HUMAN_REVIEW; clean verified plans may use "
                "AUTO_SAFE."
            ),
            options=_TIER_OPTIONS,
            criteria={
                "AUTO_SAFE": "Verified plan, valid citations/ROI and no unresolved contradiction",
                "HUMAN_REVIEW": "Material contradiction or manual operator review required",
                "CRITICAL_BLOCK": (
                    "Physics/bbox/ROI invariant failure or critical escalating "
                    "contradiction; block auto-commit"
                ),
            },
        ),
        OPERATIONAL_RISK_ID: ScoreQuestion(
            instructions=(
                "Score the overall operational risk of auto-committing this plan "
                "from 1 (negligible) to 10 (catastrophic)."
            ),
            levels=_RISK_LEVELS,
            min_value=1.0,
            max_value=10.0,
        ),
    }


def _deterministic_min_risk(
    contradictions: Sequence[ContradictionSummary],
    issues: Sequence[VerificationIssue],
) -> float:
    risk = 1.0
    if issues:
        risk = max(risk, 9.0)
    if any(
        contradiction.severity == "CRITICAL" and contradiction.requires_escalation
        for contradiction in contradictions
    ):
        risk = max(risk, 8.0)
    elif any(contradiction.severity == "HIGH" for contradiction in contradictions):
        risk = max(risk, 5.0)
    elif contradictions:
        risk = max(risk, 3.0)
    return risk


def _apply_fail_closed_overrides(
    *,
    engine_tier: EscalationTier,
    engine_tier_confidence: float,
    semantic_probability: float,
    deterministic: DeterministicLayerReport,
    contradictions: Sequence[ContradictionSummary],
) -> tuple[EscalationTier, list[str]]:
    tier = engine_tier
    reasons: list[str] = []
    if not deterministic.valid:
        if tier != "CRITICAL_BLOCK":
            reasons.append(
                "deterministic verifier reported physics/bbox/ROI issues; "
                "fail-closed CRITICAL_BLOCK override"
            )
        tier = "CRITICAL_BLOCK"
    critical_escalation = any(
        contradiction.severity == "CRITICAL" and contradiction.requires_escalation
        for contradiction in contradictions
    )
    if critical_escalation and tier != "CRITICAL_BLOCK":
        reasons.append(
            "CRITICAL contradiction requires escalation; fail-closed "
            "CRITICAL_BLOCK override"
        )
        tier = "CRITICAL_BLOCK"
    if semantic_probability >= SEMANTIC_CONTRADICTION_THRESHOLD and tier == "AUTO_SAFE":
        reasons.append(
            "semantic contradiction probability above threshold; escalating "
            "AUTO_SAFE to HUMAN_REVIEW"
        )
        tier = "HUMAN_REVIEW"
    if (
        tier == "AUTO_SAFE"
        and engine_tier_confidence < REVIEW_CONFIDENCE_THRESHOLD
        and engine_tier == "AUTO_SAFE"
    ):
        reasons.append(
            "low escalation-tier confidence; escalating AUTO_SAFE to HUMAN_REVIEW"
        )
        tier = "HUMAN_REVIEW"
    return tier, reasons


def run_verifier_guardrail(
    *,
    problem: SolverProblem | None = None,
    plan: SolutionPlan | None = None,
    frontier: ParetoFrontierResult | None = None,
    citations: Sequence[Any] = (),
    unlock_checks: Sequence[Any] = (),
    contradictions: Sequence[Any] = (),
    incident_id: str | None = None,
    branch_id: str | None = None,
    engine: DecisionEngine | None = None,
    settings: Settings | None = None,
    citation_require_evidence: bool = True,
) -> VerifierGuardrailResult:
    """Run deterministic verification then calibrated semantic risk scoring."""
    resolved_citations = tuple(_coerce_citation_check(item) for item in citations)
    resolved_unlocks = tuple(_coerce_unlock_check(item) for item in unlock_checks)
    resolved_contradictions = tuple(
        _coerce_contradiction(item) for item in contradictions
    )
    resolved_incident = incident_id
    if resolved_incident is None and problem is not None:
        resolved_incident = problem.incident_id
    if resolved_incident is None and frontier is not None:
        resolved_incident = frontier.incident_id
    deterministic, issues = _deterministic_layer(
        problem=problem,
        plan=plan,
        frontier=frontier,
        citations=resolved_citations,
        unlock_checks=resolved_unlocks,
        contradictions=resolved_contradictions,
        citation_require_evidence=citation_require_evidence,
    )
    decision_state = _build_decision_state(
        incident_id=resolved_incident,
        deterministic=deterministic,
        issues=issues,
        contradictions=resolved_contradictions,
        unlock_checks=resolved_unlocks,
        plan=plan,
        frontier=frontier,
    )
    questions = _build_questions()
    resolved_engine = (
        engine if engine is not None else resolve_decision_engine(settings)
    )
    decision = resolved_engine.decide(decision_state, questions)
    tier_answer = decision.choices[ESCALATION_TIER_ID]
    engine_tier = cast(EscalationTier, tier_answer.choice)
    noul_answer = decision.nouls[SEMANTIC_CONTRADICTION_ID]
    score_answer = decision.scores[OPERATIONAL_RISK_ID]
    final_tier, override_reasons = _apply_fail_closed_overrides(
        engine_tier=engine_tier,
        engine_tier_confidence=tier_answer.confidence,
        semantic_probability=noul_answer.probability,
        deterministic=deterministic,
        contradictions=resolved_contradictions,
    )
    semantic_confirmed = noul_answer.probability >= SEMANTIC_CONTRADICTION_THRESHOLD
    risk_floor = _deterministic_min_risk(resolved_contradictions, issues)
    risk_score = min(
        score_answer.max_value,
        max(score_answer.min_value, risk_floor, score_answer.score),
    )
    result = VerifierGuardrailResult(
        incident_id=resolved_incident,
        branch_id=branch_id,
        deterministic=deterministic,
        issues=issues,
        contradictions=resolved_contradictions,
        deterministic_valid=deterministic.valid,
        escalation_tier=final_tier,
        tier_probabilities=tier_answer.probabilities,
        semantic_contradiction_probability=noul_answer.probability,
        semantic_contradiction_confirmed=semantic_confirmed,
        operational_risk_score=round(risk_score, 4),
        operational_risk_confidence=score_answer.confidence,
        risk_probabilities=score_answer.probabilities,
        override_reasons=tuple(override_reasons),
        requires_escalation=final_tier != "AUTO_SAFE",
        auto_commit_allowed=(
            final_tier == "AUTO_SAFE"
            and deterministic.valid
            and deterministic.physics_checked
        ),
        requested_engine=decision.requested_engine,
        engine=decision.engine,
        model=decision.model,
        fallback_used=decision.fallback_used,
        fallback_reason=decision.fallback_reason,
        decision_latency_ms=decision.latency_ms,
        decision=decision,
    )
    return result


def _model_from_state(
    state: Mapping[str, Any],
    keys: tuple[str, ...],
    model_type: type[Any],
) -> Any:
    for key in keys:
        if key not in state or state[key] is None:
            continue
        value = state[key]
        if isinstance(value, model_type):
            return value
        if isinstance(value, Mapping):
            return model_type.model_validate(dict(cast(Mapping[str, Any], value)))
        if isinstance(value, BaseModel):
            return model_type.model_validate(value.model_dump(mode="python"))
        raise GuardrailInputError(
            f"state[{key!r}] must be {model_type.__name__} or mapping"
        )
    return None


def _state_sequence(state: Mapping[str, Any], *keys: str) -> list[Any]:
    for key in keys:
        value = state.get(key)
        if isinstance(value, Sequence) and not isinstance(value, str | bytes):
            return list(value)
    return []


def _state_contradictions(state: Mapping[str, Any]) -> list[Any]:
    explicit = _state_sequence(state, "contradictions", "contract_contradictions")
    if explicit:
        return explicit
    contracts = state.get("contracts_rag")
    if isinstance(contracts, Mapping):
        raw = cast(Mapping[str, Any], contracts).get("contradictions")
        if isinstance(raw, Sequence) and not isinstance(raw, str | bytes):
            return list(raw)
    if isinstance(contracts, BaseModel):
        raw = getattr(contracts, "contradictions", None)
        if isinstance(raw, Sequence) and not isinstance(raw, str | bytes):
            return list(raw)
    return []


def _node_incident_id(state: Mapping[str, Any]) -> str | None:
    for key in ("incident_id", "branch_id"):
        if key == "branch_id":
            continue
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    incident = state.get("incident")
    if isinstance(incident, Mapping):
        value = cast(Mapping[str, Any], incident).get("incident_id")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def verifier_guardrail_node(
    state: Mapping[str, Any],
    *,
    engine: DecisionEngine | None = None,
    settings: Settings | None = None,
    citation_require_evidence: bool = True,
) -> dict[str, Any]:
    """LangGraph node wrapper returning JSON-serializable ``verifier_guardrail``."""
    if not isinstance(state, Mapping):
        raise GuardrailInputError("verifier_guardrail_node state must be a mapping")
    problem = _model_from_state(
        state,
        ("solver_problem", "problem"),
        SolverProblem,
    )
    plan = _model_from_state(state, ("plan", "selected_plan"), SolutionPlan)
    frontier = _model_from_state(
        state,
        ("pareto_frontier", "frontier", "optimizer_result"),
        ParetoFrontierResult,
    )
    citations = _state_sequence(state, "citation_checks", "citations")
    unlock_checks = _state_sequence(state, "unlock_checks", "unlock_claims")
    contradictions = _state_contradictions(state)
    branch_id = state.get("branch_id")
    result = run_verifier_guardrail(
        problem=problem,
        plan=plan,
        frontier=frontier,
        citations=citations,
        unlock_checks=unlock_checks,
        contradictions=contradictions,
        incident_id=_node_incident_id(state),
        branch_id=branch_id if isinstance(branch_id, str) else None,
        engine=engine,
        settings=settings,
        citation_require_evidence=citation_require_evidence,
    )
    return {"verifier_guardrail": result.model_dump(mode="json")}


__all__ = [
    "ESCALATION_TIER_ID",
    "OPERATIONAL_RISK_ID",
    "REVIEW_CONFIDENCE_THRESHOLD",
    "SEMANTIC_CONTRADICTION_ID",
    "SEMANTIC_CONTRADICTION_THRESHOLD",
    "CitationCheck",
    "ContradictionSummary",
    "DeterministicLayerReport",
    "GuardrailInputError",
    "UnlockMoveCheck",
    "VerifierGuardrailResult",
    "run_verifier_guardrail",
    "verifier_guardrail_node",
]
