"""E2E & contract tests for the 4-subgraph topology, LLM Budget Guard & cache (D24)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import mlflow
import pytest
from pydantic import SecretStr

from control_tower.config import OpenAICompatibleConfig, Settings
from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.evals.runner import (
    build_incident_problem,
    contract_specs_from_ground_truth,
)
from control_tower.graph import (
    COGNITIVE_ROLES,
    DETERMINISTIC_NODES,
    SUBGRAPH_NAMES,
    GraphDependencies,
    build_control_tower_graph,
    make_thread_config,
    open_postgres_checkpointer,
)
from control_tower.graph.decision_engine import (
    ChoiceQuestion,
    LLMDecisionEngine,
)
from control_tower.graph.llm import (
    LLMBudgetBreachError,
    LLMBudgetPolicy,
    OpenAICompatibleLLM,
    compute_llm_cache_key,
    compute_llm_input_hash,
    get_daily_llm_spend_eur,
    llm_budget_scope,
    reset_daily_llm_spend,
)
from control_tower.graph.nodes.impact_sql import (
    CANONICAL_GOLD_SQL,
    ImpactIncident,
    LlmSqlProposer,
    SqlGenerationRequest,
)
from control_tower.graph.roles import (
    event_triage_node,
    legal_drafting_node,
    recommendation_synthesizer_node,
)
from control_tower.graph.state import ControlTowerState
from control_tower.graph.tracing import (
    configure_mlflow_tracing,
    is_mlflow_tracing_active,
)
from control_tower.lakehouse.ingest import run_pipeline
from control_tower.rag.ingest_pdfs import ingest_directory
from control_tower.synthetic.generator import DEFAULT_SEED, generate_dataset
from control_tower.synthetic.pdf_factory import build_contract_corpus

SNAPSHOT_DIR = Path("data/external/snapshots")


def _live_config(model: str = "deepseek-chat") -> OpenAICompatibleConfig:
    return OpenAICompatibleConfig(
        provider="deepseek",
        base_url="https://api.example.invalid/v1",
        model=model,
        api_key=SecretStr("sk-live-unit-test-token-123456"),
    )


class _CountingMockTransport(httpx.BaseTransport):
    """Deterministic OpenAI-compatible HTTP mock that counts outbound requests."""

    def __init__(
        self,
        *,
        content: str = CANONICAL_GOLD_SQL,
        prompt_tokens: int = 1000,
        completion_tokens: int = 500,
    ) -> None:
        self.calls = 0
        self._content = content
        self._prompt_tokens = prompt_tokens
        self._completion_tokens = completion_tokens

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return httpx.Response(
            200,
            json={
                "model": "deepseek-chat",
                "choices": [{"message": {"content": self._content}}],
                "usage": {
                    "prompt_tokens": self._prompt_tokens,
                    "completion_tokens": self._completion_tokens,
                },
            },
        )


def _require_db() -> str:
    url = Settings().database_url
    try:
        with connect(url, autocommit=True) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:  # pragma: no cover - environment gate
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    return url


def test_topology_constants_and_deterministic_roles() -> None:
    """Verify 4 subgraphs, 5 cognitive roles, and 0-EUR deterministic nodes."""
    assert SUBGRAPH_NAMES == (
        "data_graph",
        "contracts_graph",
        "decision_graph",
        "action_graph",
    )
    assert COGNITIVE_ROLES == (
        "event_triage",
        "sql_impact",
        "contracts_contradiction",
        "independent_critic",
        "legal_drafting",
    )
    for det_node in (
        "watchdog",
        "risk_monte_carlo",
        "recommendation_synthesizer",
        "post_mortem_pdf",
    ):
        assert det_node in DETERMINISTIC_NODES
        assert det_node not in COGNITIVE_ROLES

    graph = build_control_tower_graph(GraphDependencies())
    top_nodes = set(graph.get_graph().nodes)
    assert set(SUBGRAPH_NAMES) <= top_nodes
    assert {"intake", "evidence_join"} <= top_nodes

    triage = event_triage_node(
        {
            "incident_id": "INC-1",
            "incident": {"severity": "CRITICAL", "disruption_type": "REFINERY_OUTAGE"},
        }
    )["event_triage"]
    assert triage["cost_eur"] == 0.0
    assert triage["severity"] == "CRITICAL"
    assert triage["recommended_path"] == "CRITICAL_ESCALATION"

    synth = recommendation_synthesizer_node(
        {
            "incident_id": "INC-1",
            "branch_id": "v1",
            "event_triage": triage,
            "pareto_frontier": {"status": "OPTIMAL"},
            "selected_plan": {
                "plan_id": "PLAN-MIN-COST",
                "metrics": {
                    "total_cost_eur": 12000.0,
                    "total_delay_hours": 6.0,
                    "scope3_tco2e": 1.8,
                },
            },
            "verifier_guardrail": {
                "escalation_tier": "AUTO_SAFE",
                "deterministic_valid": True,
                "auto_commit_allowed": True,
            },
            "telemetry_proofs": [{"feed": "dgt_datex2", "sha256": "abc123"}],
        }
    )["recommendation_summary"]
    assert synth["is_llm"] is False
    assert synth["cost_eur"] == 0.0
    assert synth["telemetry_sha256"] == {"dgt_datex2": "abc123"}

    draft = legal_drafting_node(
        {
            "legal_notice_packet": {
                "notice_type": "INVOKE_FORCE_MAJEURE",
                "counterparty": "IberPlast",
                "subject": "FM notice",
                "citations": [
                    {
                        "clause_id": "11.3",
                        "pdf_id": "CTR-1",
                        "page_number": 4,
                        "verbatim_quote": "wave height > 3.5m",
                    }
                ],
                "telemetry_proofs": [{"feed": "open_meteo", "sha256": "deadbeef"}],
            }
        }
    )["legal_draft"]
    assert draft["cost_eur"] == 0.0
    assert draft["fallback_used"] is False
    assert "11.3" in draft["draft_text"]
    assert "deadbeef" in draft["draft_text"]


def test_content_addressed_cache_key_and_zero_cost_hit(tmp_path: Path) -> None:
    """Cache key depends on (role, prompt_version, model, input_hash); hits cost 0 EUR."""
    reset_daily_llm_spend()
    h1 = compute_llm_input_hash({"messages": [{"role": "user", "content": "A"}]})
    h2 = compute_llm_input_hash({"messages": [{"role": "user", "content": "B"}]})
    base = compute_llm_cache_key(
        role="legal_drafting",
        prompt_version="legal_drafting.v1",
        model="deepseek-chat",
        input_hash=h1,
    )
    assert base != compute_llm_cache_key(
        role="sql_impact",
        prompt_version="legal_drafting.v1",
        model="deepseek-chat",
        input_hash=h1,
    )
    assert base != compute_llm_cache_key(
        role="legal_drafting",
        prompt_version="legal_drafting.v2",
        model="deepseek-chat",
        input_hash=h1,
    )
    assert base != compute_llm_cache_key(
        role="legal_drafting",
        prompt_version="legal_drafting.v1",
        model="gpt-4.1-mini",
        input_hash=h1,
    )
    assert base != compute_llm_cache_key(
        role="legal_drafting",
        prompt_version="legal_drafting.v1",
        model="deepseek-chat",
        input_hash=h2,
    )

    transport = _CountingMockTransport(content="drafted text")
    policy = LLMBudgetPolicy(
        app_mode="live",
        cache_enabled=True,
        cache_dir=tmp_path / "llm_cache",
        max_calls_per_run=1,
    )
    llm = OpenAICompatibleLLM(
        _live_config(),
        transport=transport,
        budget_policy=policy,
    )
    messages = [{"role": "user", "content": "Draft notice"}]

    with llm_budget_scope(policy) as budget:
        first = llm.complete(
            messages,
            role="legal_drafting",
            prompt_version="legal_drafting.v1",
            subgraph="action_graph",
        )
        second = llm.complete(
            messages,
            role="legal_drafting",
            prompt_version="legal_drafting.v1",
            subgraph="action_graph",
        )
        assert transport.calls == 1
        assert first.cache_hit is False
        assert first.estimated_cost_eur > 0.0
        assert second.cache_hit is True
        assert second.estimated_cost_eur == 0.0
        assert second.budget_guard_action == "cache_hit"
        assert second.content == "drafted text"
        assert budget.cache_hits == 1
        assert budget.calls == 1


def test_budget_guard_replay_disabled_calls_cost_and_daily_breaches(
    tmp_path: Path,
) -> None:
    """Every budget guard condition blocks outbound HTTP and traces fallback_reason."""
    messages = [{"role": "user", "content": "ping"}]
    cache_dir = tmp_path / "cache"

    # 1. Replay mode -> EUR 0.00, 0 HTTP calls
    reset_daily_llm_spend()
    transport = _CountingMockTransport()
    replay_policy = LLMBudgetPolicy(
        app_mode="replay", cache_enabled=False, cache_dir=cache_dir
    )
    llm = OpenAICompatibleLLM(_live_config(), transport=transport)
    with llm_budget_scope(replay_policy):
        res = llm.complete(messages, fallback_fn=lambda: "deterministic-replay")
        assert res.fallback_used is True
        assert res.fallback_reason == "replay_mode_no_llm"
        assert res.estimated_cost_eur == 0.0
        assert transport.calls == 0

    # 2. LLM_DISABLED=true kill switch -> blocks OpenAI, DecisionEngine & SQL proposer
    reset_daily_llm_spend()
    disabled_policy = LLMBudgetPolicy(
        app_mode="live", disabled=True, cache_enabled=False, cache_dir=cache_dir
    )
    with llm_budget_scope(disabled_policy):
        with pytest.raises(LLMBudgetBreachError, match="llm_disabled"):
            llm.complete(messages)
        decision = LLMDecisionEngine(_live_config(), transport=transport).decide(
            {"gate": "event_triage"},
            {
                "sev": ChoiceQuestion(
                    instructions="Pick severity",
                    options=("LOW", "HIGH"),
                )
            },
        )
        assert decision.fallback_used is True
        assert decision.fallback_reason == "llm_disabled"
        assert decision.cost_eur == 0.0
        sql = LlmSqlProposer(_live_config(), transport=transport)(
            SqlGenerationRequest(
                incident=ImpactIncident(
                    incident_id="INC-BUDGET-1",
                    disrupted_node_ids=("TERM-CAR",),
                    severity="HIGH",
                ),
                attempt=1,
                max_attempts=3,
                gold_schema_hint="gold.order_exposure",
            )
        )
        assert "SELECT" in sql
        assert transport.calls == 0

    # 3. max_calls_per_run breach
    reset_daily_llm_spend()
    calls_policy = LLMBudgetPolicy(
        app_mode="live",
        max_calls_per_run=1,
        max_cost_per_run_eur=0.05,
        daily_budget_eur=1.0,
        cache_enabled=False,
        cache_dir=cache_dir,
    )
    with llm_budget_scope(calls_policy) as budget:
        r1 = llm.complete(messages, fallback_fn=lambda: "fb")
        r2 = llm.complete(messages, fallback_fn=lambda: "fb")
        assert r1.fallback_used is False
        assert r2.fallback_used is True
        assert r2.fallback_reason == "max_calls_per_run_exceeded"
        assert r2.estimated_cost_eur == 0.0
        assert transport.calls == 1
        assert budget.fallback_count == 1

    # 4. max_cost_per_run_eur breach
    reset_daily_llm_spend()
    cost_transport = _CountingMockTransport(prompt_tokens=2000, completion_tokens=1000)
    cost_llm = OpenAICompatibleLLM(_live_config(), transport=cost_transport)
    cost_policy = LLMBudgetPolicy(
        app_mode="live",
        max_calls_per_run=5,
        max_cost_per_run_eur=0.0005,
        daily_budget_eur=1.0,
        cache_enabled=False,
        cache_dir=cache_dir,
    )
    with llm_budget_scope(cost_policy):
        r1 = cost_llm.complete(messages, fallback_fn=lambda: "fb")
        r2 = cost_llm.complete(messages, fallback_fn=lambda: "fb")
        assert r1.estimated_cost_eur > 0.0005
        assert r2.fallback_used is True
        assert r2.fallback_reason == "max_cost_per_run_exceeded"
        assert cost_transport.calls == 1

    # 5. daily_budget_eur breach across separate run scopes
    reset_daily_llm_spend()
    daily_transport = _CountingMockTransport(prompt_tokens=2000, completion_tokens=1000)
    daily_llm = OpenAICompatibleLLM(_live_config(), transport=daily_transport)
    daily_policy = LLMBudgetPolicy(
        app_mode="live",
        max_calls_per_run=5,
        max_cost_per_run_eur=0.05,
        daily_budget_eur=0.0005,
        cache_enabled=False,
        cache_dir=cache_dir,
    )
    with llm_budget_scope(daily_policy):
        daily_llm.complete(messages, fallback_fn=lambda: "fb")
    assert get_daily_llm_spend_eur() > 0.0005
    with llm_budget_scope(daily_policy):
        r_daily = daily_llm.complete(messages, fallback_fn=lambda: "fb")
        assert r_daily.fallback_used is True
        assert r_daily.fallback_reason == "daily_budget_exceeded"
        assert daily_transport.calls == 1
    reset_daily_llm_spend()


def test_full_graph_mlflow_subgraph_role_and_fallback_spans(tmp_path: Path) -> None:
    """End-to-end graph emits 4 subgraph spans, role attrs, cost & fallback_reason."""
    database_url = _require_db()
    reset_daily_llm_spend()
    dataset = generate_dataset(seed=DEFAULT_SEED)
    s1 = next(inc for inc in dataset.incidents if inc.scenario_code == "S1")
    corpus_dir = tmp_path / "contracts"
    build_contract_corpus(
        corpus_dir,
        contract_specs_from_ground_truth(dataset.ground_truth.contract_documents),
    )
    warehouse_path = tmp_path / "control_tower.duckdb"
    pipeline_settings = Settings(
        delta_root=tmp_path / "delta",
        external_feeds_mode="snapshot",
    )
    run_pipeline(
        pipeline_settings,
        warehouse_path=warehouse_path,
        dataset=dataset,
        snapshot_dir=SNAPSHOT_DIR,
    )
    with connect(database_url, autocommit=True) as conn:
        apply_migrations(conn)
        seed_erp_postgres(connection=conn, dataset=dataset)
        ingest_directory(corpus_dir, conn=conn)

    tracking_uri = f"sqlite:///{tmp_path / 'mlflow_subgraphs.db'}"
    live_settings = Settings(
        app_mode="replay",
        decision_engine="deterministic",
        external_feeds_mode="snapshot",
        mlflow_tracking_uri=tracking_uri,
        llm_max_calls_per_run=1,
        llm_max_cost_per_run_eur=0.05,
        llm_daily_budget_eur=1.0,
        llm_cache_enabled=True,
        llm_cache_dir=tmp_path / "llm_cache",
    )
    live_policy = LLMBudgetPolicy(
        app_mode="live",
        max_calls_per_run=1,
        max_cost_per_run_eur=0.05,
        daily_budget_eur=1.0,
        cache_enabled=True,
        cache_dir=tmp_path / "llm_cache",
    )
    configure_mlflow_tracing(live_settings, force=True, autolog=False)
    assert is_mlflow_tracing_active()

    transport = _CountingMockTransport(
        content=CANONICAL_GOLD_SQL,
        prompt_tokens=200,
        completion_tokens=60,
    )
    llm_client = OpenAICompatibleLLM(
        _live_config(),
        transport=transport,
        budget_policy=live_policy,
    )
    thread_id = f"thread-v2004-{uuid.uuid4().hex[:8]}"

    with (
        connect(database_url, autocommit=True) as rag_conn,
        open_postgres_checkpointer(database_url) as saver,
    ):
        deps = GraphDependencies(
            warehouse_path=warehouse_path,
            llm=llm_client,
            legal_llm=llm_client,
            budget_policy=live_policy,
            rag_conn=rag_conn,
            pdf_dir=corpus_dir,
            database_url=database_url,
            snapshot_dir=SNAPSHOT_DIR,
            settings=live_settings,
        )
        graph = build_control_tower_graph(deps, checkpointer=saver)
        initial_state: ControlTowerState = {
            "incident": s1.model_dump(mode="json"),
            "incident_id": s1.incident_id,
            "thread_id": thread_id,
            "branch_id": "v1",
            "pdf_dir": str(corpus_dir),
            "base_solver_problem": build_incident_problem(dataset, s1).model_dump(
                mode="json"
            ),
        }
        out = graph.invoke(initial_state, make_thread_config(thread_id))

    assert "__interrupt__" in out
    assert out["event_triage"]["role"] == "event_triage"
    assert out["recommendation_summary"]["is_llm"] is False
    assert out["recommendation_summary"]["cost_eur"] == 0.0
    assert out["legal_draft"]["fallback_used"] is True
    assert out["legal_draft"]["fallback_reason"] == "max_calls_per_run_exceeded"
    assert transport.calls == 1

    mlflow.flush_trace_async_logging()
    experiment = mlflow.get_experiment_by_name("control-tower")
    assert experiment is not None
    traces = mlflow.search_traces(
        locations=[experiment.experiment_id],
        filter_string=f"tags.thread_id = '{thread_id}'",
        return_type="list",
        include_spans=True,
        max_results=5,
    )
    assert len(traces) == 1
    trace = traces[0]
    assert "max_calls_per_run_exceeded" in str(trace.info.tags.get("fallback_reason"))

    subgraph_spans = {
        str((span.attributes or {}).get("subgraph")): span
        for span in trace.data.spans
        if span.name.startswith("subgraph:")
    }
    assert set(SUBGRAPH_NAMES) <= set(subgraph_spans)

    data_attrs = dict(subgraph_spans["data_graph"].attributes or {})
    assert int(data_attrs["prompt_tokens"]) == 200
    assert int(data_attrs["completion_tokens"]) == 60
    assert float(data_attrs["cost_eur"]) > 0.0
    assert "sql_impact" in str(data_attrs["roles"])

    action_attrs = dict(subgraph_spans["action_graph"].attributes or {})
    assert int(action_attrs["fallback_count"]) >= 1
    assert "max_calls_per_run_exceeded" in str(action_attrs["fallback_reason"])
    assert "legal_drafting" in str(action_attrs["roles"])

    llm_spans = [span for span in trace.data.spans if span.span_type == "LLM"]
    assert any(
        (span.attributes or {}).get("role") == "sql_impact"
        and (span.attributes or {}).get("subgraph") == "data_graph"
        for span in llm_spans
    )
    assert any(
        (span.attributes or {}).get("role") == "legal_drafting"
        and (span.attributes or {}).get("fallback_reason")
        == "max_calls_per_run_exceeded"
        for span in llm_spans
    )
    # Verify serialized payload in trace attributes stayed valid JSON.
    assert json.loads(json.dumps(out["recommendation_summary"]))["cost_eur"] == 0.0
    reset_daily_llm_spend()
