"""Acceptance tests for the seeded synthetic generator and ground truth (F1-02)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from control_tower.synthetic.generator import (
    BASE_TIME,
    BUCKET_COUNT,
    DEFAULT_SEED,
    FAMILY_ORDER,
    ErpShipmentRow,
    IncidentFamily,
    IncidentGroundTruth,
    IncidentSpec,
    SplitName,
    SyntheticDataset,
    _constraint_set_feasible,
    _generate_baseline,
    _numeric_term,
    _reference_gross_savings,
    generate_dataset,
    write_generated_dataset,
)
from control_tower.synthetic.network import NETWORK


@pytest.fixture(scope="module")
def dataset() -> SyntheticDataset:
    return generate_dataset()


@pytest.fixture(scope="module")
def labels_by_id(dataset: SyntheticDataset) -> dict[str, IncidentGroundTruth]:
    return {item.incident_id: item for item in dataset.ground_truth.incidents}


@pytest.fixture(scope="module")
def incidents_by_id(dataset: SyntheticDataset) -> dict[str, IncidentSpec]:
    return {item.incident_id: item for item in dataset.incidents}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_default_seed_and_balance_counts(dataset: SyntheticDataset) -> None:
    assert dataset.seed == DEFAULT_SEED == 202701
    assert len(dataset.incidents) == 45
    assert len(dataset.ground_truth.incidents) == 45
    assert len({item.incident_id for item in dataset.incidents}) == 45
    assert dataset.ground_truth.split_counts == {"dev": 30, "golden": 15}
    assert dataset.ground_truth.family_counts == {
        family.value: 9 for family in FAMILY_ORDER
    }

    for family in FAMILY_ORDER:
        members = [item for item in dataset.incidents if item.family == family]
        assert len(members) == 9
        assert sum(item.split == SplitName.DEV for item in members) == 6
        assert sum(item.split == SplitName.GOLDEN for item in members) == 3
        assert all(item.family_index in range(1, 10) for item in members)


def test_double_run_same_seed_is_byte_identical(tmp_path: Path) -> None:
    first_dir = tmp_path / "run-a"
    second_dir = tmp_path / "run-b"

    first = write_generated_dataset(first_dir)
    second = write_generated_dataset(second_dir)

    assert first.dataset_sha256 == second.dataset_sha256
    assert first.files == second.files
    assert sorted(path.name for path in first_dir.iterdir()) == sorted(
        path.name for path in second_dir.iterdir()
    )
    for path in sorted(first_dir.iterdir()):
        assert path.read_bytes() == (second_dir / path.name).read_bytes()

    manifest = json.loads((first_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["dataset_sha256"] == first.dataset_sha256
    for filename, digest in first.files.items():
        content = (first_dir / filename).read_bytes()
        assert _sha256(content) == digest
        assert digest == manifest["files"][filename]
    combined = "".join(
        f"{filename}:{first.files[filename]}\n" for filename in sorted(first.files)
    )
    assert _sha256(combined.encode("utf-8")) == first.dataset_sha256


def test_different_seed_changes_checksum(tmp_path: Path) -> None:
    first = write_generated_dataset(tmp_path / "seed-a")
    other = write_generated_dataset(tmp_path / "seed-b", seed=202702)
    assert first.dataset_sha256 != other.dataset_sha256
    assert first.seed == 202701
    assert other.seed == 202702


def test_erp_baseline_tables_are_multi_period_and_referential(
    dataset: SyntheticDataset,
) -> None:
    baseline = dataset.erp_baseline
    assert len(baseline.customers) == 18
    assert len(baseline.orders) == 432
    assert len(baseline.shipments) == 864
    assert len(baseline.allocations) == 864
    assert len(baseline.inventory) > 20
    assert baseline.base_time == BASE_TIME
    assert baseline.horizon_hours == 72
    assert baseline.bucket_hours == 6

    customers = {row.customer_id: row for row in baseline.customers}
    assert len(customers) == 18
    network_customers = {item.node_id: item for item in NETWORK.customers}
    assert set(customers) == set(network_customers)
    for customer_id, row in customers.items():
        network_row = network_customers[customer_id]
        assert row.tier == network_row.tier
        assert row.stoppage_threshold_hours == network_row.stoppage_threshold_hours
        if row.tier == "VIP":
            assert row.stoppage_cliff_eur == 0.0
            assert row.sla_penalty_eur_per_hour < network_row.sla_penalty_eur_per_hour
        else:
            assert row.sla_penalty_eur_per_hour == network_row.sla_penalty_eur_per_hour
            assert row.stoppage_cliff_eur == network_row.stoppage_cliff_eur
    iberplast = customers["CUST-IBERPLAST"]
    assert iberplast.sla_penalty_eur_per_hour == 1200.0
    assert iberplast.stoppage_cliff_eur == 0.0

    order_ids = {row.order_id for row in baseline.orders}
    assert len(order_ids) == len(baseline.orders)
    buckets: set[int] = set()
    for order in baseline.orders:
        assert order.customer_id in customers
        assert order.quantity_t > 0
        due_hours = (order.due_at - baseline.base_time).total_seconds() / 3600
        assert 6 <= due_hours <= 72
        assert due_hours % 6 == 0
        buckets.add(int(due_hours // 6) - 1)
    assert buckets == set(range(BUCKET_COUNT))

    shipments_by_order: dict[str, list[ErpShipmentRow]] = {}
    for shipment in baseline.shipments:
        assert shipment.order_id in order_ids
        assert shipment.quantity_t > 0
        assert shipment.eta_at >= shipment.depart_at
        shipments_by_order.setdefault(shipment.order_id, []).append(shipment)
    assert set(shipments_by_order) == order_ids
    assert all(len(rows) == 2 for rows in shipments_by_order.values())
    for shipment in baseline.shipments:
        order = next(
            item for item in baseline.orders if item.order_id == shipment.order_id
        )
        assert shipment.sku_id == order.sku_id
        assert shipment.quantity_t == order.quantity_t

    assert all(row.order_id in order_ids for row in baseline.allocations)
    assert all(row.shipment_id for row in baseline.allocations)
    assert all(row.quantity_t > 0 for row in baseline.allocations)

    # Every terminal, hub and transport mode participates in the baseline.
    nodes_in_shipments = {
        node
        for shipment in baseline.shipments
        for node in (shipment.origin_node_id, shipment.destination_node_id)
    }
    assert {terminal.node_id for terminal in NETWORK.terminals} <= nodes_in_shipments
    assert {hub.node_id for hub in NETWORK.hubs} <= nodes_in_shipments
    assert {customer.node_id for customer in NETWORK.customers} <= nodes_in_shipments
    assert {shipment.mode for shipment in baseline.shipments} == {
        "TRUCK",
        "RAIL",
        "SEA",
    }

    inventory_keys = {(row.node_id, row.sku_id) for row in baseline.inventory}
    assert ("TERM-PUE", "PP-HOMO-25") in inventory_keys
    assert ("HUB-VAL", "PP-HOMO-25") in inventory_keys
    assert all(
        row.quantity_t >= 0 and row.reserved_t >= 0 for row in baseline.inventory
    )
    assert len(inventory_keys) == len(baseline.inventory)


def test_contract_corpus_has_all_document_types(dataset: SyntheticDataset) -> None:
    docs = dataset.ground_truth.contract_documents
    assert len(docs) >= 12
    assert len({doc.pdf_id for doc in docs}) == len(docs)
    assert {doc.doc_type for doc in docs} == {
        "MSA",
        "ADDENDUM",
        "CARRIER_TARIFF",
        "ADR_ESG_CHARTER",
    }
    for doc in docs:
        assert doc.page_count >= max(clause.page_number for clause in doc.clauses)
        clause_keys = [(clause.page_number, clause.clause_id) for clause in doc.clauses]
        assert len(set(clause_keys)) == len(clause_keys)
        for clause in doc.clauses:
            assert clause.clause_id
            assert clause.citation_quote


def test_ground_truth_labels_are_internally_consistent(
    dataset: SyntheticDataset,
    labels_by_id: dict[str, IncidentGroundTruth],
    incidents_by_id: dict[str, IncidentSpec],
) -> None:
    baseline = dataset.erp_baseline
    orders = {row.order_id: row for row in baseline.orders}
    customers = {row.customer_id: row for row in baseline.customers}
    documents = {doc.pdf_id: doc for doc in dataset.ground_truth.contract_documents}

    for incident in dataset.incidents:
        labels = labels_by_id[incident.incident_id]
        assert labels.incident_id == incident.incident_id
        assert labels.family == incident.family
        assert labels.split == incident.split
        assert labels.scenario_code == incident.scenario_code

        affected = labels.affected_order_ids
        assert affected == tuple(sorted(affected))
        assert affected
        assert len(set(affected)) == len(affected)
        assert set(affected) <= set(orders)
        for order_id in affected:
            order = orders[order_id]
            due_hours = (order.due_at - baseline.base_time).total_seconds() / 3600
            order_bucket = int(due_hours // 6) - 1
            assert (
                incident.start_bucket
                <= order_bucket
                < min(
                    BUCKET_COUNT,
                    incident.start_bucket + incident.duration_hours // 6,
                )
            )
            route = [
                shipment
                for shipment in baseline.shipments
                if shipment.order_id == order_id
            ]
            touched = any(
                shipment.origin_node_id in incident.disrupted_node_ids
                or shipment.destination_node_id in incident.disrupted_node_ids
                or (
                    f"EDGE-{shipment.origin_node_id}-"
                    f"{shipment.destination_node_id}-{shipment.mode}"
                )
                in incident.disrupted_edge_ids
                or shipment.mode in incident.disrupted_modes
                for shipment in route
            )
            assert touched, f"{order_id} does not touch {incident.incident_id} target"

        assert labels.affected_customer_ids == tuple(
            sorted({orders[order_id].customer_id for order_id in affected})
        )
        assert labels.affected_vip_ids == tuple(
            sorted(
                customer_id
                for customer_id in labels.affected_customer_ids
                if customers[customer_id].tier == "VIP"
            )
        )
        assert labels.affected_vip_ids
        assert set(labels.vip_cliff_buckets) == set(labels.affected_vip_ids)
        for vip_id, cliff_bucket in labels.vip_cliff_buckets.items():
            threshold = customers[vip_id].stoppage_threshold_hours
            expected_bucket = min(
                BUCKET_COUNT,
                (incident.start_bucket * 6 + threshold + 5) // 6,
            )
            assert cliff_bucket == expected_bucket
        expected_cliff_bucket = min(labels.vip_cliff_buckets.values())
        assert labels.stockout_cliff_bucket == expected_cliff_bucket
        assert labels.stockout_cliff_hour == expected_cliff_bucket * 6

        assert len(labels.cascade_72h) == BUCKET_COUNT
        active_buckets = {
            bucket.bucket_index
            for bucket in labels.cascade_72h
            if bucket.active_disruption
        }
        assert active_buckets == set(
            range(
                incident.start_bucket,
                min(
                    BUCKET_COUNT,
                    incident.start_bucket + incident.duration_hours // 6,
                ),
            )
        )
        previous_cliff_vips: tuple[str, ...] = ()
        for bucket in labels.cascade_72h:
            assert bucket.bucket_start_hour == bucket.bucket_index * 6
            if bucket.active_disruption:
                expected_orders = tuple(
                    sorted(
                        order_id
                        for order_id in affected
                        if int(
                            (
                                orders[order_id].due_at - baseline.base_time
                            ).total_seconds()
                            // 21600
                        )
                        - 1
                        == bucket.bucket_index
                    )
                )
                assert bucket.exposed_order_ids == expected_orders
                expected_uncovered = round(
                    sum(orders[order_id].quantity_t for order_id in expected_orders)
                    * incident.capacity_loss_pct
                    / 100.0,
                    3,
                )
                assert bucket.uncovered_demand_t == expected_uncovered
            else:
                assert bucket.exposed_order_ids == ()
                assert bucket.uncovered_demand_t == 0.0
            assert set(previous_cliff_vips) <= set(bucket.cliff_triggered_vip_ids)
            previous_cliff_vips = bucket.cliff_triggered_vip_ids
        assert (
            labels.cascade_72h[-1].cliff_triggered_vip_ids
            == tuple(sorted(labels.affected_vip_ids))
            or labels.cascade_72h[-1].cliff_triggered_vip_ids == previous_cliff_vips
        )

        for hub_id in labels.hub_depletion_hours:
            assert hub_id in {hub.node_id for hub in NETWORK.hubs}
            assert labels.hub_depletion_hours[hub_id] > 0

        for contradiction in labels.contradictions:
            doc = documents[contradiction.pdf_id]
            assert doc.doc_type == contradiction.doc_type
            matching = [
                clause
                for clause in doc.clauses
                if clause.clause_id == contradiction.clause_id
            ]
            assert len(matching) == 1
            clause = matching[0]
            assert clause.page_number == contradiction.page_number
            assert clause.citation_quote == contradiction.citation_quote

        for check in labels.force_majeure_checks:
            doc = documents[check.pdf_id]
            assert any(
                clause.clause_id == check.clause_id and clause.page_number == 5
                for clause in doc.clauses
            )
            observation_payload = json.dumps(
                check.observation.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            assert check.telemetry_sha256 == _sha256(observation_payload)
            assert check.eligible == (check.observed_wave_m > check.threshold_wave_m)
            assert check.notice_window_hours == 12
            assert check.min_duration_hours == 6
            assert check.wind_gust_threshold_kmh == 90.0
            assert check.observed_wave_m == check.observation.observed_value

        for move in labels.unlock_moves:
            doc = documents[move.pdf_id]
            assert doc.doc_type == move.doc_type
            matching_clauses = [
                clause
                for clause in doc.clauses
                if clause.clause_id == move.clause_id
                and clause.page_number == move.page_number
            ]
            assert len(matching_clauses) == 1
            clause = matching_clauses[0]
            if move.move_type == "APPLY_WAIVER":
                assert move.fee_eur == _numeric_term(clause, "waiver_fee_eur")
            elif move.move_type == "SPOT_CHARTER":
                assert move.fee_eur == _numeric_term(clause, "spot_charter_fee_eur")
            else:
                assert move.fee_eur == 0.0
            assert move.expected_positive_roi == (
                round(move.reference_gross_savings_eur - move.fee_eur, 2) > 0
            )
            assert move.reference_net_roi_eur == round(
                move.reference_gross_savings_eur - move.fee_eur, 2
            )
            if move.move_type == "INVOKE_FORCE_MAJEURE":
                assert move.requires_telemetry
                assert move.telemetry_sha256 is not None
                assert any(
                    check.telemetry_sha256 == move.telemetry_sha256
                    for check in labels.force_majeure_checks
                )
            else:
                assert not move.requires_telemetry
        assert labels.valid_unlock_move_ids == tuple(
            sorted(
                move.unlock_id
                for move in labels.unlock_moves
                if move.expected_positive_roi
            )
        )

        if labels.time_travel is not None:
            assert labels.expected_infeasible is not None
            assert labels.time_travel.operator_constraints == (
                incident.operator_constraints
            )
            expected_status = "INFEASIBLE" if labels.expected_infeasible else "FEASIBLE"
            assert labels.time_travel.expected_initial_status == expected_status
            if labels.expected_infeasible:
                assert labels.time_travel.iis_constraint_ids
                assert labels.time_travel.shortfall_tonnes_by_sku_bucket
                for (
                    sku_map
                ) in labels.time_travel.shortfall_tonnes_by_sku_bucket.values():
                    assert sku_map
                    assert all(value > 0 for value in sku_map.values())
            else:
                assert labels.time_travel.iis_constraint_ids == ()
                assert labels.time_travel.shortfall_tonnes_by_sku_bucket == {}
        else:
            assert labels.expected_infeasible is None

        assert incidents_by_id[incident.incident_id].incident_id == labels.incident_id


def test_family_specific_feature_assignment(
    dataset: SyntheticDataset, labels_by_id: dict[str, IncidentGroundTruth]
) -> None:
    for labels in dataset.ground_truth.incidents:
        if labels.family == IncidentFamily.SCHEMA_DRIFT_QUARANTINE:
            assert labels.schema_faults is not None
            assert labels.scope3_tradeoff is None
            assert labels.time_travel is None
            assert labels.unlock_moves == ()
        else:
            assert labels.schema_faults is None
        if labels.family in (
            IncidentFamily.STORM_ADR_SCOPE3,
            IncidentFamily.MULTIDOC_FORCE_MAJEURE,
        ):
            assert labels.scope3_tradeoff is not None
            assert labels.adr_restricted_order_ids
        if labels.family == IncidentFamily.STORM_ADR_SCOPE3:
            assert labels.time_travel is None
            assert labels.unlock_moves
            assert all(move.move_type == "APPLY_WAIVER" for move in labels.unlock_moves)
        if labels.family == IncidentFamily.IIS_WAIVER_ARBITRAGE:
            assert labels.time_travel is not None
            assert labels.unlock_moves
            assert labels.scope3_tradeoff is None
        if labels.family == IncidentFamily.TERMINAL_CASCADE:
            assert labels.scope3_tradeoff is None
            assert labels.time_travel is None
        if labels.family == IncidentFamily.MULTIDOC_FORCE_MAJEURE:
            assert labels.time_travel is None
            assert len(labels.force_majeure_checks) == 1


def test_scenario_s1_iberplast_cascade_and_force_majeure(
    dataset: SyntheticDataset,
    labels_by_id: dict[str, IncidentGroundTruth],
    incidents_by_id: dict[str, IncidentSpec],
) -> None:
    incident = next(item for item in dataset.incidents if item.scenario_code == "S1")
    labels = labels_by_id[incident.incident_id]
    assert incident.family == IncidentFamily.TERMINAL_CASCADE
    assert incident.split == SplitName.DEV
    assert incident.disrupted_node_ids == ("TERM-CAR",)
    assert incident.duration_hours == 72
    assert "CUST-IBERPLAST" in labels.affected_vip_ids
    assert labels.vip_cliff_buckets["CUST-IBERPLAST"] == 6
    assert labels.hub_depletion_hours["HUB-VAL"] == 18.0
    assert labels.cascade_72h[6].cliff_triggered_vip_ids.__contains__("CUST-IBERPLAST")
    assert not labels.cascade_72h[5].cliff_triggered_vip_ids.__contains__(
        "CUST-IBERPLAST"
    )

    addendum = next(
        item
        for item in labels.contradictions
        if item.contradiction_class == "stale_erp_vs_addendum_cliff"
    )
    assert addendum.pdf_id == "CTR-IBERPLAST-2026-ADD.pdf"
    assert addendum.page_number == 4
    assert addendum.clause_id == "7.2"
    assert addendum.erp_facts["sla_penalty_eur_per_hour"] == 1200.0
    assert addendum.erp_facts["stoppage_cliff_eur"] == 0.0
    assert addendum.contract_facts["sla_penalty_eur_per_hour"] == 3400.0
    assert addendum.contract_facts["stoppage_cliff_eur"] == 85000.0
    assert addendum.severity == "CRITICAL"
    assert addendum.requires_escalation

    check = labels.force_majeure_checks[0]
    assert check.clause_id == "11.3"
    assert check.pdf_id == "CTR-IBERPLAST-2026-ADD.pdf"
    assert check.observed_wave_m == 3.8
    assert check.threshold_wave_m == 3.5
    assert check.eligible
    assert check.notice_window_hours == 12

    move = labels.unlock_moves[0]
    assert move.move_type == "INVOKE_FORCE_MAJEURE"
    assert move.clause_id == "11.3"
    assert move.fee_eur == 0.0
    assert move.reference_net_roi_eur == 64_000.0
    assert move.telemetry_sha256 == check.telemetry_sha256
    assert labels_by_id[incident.incident_id].valid_unlock_move_ids == (move.unlock_id,)
    assert incidents_by_id[incident.incident_id].telemetry_observations


def test_scenario_s2_transiberia_waiver_and_scope3(
    dataset: SyntheticDataset, labels_by_id: dict[str, IncidentGroundTruth]
) -> None:
    incident = next(item for item in dataset.incidents if item.scenario_code == "S2")
    labels = labels_by_id[incident.incident_id]
    assert incident.family == IncidentFamily.STORM_ADR_SCOPE3
    assert incident.disrupted_node_ids == ("TERM-TAR",)
    assert incident.disrupted_modes == ("SEA",)
    assert labels.adr_restricted_order_ids
    assert all(
        "SOLV-IND-90" in order_id for order_id in labels.adr_restricted_order_ids
    )

    tariff = next(
        item for item in labels.contradictions if item.pdf_id == "CTR-TRANSIBERIA.pdf"
    )
    assert tariff.clause_id == "3.4"
    assert tariff.page_number == 2
    assert tariff.contract_facts["rail_surcharge_pct"] == 28.0
    assert tariff.contract_facts["rail_min_lot_tonnes"] == 60.0
    assert any(
        item.clause_id == "3.1"
        and item.contradiction_class == "hidden_carrier_surcharge_min_lot_adr"
        for item in labels.contradictions
    )
    assert any(
        item.contradiction_class == "scope3_carbon_excess_penalty"
        for item in labels.contradictions
    )

    scope3 = labels.scope3_tradeoff
    assert scope3 is not None
    assert scope3.rail_co2_kg_per_tonne < scope3.truck_co2_kg_per_tonne
    assert scope3.rail_cost_eur_per_tonne < scope3.truck_cost_eur_per_tonne
    assert scope3.rail_min_lot_tonnes == 60.0
    assert scope3.rail_co2_saving_pct > 0
    assert scope3.adr_restricted_sku_id == "SOLV-IND-90"
    assert scope3.incompatible_sku_id == "PP-HOMO-25"

    move = labels.unlock_moves[0]
    assert move.move_type == "APPLY_WAIVER"
    assert move.pdf_id == "CTR-TRANSIBERIA.pdf"
    assert move.clause_id == "4.1"
    assert move.fee_eur == 4200.0
    assert move.reference_gross_savings_eur == 118_400.0
    assert move.reference_net_roi_eur == 114_200.0
    assert round(move.reference_gross_savings_eur / move.fee_eur, 1) == 28.2


def test_scenario_s3_schema_drift_and_quarantine_labels(
    dataset: SyntheticDataset, labels_by_id: dict[str, IncidentGroundTruth]
) -> None:
    incident = next(item for item in dataset.incidents if item.scenario_code == "S3")
    labels = labels_by_id[incident.incident_id]
    assert incident.family == IncidentFamily.SCHEMA_DRIFT_QUARANTINE
    assert incident.disrupted_node_ids == ("HUB-MAD",)
    faults = labels.schema_faults
    assert faults is not None
    assert faults.schema_drift_from == "delay_mins"
    assert faults.schema_drift_to == "eta_slip_minutes"
    assert len(faults.corrupt_records) == 6
    negative = faults.corrupt_records[0]
    assert negative.source_table == "inventory"
    assert negative.rejection_rule == "negative_stock"
    assert negative.record_pk == "TERM-PUE:PP-HOMO-25"
    assert negative.corrupt_value == -450.0
    assert len(faults.malformed_dgt_xml_records) == 2
    assert {record.rejection_rule for record in faults.malformed_dgt_xml_records} == {
        "malformed_xml_unclosed_element",
        "missing_coordinates",
    }
    impact = faults.counterfactual_impact
    assert impact.would_trigger_phantom_infeasible
    assert impact.phantom_shortfall_tonnes == 450.0
    assert impact.prevented_misallocation_eur == 184_200.0
    assert impact.corrupt_row_count == 6
    assert impact.malformed_xml_count == 2
    assert impact.expected_quarantined_total == 8


def test_scenario_s4_iis_and_spot_charter_unlock(
    dataset: SyntheticDataset, labels_by_id: dict[str, IncidentGroundTruth]
) -> None:
    incident = next(item for item in dataset.incidents if item.scenario_code == "S4")
    labels = labels_by_id[incident.incident_id]
    assert incident.family == IncidentFamily.IIS_WAIVER_ARBITRAGE
    assert incident.disrupted_node_ids == ("TERM-HUE",)
    assert labels.expected_infeasible is True
    time_travel = labels.time_travel
    assert time_travel is not None
    assert time_travel.nl_command == (
        "No uses Puertollano ni transporte por ferrocarril"
    )
    assert time_travel.expected_initial_status == "INFEASIBLE"
    constraints = {
        (item.kind, item.target_id) for item in time_travel.operator_constraints
    }
    assert constraints == {("ban_node", "TERM-PUE"), ("ban_mode", "RAIL")}
    assert any(
        item == "OP-BAN-NODE-TERM-PUE" for item in time_travel.iis_constraint_ids
    )
    # Minimal IIS: the rail ban is not required once Huelva + Puertollano are out.
    assert frozenset(time_travel.iis_constraint_ids) == frozenset(
        {f"DISRUPTION-{incident.incident_id}", "OP-BAN-NODE-TERM-PUE"}
    )
    assert "OP-BAN-MODE-RAIL" not in time_travel.iis_constraint_ids
    assert time_travel.shortfall_tonnes_by_sku_bucket
    assert all(
        next(iter(sku_map)).startswith("T+")
        for sku_map in time_travel.shortfall_tonnes_by_sku_bucket.values()
    )
    move = labels.unlock_moves[0]
    assert move.move_type == "SPOT_CHARTER"
    assert move.pdf_id == "CTR-TRANSIBERIA.pdf"
    assert move.clause_id == "9.2"
    assert move.fee_eur == 6800.0
    assert move.expected_positive_roi
    assert move.reference_net_roi_eur > 0


def test_scenario_s5_bilbao_scope3_and_locked_force_majeure(
    dataset: SyntheticDataset, labels_by_id: dict[str, IncidentGroundTruth]
) -> None:
    incident = next(item for item in dataset.incidents if item.scenario_code == "S5")
    labels = labels_by_id[incident.incident_id]
    assert incident.family == IncidentFamily.MULTIDOC_FORCE_MAJEURE
    assert incident.disrupted_node_ids == ("TERM-BIL",)
    assert labels.scope3_tradeoff is not None
    assert labels.scope3_tradeoff.rail_co2_kg_per_tonne < (
        labels.scope3_tradeoff.truck_co2_kg_per_tonne
    )
    check = labels.force_majeure_checks[0]
    assert not check.eligible
    assert check.observed_wave_m <= check.threshold_wave_m
    assert labels.unlock_moves == ()
    assert labels.valid_unlock_move_ids == ()


def test_multidoc_family_balances_eligible_and_locked_scenarios(
    dataset: SyntheticDataset,
) -> None:
    members = [
        item
        for item in dataset.ground_truth.incidents
        if item.family == IncidentFamily.MULTIDOC_FORCE_MAJEURE
    ]
    eligible = [item for item in members if item.force_majeure_checks[0].eligible]
    locked = [item for item in members if not item.force_majeure_checks[0].eligible]
    assert len(eligible) == 4
    assert len(locked) == 5
    assert all(item.unlock_moves for item in eligible)
    assert all(not item.unlock_moves for item in locked)


def test_scenario_codes_are_present_once_and_dev_only(
    dataset: SyntheticDataset,
) -> None:
    by_code: dict[str, list[IncidentSpec]] = {}
    for incident in dataset.incidents:
        if incident.scenario_code is not None:
            by_code.setdefault(incident.scenario_code, []).append(incident)
    assert set(by_code) == {"S1", "S2", "S3", "S4", "S5"}
    for items in by_code.values():
        assert len(items) == 1
        assert items[0].split == SplitName.DEV


def test_splits_do_not_leak_golden_incidents(tmp_path: Path) -> None:
    full = generate_dataset()
    dev = generate_dataset(split="dev")
    golden = generate_dataset(split="golden")

    dev_ids = {item.incident_id for item in dev.incidents}
    golden_ids = {item.incident_id for item in golden.incidents}
    full_ids = {item.incident_id for item in full.incidents}
    assert len(dev_ids) == 30
    assert len(golden_ids) == 15
    assert dev_ids.isdisjoint(golden_ids)
    assert dev_ids | golden_ids == full_ids
    assert dev.ground_truth.split_counts == {"dev": 30}
    assert golden.ground_truth.split_counts == {"golden": 15}
    assert dev.ground_truth.family_counts == {
        family.value: 6 for family in FAMILY_ORDER
    }
    assert golden.ground_truth.family_counts == {
        family.value: 3 for family in FAMILY_ORDER
    }
    assert {item.incident_id for item in dev.ground_truth.incidents} == dev_ids
    assert {item.incident_id for item in golden.ground_truth.incidents} == golden_ids

    dev_dir = tmp_path / "dev"
    manifest = write_generated_dataset(dev_dir, split="dev")
    assert manifest.included_splits == (SplitName.DEV,)
    for path in dev_dir.iterdir():
        text = path.read_text(encoding="utf-8")
        for golden_id in golden_ids:
            assert golden_id not in text

    # Different seed changes observable data, not just metadata.
    other = generate_dataset(seed=DEFAULT_SEED + 1)
    assert other.ground_truth.model_dump(mode="json") != (
        full.ground_truth.model_dump(mode="json")
    )


def test_unlock_fees_match_clause_terms_and_reference_savings(
    dataset: SyntheticDataset,
) -> None:
    labels_by_id = {item.incident_id: item for item in dataset.ground_truth.incidents}
    documents = {doc.pdf_id: doc for doc in dataset.ground_truth.contract_documents}
    baseline, index = _generate_baseline(DEFAULT_SEED, NETWORK)
    assert baseline.orders

    # Explicit regression for the even-index IberCargo fee bug (findings 1).
    for incident_id in ("INC-F5-02", "INC-F5-06"):
        move = labels_by_id[incident_id].unlock_moves[0]
        assert move.fee_eur == 3600.0
        assert move.pdf_id == "CTR-IBERICARGO.pdf"

    for labels in dataset.ground_truth.incidents:
        for move in labels.unlock_moves:
            doc = documents[move.pdf_id]
            clause = next(
                clause
                for clause in doc.clauses
                if clause.clause_id == move.clause_id
                and clause.page_number == move.page_number
            )
            if move.move_type == "APPLY_WAIVER":
                assert move.fee_eur == _numeric_term(clause, "waiver_fee_eur")
            elif move.move_type == "SPOT_CHARTER":
                assert move.fee_eur == _numeric_term(clause, "spot_charter_fee_eur")
            else:
                assert move.fee_eur == 0.0
            if labels.incident_id not in ("INC-F1-01", "INC-F2-01"):
                assert move.reference_gross_savings_eur == _reference_gross_savings(
                    index, labels.affected_order_ids
                )


def test_hub_inventory_coverage_matches_ground_truth_labels(
    dataset: SyntheticDataset,
) -> None:
    baseline = dataset.erp_baseline
    order_by_id = {row.order_id: row for row in baseline.orders}
    leg_two_by_order = {
        row.order_id: row
        for row in baseline.shipments
        if row.shipment_id.endswith("-L2")
    }
    daily_by_hub_sku: dict[tuple[str, str], float] = {}
    for order_id, order in order_by_id.items():
        hub_id = leg_two_by_order[order_id].origin_node_id
        key = (hub_id, order.sku_id)
        daily_by_hub_sku[key] = daily_by_hub_sku.get(key, 0.0) + order.quantity_t / 3.0
    inventory = {
        (row.node_id, row.sku_id): row.quantity_t
        for row in baseline.inventory
        if row.node_id.startswith("HUB-")
    }
    actual_coverage: dict[tuple[str, str], float] = {}
    for key, quantity in inventory.items():
        coverage = quantity / daily_by_hub_sku[key] * 24.0
        actual_coverage[key] = coverage
        assert (
            abs(
                coverage
                - dataset.ground_truth.baseline_reference.hub_buffer_hours[key[0]][
                    key[1]
                ]
            )
            < 0.02
        )

    for labels in dataset.ground_truth.incidents:
        touched: dict[str, set[str]] = {}
        for order_id in labels.affected_order_ids:
            order = order_by_id[order_id]
            for shipment in baseline.shipments:
                if (
                    shipment.order_id == order_id
                    and shipment.destination_node_id.startswith("HUB-")
                ):
                    touched.setdefault(shipment.destination_node_id, set()).add(
                        order.sku_id
                    )
        for hub_id, skus in touched.items():
            expected = min(actual_coverage[(hub_id, sku_id)] for sku_id in skus)
            assert abs(labels.hub_depletion_hours[hub_id] - expected) < 0.11


def test_iis_labels_are_derived_minimal_and_consistent(
    dataset: SyntheticDataset,
) -> None:
    _, index = _generate_baseline(DEFAULT_SEED, NETWORK)
    family_incidents = [
        (incident, labels)
        for incident, labels in zip(
            dataset.incidents, dataset.ground_truth.incidents, strict=True
        )
        if incident.family == IncidentFamily.IIS_WAIVER_ARBITRAGE
    ]
    assert len(family_incidents) == 9

    def feasible(incident: IncidentSpec, active_ids: frozenset[str]) -> bool:
        disruption_id = f"DISRUPTION-{incident.incident_id}"
        end_bucket = min(
            BUCKET_COUNT,
            incident.start_bucket + incident.duration_hours // 6,
        )
        return _constraint_set_feasible(
            index,
            disruption_id=disruption_id,
            start_bucket=incident.start_bucket,
            end_bucket=end_bucket,
            disrupted_nodes=incident.disrupted_node_ids,
            disrupted_edges=incident.disrupted_edge_ids,
            disrupted_modes=incident.disrupted_modes,
            operator_constraints=incident.operator_constraints,
            active_ids=active_ids,
        )

    infeasible_count = 0
    for incident, labels in family_incidents:
        assert labels.time_travel is not None
        disruption_id = f"DISRUPTION-{incident.incident_id}"
        all_ids = frozenset(
            {
                disruption_id,
                *(item.constraint_id for item in incident.operator_constraints),
            }
        )
        full_feasible = feasible(incident, all_ids)
        assert labels.expected_infeasible is (not full_feasible)
        assert labels.time_travel.expected_initial_status == (
            "INFEASIBLE" if labels.expected_infeasible else "FEASIBLE"
        )
        if labels.expected_infeasible:
            infeasible_count += 1
            iis = frozenset(labels.time_travel.iis_constraint_ids)
            assert iis
            assert iis <= all_ids
            assert not feasible(incident, iis)
            for constraint_id in sorted(iis):
                assert feasible(incident, iis - {constraint_id}), (
                    f"{incident.incident_id} IIS is not minimal: {constraint_id}"
                )
            assert labels.time_travel.shortfall_tonnes_by_sku_bucket
        else:
            assert labels.time_travel.iis_constraint_ids == ()
            assert labels.time_travel.shortfall_tonnes_by_sku_bucket == {}
    assert infeasible_count == 7
    # S4 remains the documented INFEASIBLE scenario with a non-trivial IIS.
    s4_labels = next(
        labels
        for incident, labels in family_incidents
        if incident.scenario_code == "S4"
    )
    assert s4_labels.expected_infeasible is True
    assert s4_labels.time_travel is not None
    assert len(s4_labels.time_travel.iis_constraint_ids) >= 2
