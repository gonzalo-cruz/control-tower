"""E2E contract tests for DecisionEngine, constraint parser and guardrail (F2-05)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from pydantic import SecretStr
from typesafe_sdk import Choice, Noul, Score

from control_tower.config import OpenAICompatibleConfig, Settings
from control_tower.domain.models import (
    DemandEntry,
    DisruptionWindow,
    DomainEdge,
    DomainNode,
    DomainSku,
    InventoryEntry,
    OperatorConstraint,
    ParetoFrontierResult,
    SolverProblem,
)
from control_tower.domain.solver import solve_pareto_frontier
from control_tower.domain.verifier import (
    CitationClaim,
    ClauseEvidence,
    WaiverRoiClaim,
)
from control_tower.graph.constraint_parser import (
    constraint_parser_node,
    run_constraint_parser,
)
from control_tower.graph.decision_engine import (
    DeterministicDecisionEngine,
    JevDecisionEngine,
    LLMDecisionEngine,
    resolve_decision_engine,
)
from control_tower.graph.verifier_guardrail import (
    CitationCheck,
    UnlockMoveCheck,
    run_verifier_guardrail,
    verifier_guardrail_node,
)
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.network import NETWORK


def _fake_constraint_answer(
    state: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    choices: dict[str, Any] = {}
    for index, segment in enumerate(state.get("segments", [])):
        text = str(segment.get("text", "")).lower()
        move_type = None
        structured = segment.get("structured_action")
        if isinstance(structured, Mapping):
            move_type = structured.get("move_type")
        if move_type is None and "waiver" in text:
            move_type = "APPLY_WAIVER"
        if move_type is not None:
            clause = "4.1" if "4.1" in text or "waiver" in text else "11.3"
            kind, target = move_type, clause
        elif "valencia" in text:
            kind, target = "ban_node", "HUB-VAL"
        elif "ferrocarril" in text:
            kind, target = "ban_mode", "RAIL"
        else:
            kind, target = "CLARIFY", "UNKNOWN"
        choices[f"seg{index}_kind"] = {
            "choice": kind,
            "confidence": 0.92,
            "probabilities": {kind: 0.92},
        }
        choices[f"seg{index}_target"] = {
            "choice": target,
            "confidence": 0.91,
            "probabilities": {target: 0.91},
        }
    return choices, {}


class FakeJevClient:
    """Scripted TypeSafe client that asserts real Choice/Noul/Score objects."""

    def __init__(self, *, always_safe: bool = False) -> None:
        self.calls: list[tuple[Any, dict[str, Any]]] = []
        self.always_safe = always_safe

    def system_one(
        self,
        state: Any,
        questions: Mapping[str, Any],
    ) -> Any:
        self.calls.append((state, dict(questions)))
        choices: dict[str, Any] = {}
        nouls: dict[str, Any] = {}
        scores: dict[str, Any] = {}
        if isinstance(state, Mapping) and state.get("gate") == "constraint_parser":
            for question in questions.values():
                assert isinstance(question, Choice)
            raw_choices, _ = _fake_constraint_answer(cast(Mapping[str, Any], state))
            for question_id, answer in raw_choices.items():
                choices[question_id] = SimpleNamespace(
                    choice=answer["choice"],
                    confidence=answer["confidence"],
                    probabilities=answer["probabilities"],
                )
        else:
            contradiction_probability = 0.02
            tier = "AUTO_SAFE"
            risk = 1.0
            if not self.always_safe and isinstance(state, Mapping):
                contradictions = state.get("contradictions", [])
                if contradictions:
                    severity = max(
                        (str(item.get("severity", "LOW")) for item in contradictions),
                        key=lambda value: {
                            "LOW": 1,
                            "MEDIUM": 2,
                            "HIGH": 3,
                            "CRITICAL": 4,
                        }[value],
                    )
                    if severity == "CRITICAL":
                        contradiction_probability = 0.96
                        tier = "CRITICAL_BLOCK"
                        risk = 9.0
                    elif severity == "HIGH":
                        contradiction_probability = 0.9
                        tier = "HUMAN_REVIEW"
                        risk = 6.0
            for question_id, question in questions.items():
                if isinstance(question, Choice):
                    assert question_id == "escalation_tier"
                    choices[question_id] = SimpleNamespace(
                        choice=tier,
                        confidence=0.9,
                        probabilities={tier: 0.9},
                    )
                elif isinstance(question, Noul):
                    nouls[question_id] = SimpleNamespace(noul=contradiction_probability)
                elif isinstance(question, Score):
                    scores[question_id] = SimpleNamespace(
                        score=risk - 1.0,
                        confidence=0.88,
                        probabilities={str(int(risk - 1.0)): 0.88},
                    )
                else:  # pragma: no cover - guarded by sdk question construction
                    raise AssertionError(f"Unexpected question type {type(question)}")
        return SimpleNamespace(
            model="jev-test-1",
            choices=choices,
            nouls=nouls,
            scores=scores,
        )


class LlmScriptedTransport(httpx.BaseTransport):
    """Fake OpenAI-compatible transport that answers from the JSON prompt."""

    def __init__(self, *, malformed: bool = False, always_safe: bool = False) -> None:
        self.malformed = malformed
        self.always_safe = always_safe
        self.requests: list[dict[str, Any]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if self.malformed:
            content = "not-json"
        else:
            payload = json.loads(body["messages"][1]["content"])
            state = payload["state"]
            if state.get("gate") == "constraint_parser":
                choices, _ = _fake_constraint_answer(state)
                content = json.dumps(
                    {
                        "choices": {
                            question_id: {
                                "choice": answer["choice"],
                                "confidence": answer["confidence"],
                            }
                            for question_id, answer in choices.items()
                        },
                        "nouls": {},
                        "scores": {},
                    }
                )
            else:
                frontier_tier = "AUTO_SAFE"
                probability = 0.02
                risk = 1.0
                contradictions = state.get("contradictions", [])
                if not self.always_safe and contradictions:
                    severity = max(
                        (str(item.get("severity", "LOW")) for item in contradictions),
                        key=lambda value: {
                            "LOW": 1,
                            "MEDIUM": 2,
                            "HIGH": 3,
                            "CRITICAL": 4,
                        }[value],
                    )
                    if severity == "CRITICAL":
                        frontier_tier, probability, risk = (
                            "CRITICAL_BLOCK",
                            0.95,
                            9.0,
                        )
                    elif severity == "HIGH":
                        frontier_tier, probability, risk = "HUMAN_REVIEW", 0.9, 6.0
                content = json.dumps(
                    {
                        "choices": {
                            "escalation_tier": {
                                "choice": frontier_tier,
                                "confidence": 0.9,
                            }
                        },
                        "nouls": {
                            "semantic_contradiction": {"probability": probability}
                        },
                        "scores": {
                            "operational_risk": {"score": risk, "confidence": 0.87}
                        },
                    }
                )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
            request=request,
        )


def _llm_config() -> OpenAICompatibleConfig:
    return OpenAICompatibleConfig(
        provider="deepseek",
        base_url="https://llm.example.test/v1",
        model="deepseek-chat",
        api_key=SecretStr("sk-live-test-token-abcdef123456"),
    )


def test_constraint_parser_maps_acceptance_phrases_across_all_backends() -> None:
    deterministic = DeterministicDecisionEngine()
    assert isinstance(resolve_decision_engine(Settings()), DeterministicDecisionEngine)

    replay_valencia = run_constraint_parser(
        "No uses el almacen de Valencia", settings=Settings()
    )
    replay_waiver = run_constraint_parser("aplica waiver 4.1", settings=Settings())
    for result in (replay_valencia, replay_waiver):
        assert result.engine == "deterministic"
        assert result.requested_engine == "deterministic"
        assert result.fallback_used is False
    assert replay_valencia.operator_constraints[0].target_id == "HUB-VAL"
    assert replay_waiver.unlock_action is not None
    assert replay_waiver.unlock_action.clause_id == "4.1"
    assert replay_waiver.unlock_action.move_type == "APPLY_WAIVER"

    compound = run_constraint_parser(
        "No uses el almacen de Valencia ni transporte por ferrocarril",
        engine=deterministic,
    )
    assert [item.target_id for item in compound.operator_constraints] == [
        "HUB-VAL",
        "RAIL",
    ]

    jev_missing_key = Settings(decision_engine="jev")
    assert isinstance(resolve_decision_engine(jev_missing_key), JevDecisionEngine)
    jev_fallback = run_constraint_parser(
        "No uses el almacen de Valencia", settings=jev_missing_key
    )
    assert jev_fallback.requested_engine == "jev"
    assert jev_fallback.engine == "deterministic"
    assert jev_fallback.fallback_used is True
    assert jev_fallback.fallback_reason is not None
    assert "TYPESAFE_API_KEY" in jev_fallback.fallback_reason
    assert jev_fallback.operator_constraints[0].constraint_id == ("OP-BAN-NODE-HUB-VAL")
    jev_fallback_waiver = run_constraint_parser(
        "aplica waiver 4.1", settings=jev_missing_key
    )
    assert jev_fallback_waiver.requested_engine == "jev"
    assert jev_fallback_waiver.engine == "deterministic"
    assert jev_fallback_waiver.fallback_used is True
    assert jev_fallback_waiver.unlock_action is not None
    assert jev_fallback_waiver.unlock_action.clause_id == "4.1"

    jev_client = FakeJevClient()
    jev_engine = JevDecisionEngine(client=jev_client)
    jev_valencia = run_constraint_parser(
        "No uses el almacen de Valencia", engine=jev_engine
    )
    jev_waiver = run_constraint_parser("aplica waiver 4.1", engine=jev_engine)
    assert jev_valencia.requested_engine == "jev"
    assert jev_valencia.engine == "jev"
    assert jev_valencia.fallback_used is False
    assert jev_valencia.operator_constraints[0].target_id == "HUB-VAL"
    assert jev_waiver.unlock_action is not None
    assert jev_waiver.unlock_action.clause_id == "4.1"
    assert jev_waiver.unlock_action.move_type == "APPLY_WAIVER"
    assert len(jev_client.calls) == 2
    for call_index, (_, questions) in enumerate(jev_client.calls):
        assert all(isinstance(question, Choice) for question in questions.values())
        target_question = questions["seg0_target"]
        assert "HUB-VAL" in target_question.criteria
        if call_index == 1:
            assert "4.1" in target_question.criteria

    class BrokenJevClient:
        def system_one(self, state: Any, questions: Mapping[str, Any]) -> Any:
            raise RuntimeError("provider down")

    broken = run_constraint_parser(
        "aplica waiver 4.1",
        engine=JevDecisionEngine(client=BrokenJevClient()),
    )
    assert broken.requested_engine == "jev"
    assert broken.engine == "deterministic"
    assert broken.fallback_used is True
    assert broken.fallback_reason is not None
    assert "jev error" in broken.fallback_reason
    assert broken.unlock_action is not None
    assert broken.unlock_action.clause_id == "4.1"

    llm_missing_key = Settings(decision_engine="llm")
    resolved_llm = resolve_decision_engine(llm_missing_key)
    assert isinstance(resolved_llm, LLMDecisionEngine)
    llm_fallback = run_constraint_parser("aplica waiver 4.1", settings=llm_missing_key)
    assert llm_fallback.requested_engine == "llm"
    assert llm_fallback.engine == "deterministic"
    assert llm_fallback.fallback_used is True
    assert llm_fallback.fallback_reason is not None
    assert "LLM_API_KEY" in llm_fallback.fallback_reason
    assert llm_fallback.unlock_action is not None
    assert llm_fallback.unlock_action.clause_id == "4.1"

    llm_transport = LlmScriptedTransport()
    llm_engine = LLMDecisionEngine(_llm_config(), transport=llm_transport)
    llm_valencia = run_constraint_parser(
        "No uses el almacen de Valencia", engine=llm_engine
    )
    llm_waiver = run_constraint_parser("aplica waiver 4.1", engine=llm_engine)
    assert llm_valencia.requested_engine == "llm"
    assert llm_valencia.engine == "llm"
    assert llm_valencia.fallback_used is False
    assert llm_valencia.operator_constraints[0].target_id == "HUB-VAL"
    assert llm_waiver.unlock_action is not None
    assert llm_waiver.unlock_action.clause_id == "4.1"
    assert len(llm_transport.requests) == 2
    assert llm_transport.requests[0]["model"] == "deepseek-chat"

    malformed_engine = LLMDecisionEngine(
        _llm_config(), transport=LlmScriptedTransport(malformed=True)
    )
    malformed = run_constraint_parser(
        "No uses el almacen de Valencia", engine=malformed_engine
    )
    assert malformed.engine == "deterministic"
    assert malformed.fallback_used is True
    assert malformed.fallback_reason is not None
    assert "llm error" in malformed.fallback_reason
    assert malformed.operator_constraints[0].target_id == "HUB-VAL"


def test_constraint_parser_structured_unlock_and_node_contract() -> None:
    unlocks = [
        {
            "unlock_id": "UNLOCK-S2-APPLY_WAIVER",
            "move_type": "APPLY_WAIVER",
            "clause_id": "4.1",
        },
        {
            "unlock_id": "UNLOCK-S1-INVOKE_FORCE_MAJEURE",
            "move_type": "INVOKE_FORCE_MAJEURE",
            "clause_id": "11.3",
        },
    ]
    result = run_constraint_parser(
        structured_action={"move_type": "APPLY_WAIVER", "clause_id": "4.1"},
        available_unlocks=unlocks,
        engine=DeterministicDecisionEngine(),
    )
    action = result.unlock_action
    assert action is not None
    assert action.move_type == "APPLY_WAIVER"
    assert action.clause_id == "4.1"
    assert action.unlock_id == "UNLOCK-S2-APPLY_WAIVER"
    assert result.operator_constraints == ()
    assert result.requires_review is False

    fm = run_constraint_parser(
        "aplica fuerza mayor 11.3",
        available_unlocks=unlocks,
        engine=DeterministicDecisionEngine(),
    )
    assert fm.unlock_action is not None
    assert fm.unlock_action.move_type == "INVOKE_FORCE_MAJEURE"
    assert fm.unlock_action.clause_id == "11.3"
    assert fm.unlock_action.unlock_id == "UNLOCK-S1-INVOKE_FORCE_MAJEURE"

    node_state = {
        "incident_id": "INC-F1-01",
        "branch_id": "fork-1",
        "pending_nl_constraints": "No uses el almacen de Valencia",
    }
    update = constraint_parser_node(node_state, engine=DeterministicDecisionEngine())
    assert update["operator_constraints"][0]["constraint_id"] == ("OP-BAN-NODE-HUB-VAL")
    assert update["constraint_parse"]["branch_id"] == "fork-1"
    json.dumps(update)


def _problem_from_s1() -> tuple[SolverProblem, ParetoFrontierResult]:
    dataset = generate_dataset(seed=202701)
    baseline = dataset.erp_baseline
    incident = next(inc for inc in dataset.incidents if inc.scenario_code == "S1")
    nodes = tuple(
        DomainNode(
            node_id=node.node_id,
            node_type=node.node_type,
            city=node.city,
            province=node.province,
            latitude=node.latitude,
            longitude=node.longitude,
            tier=getattr(node, "tier", None),
            sla_penalty_eur_per_hour=getattr(node, "sla_penalty_eur_per_hour", 0.0),
            stoppage_cliff_eur=getattr(node, "stoppage_cliff_eur", 0.0),
            stoppage_threshold_hours=getattr(node, "stoppage_threshold_hours", 72),
            served_sku_ids=getattr(node, "served_sku_ids", ()),
        )
        for node in NETWORK.nodes
    )
    skus = tuple(
        DomainSku(
            sku_id=sku.sku_id,
            food_grade=sku.food_grade,
            hazardous=sku.hazardous,
            adr_class=sku.adr_class,
            incompatible_sku_ids=sku.incompatible_sku_ids,
        )
        for sku in NETWORK.skus
    )
    edges = tuple(
        DomainEdge(
            edge_id=edge.edge_id,
            source_node_id=edge.source_node_id,
            target_node_id=edge.target_node_id,
            mode=edge.mode,
            distance_km=edge.distance_km,
            transit_hours=edge.transit_hours,
            capacity_t_per_day=edge.capacity_t_per_day,
            cost_eur_per_tonne=edge.cost_eur_per_tonne,
            co2_kg_per_tonne=edge.co2_kg_per_tonne,
            min_lot_tonnes=edge.min_lot_tonnes,
        )
        for edge in NETWORK.edges
    )
    inventory = tuple(
        InventoryEntry(
            node_id=row.node_id,
            sku_id=row.sku_id,
            quantity_t=row.quantity_t,
        )
        for row in baseline.inventory
    )
    demands = tuple(
        DemandEntry(
            customer_id=order.customer_id,
            sku_id=order.sku_id,
            bucket_index=min(
                11,
                max(
                    0,
                    int((order.due_at - baseline.base_time).total_seconds() // 21_600)
                    - 1,
                ),
            ),
            quantity_t=order.quantity_t,
        )
        for order in baseline.orders
    )
    end_bucket = min(12, incident.start_bucket + max(1, incident.duration_hours // 6))
    problem = SolverProblem(
        incident_id=incident.incident_id,
        nodes=nodes,
        skus=skus,
        edges=edges,
        initial_inventory=inventory,
        demands=demands,
        disruptions=(
            DisruptionWindow(
                disruption_id=f"DISR-{incident.incident_id}",
                start_bucket=incident.start_bucket,
                end_bucket=end_bucket,
                capacity_loss_pct=incident.capacity_loss_pct,
                disrupted_node_ids=incident.disrupted_node_ids,
                disrupted_edge_ids=incident.disrupted_edge_ids,
                disrupted_modes=incident.disrupted_modes,
            ),
        ),
        operator_constraints=tuple(
            OperatorConstraint(
                constraint_id=constraint.constraint_id,
                kind=constraint.kind,
                target_id=constraint.target_id,
                nl_text=constraint.nl_text,
            )
            for constraint in incident.operator_constraints
        ),
        max_solve_time_ms=1200,
    )
    return problem, solve_pareto_frontier(problem)


@pytest.fixture(scope="module")
def s1_problem_frontier() -> tuple[SolverProblem, ParetoFrontierResult]:
    return _problem_from_s1()


def _valid_citation_pair() -> tuple[CitationClaim, ClauseEvidence]:
    quote = (
        "Clause 4.1 - Rail Min-Lot Waiver: a EUR 4,200.00 waiver fee per lane "
        "per 72 h window waives the 60 t rail minimum lot."
    )
    bbox = (0.11, 0.22, 0.88, 0.34)
    claim = CitationClaim(
        pdf_id="CTR-TRANSIBERIA",
        doc_type="CARRIER_TARIFF",
        entity_id="CARRIER-TRANSIBERIA",
        clause_id="4.1",
        page_number=3,
        bbox_json=bbox,
        verbatim_quote=quote,
    )
    evidence = ClauseEvidence(
        pdf_id="CTR-TRANSIBERIA",
        doc_type="CARRIER_TARIFF",
        entity_id="CARRIER-TRANSIBERIA",
        clause_id="4.1",
        page_number=3,
        bbox_json=bbox,
        page_text=f"Header text. {quote} Trailing text.",
        bbox_text=quote,
    )
    return claim, evidence


def test_verifier_guardrail_deterministic_physics_bbox_roi_fail_closed(
    s1_problem_frontier: tuple[SolverProblem, ParetoFrontierResult],
) -> None:
    problem, frontier = s1_problem_frontier
    deterministic = DeterministicDecisionEngine()
    empty = run_verifier_guardrail(engine=deterministic)
    assert empty.escalation_tier == "CRITICAL_BLOCK"
    assert "verification_evidence_missing" in {issue.code for issue in empty.issues}
    assert empty.auto_commit_allowed is False

    clean = run_verifier_guardrail(
        problem=problem, frontier=frontier, engine=deterministic
    )
    assert clean.deterministic_valid is True
    assert clean.deterministic.physics_checked is True
    assert clean.deterministic.physics_valid is True
    assert clean.escalation_tier == "AUTO_SAFE"
    assert clean.auto_commit_allowed is True
    assert clean.requires_escalation is False
    assert clean.operational_risk_score == 1.0

    citation, evidence = _valid_citation_pair()
    valid_cite = run_verifier_guardrail(
        citations=[CitationCheck(citation=citation, evidence=evidence)],
        engine=deterministic,
    )
    assert valid_cite.deterministic.citations_valid is True
    assert valid_cite.deterministic.bbox_valid is True
    assert valid_cite.escalation_tier == "AUTO_SAFE"

    bad_bbox = citation.model_copy(update={"bbox_json": (0.9, 0.9, 0.1, 0.1)})
    invalid_cite = run_verifier_guardrail(
        citations=[CitationCheck(citation=bad_bbox, evidence=evidence)],
        engine=deterministic,
    )
    assert invalid_cite.deterministic_valid is False
    assert invalid_cite.deterministic.bbox_valid is False
    assert invalid_cite.escalation_tier == "CRITICAL_BLOCK"
    assert invalid_cite.auto_commit_allowed is False
    assert "citation_bbox_invalid" in {issue.code for issue in invalid_cite.issues}

    bad_quote = citation.model_copy(update={"verbatim_quote": "Invented clause"})
    bad_quote_result = run_verifier_guardrail(
        citations=[CitationCheck(citation=bad_quote, evidence=evidence)],
        engine=deterministic,
    )
    assert bad_quote_result.escalation_tier == "CRITICAL_BLOCK"
    assert "citation_quote_not_verbatim" in {
        issue.code for issue in bad_quote_result.issues
    }

    good_claim = WaiverRoiClaim(
        unlock_id="UNLOCK-S2-RAIL-WAIVER-4.1",
        fee_eur=4200.0,
        gross_savings_eur=118400.0,
        net_roi_eur=114200.0,
        roi_ratio=118400.0 / 4200.0,
        citation=citation,
    )
    good_roi = run_verifier_guardrail(
        problem=problem,
        frontier=frontier,
        unlock_checks=[
            UnlockMoveCheck(
                claim=good_claim,
                clause_evidence=evidence,
                require_citation=True,
            )
        ],
        engine=deterministic,
    )
    assert good_roi.deterministic.roi_valid is True
    assert good_roi.deterministic_valid is True
    assert good_roi.escalation_tier == "AUTO_SAFE"

    bad_claim = good_claim.model_copy(
        update={"gross_savings_eur": 100.0, "net_roi_eur": 5000.0, "roi_ratio": None}
    )
    bad_roi = run_verifier_guardrail(
        unlock_checks=[
            UnlockMoveCheck(
                claim=bad_claim,
                clause_evidence=evidence,
                require_citation=True,
            )
        ],
        engine=deterministic,
    )
    assert bad_roi.deterministic.roi_valid is False
    assert bad_roi.escalation_tier == "CRITICAL_BLOCK"
    codes = {issue.code for issue in bad_roi.issues}
    assert "waiver_net_roi_mismatch" in codes
    assert "waiver_non_positive_roi" in codes

    # A provider trying to say AUTO_SAFE cannot override deterministic failure.
    fake_jev = FakeJevClient(always_safe=True)
    fail_closed = run_verifier_guardrail(
        citations=[CitationCheck(citation=bad_bbox, evidence=evidence)],
        engine=JevDecisionEngine(client=fake_jev),
    )
    assert fail_closed.engine == "jev"
    assert fail_closed.escalation_tier == "CRITICAL_BLOCK"
    assert fail_closed.auto_commit_allowed is False
    assert fail_closed.override_reasons
    assert fail_closed.operational_risk_score >= 9.0


def test_verifier_guardrail_semantic_tiers_parallel_jev_and_llm() -> None:
    deterministic = DeterministicDecisionEngine()
    high_contradiction = {
        "contradiction_id": "CONTRA-S1-TARIFF-3.4",
        "contradiction_class": "hidden_carrier_surcharge_min_lot_adr",
        "severity": "HIGH",
        "requires_escalation": True,
        "erp_facts": {"rail_surcharge_pct": 0.0},
        "contract_facts": {"rail_surcharge_pct": 28.0},
    }
    critical_contradiction = {
        "contradiction_id": "CONTRA-S1-ADD-7.2",
        "contradiction_class": "stale_erp_vs_addendum_cliff",
        "severity": "CRITICAL",
        "requires_escalation": True,
        "citation_quote": "Clause 7.2 - Liquidated Damages: EUR 3,400.00 per hour.",
    }
    high = run_verifier_guardrail(
        contradictions=[high_contradiction], engine=deterministic
    )
    assert high.escalation_tier == "HUMAN_REVIEW"
    assert high.requires_escalation is True
    assert high.auto_commit_allowed is False
    assert high.semantic_contradiction_probability >= 0.6
    assert high.semantic_contradiction_confirmed is True
    assert high.operational_risk_score >= 5.0

    critical = run_verifier_guardrail(
        contradictions=[critical_contradiction], engine=deterministic
    )
    assert critical.escalation_tier == "CRITICAL_BLOCK"
    assert critical.semantic_contradiction_confirmed is True
    assert critical.operational_risk_score >= 8.0
    assert critical.auto_commit_allowed is False

    jev_client = FakeJevClient()
    jev = run_verifier_guardrail(
        contradictions=[high_contradiction],
        engine=JevDecisionEngine(client=jev_client),
    )
    assert jev.requested_engine == "jev"
    assert jev.engine == "jev"
    assert jev.fallback_used is False
    assert jev.escalation_tier == "HUMAN_REVIEW"
    assert jev.operational_risk_score == 6.0
    assert jev.semantic_contradiction_probability == 0.9
    assert len(jev_client.calls) == 1
    sdk_questions = jev_client.calls[0][1]
    assert len(sdk_questions) == 3
    assert sum(isinstance(item, Noul) for item in sdk_questions.values()) == 1
    assert sum(isinstance(item, Choice) for item in sdk_questions.values()) == 1
    assert sum(isinstance(item, Score) for item in sdk_questions.values()) == 1

    llm_transport = LlmScriptedTransport()
    llm = run_verifier_guardrail(
        contradictions=[high_contradiction],
        engine=LLMDecisionEngine(_llm_config(), transport=llm_transport),
    )
    assert llm.requested_engine == "llm"
    assert llm.engine == "llm"
    assert llm.fallback_used is False
    assert llm.escalation_tier == "HUMAN_REVIEW"
    assert llm.operational_risk_score == 6.0
    assert llm.semantic_contradiction_probability == 0.9
    assert len(llm_transport.requests) == 1


def test_verifier_guardrail_node_contract() -> None:
    citation, evidence = _valid_citation_pair()
    update = verifier_guardrail_node(
        {
            "incident_id": "INC-F1-01",
            "citation_checks": [{"citation": citation, "evidence": evidence}],
        },
        engine=DeterministicDecisionEngine(),
    )
    payload = update["verifier_guardrail"]
    assert payload["escalation_tier"] == "AUTO_SAFE"
    assert payload["auto_commit_allowed"] is True
    assert payload["engine"] == "deterministic"
    json.dumps(update)
