"""E2E contract tests for the Contracts RAG agent (F2-04)."""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg
import pytest

from control_tower.db.postgres import apply_migrations, connect
from control_tower.db.seed import seed_erp_postgres
from control_tower.graph.nodes.contracts_rag import (
    ContractCitationError,
    ContractClauseExtraction,
    ContractContradiction,
    ContractsRagInputError,
    contracts_rag_node,
    extract_contract_clauses,
    run_contracts_rag,
    verify_contract_citation,
)
from control_tower.rag.ingest_pdfs import (
    ChunkRecord,
    IngestReport,
    build_chunk_records,
    ingest_directory,
)
from control_tower.synthetic.dirty_injector import build_dirty_contract_artifacts
from control_tower.synthetic.generator import (
    SyntheticDataset,
    TelemetryObservation,
    generate_dataset,
)

DEFAULT_TEST_URL = (
    "postgresql://control_tower:control_tower@localhost:5432/control_tower"
)


@pytest.fixture(scope="module")
def dataset() -> SyntheticDataset:
    return generate_dataset()


@pytest.fixture(scope="module")
def corpus_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("contracts_rag")
    build_dirty_contract_artifacts(directory)
    return directory


@pytest.fixture(scope="module")
def chunks(corpus_dir: Path) -> tuple[ChunkRecord, ...]:
    return build_chunk_records(corpus_dir)


def _scenario(dataset: SyntheticDataset, scenario_code: str) -> tuple[Any, Any]:
    incident = next(
        item for item in dataset.incidents if item.scenario_code == scenario_code
    )
    labels = next(
        item
        for item in dataset.ground_truth.incidents
        if item.incident_id == incident.incident_id
    )
    return incident, labels


def _db_url() -> str:
    url = os.environ.get("DATABASE_URL", DEFAULT_TEST_URL)
    try:
        with psycopg.connect(url, connect_timeout=2):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable at {url}: {exc}")
    with connect(url, autocommit=True) as conn:
        apply_migrations(conn)
    return url


def _by_key(
    contradictions: tuple[ContractContradiction, ...],
    *,
    clause_id: str,
) -> ContractContradiction:
    matches = [item for item in contradictions if item.clause_id == clause_id]
    assert len(matches) == 1, f"Expected one contradiction for {clause_id}: {matches}"
    return matches[0]


def test_s1_s2_detect_traps_with_verified_bbox_citations(
    dataset: SyntheticDataset,
    corpus_dir: Path,
    chunks: tuple[ChunkRecord, ...],
) -> None:
    url = _db_url()
    record_by_id = {record.chunk_id: record for record in chunks}
    conn = connect(url)
    try:
        seed_erp_postgres(connection=conn, dataset=dataset)
        report: IngestReport = ingest_directory(corpus_dir, conn=conn)
        assert report.chunk_count == 40

        s1, s1_gt = _scenario(dataset, "S1")
        result_s1 = run_contracts_rag(s1, conn=conn, pdf_dir=corpus_dir)
        assert result_s1.citations_verified == len(result_s1.clauses) > 0
        categories = {item.category for item in result_s1.clauses}
        assert {
            "tariff",
            "stoppage_cliff",
            "adr_rule",
            "force_majeure",
            "carbon_penalty",
            "waiver",
        } <= categories
        assert Counter(
            item.contradiction_class for item in result_s1.contradictions
        ) == {
            "stale_erp_vs_addendum_cliff": 1,
            "force_majeure_eligibility": 1,
            "hidden_carrier_surcharge_min_lot_adr": 2,
            "scope3_carbon_excess_penalty": 1,
        }

        addendum = _by_key(
            result_s1.contradictions,
            clause_id="7.2",
        )
        expected_7_2 = record_by_id["CTR-IBERPLAST-2026-ADD:p4:7.2"]
        assert addendum.contradiction_class == "stale_erp_vs_addendum_cliff"
        assert addendum.entity_id == "CUST-IBERPLAST"
        assert addendum.pdf_id == "CTR-IBERPLAST-2026-ADD"
        assert addendum.page_number == 4
        assert addendum.bbox_json == expected_7_2.bbox_json
        assert addendum.verbatim_quote == expected_7_2.content
        assert "85,000 EUR" in addendum.verbatim_quote
        assert addendum.contract_facts == {
            "sla_penalty_eur_per_hour": 3400.0,
            "stoppage_cliff_eur": 85000.0,
            "stoppage_threshold_hours": 36,
        }
        assert addendum.erp_facts == {
            "sla_penalty_eur_per_hour": 1200.0,
            "stoppage_cliff_eur": 0.0,
        }
        assert addendum.severity == "CRITICAL"
        assert addendum.requires_escalation is True
        assert addendum.superseded_citation is not None
        assert addendum.superseded_citation.clause_id == "7.1"
        assert addendum.superseded_citation.page_number == 2
        verify_contract_citation(addendum.citation, corpus_dir)

        fm = _by_key(result_s1.contradictions, clause_id="11.3")
        expected_11_3 = record_by_id["CTR-IBERPLAST-2026-ADD:p5:11.3"]
        assert fm.contradiction_class == "force_majeure_eligibility"
        assert fm.page_number == 5
        assert fm.bbox_json == expected_11_3.bbox_json
        assert fm.verbatim_quote == expected_11_3.content
        gt_fm = next(
            item
            for item in s1_gt.contradictions
            if item.contradiction_class == "force_majeure_eligibility"
        )
        assert (
            fm.contract_facts["telemetry_sha256"]
            == gt_fm.contract_facts["telemetry_sha256"]
        )
        assert fm.contract_facts["telemetry_verified"] is True
        assert fm.erp_facts["force_majeure_acknowledged"] is False
        assert fm.erp_record_pk == "CUST-IBERPLAST"
        verify_contract_citation(fm.citation, corpus_dir)

        s2, _s2_gt = _scenario(dataset, "S2")
        result_s2 = run_contracts_rag(s2, conn=conn, pdf_dir=corpus_dir)
        assert result_s2.citations_verified == len(result_s2.clauses)
        assert Counter(
            item.contradiction_class for item in result_s2.contradictions
        ) == {
            "stale_erp_vs_addendum_cliff": 1,
            "hidden_carrier_surcharge_min_lot_adr": 2,
            "scope3_carbon_excess_penalty": 1,
        }
        carrier = _by_key(result_s2.contradictions, clause_id="3.4")
        expected_3_4 = record_by_id["CTR-TRANSIBERIA:p2:3.4"]
        assert carrier.contradiction_class == "hidden_carrier_surcharge_min_lot_adr"
        assert carrier.entity_id == "CARRIER-TRANSIBERIA"
        assert carrier.page_number == 2
        assert carrier.bbox_json == expected_3_4.bbox_json
        assert carrier.verbatim_quote == expected_3_4.content
        assert carrier.contract_facts == {
            "rail_surcharge_pct": 28.0,
            "rail_min_lot_tonnes": 60.0,
            "applies_to_modes": "TRUCK|RAIL",
        }
        assert carrier.erp_facts["rail_surcharge_pct"] is None
        assert carrier.erp_facts["rail_min_lot_tonnes"] is None
        assert carrier.erp_facts["shipment_id"] == carrier.erp_record_pk
        assert (
            conn.execute(
                "SELECT 1 FROM erp.shipments WHERE shipment_id = %s",
                (carrier.erp_record_pk,),
            ).fetchone()
            is not None
        )
        verify_contract_citation(carrier.citation, corpus_dir)

        adr = _by_key(result_s2.contradictions, clause_id="3.1")
        assert adr.page_number == 3
        assert adr.pdf_id == "CTR-ADR-ESG-CHARTER-2026"
        assert adr.contract_facts["adr_class"] == 3
        assert adr.contract_facts["un_number"] == 3295
        assert adr.contract_facts["co_load_allowed"] is False
        assert adr.contract_facts["restricted_skus"] == "SOLV-IND-90"
        assert set(str(adr.contract_facts["segregated_skus"]).split("|")) == {
            "SOLV-IND-90",
            "PP-HOMO-25",
        }
        assert adr.erp_facts["sku_id"] == "SOLV-IND-90"
        assert adr.erp_facts["adr_segregation_enforced"] is None
        assert adr.erp_record_pk == adr.erp_facts["shipment_id"]
        assert (
            conn.execute(
                "SELECT 1 FROM erp.shipments WHERE shipment_id = %s",
                (adr.erp_record_pk,),
            ).fetchone()
            is not None
        )
        verify_contract_citation(adr.citation, corpus_dir)

        scope3 = _by_key(result_s2.contradictions, clause_id="4.2")
        assert scope3.contradiction_class == "scope3_carbon_excess_penalty"
        assert scope3.page_number == 4
        assert scope3.pdf_id == "CTR-ADR-ESG-CHARTER-2026"
        assert scope3.contract_facts == {
            "threshold_gco2e_per_t_km": 45.0,
            "penalty_eur_per_tco2e": 95.0,
        }
        assert scope3.erp_facts["scope3_carbon_penalty_eur_per_tco2e"] is None
        assert scope3.erp_record_pk == scope3.erp_facts["shipment_id"]
        assert (
            conn.execute(
                "SELECT 1 FROM erp.shipments WHERE shipment_id = %s",
                (scope3.erp_record_pk,),
            ).fetchone()
            is not None
        )
        verify_contract_citation(scope3.citation, corpus_dir)

        for contradiction in result_s2.contradictions:
            x0, y0, x1, y1 = contradiction.bbox_json
            assert 0.0 <= x0 < x1 <= 1.0
            assert 0.0 <= y0 < y1 <= 1.0

        node_payload = contracts_rag_node(
            {"incident": s1},
            conn=conn,
            pdf_dir=corpus_dir,
        )
        assert node_payload["contracts_rag"]["incident_id"] == s1.incident_id
        assert len(node_payload["contracts_rag"]["contradictions"]) == 5
    finally:
        conn.rollback()
        conn.close()


def test_aligned_contracts_produce_zero_false_positives(
    dataset: SyntheticDataset,
    corpus_dir: Path,
    chunks: tuple[ChunkRecord, ...],
) -> None:
    s1, _ = _scenario(dataset, "S1")
    aligned_s1 = s1.model_copy(update={"telemetry_observations": ()})
    aligned_erp_s1 = {
        "customers": [
            {
                "customer_id": "CUST-IBERPLAST",
                "tier": "VIP",
                "sla_penalty_eur_per_hour": 3400.0,
                "stoppage_cliff_eur": 85000.0,
                "stoppage_threshold_hours": 36,
            }
        ]
    }
    result_s1 = run_contracts_rag(
        aligned_s1,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context=aligned_erp_s1,
    )
    assert result_s1.contradictions == ()

    s2, _ = _scenario(dataset, "S2")
    aligned_erp_s2 = {
        "orders": [
            {
                "order_id": "ORD-ALIGNED-1",
                "customer_id": "CUST-X",
                "sku_id": "SOLV-IND-90",
                "quantity_t": 12.0,
                "due_at": "2027-01-01T12:00:00Z",
            }
        ],
        "shipments": [
            {
                "shipment_id": "SHP-ALIGNED-1",
                "order_id": "ORD-ALIGNED-1",
                "origin_node_id": "TERM-TAR",
                "destination_node_id": "HUB-VAL",
                "mode": "TRUCK",
                "sku_id": "SOLV-IND-90",
                "quantity_t": 12.0,
            }
        ],
        "carrier_terms": {
            "CARRIER-TRANSIBERIA": {
                "rail_surcharge_pct": 28.0,
                "rail_min_lot_tonnes": 60.0,
            }
        },
        "adr_segregation_enforced": True,
        "scope3_carbon_penalty_eur_per_tco2e": 95.0,
    }
    result_s2 = run_contracts_rag(
        s2,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context=aligned_erp_s2,
    )
    assert result_s2.contradictions == ()

    # Sub-threshold Force Majeure telemetry must not trigger a false positive.
    s1_low_wave = s1.model_copy(
        update={
            "telemetry_observations": (
                s1.telemetry_observations[0].model_copy(update={"observed_value": 2.1}),
            )
        }
    )
    result_low_wave = run_contracts_rag(
        s1_low_wave,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context=aligned_erp_s1,
    )
    assert result_low_wave.contradictions == ()


def test_detection_is_evidence_driven_and_label_invariant(
    dataset: SyntheticDataset,
    corpus_dir: Path,
    chunks: tuple[ChunkRecord, ...],
) -> None:
    s1, _ = _scenario(dataset, "S1")
    baseline_erp = {
        "customers": [
            row.model_dump(mode="json") for row in dataset.erp_baseline.customers
        ],
        "orders": [row.model_dump(mode="json") for row in dataset.erp_baseline.orders],
        "shipments": [
            row.model_dump(mode="json") for row in dataset.erp_baseline.shipments
        ],
        "force_majeure_acknowledged": False,
    }
    base = run_contracts_rag(
        s1, chunks=chunks, pdf_dir=corpus_dir, erp_context=baseline_erp
    )
    variants = (
        s1.model_copy(
            update={
                "feature_tags": ("unforeseen_tag",),
                "scenario_code": None,
            }
        ),
        s1.model_copy(update={"feature_tags": (), "scenario_code": None}),
        s1.model_copy(update={"feature_tags": (), "scenario_code": "S2"}),
    )
    for variant in variants:
        result = run_contracts_rag(
            variant, chunks=chunks, pdf_dir=corpus_dir, erp_context=baseline_erp
        )
        assert result.contradictions == base.contradictions
    assert any(
        item.contradiction_class == "stale_erp_vs_addendum_cliff"
        for item in base.contradictions
    )

    # Unknown future tags must not disable evidence-backed stale-ERP detection.
    unknown_tags = s1.model_copy(
        update={
            "feature_tags": ("unforeseen_tag",),
            "scenario_code": None,
            "telemetry_observations": (),
        }
    )
    stale_only = run_contracts_rag(
        unknown_tags,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context={
            "customers": [
                {
                    "customer_id": "CUST-IBERPLAST",
                    "tier": "VIP",
                    "sla_penalty_eur_per_hour": 1200.0,
                    "stoppage_cliff_eur": 0.0,
                    "stoppage_threshold_hours": 36,
                }
            ]
        },
    )
    assert [item.contradiction_class for item in stale_only.contradictions] == [
        "stale_erp_vs_addendum_cliff"
    ]

    # Explicit snapshot with aligned row but unknown optional flags must not
    # fabricate carrier/ADR/carbon/Force-Majeure contradictions.
    aligned_only = {
        "customers": [
            {
                "customer_id": "CUST-IBERPLAST",
                "tier": "VIP",
                "sla_penalty_eur_per_hour": 3400.0,
                "stoppage_cliff_eur": 85000.0,
                "stoppage_threshold_hours": 36,
            }
        ]
    }
    no_fabrication = run_contracts_rag(
        s1,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context=aligned_only,
    )
    assert no_fabrication.contradictions == ()

    # Addendum mismatch must depend on the exposed customer, not its tier.
    standard_erp = {
        "customers": [
            {
                "customer_id": "CUST-IBERPLAST",
                "tier": "STANDARD",
                "sla_penalty_eur_per_hour": 500.0,
                "stoppage_cliff_eur": 0.0,
                "stoppage_threshold_hours": 36,
            }
        ],
        "orders": baseline_erp["orders"],
        "shipments": baseline_erp["shipments"],
    }
    standard_result = run_contracts_rag(
        unknown_tags,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context=standard_erp,
    )
    assert [item.contradiction_class for item in standard_result.contradictions] == [
        "stale_erp_vs_addendum_cliff"
    ]

    # Wind gusts require the clause's sustained duration; 1 h is not enough.
    observed_at = s1.telemetry_observations[0].observed_at
    wind_observation = TelemetryObservation(
        feed="open_meteo_marine",
        node_id="HUB-VAL",
        metric="wind_gust_kmh",
        unit="km/h",
        observed_value=120.0,
        observed_at=observed_at,
    )
    short_incident = s1.model_copy(
        update={
            "duration_hours": 1,
            "telemetry_observations": (wind_observation,),
        }
    )
    long_incident = s1.model_copy(
        update={
            "duration_hours": 72,
            "telemetry_observations": (wind_observation,),
        }
    )
    fm_known = {**aligned_only, "force_majeure_acknowledged": False}
    short_result = run_contracts_rag(
        short_incident,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context=fm_known,
    )
    assert short_result.contradictions == ()
    long_result = run_contracts_rag(
        long_incident,
        chunks=chunks,
        pdf_dir=corpus_dir,
        erp_context=fm_known,
    )
    assert [item.contradiction_class for item in long_result.contradictions] == [
        "force_majeure_eligibility"
    ]

    with pytest.raises(ContractCitationError, match="pdf_dir is required"):
        run_contracts_rag(
            s1,
            chunks=chunks,
            erp_context=aligned_only,
        )
    with pytest.raises(ContractsRagInputError, match="pdf_dir"):
        contracts_rag_node(
            {"incident": s1},
            chunks=chunks,
            erp_context=aligned_only,
        )


def test_citation_verification_rejects_tampered_bbox(
    corpus_dir: Path,
    chunks: tuple[ChunkRecord, ...],
) -> None:
    clauses = extract_contract_clauses(chunks, pdf_dir=corpus_dir)
    assert clauses
    assert all(isinstance(item, ContractClauseExtraction) for item in clauses)
    assert all(item.citation_verified for item in clauses)

    valid = next(item for item in clauses if item.clause_id == "7.2")
    verify_contract_citation(valid.citation, corpus_dir)
    tampered = valid.model_copy(update={"bbox_json": (0.0, 0.0, 0.01, 0.01)})
    with pytest.raises(ContractCitationError, match="bbox clip"):
        verify_contract_citation(tampered.citation, corpus_dir)
