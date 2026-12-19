"""Closed-loop ``waiver_arbitrage`` node (D17).

Turns mathematically binding bottlenecks (dual shadow prices or IIS conflicts)
from ``domain/sensitivity.py`` and telemetry-verified signals from
``domain/force_majeure.py`` into targeted queries over ``rag.contract_chunks``,
deterministically re-solves candidate relaxations via ``domain/solver.py``
charging the exact contractual fee, verifies every surviving move with
``domain/verifier.py``, and emits ranked ``UnlockMove`` proposals.

Design invariants:
- No LLM performs fee extraction, ROI arithmetic, or eligibility math.
- Bottlenecks come exclusively from ``SensitivityReport``; Force Majeure
  requires an eligible ``ForceMajeureEvaluation`` with a telemetry SHA-256
  linked to the problem's incident/node/entity when present.
- Base ``MSA`` documents can never produce an ``UnlockMove``.
- Feasible counterfactual re-solves compare apples-to-apples anchors, scope
  Force Majeure SLA/cliff relief strictly to the signatory customer, charge
  per-lane fees per waived rail lane, and verify ROI + plan + citation via
  ``verify_unlock_move`` (``roi_verified=True``).
- ``INFEASIBLE`` rescues verify the counterfactual plan and citation via
  ``verify_plan`` + ``verify_citation`` while setting ``roi_verified=False``
  (no feasible baseline exists for ``verify_unlock_move``); unpriced rescues
  compare against a solver-verified ``allow_final_backlog=True`` baseline
  (no heuristic VIP cliffs).
- Independent PDF citation verification runs when ``clause_evidence_by_chunk``
  or ``pdf_dir`` is supplied (``citation_verified_independently=True``).
"""

from __future__ import annotations

import logging
import re
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol

import psycopg
import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from control_tower.domain.force_majeure import ForceMajeureEvaluation
from control_tower.domain.models import (
    TRUCK_PAYLOAD_TONNES,
    SolutionPlan,
    SolverProblem,
    SolverStatus,
    WaiverRelaxation,
)
from control_tower.domain.sensitivity import (
    BindingBottleneck,
    ConstraintCategory,
    IISConflict,
    SensitivityReport,
)
from control_tower.domain.solver import solve_single
from control_tower.domain.verifier import (
    CitationClaim,
    ClauseEvidence,
    WaiverRoiClaim,
    verify_citation,
    verify_plan,
    verify_unlock_move,
)
from control_tower.rag.retriever import BBox, DocType, RetrievalHit, RetrievalResult
from control_tower.rag.retriever import hybrid_search as default_hybrid_search
from control_tower.synthetic.pdf_factory import ClauseCitation, normalize_ws

logger = logging.getLogger(__name__)

_FROZEN: Final[ConfigDict] = ConfigDict(frozen=True, extra="forbid")
_EPS: Final[float] = 1e-6

# Actionable bottleneck lever groups prioritized when building targeted RAG queries.
# Grouping ensures a waivable contractual constraint (e.g. rail_min_lot) is never
# crowded out by higher raw per-tonne supply duals under the top-3 budget (D17).
_LEVER_GROUPS: Final[tuple[tuple[ConstraintCategory, ...], ...]] = (
    ("rail_min_lot",),
    ("disruption", "weather_closure", "operator_constraint", "edge_capacity"),
    ("terminal_supply", "hub_supply"),
)

MoveType = Literal["APPLY_WAIVER", "INVOKE_FORCE_MAJEURE", "SPOT_CHARTER"]
ExposureBasis = Literal[
    "solver_feasible_delta",
    "caller_infeasible_exposure",
    "solver_backlog_delta",
]

_RAIL_WAIVER_FEE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"(?:EUR\s*([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s*EUR)"
        r"\s+waiver\s+fee",
        re.IGNORECASE,
    ),
    re.compile(
        r"waiver\s+fee\s*(?:of\s+)?(?:EUR\s*([\d,]+(?:\.\d{1,2})?)|"
        r"([\d,]+(?:\.\d{1,2})?)\s*EUR)",
        re.IGNORECASE,
    ),
)
_SPOT_CHARTER_FEE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"spot\s+charter\s*[:\-]?\s*(?:EUR\s*([\d,]+(?:\.\d{1,2})?)|"
        r"([\d,]+(?:\.\d{1,2})?)\s*EUR)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:EUR\s*([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s*EUR)"
        r"\s+fee\s+for\s+(?:one\s+)?(?:dedicated\s+)?(?:road\s+)?"
        r"spot\s+charter",
        re.IGNORECASE,
    ),
)
_PER_LANE_RE: Final[re.Pattern[str]] = re.compile(r"\bper\s+lane\b", re.IGNORECASE)
_BBOX_CLIP_PADDING_PT: Final[float] = 0.75


class RetrieverFn(Protocol):
    """Protocol matching ``control_tower.rag.retriever.hybrid_search``."""

    def __call__(
        self,
        query: str,
        *,
        top_k: int = 5,
        doc_types: Sequence[DocType] | None = None,
        entity_ids: Sequence[str] | None = None,
        conn: psycopg.Connection[Any] | None = None,
        database_url: str | None = None,
    ) -> RetrievalResult:
        """Execute a hybrid forensic search over ``rag.contract_chunks``."""


class WaiverArbitrageConfig(BaseModel):
    """Tuning and guardrail limits for closed-loop waiver arbitrage."""

    model_config = _FROZEN

    max_bottlenecks: int = Field(default=3, ge=1, le=10)
    top_k_hits: int = Field(default=5, ge=1, le=20)
    supply_safety_margin_t: float = Field(default=0.05, ge=0.0)
    spot_charter_lot_tonnes: float = Field(default=TRUCK_PAYLOAD_TONNES, gt=0.0)
    max_re_solves: int = Field(default=6, ge=1, le=20)


class ArbitrageQueryTrace(BaseModel):
    """Audit trace of one targeted RAG lookup triggered by solver signals."""

    model_config = _FROZEN

    query: str
    doc_types: tuple[DocType, ...]
    source_bottleneck_ids: tuple[str, ...]
    hit_chunk_ids: tuple[str, ...]


class UnlockMove(BaseModel):
    """Solver-proven, bbox-grounded contractual Unlock Move ranked by net ROI."""

    model_config = _FROZEN

    unlock_id: str = Field(min_length=1)
    move_type: MoveType
    pdf_id: str = Field(min_length=1)
    doc_type: DocType
    entity_id: str = Field(min_length=1)
    clause_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    bbox_json: BBox
    verbatim_quote: str = Field(min_length=1)
    source_bottleneck_ids: tuple[str, ...]
    waiver: WaiverRelaxation
    fee_eur: float = Field(ge=0.0)
    baseline_cost_eur: float = Field(ge=0.0)
    counterfactual_cost_eur: float = Field(ge=0.0)
    gross_savings_eur: float
    net_roi_eur: float
    roi_ratio: float | None = None
    exposure_basis: ExposureBasis
    rescues_infeasible: bool = False
    unmet_avoided_tonnes: float = Field(default=0.0, ge=0.0)
    telemetry_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    verified: bool = True
    roi_verified: bool = True
    citation_verified_independently: bool = False
    verification_issues: tuple[str, ...] = ()
    counterfactual_plan_id: str
    counterfactual_status: SolverStatus
    solve_time_ms: float = Field(ge=0.0)

    @property
    def citation(self) -> ClauseCitation:
        """Return the verbatim bbox-grounded citation for downstream packets."""
        return ClauseCitation(
            pdf_id=self.pdf_id,
            doc_type=self.doc_type,
            entity_id=self.entity_id,
            clause_id=self.clause_id,
            page_number=self.page_number,
            bbox_json=self.bbox_json,
            verbatim_quote=self.verbatim_quote,
        )

    @property
    def roi_claim(self) -> WaiverRoiClaim:
        """Return a ``WaiverRoiClaim`` for ``domain/verifier.py`` audits."""
        return WaiverRoiClaim(
            unlock_id=self.unlock_id,
            move_type=self.move_type,
            fee_eur=self.fee_eur,
            gross_savings_eur=self.gross_savings_eur,
            net_roi_eur=self.net_roi_eur,
            roi_ratio=self.roi_ratio,
            citation=CitationClaim(
                pdf_id=self.pdf_id,
                doc_type=self.doc_type,
                entity_id=self.entity_id,
                clause_id=self.clause_id,
                page_number=self.page_number,
                bbox_json=self.bbox_json,
                verbatim_quote=self.verbatim_quote,
            ),
            telemetry_sha256=self.telemetry_sha256,
        )


class RejectedArbitrageCandidate(BaseModel):
    """Candidate escape hatch dropped due to eligibility, ROI, or verifier checks."""

    model_config = _FROZEN

    candidate_id: str
    move_type: MoveType
    reason: str
    pdf_id: str | None = None
    clause_id: str | None = None
    source_bottleneck_ids: tuple[str, ...] = ()
    fee_eur: float = Field(default=0.0, ge=0.0)
    gross_savings_eur: float | None = None
    net_roi_eur: float | None = None
    details: str = ""


class WaiverArbitrageResult(BaseModel):
    """Full output of the closed-loop ``waiver_arbitrage`` node."""

    model_config = _FROZEN

    incident_id: str
    baseline_status: Literal["FEASIBLE", "INFEASIBLE", "ERROR"]
    baseline_plan_id: str | None = None
    baseline_cost_eur: float | None = None
    considered_bottleneck_ids: tuple[str, ...] = ()
    queries: tuple[ArbitrageQueryTrace, ...] = ()
    unlock_moves: tuple[UnlockMove, ...] = ()
    rejected_candidates: tuple[RejectedArbitrageCandidate, ...] = ()
    total_solve_time_ms: float = Field(default=0.0, ge=0.0)
    arbitrage_time_ms: float = Field(default=0.0, ge=0.0)
    re_solve_count: int = Field(default=0, ge=0)


@dataclass(frozen=True, slots=True)
class _ParsedClauseCandidate:
    move_type: MoveType
    hit: RetrievalHit
    fee_eur: float
    per_lane: bool
    fm_evaluation: ForceMajeureEvaluation | None = None


@dataclass(frozen=True, slots=True)
class _TargetedQuery:
    query: str
    doc_types: tuple[DocType, ...]
    source_bottleneck_ids: tuple[str, ...]
    kind: Literal["rail_waiver", "spot_charter", "force_majeure"]
    fm_evaluation: ForceMajeureEvaluation | None = None


def _parse_eur_amount(
    text: str,
    patterns: Sequence[re.Pattern[str]],
) -> float | None:
    """Extract the first positive EUR fee matching any contractual pattern."""
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        raw = next((group for group in match.groups() if group is not None), None)
        if raw is None:
            continue
        cleaned = raw.replace(",", "").replace(" ", "")
        try:
            value = float(cleaned)
        except ValueError:
            continue
        if value > 0.0:
            return round(value, 2)
    return None


def _is_rail_waiver_clause(text: str) -> bool:
    lowered = text.lower()
    return (
        "waiv" in lowered
        and "rail" in lowered
        and ("minimum lot" in lowered or "min-lot" in lowered or "min lot" in lowered)
    )


def _is_spot_charter_clause(text: str) -> bool:
    lowered = text.lower()
    return "spot charter" in lowered


def _is_force_majeure_clause(text: str) -> bool:
    lowered = text.lower()
    return "force majeure" in lowered and any(
        token in lowered for token in ("relief", "suspend", "trigger", "waive")
    )


def _select_bottlenecks(
    sensitivity: SensitivityReport,
    *,
    max_bottlenecks: int,
) -> tuple[BindingBottleneck, ...]:
    """Select top actionable binding bottlenecks strictly from ``sensitivity``."""
    selected: list[BindingBottleneck] = []
    seen_ids: set[str] = set()

    # First pick the highest shadow-price leader from each distinct lever group
    # so waivable levers (e.g. rail_min_lot) survive the top-3 budget (D17).
    for group in _LEVER_GROUPS:
        if len(selected) >= max_bottlenecks:
            break
        candidates: list[BindingBottleneck] = []
        for category in group:
            entries = sensitivity.top_by_category.get(category, ())
            candidates.extend(
                b for b in entries if b.is_binding and b.shadow_price_eur_per_unit > 0
            )
        if not candidates:
            continue
        best = sorted(
            candidates,
            key=lambda b: (-b.shadow_price_eur_per_unit, b.constraint_id),
        )[0]
        if best.constraint_id not in seen_ids:
            selected.append(best)
            seen_ids.add(best.constraint_id)

    if len(selected) < max_bottlenecks:
        remaining = sorted(
            (
                b
                for b in sensitivity.binding_bottlenecks
                if b.is_binding
                and b.shadow_price_eur_per_unit > 0
                and b.constraint_id not in seen_ids
            ),
            key=lambda b: (-b.shadow_price_eur_per_unit, b.constraint_id),
        )
        for bottleneck in remaining:
            if len(selected) >= max_bottlenecks:
                break
            selected.append(bottleneck)
            seen_ids.add(bottleneck.constraint_id)

    selected.sort(key=lambda b: (-b.shadow_price_eur_per_unit, b.constraint_id))
    return tuple(selected)


def _build_targeted_queries(
    *,
    sensitivity: SensitivityReport,
    selected_bottlenecks: Sequence[BindingBottleneck],
    eligible_fm_evals: Sequence[ForceMajeureEvaluation],
    max_bottlenecks: int,
) -> tuple[_TargetedQuery, ...]:
    """Derive targeted RAG queries strictly from solver bottlenecks and FM."""
    queries: list[_TargetedQuery] = []

    if sensitivity.status == "INFEASIBLE" and sensitivity.iis is not None:
        iis = sensitivity.iis
        iis_ids = iis.constraint_ids[:max_bottlenecks]
        if iis.shortfall_by_sku_t:
            queries.append(
                _TargetedQuery(
                    query="emergency spot charter dedicated road relief fee",
                    doc_types=("CARRIER_TARIFF",),
                    source_bottleneck_ids=iis_ids,
                    kind="spot_charter",
                )
            )
        if "RAIL-MIN-LOTS" in iis.constraint_ids:
            queries.append(
                _TargetedQuery(
                    query="rail minimum lot 60 t waiver fee 72 h",
                    doc_types=("CARRIER_TARIFF",),
                    source_bottleneck_ids=("RAIL-MIN-LOTS",),
                    kind="rail_waiver",
                )
            )
    else:
        rail_ids = tuple(
            b.constraint_id
            for b in selected_bottlenecks
            if b.category == "rail_min_lot"
        )
        if rail_ids:
            queries.append(
                _TargetedQuery(
                    query="rail minimum lot 60 t waiver fee 72 h",
                    doc_types=("CARRIER_TARIFF",),
                    source_bottleneck_ids=rail_ids,
                    kind="rail_waiver",
                )
            )
        supply_or_lane_ids = tuple(
            b.constraint_id
            for b in selected_bottlenecks
            if b.category
            in {
                "terminal_supply",
                "hub_supply",
                "disruption",
                "weather_closure",
                "edge_capacity",
            }
        )
        if supply_or_lane_ids:
            queries.append(
                _TargetedQuery(
                    query="emergency spot charter dedicated road relief fee",
                    doc_types=("CARRIER_TARIFF",),
                    source_bottleneck_ids=supply_or_lane_ids,
                    kind="spot_charter",
                )
            )

    seen_fm_clauses: set[str] = set()
    for fm_eval in eligible_fm_evals:
        if fm_eval.clause_id in seen_fm_clauses:
            continue
        seen_fm_clauses.add(fm_eval.clause_id)
        source_ids: list[str] = [f"FM:{fm_eval.clause_id}"]
        if fm_eval.affected_node_id:
            source_ids.append(fm_eval.affected_node_id)
        queries.append(
            _TargetedQuery(
                query=(
                    f"Force Majeure Relief Trigger clause {fm_eval.clause_id} "
                    "Service Level Penalty suspended cliff"
                ),
                doc_types=("ADDENDUM",),
                source_bottleneck_ids=tuple(source_ids),
                kind="force_majeure",
                fm_evaluation=fm_eval,
            )
        )

    return tuple(queries)


def _resolve_clause_evidence(
    hit: RetrievalHit,
    evidence_override: Mapping[str, ClauseEvidence] | None,
    pdf_dir: Path | None,
) -> tuple[ClauseEvidence, bool]:
    """Return ``(evidence, verified_independently)`` for citation checking."""
    if evidence_override and hit.chunk_id in evidence_override:
        return evidence_override[hit.chunk_id], True

    if pdf_dir is not None:
        base_dir = pdf_dir.resolve()
        candidate_pdf = (base_dir / f"{hit.pdf_id}.pdf").resolve()
        if candidate_pdf.is_relative_to(base_dir) and candidate_pdf.is_file():
            with pymupdf.open(candidate_pdf) as doc:  # type: ignore[no-untyped-call]
                if 1 <= hit.page_number <= doc.page_count:
                    page = doc[hit.page_number - 1]
                    pw = float(page.rect.width)
                    ph = float(page.rect.height)
                    x0, y0, x1, y1 = hit.bbox_json
                    clip = pymupdf.Rect(  # type: ignore[no-untyped-call]
                        max(0.0, x0 * pw - _BBOX_CLIP_PADDING_PT),
                        max(0.0, y0 * ph - _BBOX_CLIP_PADDING_PT),
                        min(pw, x1 * pw + _BBOX_CLIP_PADDING_PT),
                        min(ph, y1 * ph + _BBOX_CLIP_PADDING_PT),
                    )
                    page_text = normalize_ws(page.get_text("text"))
                    bbox_text = normalize_ws(
                        page.get_text("text", clip=clip, sort=True)
                    )
                    return (
                        ClauseEvidence(
                            pdf_id=hit.pdf_id,
                            doc_type=hit.doc_type,
                            entity_id=hit.entity_id,
                            clause_id=hit.clause_id,
                            page_number=hit.page_number,
                            bbox_json=hit.bbox_json,
                            page_text=page_text,
                            bbox_text=bbox_text,
                        ),
                        True,
                    )

    return (
        ClauseEvidence(
            pdf_id=hit.pdf_id,
            doc_type=hit.doc_type,
            entity_id=hit.entity_id,
            clause_id=hit.clause_id,
            page_number=hit.page_number,
            bbox_json=hit.bbox_json,
            page_text=hit.content,
            bbox_text=hit.content,
        ),
        False,
    )


def _choose_spot_charter_terminal(
    problem: SolverProblem,
    iis: IISConflict,
) -> str | None:
    """Select an unbanned, undisrupted terminal for emergency spot supply."""
    banned_nodes = {
        c.target_id for c in problem.operator_constraints if c.kind == "ban_node"
    }
    disrupted_nodes: set[str] = set()
    for window in problem.disruptions:
        if window.capacity_loss_pct >= 100.0:
            disrupted_nodes.update(window.disrupted_node_ids)

    candidates = [
        node.node_id
        for node in problem.nodes
        if node.node_type == "terminal"
        and node.node_id not in banned_nodes
        and node.node_id not in disrupted_nodes
    ]
    if not candidates:
        return None

    # Prefer terminals that already stock the largest fraction of shortfall SKUs
    # (deterministic tie-break by node_id).
    shortfall_skus = set(iis.shortfall_by_sku_t)
    stocked_count: dict[str, int] = defaultdict(int)
    for inv in problem.initial_inventory:
        if (
            inv.node_id in candidates
            and inv.sku_id in shortfall_skus
            and inv.quantity_t > 0
        ):
            stocked_count[inv.node_id] += 1
    candidates.sort(key=lambda nid: (-stocked_count[nid], nid))
    return candidates[0]


def _estimate_infeasible_exposure(
    problem: SolverProblem,
    *,
    caller_exposure_eur: float | None,
) -> tuple[float, ExposureBasis, float, int]:
    """Compute honest baseline exposure for an ``INFEASIBLE`` problem.

    Returns ``(baseline_cost_eur, exposure_basis, solve_time_ms, solve_count)``.
    Never fabricates heuristic VIP cliffs; uses either caller-supplied exposure
    or the solver's own ``verify_plan``-checked ``allow_final_backlog=True``
    plan cost (transport + SLA + streak-triggered cliffs).
    """
    if caller_exposure_eur is not None:
        return caller_exposure_eur, "caller_infeasible_exposure", 0.0, 0

    backlog_problem = problem.model_copy(update={"allow_final_backlog": True})
    backlog_plan = solve_single(backlog_problem, anchor="MIN_COST")
    if backlog_plan is None:
        return 0.0, "solver_backlog_delta", 0.0, 1
    check = verify_plan(backlog_problem, backlog_plan)
    if not check.valid:
        logger.warning(
            "Backlog exposure plan failed verifier for %s: %s",
            problem.incident_id,
            [issue.code for issue in check.issues],
        )
    return (
        round(backlog_plan.metrics.total_cost_eur, 2),
        "solver_backlog_delta",
        backlog_plan.solve_time_ms,
        1,
    )


def _parse_candidate_from_hit(
    query: _TargetedQuery,
    hit: RetrievalHit,
    rejected: list[RejectedArbitrageCandidate],
) -> _ParsedClauseCandidate | None:
    """Validate and parse a contract hit into a deterministic relaxation candidate."""
    if query.kind == "rail_waiver":
        if not _is_rail_waiver_clause(hit.content):
            return None
        if hit.doc_type == "MSA":
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{hit.pdf_id}:{hit.clause_id}",
                    move_type="APPLY_WAIVER",
                    reason="base_msa_disallowed",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=query.source_bottleneck_ids,
                    details="An UnlockMove cannot cite a base MSA document",
                )
            )
            return None
        fee = _parse_eur_amount(hit.content, _RAIL_WAIVER_FEE_PATTERNS)
        if fee is None:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{hit.pdf_id}:{hit.clause_id}",
                    move_type="APPLY_WAIVER",
                    reason="fee_missing",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=query.source_bottleneck_ids,
                    details="Rail waiver clause does not state a parseable EUR fee",
                )
            )
            return None
        return _ParsedClauseCandidate(
            move_type="APPLY_WAIVER",
            hit=hit,
            fee_eur=fee,
            per_lane=bool(_PER_LANE_RE.search(hit.content)),
        )

    if query.kind == "spot_charter":
        if not _is_spot_charter_clause(hit.content):
            return None
        if hit.doc_type == "MSA":
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{hit.pdf_id}:{hit.clause_id}",
                    move_type="SPOT_CHARTER",
                    reason="base_msa_disallowed",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=query.source_bottleneck_ids,
                    details="An UnlockMove cannot cite a base MSA document",
                )
            )
            return None
        fee = _parse_eur_amount(hit.content, _SPOT_CHARTER_FEE_PATTERNS)
        if fee is None:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{hit.pdf_id}:{hit.clause_id}",
                    move_type="SPOT_CHARTER",
                    reason="fee_missing",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=query.source_bottleneck_ids,
                    details="Spot charter clause does not state a parseable EUR fee",
                )
            )
            return None
        return _ParsedClauseCandidate(
            move_type="SPOT_CHARTER",
            hit=hit,
            fee_eur=fee,
            per_lane=False,
        )

    if query.kind == "force_majeure":
        fm_eval = query.fm_evaluation
        if fm_eval is None or not _is_force_majeure_clause(hit.content):
            return None
        if hit.clause_id != fm_eval.clause_id:
            return None
        if hit.doc_type == "MSA":
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{hit.pdf_id}:{hit.clause_id}",
                    move_type="INVOKE_FORCE_MAJEURE",
                    reason="base_msa_disallowed",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=query.source_bottleneck_ids,
                    details="An UnlockMove cannot cite a base MSA document",
                )
            )
            return None
        if hit.doc_type != "ADDENDUM":
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{hit.pdf_id}:{hit.clause_id}",
                    move_type="INVOKE_FORCE_MAJEURE",
                    reason="non_addendum_force_majeure_doc",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=query.source_bottleneck_ids,
                    details=(
                        f"Force Majeure unlock requires an ADDENDUM clause, "
                        f"got {hit.doc_type}"
                    ),
                )
            )
            return None
        if fm_eval.entity_id is not None and hit.entity_id != fm_eval.entity_id:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{hit.pdf_id}:{hit.clause_id}",
                    move_type="INVOKE_FORCE_MAJEURE",
                    reason="force_majeure_entity_mismatch",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=query.source_bottleneck_ids,
                    details=(
                        f"Evaluation entity {fm_eval.entity_id!r} != "
                        f"clause entity {hit.entity_id!r}"
                    ),
                )
            )
            return None
        return _ParsedClauseCandidate(
            move_type="INVOKE_FORCE_MAJEURE",
            hit=hit,
            fee_eur=0.0,
            per_lane=False,
            fm_evaluation=fm_eval,
        )

    return None


def _build_waiver_for_candidate(
    *,
    problem: SolverProblem,
    sensitivity: SensitivityReport,
    selected_bottlenecks: Sequence[BindingBottleneck],
    candidate: _ParsedClauseCandidate,
    config: WaiverArbitrageConfig,
) -> tuple[WaiverRelaxation | None, tuple[str, ...], float, str | None]:
    """Construct a deterministic ``WaiverRelaxation`` for one parsed clause.

    Returns ``(waiver, source_bottleneck_ids, unmet_avoided_tonnes, skip_reason)``.
    """
    hit = candidate.hit
    customer_ids = {n.node_id for n in problem.nodes if n.node_type == "customer"}

    if candidate.move_type == "APPLY_WAIVER":
        rail_bottlenecks = [
            b for b in selected_bottlenecks if b.category == "rail_min_lot"
        ]
        rail_edges = sorted(
            {b.edge_id for b in rail_bottlenecks if b.edge_id is not None}
        )
        if rail_edges:
            # Prefer relaxing the single highest shadow-price rail lane first
            # so Clause 4.1 charges exactly one per-lane fee.
            rail_with_edge = [
                (b, b.edge_id) for b in rail_bottlenecks if b.edge_id is not None
            ]
            top_rail, target_edge = max(
                rail_with_edge,
                key=lambda pair: (
                    pair[0].shadow_price_eur_per_unit,
                    -len(pair[0].constraint_id),
                ),
            )
            fee = candidate.fee_eur
            return (
                WaiverRelaxation(
                    waiver_id=f"UNLOCK-{problem.incident_id}-RAIL-{hit.clause_id}-{target_edge}",
                    fee_eur=fee,
                    waive_rail_min_lots=False,
                    waived_rail_edge_ids=(target_edge,),
                ),
                (top_rail.constraint_id,),
                0.0,
                None,
            )
        if (
            sensitivity.iis is not None
            and "RAIL-MIN-LOTS" in sensitivity.iis.constraint_ids
        ):
            if candidate.per_lane:
                banned_nodes = {
                    c.target_id
                    for c in problem.operator_constraints
                    if c.kind == "ban_node"
                }
                banned_edges = {
                    c.target_id
                    for c in problem.operator_constraints
                    if c.kind == "ban_edge"
                }
                banned_modes = {
                    c.target_id
                    for c in problem.operator_constraints
                    if c.kind == "ban_mode"
                }
                if "RAIL" in banned_modes:
                    return None, ("RAIL-MIN-LOTS",), 0.0, "rail_mode_banned"
                min_lot_rail_edges = sorted(
                    edge.edge_id
                    for edge in problem.edges
                    if edge.mode == "RAIL"
                    and edge.min_lot_tonnes is not None
                    and edge.edge_id not in banned_edges
                    and edge.source_node_id not in banned_nodes
                    and edge.target_node_id not in banned_nodes
                )
                if not min_lot_rail_edges:
                    return None, ("RAIL-MIN-LOTS",), 0.0, "no_rail_min_lot_edges"
                total_fee = round(candidate.fee_eur * len(min_lot_rail_edges), 2)
                return (
                    WaiverRelaxation(
                        waiver_id=f"UNLOCK-{problem.incident_id}-RAIL-{hit.clause_id}-LANES",
                        fee_eur=total_fee,
                        waive_rail_min_lots=False,
                        waived_rail_edge_ids=tuple(min_lot_rail_edges),
                    ),
                    ("RAIL-MIN-LOTS",),
                    0.0,
                    None,
                )
            return (
                WaiverRelaxation(
                    waiver_id=f"UNLOCK-{problem.incident_id}-RAIL-{hit.clause_id}-ALL",
                    fee_eur=candidate.fee_eur,
                    waive_rail_min_lots=True,
                ),
                ("RAIL-MIN-LOTS",),
                0.0,
                None,
            )
        return None, (), 0.0, "no_binding_rail_min_lot"

    if candidate.move_type == "INVOKE_FORCE_MAJEURE":
        fm_eval = candidate.fm_evaluation
        if fm_eval is None or not fm_eval.eligible or fm_eval.telemetry_sha256 is None:
            return None, (), 0.0, "force_majeure_ineligible"
        if hit.entity_id not in customer_ids:
            return None, (), 0.0, "no_matching_customer"
        source_ids: tuple[str, ...] = (f"FM:{hit.clause_id}",)
        if fm_eval.affected_node_id:
            source_ids = (f"FM:{hit.clause_id}", fm_eval.affected_node_id)
        return (
            WaiverRelaxation(
                waiver_id=f"UNLOCK-{problem.incident_id}-FM-{hit.clause_id}-{hit.entity_id}",
                fee_eur=0.0,
                sla_penalty_discount_pct=0.0,
                sla_waived_customer_ids=(hit.entity_id,),
                cliff_waived_customer_ids=(hit.entity_id,),
            ),
            source_ids,
            0.0,
            None,
        )

    # SPOT_CHARTER
    if sensitivity.status == "INFEASIBLE" and sensitivity.iis is not None:
        iis = sensitivity.iis
        terminal_id = _choose_spot_charter_terminal(problem, iis)
        if terminal_id is None:
            return None, iis.constraint_ids, 0.0, "no_open_terminal_for_spot_charter"
        extra_skus = {
            sku_id: round(qty + config.supply_safety_margin_t, 3)
            for sku_id, qty in sorted(iis.shortfall_by_sku_t.items())
            if qty > 0.0
        }
        if not extra_skus:
            return None, iis.constraint_ids, 0.0, "zero_shortfall"
        avoided_tonnes = round(sum(iis.shortfall_by_sku_t.values()), 3)
        return (
            WaiverRelaxation(
                waiver_id=f"UNLOCK-{problem.incident_id}-SPOT-{hit.clause_id}-{terminal_id}",
                fee_eur=candidate.fee_eur,
                extra_terminal_supply_t={terminal_id: extra_skus},
            ),
            iis.constraint_ids,
            avoided_tonnes,
            None,
        )

    # Feasible spot-charter relief targeting the top supply bottleneck.
    supply_match = next(
        (
            (b, b.node_id, b.sku_id)
            for b in selected_bottlenecks
            if b.category in {"terminal_supply", "hub_supply"}
            and b.node_id is not None
            and b.sku_id is not None
        ),
        None,
    )
    if supply_match is None:
        return None, (), 0.0, "no_supply_bottleneck_for_spot_charter"
    supply_bottleneck, supply_node_id, supply_sku_id = supply_match
    return (
        WaiverRelaxation(
            waiver_id=(
                f"UNLOCK-{problem.incident_id}-SPOT-{hit.clause_id}-"
                f"{supply_node_id}-{supply_sku_id}"
            ),
            fee_eur=candidate.fee_eur,
            extra_terminal_supply_t={
                supply_node_id: {supply_sku_id: config.spot_charter_lot_tonnes}
            },
        ),
        (supply_bottleneck.constraint_id,),
        0.0,
        None,
    )


def run_waiver_arbitrage(
    *,
    problem: SolverProblem,
    baseline_plan: SolutionPlan | None,
    sensitivity: SensitivityReport,
    force_majeure_evaluations: Sequence[ForceMajeureEvaluation] = (),
    infeasible_exposure_eur: float | None = None,
    conn: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
    retriever: RetrieverFn | None = None,
    clause_evidence_by_chunk: Mapping[str, ClauseEvidence] | None = None,
    pdf_dir: Path | None = None,
    config: WaiverArbitrageConfig | None = None,
) -> WaiverArbitrageResult:
    """Execute the closed-loop IIS/shadow-price -> RAG -> solver arbitrage step.

    Args:
        problem: Pure ``SolverProblem`` representing the current branch.
        baseline_plan: Selected feasible plan, or ``None`` when ``INFEASIBLE``.
        sensitivity: Output from ``domain/sensitivity.py`` for this branch.
        force_majeure_evaluations: Deterministic evaluations from
            ``domain/force_majeure.py``.
        infeasible_exposure_eur: Optional caller-provided failure exposure (EUR)
            used when ``baseline_plan`` is ``None`` (e.g. Gold 72 h exposure).
        conn: Optional open PostgreSQL connection for ``rag.contract_chunks``.
        database_url: Optional PostgreSQL DSN override.
        retriever: Optional override matching ``hybrid_search`` signature.
        clause_evidence_by_chunk: Optional trusted page-level clause evidence
            for strict ``domain/verifier.py`` citation verification.
        pdf_dir: Optional directory containing ``<pdf_id>.pdf`` files used for
            independent PyMuPDF page/bbox extraction when overrides are absent.
        config: Optional arbitrage limits and tuning parameters.

    Returns:
        ``WaiverArbitrageResult`` with solver-verified ``UnlockMove`` proposals
        ordered deterministically by descending ``net_roi_eur``.

    Raises:
        ValueError: If ``sensitivity`` does not match ``problem`` or lacks a
            required baseline plan / IIS payload.
    """
    started = time.perf_counter()
    cfg = config or WaiverArbitrageConfig()
    search_fn: RetrieverFn = retriever or default_hybrid_search

    if sensitivity.incident_id != problem.incident_id:
        raise ValueError(
            f"Sensitivity incident_id {sensitivity.incident_id!r} != "
            f"problem incident_id {problem.incident_id!r}"
        )
    if sensitivity.status == "ERROR":
        return WaiverArbitrageResult(
            incident_id=problem.incident_id,
            baseline_status="ERROR",
            arbitrage_time_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )
    if sensitivity.status == "FEASIBLE" and baseline_plan is None:
        raise ValueError("FEASIBLE sensitivity report requires a baseline_plan")
    if sensitivity.status == "INFEASIBLE" and sensitivity.iis is None:
        raise ValueError("INFEASIBLE sensitivity report requires an iis conflict")
    if sensitivity.status == "INFEASIBLE" and baseline_plan is not None:
        raise ValueError(
            "INFEASIBLE sensitivity report must not include a feasible baseline_plan"
        )

    rejected: list[RejectedArbitrageCandidate] = []
    eligible_fm_evals: list[ForceMajeureEvaluation] = []
    problem_node_ids = {n.node_id for n in problem.nodes}
    for fm_eval in force_majeure_evaluations:
        if not fm_eval.eligible:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"FM:{fm_eval.clause_id}:{fm_eval.affected_node_id or 'UNKNOWN'}",
                    move_type="INVOKE_FORCE_MAJEURE",
                    reason="force_majeure_ineligible",
                    clause_id=fm_eval.clause_id,
                    details=", ".join(fm_eval.blocking_reasons)
                    or "Telemetry did not meet Force Majeure thresholds",
                )
            )
            continue
        if fm_eval.telemetry_sha256 is None:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"FM:{fm_eval.clause_id}:{fm_eval.affected_node_id or 'UNKNOWN'}",
                    move_type="INVOKE_FORCE_MAJEURE",
                    reason="force_majeure_missing_telemetry_hash",
                    clause_id=fm_eval.clause_id,
                    details="Eligible Force Majeure lacks SHA-256 telemetry digest",
                )
            )
            continue
        if (
            fm_eval.incident_id is not None
            and fm_eval.incident_id != problem.incident_id
        ):
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"FM:{fm_eval.clause_id}:{fm_eval.affected_node_id or 'UNKNOWN'}",
                    move_type="INVOKE_FORCE_MAJEURE",
                    reason="force_majeure_incident_mismatch",
                    clause_id=fm_eval.clause_id,
                    details=(
                        f"Evaluation incident_id {fm_eval.incident_id!r} != "
                        f"problem incident_id {problem.incident_id!r}"
                    ),
                )
            )
            continue
        if (
            fm_eval.affected_node_id is not None
            and fm_eval.affected_node_id not in problem_node_ids
        ):
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"FM:{fm_eval.clause_id}:{fm_eval.affected_node_id}",
                    move_type="INVOKE_FORCE_MAJEURE",
                    reason="force_majeure_node_not_in_problem",
                    clause_id=fm_eval.clause_id,
                    details=(
                        f"Affected node {fm_eval.affected_node_id!r} is not "
                        f"present in problem {problem.incident_id!r}"
                    ),
                )
            )
            continue
        eligible_fm_evals.append(fm_eval)

    selected_bottlenecks = (
        _select_bottlenecks(sensitivity, max_bottlenecks=cfg.max_bottlenecks)
        if sensitivity.status == "FEASIBLE"
        else ()
    )
    considered_ids = (
        tuple(sensitivity.iis.constraint_ids[: cfg.max_bottlenecks])
        if sensitivity.status == "INFEASIBLE" and sensitivity.iis is not None
        else tuple(b.constraint_id for b in selected_bottlenecks)
    )

    targeted_queries = _build_targeted_queries(
        sensitivity=sensitivity,
        selected_bottlenecks=selected_bottlenecks,
        eligible_fm_evals=eligible_fm_evals,
        max_bottlenecks=cfg.max_bottlenecks,
    )

    query_traces: list[ArbitrageQueryTrace] = []
    candidates: list[_ParsedClauseCandidate] = []
    seen_candidates: set[tuple[str, str, str, str]] = set()

    for tq in targeted_queries:
        result = search_fn(
            tq.query,
            top_k=cfg.top_k_hits,
            doc_types=tq.doc_types,
            conn=conn,
            database_url=database_url,
        )
        query_traces.append(
            ArbitrageQueryTrace(
                query=tq.query,
                doc_types=tq.doc_types,
                source_bottleneck_ids=tq.source_bottleneck_ids,
                hit_chunk_ids=tuple(hit.chunk_id for hit in result.hits),
            )
        )
        for hit in result.hits:
            parsed = _parse_candidate_from_hit(tq, hit, rejected)
            if parsed is None:
                continue
            dedup_key = (
                parsed.move_type,
                parsed.hit.pdf_id,
                parsed.hit.clause_id,
                parsed.hit.entity_id,
            )
            if dedup_key in seen_candidates:
                continue
            seen_candidates.add(dedup_key)
            candidates.append(parsed)

    unlock_moves: list[UnlockMove] = []
    total_solve_ms = 0.0
    re_solve_count = 0
    baseline_anchor = baseline_plan.anchor if baseline_plan is not None else "MIN_COST"

    # Lazily compute infeasible failure exposure only if a rescue solves cleanly.
    cached_infeasible_exposure: tuple[float, ExposureBasis] | None = None

    for candidate in candidates:
        if re_solve_count >= cfg.max_re_solves:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{candidate.hit.pdf_id}:{candidate.hit.clause_id}",
                    move_type=candidate.move_type,
                    reason="max_re_solves_exhausted",
                    pdf_id=candidate.hit.pdf_id,
                    clause_id=candidate.hit.clause_id,
                    fee_eur=candidate.fee_eur,
                    details=(
                        f"Skipped because max_re_solves={cfg.max_re_solves} was reached"
                    ),
                )
            )
            continue
        waiver, source_ids, avoided_tonnes, skip_reason = _build_waiver_for_candidate(
            problem=problem,
            sensitivity=sensitivity,
            selected_bottlenecks=selected_bottlenecks,
            candidate=candidate,
            config=cfg,
        )
        if waiver is None:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=f"{candidate.hit.pdf_id}:{candidate.hit.clause_id}",
                    move_type=candidate.move_type,
                    reason=skip_reason or "clause_not_actionable",
                    pdf_id=candidate.hit.pdf_id,
                    clause_id=candidate.hit.clause_id,
                    source_bottleneck_ids=source_ids,
                    fee_eur=candidate.fee_eur,
                )
            )
            continue

        cf_problem = problem.model_copy(update={"waivers": (*problem.waivers, waiver)})
        re_solve_count += 1
        cf_plan = solve_single(cf_problem, anchor=baseline_anchor)
        if cf_plan is None:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=waiver.waiver_id,
                    move_type=candidate.move_type,
                    reason="counterfactual_infeasible",
                    pdf_id=candidate.hit.pdf_id,
                    clause_id=candidate.hit.clause_id,
                    source_bottleneck_ids=source_ids,
                    fee_eur=waiver.fee_eur,
                    details=f"Counterfactual solve under anchor {baseline_anchor} failed",
                )
            )
            continue

        total_solve_ms += cf_plan.solve_time_ms
        fee_eur = round(waiver.fee_eur, 2)
        rescues_infeasible = baseline_plan is None

        if baseline_plan is not None:
            base_cost = baseline_plan.metrics.total_cost_eur
            exposure_basis: ExposureBasis = "solver_feasible_delta"
        else:
            if cached_infeasible_exposure is None:
                (
                    cached_base_cost,
                    cached_basis,
                    backlog_ms,
                    backlog_count,
                ) = _estimate_infeasible_exposure(
                    problem,
                    caller_exposure_eur=infeasible_exposure_eur,
                )
                total_solve_ms += backlog_ms
                re_solve_count += backlog_count
                cached_infeasible_exposure = (cached_base_cost, cached_basis)
            base_cost, exposure_basis = cached_infeasible_exposure

        cf_cost = cf_plan.metrics.total_cost_eur
        gross_savings = round(base_cost - (cf_cost - fee_eur), 2)
        net_roi = round(gross_savings - fee_eur, 2)
        roi_ratio = round(gross_savings / fee_eur, 4) if fee_eur > _EPS else None

        # Require positive net ROI for feasible optimizations and caller-priced
        # rescues; keep unpriced backlog-delta rescues that restore feasibility
        # (with their real solver delta and roi_verified=False).
        if net_roi <= _EPS and exposure_basis != "solver_backlog_delta":
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=waiver.waiver_id,
                    move_type=candidate.move_type,
                    reason="non_positive_net_roi",
                    pdf_id=candidate.hit.pdf_id,
                    clause_id=candidate.hit.clause_id,
                    source_bottleneck_ids=source_ids,
                    fee_eur=fee_eur,
                    gross_savings_eur=gross_savings,
                    net_roi_eur=net_roi,
                    details=(
                        f"Solver counterfactual yielded {net_roi:.2f} EUR net ROI "
                        f"(fee {fee_eur:.2f} EUR, gross {gross_savings:.2f} EUR)"
                    ),
                )
            )
            continue

        hit = candidate.hit
        telemetry_sha256 = (
            candidate.fm_evaluation.telemetry_sha256
            if candidate.fm_evaluation is not None
            else None
        )
        claim = WaiverRoiClaim(
            unlock_id=waiver.waiver_id,
            move_type=candidate.move_type,
            fee_eur=fee_eur,
            gross_savings_eur=gross_savings,
            net_roi_eur=net_roi,
            roi_ratio=roi_ratio,
            citation=CitationClaim(
                pdf_id=hit.pdf_id,
                doc_type=hit.doc_type,
                entity_id=hit.entity_id,
                clause_id=hit.clause_id,
                page_number=hit.page_number,
                bbox_json=hit.bbox_json,
                verbatim_quote=hit.content,
            ),
            telemetry_sha256=telemetry_sha256,
        )
        evidence, citation_independent = _resolve_clause_evidence(
            hit, clause_evidence_by_chunk, pdf_dir
        )

        if baseline_plan is not None:
            verification = verify_unlock_move(
                baseline_problem=problem,
                baseline_plan=baseline_plan,
                counterfactual_problem=cf_problem,
                counterfactual_plan=cf_plan,
                claim=claim,
                clause_evidence=evidence,
                force_majeure_evaluation=candidate.fm_evaluation,
                require_citation=True,
            )
            issue_codes = tuple(issue.code for issue in verification.issues)
            is_valid = verification.valid
            roi_verified = verification.valid
        else:
            plan_check = verify_plan(cf_problem, cf_plan)
            citation_claim = claim.citation
            if citation_claim is None:
                raise ValueError("UnlockMove claim requires a bbox-grounded citation")
            cite_check = verify_citation(citation_claim, evidence)
            issue_codes = tuple(
                issue.code for issue in (*plan_check.issues, *cite_check.issues)
            )
            is_valid = plan_check.valid and cite_check.valid
            roi_verified = False

        if not is_valid:
            rejected.append(
                RejectedArbitrageCandidate(
                    candidate_id=waiver.waiver_id,
                    move_type=candidate.move_type,
                    reason="verifier_failed",
                    pdf_id=hit.pdf_id,
                    clause_id=hit.clause_id,
                    source_bottleneck_ids=source_ids,
                    fee_eur=fee_eur,
                    gross_savings_eur=gross_savings,
                    net_roi_eur=net_roi,
                    details=", ".join(issue_codes),
                )
            )
            continue

        unlock_moves.append(
            UnlockMove(
                unlock_id=waiver.waiver_id,
                move_type=candidate.move_type,
                pdf_id=hit.pdf_id,
                doc_type=hit.doc_type,
                entity_id=hit.entity_id,
                clause_id=hit.clause_id,
                page_number=hit.page_number,
                bbox_json=hit.bbox_json,
                verbatim_quote=hit.content,
                source_bottleneck_ids=source_ids,
                waiver=waiver,
                fee_eur=fee_eur,
                baseline_cost_eur=round(base_cost, 2),
                counterfactual_cost_eur=round(cf_cost, 2),
                gross_savings_eur=gross_savings,
                net_roi_eur=net_roi,
                roi_ratio=roi_ratio,
                exposure_basis=exposure_basis,
                rescues_infeasible=rescues_infeasible,
                unmet_avoided_tonnes=avoided_tonnes,
                telemetry_sha256=telemetry_sha256,
                verified=True,
                roi_verified=roi_verified,
                citation_verified_independently=citation_independent,
                verification_issues=(),
                counterfactual_plan_id=cf_plan.plan_id,
                counterfactual_status=cf_plan.status,
                solve_time_ms=round(cf_plan.solve_time_ms, 2),
            )
        )

    unlock_moves.sort(
        key=lambda m: (
            not (m.net_roi_eur > _EPS),
            -m.net_roi_eur,
            m.fee_eur,
            m.unlock_id,
        )
    )

    baseline_cost_out: float | None = None
    if baseline_plan is not None:
        baseline_cost_out = round(baseline_plan.metrics.total_cost_eur, 2)
    elif cached_infeasible_exposure is not None:
        baseline_cost_out = cached_infeasible_exposure[0]

    logger.info(
        "waiver_arbitrage incident=%s status=%s bottlenecks=%d queries=%d "
        "re_solves=%d unlocks=%d rejected=%d",
        problem.incident_id,
        sensitivity.status,
        len(considered_ids),
        len(query_traces),
        re_solve_count,
        len(unlock_moves),
        len(rejected),
    )

    return WaiverArbitrageResult(
        incident_id=problem.incident_id,
        baseline_status=sensitivity.status,
        baseline_plan_id=baseline_plan.plan_id if baseline_plan is not None else None,
        baseline_cost_eur=baseline_cost_out,
        considered_bottleneck_ids=considered_ids,
        queries=tuple(query_traces),
        unlock_moves=tuple(unlock_moves),
        rejected_candidates=tuple(rejected),
        total_solve_time_ms=round(total_solve_ms, 2),
        arbitrage_time_ms=round((time.perf_counter() - started) * 1000.0, 2),
        re_solve_count=re_solve_count,
    )


def waiver_arbitrage_node(
    state: Mapping[str, Any],
    *,
    conn: psycopg.Connection[Any] | None = None,
    database_url: str | None = None,
    retriever: RetrieverFn | None = None,
    clause_evidence_by_chunk: Mapping[str, ClauseEvidence] | None = None,
    pdf_dir: Path | None = None,
    config: WaiverArbitrageConfig | None = None,
) -> dict[str, Any]:
    """LangGraph-compatible node wrapper emitting JSON-serializable state updates.

    Expected state keys:
    - ``solver_problem``: ``SolverProblem`` or validated JSON dict
    - ``sensitivity_report``: ``SensitivityReport`` or validated JSON dict
    - ``baseline_plan``: optional ``SolutionPlan`` or validated JSON dict
    - ``force_majeure_evaluations``: optional sequence of
      ``ForceMajeureEvaluation`` or dicts
    - ``infeasible_exposure_eur``: optional float failure exposure
    """
    problem = SolverProblem.model_validate(state["solver_problem"])
    sensitivity = SensitivityReport.model_validate(state["sensitivity_report"])
    raw_plan = state.get("baseline_plan")
    baseline_plan = (
        SolutionPlan.model_validate(raw_plan) if raw_plan is not None else None
    )
    raw_fm = state.get("force_majeure_evaluations", ())
    fm_evals = tuple(ForceMajeureEvaluation.model_validate(item) for item in raw_fm)
    exposure = state.get("infeasible_exposure_eur")
    infeasible_exposure = float(exposure) if exposure is not None else None

    result = run_waiver_arbitrage(
        problem=problem,
        baseline_plan=baseline_plan,
        sensitivity=sensitivity,
        force_majeure_evaluations=fm_evals,
        infeasible_exposure_eur=infeasible_exposure,
        conn=conn,
        database_url=database_url,
        retriever=retriever,
        clause_evidence_by_chunk=clause_evidence_by_chunk,
        pdf_dir=pdf_dir,
        config=config,
    )
    return {
        "waiver_arbitrage": result.model_dump(mode="json"),
        "unlock_moves": [move.model_dump(mode="json") for move in result.unlock_moves],
    }
