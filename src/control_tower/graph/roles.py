"""Cognitive role nodes (Roles 1 & 5) and pure deterministic synthesizer (D24).

The 4-subgraph / 5-role topology separates cognitive roles from pure 0-EUR
deterministic logic:

- Role 1: ``event_triage_node`` (System 1 Jev Choice/Score + deterministic rules)
- Role 2: ``impact_sql_node`` (lives in ``nodes/impact_sql.py``)
- Role 3: ``contracts_rag_node`` (lives in ``nodes/contracts_rag.py``)
- Role 4: ``verifier_guardrail_node`` (lives in ``verifier_guardrail.py``)
- Role 5: ``legal_drafting_node`` (System 2 bounded prose drafting over already
  verified citations and SHA-256 telemetry digests; deterministic 0-EUR fallback)
- Pure deterministic (0 EUR): ``recommendation_synthesizer_node`` (plus Watchdog,
  Monte Carlo Risk, Optimizer, Waiver Arbitrage and Post-mortem PDF).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from typing import Any, Literal

from control_tower.config import Settings
from control_tower.graph.decision_engine import (
    ChoiceQuestion,
    DecisionEngine,
    DecisionQuestion,
    ScoreQuestion,
    resolve_decision_engine,
)
from control_tower.graph.llm import (
    LLMBudgetBreachError,
    LLMClient,
    LLMError,
    OpenAICompatibleLLM,
)
from control_tower.graph.state import DEFAULT_BRANCH_ID, ControlTowerState

logger = logging.getLogger(__name__)

EVENT_TRIAGE_PROMPT_VERSION = "event_triage.v1"
LEGAL_DRAFTING_PROMPT_VERSION = "legal_drafting.v1"

TriageSeverity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
TriagePath = Literal["STANDARD", "FAST_TRACK", "CRITICAL_ESCALATION"]

_SEVERITY_OPTIONS: tuple[TriageSeverity, ...] = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
_PATH_OPTIONS: tuple[TriagePath, ...] = (
    "STANDARD",
    "FAST_TRACK",
    "CRITICAL_ESCALATION",
)
_TRIAGE_RISK_LEVELS: tuple[str, ...] = (
    "1 - Minor localized delay",
    "2 - Low disruption absorbed by buffers",
    "3 - Moderate localized issue",
    "4 - Moderate corridor impact",
    "5 - Significant hub/corridor stress",
    "6 - High risk to SLA commitments",
    "7 - Severe disruption with penalty risk",
    "8 - Major outage with VIP cliff risk",
    "9 - Critical multi-corridor failure",
    "10 - Catastrophic network outage",
)

_LEGAL_DRAFT_SYSTEM_PROMPT = (
    "You are drafting concise formal legal notice prose for an industrial supply "
    "chain disruption. Use ONLY the verified clause IDs, verbatim quotes, and "
    "telemetry SHA-256 hashes supplied in the JSON payload. Never invent numbers, "
    "dates, clauses, or legal conclusions."
)


def _deterministic_triage(incident: Mapping[str, Any]) -> dict[str, Any]:
    """Classify disruption urgency deterministically at EUR 0.00."""
    raw_sev = str(incident.get("severity") or "MEDIUM").strip().upper()
    disruption = str(incident.get("disruption_type") or "").strip().upper()
    cap_mult = incident.get("capacity_multiplier")
    severity: TriageSeverity = "MEDIUM"
    if raw_sev in {"CRITICAL", "SEVERE", "S1"} or (
        isinstance(cap_mult, int | float) and cap_mult <= 0.1
    ):
        severity = "CRITICAL"
    elif raw_sev in {"HIGH", "MAJOR"} or disruption in {
        "REFINERY_OUTAGE",
        "PORT_STRIKE",
        "MARINE_STORM",
    }:
        severity = "HIGH"
    elif raw_sev in {"LOW", "MINOR"}:
        severity = "LOW"

    if severity == "CRITICAL":
        path: TriagePath = "CRITICAL_ESCALATION"
        risk_score = 9.0
    elif severity == "HIGH":
        path = "FAST_TRACK"
        risk_score = 7.0
    elif severity == "LOW":
        path = "STANDARD"
        risk_score = 2.0
    else:
        path = "STANDARD"
        risk_score = 4.5
    return {
        "severity": severity,
        "recommended_path": path,
        "risk_score": risk_score,
        "confidence": 0.9,
    }


def event_triage_node(
    state: ControlTowerState,
    *,
    engine: DecisionEngine | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Role 1: Event Triage (System 1 Jev Choice/Score + deterministic fallback).

    Args:
        state: Graph state containing ``incident`` and optional ``telemetry_proofs``.
        engine: Optional injected ``DecisionEngine``.
        settings: Optional application settings.

    Returns:
        State patch containing JSON-serializable ``event_triage``.
    """
    started = time.perf_counter()
    incident = state.get("incident") or {}
    fallback_triage = _deterministic_triage(incident)
    resolved_engine = (
        engine if engine is not None else resolve_decision_engine(settings)
    )
    if resolved_engine.requested_engine == "deterministic":
        latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return {
            "event_triage": {
                "role": "event_triage",
                "prompt_version": EVENT_TRIAGE_PROMPT_VERSION,
                **fallback_triage,
                "requested_engine": "deterministic",
                "engine": "deterministic",
                "fallback_used": False,
                "fallback_reason": None,
                "cost_eur": 0.0,
                "latency_ms": latency_ms,
            }
        }

    questions: dict[str, DecisionQuestion] = {
        "triage_severity": ChoiceQuestion(
            instructions="Classify disruption severity for this industrial incident.",
            options=_SEVERITY_OPTIONS,
        ),
        "triage_path": ChoiceQuestion(
            instructions="Select the operational triage path for this incident.",
            options=_PATH_OPTIONS,
        ),
        "triage_risk_score": ScoreQuestion(
            instructions="Score initial disruption urgency from 1 (minor) to 10 (critical).",
            levels=_TRIAGE_RISK_LEVELS,
            min_value=1.0,
            max_value=10.0,
        ),
    }
    decision_state = {
        "gate": "event_triage",
        "incident_id": state.get("incident_id"),
        "incident": dict(incident),
        "telemetry_count": len(state.get("telemetry_proofs") or ()),
    }
    decision = resolved_engine.decide(decision_state, questions)
    if decision.fallback_used:
        chosen = fallback_triage
    else:
        sev_ans = decision.choices.get("triage_severity")
        path_ans = decision.choices.get("triage_path")
        risk_ans = decision.scores.get("triage_risk_score")
        chosen = {
            "severity": (
                sev_ans.choice
                if sev_ans is not None and sev_ans.choice in _SEVERITY_OPTIONS
                else fallback_triage["severity"]
            ),
            "recommended_path": (
                path_ans.choice
                if path_ans is not None and path_ans.choice in _PATH_OPTIONS
                else fallback_triage["recommended_path"]
            ),
            "risk_score": (
                risk_ans.score
                if risk_ans is not None
                else fallback_triage["risk_score"]
            ),
            "confidence": (
                min(sev_ans.confidence, path_ans.confidence)
                if sev_ans is not None and path_ans is not None
                else fallback_triage["confidence"]
            ),
        }
    return {
        "event_triage": {
            "role": "event_triage",
            "prompt_version": EVENT_TRIAGE_PROMPT_VERSION,
            **chosen,
            "requested_engine": decision.requested_engine,
            "engine": decision.engine,
            "fallback_used": decision.fallback_used,
            "fallback_reason": decision.fallback_reason,
            "cost_eur": decision.cost_eur,
            "latency_ms": decision.latency_ms,
        }
    }


def recommendation_synthesizer_node(state: ControlTowerState) -> dict[str, Any]:
    """Pure deterministic 0-EUR node synthesizing the branch recommendation."""
    frontier = state.get("pareto_frontier") or {}
    selected_plan = state.get("selected_plan") or state.get("plan")
    guardrail = state.get("verifier_guardrail") or {}
    triage = state.get("event_triage") or {}
    moves = state.get("unlock_moves") or []
    top_move = dict(moves[0]) if moves and isinstance(moves[0], Mapping) else None
    proofs = state.get("telemetry_proofs") or []
    telemetry_hashes = {
        str(item["feed"]): str(item["sha256"])
        for item in proofs
        if isinstance(item, Mapping) and "feed" in item and "sha256" in item
    }
    raw_metrics = (
        selected_plan.get("metrics") if isinstance(selected_plan, Mapping) else None
    )
    metrics: Mapping[str, Any] = raw_metrics if isinstance(raw_metrics, Mapping) else {}
    summary: dict[str, Any] = {
        "incident_id": state.get("incident_id"),
        "branch_id": state.get("branch_id") or DEFAULT_BRANCH_ID,
        "status": frontier.get("status"),
        "plan_id": (
            selected_plan.get("plan_id") if isinstance(selected_plan, Mapping) else None
        ),
        "total_cost_eur": metrics.get("total_cost_eur"),
        "total_delay_hours": metrics.get("total_delay_hours"),
        "scope3_tco2e": metrics.get("scope3_tco2e"),
        "triage_severity": triage.get("severity"),
        "triage_path": triage.get("recommended_path"),
        "escalation_tier": guardrail.get("escalation_tier"),
        "deterministic_valid": bool(guardrail.get("deterministic_valid", False)),
        "auto_commit_allowed": bool(guardrail.get("auto_commit_allowed", False)),
        "top_unlock_id": top_move.get("unlock_id") if top_move else None,
        "top_unlock_roi_eur": top_move.get("net_roi_eur") if top_move else None,
        "telemetry_sha256": telemetry_hashes,
        "is_llm": False,
        "cost_eur": 0.0,
    }
    return {"recommendation_summary": summary}


def _deterministic_legal_draft(packet: Mapping[str, Any]) -> str:
    """Render grounded deterministic legal notice prose at EUR 0.00."""
    notice_type = str(packet.get("notice_type") or "LEGAL_NOTICE")
    counterparty = str(packet.get("counterparty") or packet.get("entity_id") or "")
    subject = str(packet.get("subject") or notice_type)
    citations = packet.get("citations") or ()
    proofs = packet.get("telemetry_proofs") or ()
    lines = [
        f"Subject: {subject}",
        f"To: {counterparty}",
        f"Action: {notice_type}",
    ]
    for citation in citations:
        if not isinstance(citation, Mapping):
            continue
        lines.append(
            f"Clause {citation.get('clause_id')} ({citation.get('pdf_id')} "
            f'p.{citation.get("page_number")}): "{citation.get("verbatim_quote")}"'
        )
    for proof in proofs:
        if not isinstance(proof, Mapping):
            continue
        lines.append(
            f"Telemetry proof {proof.get('feed')} sha256={proof.get('sha256')}"
        )
    return "\n".join(lines)


def legal_drafting_node(
    state: ControlTowerState,
    *,
    llm: LLMClient | None = None,
) -> dict[str, Any]:
    """Role 5: Legal Drafting over already-verified citations and hashes.

    Never modifies ``diff_sha256`` or ``legal_notice_sha256``. Falls back
    deterministically (EUR 0.00) when no LLM is supplied, in Replay mode, when
    ``LLM_DISABLED=true``, or on any budget breach / provider error.
    """
    packet = state.get("legal_notice_packet")
    if not isinstance(packet, Mapping) or not packet:
        return {"legal_draft": None}

    deterministic_text = _deterministic_legal_draft(packet)
    if llm is None:
        return {
            "legal_draft": {
                "role": "legal_drafting",
                "prompt_version": LEGAL_DRAFTING_PROMPT_VERSION,
                "draft_text": deterministic_text,
                "model": "deterministic-template-v1",
                "provider": "deterministic",
                "cache_hit": False,
                "fallback_used": False,
                "fallback_reason": None,
                "budget_guard_action": "allow",
                "cost_eur": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            }
        }

    messages = [
        {"role": "system", "content": _LEGAL_DRAFT_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "notice_type": packet.get("notice_type"),
                    "counterparty": packet.get("counterparty"),
                    "subject": packet.get("subject"),
                    "citations": packet.get("citations") or (),
                    "telemetry_proofs": packet.get("telemetry_proofs") or (),
                    "legal_notice_sha256": packet.get("legal_notice_sha256"),
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
        },
    ]
    try:
        if isinstance(llm, OpenAICompatibleLLM):
            response = llm.complete(
                messages,
                temperature=0.0,
                role="legal_drafting",
                prompt_version=LEGAL_DRAFTING_PROMPT_VERSION,
                subgraph="action_graph",
                fallback_fn=lambda: deterministic_text,
            )
        else:
            response = llm.complete(messages, temperature=0.0)
    except LLMBudgetBreachError as exc:
        logger.warning(
            "Legal drafting blocked by budget guard (%s); using deterministic draft",
            exc.reason,
        )
        return {
            "legal_draft": {
                "role": "legal_drafting",
                "prompt_version": LEGAL_DRAFTING_PROMPT_VERSION,
                "draft_text": deterministic_text,
                "model": "deterministic-template-v1",
                "provider": "deterministic",
                "cache_hit": False,
                "fallback_used": True,
                "fallback_reason": exc.reason,
                "budget_guard_action": "fallback",
                "cost_eur": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            }
        }
    except LLMError as exc:
        logger.warning("Legal drafting LLM failed; using deterministic draft: %s", exc)
        return {
            "legal_draft": {
                "role": "legal_drafting",
                "prompt_version": LEGAL_DRAFTING_PROMPT_VERSION,
                "draft_text": deterministic_text,
                "model": "deterministic-template-v1",
                "provider": "deterministic",
                "cache_hit": False,
                "fallback_used": True,
                "fallback_reason": f"llm_error: {type(exc).__name__}",
                "budget_guard_action": "fallback",
                "cost_eur": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            }
        }

    return {
        "legal_draft": {
            "role": "legal_drafting",
            "prompt_version": LEGAL_DRAFTING_PROMPT_VERSION,
            "draft_text": response.content,
            "model": response.model,
            "provider": response.provider,
            "cache_hit": response.cache_hit,
            "cache_key": response.cache_key,
            "fallback_used": response.fallback_used,
            "fallback_reason": response.fallback_reason,
            "budget_guard_action": response.budget_guard_action,
            "cost_eur": response.estimated_cost_eur,
            "prompt_tokens": response.prompt_tokens,
            "completion_tokens": response.completion_tokens,
        }
    }


__all__ = [
    "EVENT_TRIAGE_PROMPT_VERSION",
    "LEGAL_DRAFTING_PROMPT_VERSION",
    "event_triage_node",
    "legal_drafting_node",
    "recommendation_synthesizer_node",
]
