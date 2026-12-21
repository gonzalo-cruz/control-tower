"""Unit tests for What-If DSL, explainability and signed Post-mortem PDFs."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from control_tower.domain.explainability import (
    _alternative_reason,
    build_why_this_plan,
)
from control_tower.domain.models import OperatorConstraint, SolverProblem
from control_tower.domain.solver import solve_pareto_frontier, solve_single
from control_tower.domain.what_if import (
    WhatIfConstraint,
    WhatIfDsl,
    merge_what_if_dsl,
    validate_what_if_dsl,
)
from control_tower.evals.runner import build_incident_problem
from control_tower.reporting.post_mortem import (
    PostMortemCitation,
    PostMortemContent,
    PostMortemLedgerEntry,
    PostMortemTelemetryProof,
    build_post_mortem_pdf,
    compute_ledger_signature,
    verify_post_mortem_pdf,
)
from control_tower.synthetic.generator import generate_dataset


def _s1_problem() -> SolverProblem:
    dataset = generate_dataset(seed=202701, split="dev")
    incident = next(
        item for item in dataset.incidents if item.incident_id == "INC-F1-01"
    )
    return build_incident_problem(dataset, incident)


def test_what_if_dsl_merges_dedupes_and_validates_targets() -> None:
    problem = _s1_problem()
    nl_dsl = WhatIfDsl(
        raw_text="No uses Valencia ni ferrocarril",
        constraints=(
            WhatIfConstraint(kind="ban_node", target_id="HUB-VAL", nl_text="Valencia"),
            WhatIfConstraint(kind="ban_mode", target_id="RAIL", nl_text="ferrocarril"),
        ),
        confidence=0.97,
    )
    structured = (
        WhatIfConstraint(kind="ban_mode", target_id="RAIL", nl_text="rail duplicate"),
        WhatIfConstraint(kind="ban_mode", target_id="SEA", nl_text="sea"),
    )
    merged = merge_what_if_dsl(
        nl_dsl=nl_dsl,
        structured_constraints=structured,
        raw_text="No uses Valencia ni ferrocarril",
    )
    assert merged.source == "mixed"
    assert [(item.kind, item.target_id) for item in merged.constraints] == [
        ("ban_node", "HUB-VAL"),
        ("ban_mode", "RAIL"),
        ("ban_mode", "SEA"),
    ]
    validated = validate_what_if_dsl(merged, problem)
    applied = validated.apply_to_problem(problem)
    assert {c.constraint_id for c in applied.operator_constraints} == {
        "OP-BAN-NODE-HUB-VAL",
        "OP-BAN-MODE-RAIL",
        "OP-BAN-MODE-SEA",
    }
    with pytest.raises(ValueError, match="Unknown node target"):
        validate_what_if_dsl(
            WhatIfDsl(
                constraints=(WhatIfConstraint(kind="ban_node", target_id="NOPE"),)
            ),
            problem,
        )


def test_why_this_plan_reports_alternatives_and_marginal_constraint_costs() -> None:
    problem = _s1_problem().model_copy(
        update={
            "operator_constraints": (
                OperatorConstraint(
                    constraint_id="OP-BAN-MODE-SEA",
                    kind="ban_mode",
                    target_id="SEA",
                    nl_text="No uses maritimo",
                ),
            )
        }
    )
    frontier = solve_pareto_frontier(problem)
    assert frontier.plans
    selected = frontier.plans[0]
    first = build_why_this_plan(problem, frontier, selected)
    second = build_why_this_plan(problem, frontier, selected)
    assert first.deterministic is True
    assert first.cost_eur == 0.0
    assert first.selected_plan_id == selected.plan_id
    assert first.alternatives
    assert all(item.reason for item in first.alternatives)
    marginal = {item.constraint_id: item for item in first.marginal_constraints}
    assert "OP-BAN-MODE-SEA" in marginal
    assert "RAIL-MIN-LOTS" in marginal
    assert marginal["OP-BAN-MODE-SEA"].marginal_cost_eur is not None
    assert marginal["OP-BAN-MODE-SEA"].marginal_cost_eur >= 0.0
    assert marginal["OP-BAN-MODE-SEA"].relaxed_plan_id
    first_payload = first.model_dump(mode="json")
    second_payload = second.model_dump(mode="json")
    assert first_payload == second_payload


def test_alternative_reason_distinguishes_dominates_and_dominated_cases() -> None:
    assert (
        _alternative_reason(delta_cost=-10.0, delta_delay=-5.0, delta_carbon=-1.0)
        == "dominates_selected"
    )
    assert (
        _alternative_reason(delta_cost=10.0, delta_delay=5.0, delta_carbon=1.0)
        == "dominated_by_selected"
    )
    assert (
        _alternative_reason(delta_cost=10.0, delta_delay=1.0, delta_carbon=0.5)
        == "dominated_by_selected"
    )
    assert (
        _alternative_reason(delta_cost=-10.0, delta_delay=-1.0, delta_carbon=0.0)
        == "dominates_selected"
    )
    assert (
        _alternative_reason(delta_cost=10.0, delta_delay=-5.0, delta_carbon=0.0)
        == "pareto_tradeoff"
    )


def test_infeasible_why_this_plan_identifies_feasibility_restoring_relaxation() -> None:
    problem = _s1_problem().model_copy(
        update={
            "operator_constraints": (
                OperatorConstraint(
                    constraint_id="OP-BAN-NODE-HUB-VAL",
                    kind="ban_node",
                    target_id="HUB-VAL",
                    nl_text="No uses Valencia",
                ),
            )
        }
    )
    frontier = solve_pareto_frontier(problem)
    assert frontier.status == "INFEASIBLE"
    assert solve_single(problem) is None
    report = build_why_this_plan(problem, frontier, None)
    assert report.status == "INFEASIBLE"
    assert report.selected_plan_id is None
    assert report.alternatives == ()
    valencia = next(
        item
        for item in report.marginal_constraints
        if item.constraint_id == "OP-BAN-NODE-HUB-VAL"
    )
    assert valencia.restores_feasibility is True
    assert valencia.binding is True
    assert valencia.relaxed_plan_id


def test_post_mortem_pdf_is_deterministic_signed_and_tamper_evident() -> None:
    entry = PostMortemLedgerEntry(
        idempotency_key="INC-F1-01:v1:PLAN-1",
        incident_id="INC-F1-01",
        thread_id="thread-1",
        branch_id="v1",
        selected_plan="PLAN-1",
        diff_sha256="a" * 64,
        legal_notice_sha256="b" * 64,
        rows_affected=2,
        executed_by="ops-lead",
        executed_at=datetime(2027, 1, 1, 12, 0, tzinfo=UTC),
    )
    content = PostMortemContent(
        incident_id="INC-F1-01",
        thread_id="thread-1",
        branch_id="v1",
        selected_plan="PLAN-1",
        ledger_entries=(entry,),
        citations=(
            PostMortemCitation(
                pdf_id="CTR-IBERPLAST-2026-ADD.pdf",
                clause_id="11.3",
                page_number=5,
                verbatim_quote="Force Majeure relief applies above 3.5 m waves.",
                bbox_json=(0.1, 0.2, 0.9, 0.35),
            ),
        ),
        plan_metrics={"total_cost_eur": 1234.5, "scope3_tco2e": 7.25},
        decision={"decision": "APPROVED", "actor": "ops-lead"},
    )
    first = build_post_mortem_pdf(content)
    second = build_post_mortem_pdf(content)
    assert first.pdf_bytes == second.pdf_bytes
    assert first.pdf_sha256 == second.pdf_sha256
    assert first.cost_eur == 0.0
    assert first.ledger_signature == compute_ledger_signature((entry,))
    verified = verify_post_mortem_pdf(
        first.pdf_bytes,
        expected_signature=first.signature,
        expected_content_sha256=first.content_sha256,
        expected_ledger_signature=first.ledger_signature,
        expected_pdf_sha256=first.pdf_sha256,
    )
    assert verified.valid is True
    assert verified.issues == ()
    tampered = first.pdf_bytes[:-10] + b"0" * 10
    assert (
        verify_post_mortem_pdf(tampered, expected_pdf_sha256=first.pdf_sha256).valid
        is False
    )
    assert (
        verify_post_mortem_pdf(first.pdf_bytes, expected_signature="0" * 64).valid
        is False
    )


def test_post_mortem_pdf_escapes_special_chars_in_preformatted_blocks() -> None:
    entry = PostMortemLedgerEntry(
        idempotency_key="INC-F1-01:v1:PLAN&<1>",
        incident_id="INC-F1-01",
        thread_id="thread-1",
        branch_id="v1",
        selected_plan="PLAN<&>1",
        diff_sha256="c" * 64,
        legal_notice_sha256="d" * 64,
        rows_affected=1,
        executed_by="ops & <lead>",
        executed_at=datetime(2027, 1, 1, 12, 0, tzinfo=UTC),
    )
    content = PostMortemContent(
        incident_id="INC-F1-01",
        thread_id="thread-1",
        branch_id="v1",
        selected_plan="PLAN<&>1",
        ledger_entries=(entry,),
        telemetry_proofs=(
            PostMortemTelemetryProof(
                feed="open_meteo_weather&<marine>",
                sha256="e" * 64,
            ),
        ),
    )
    bundle = build_post_mortem_pdf(content)
    assert (
        verify_post_mortem_pdf(
            bundle.pdf_bytes,
            expected_signature=bundle.signature,
            expected_pdf_sha256=bundle.pdf_sha256,
        ).valid
        is True
    )
    import pymupdf

    with pymupdf.open(stream=bundle.pdf_bytes, filetype="pdf") as document:  # type: ignore[no-untyped-call]
        text = "\n".join(page.get_text("text") for page in document)
    assert "INC-F1-01:v1:PLAN&<1>" in text
    assert "ops & <lead>" in text
    assert "open_meteo_weather&<marine>" in text
