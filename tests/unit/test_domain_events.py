"""Determinism, taxonomy, curve and cascade invariants for ``domain/events``."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from control_tower.domain.events import (
    DEFAULT_BASE_TIME,
    DEFAULT_TOPOLOGY,
    EVENT_TYPES,
    DeterministicPRNG,
    EventType,
    compute_events_sha256,
    derive_stream_seed,
    event_count_for,
    generate_events,
    verify_event_telemetry_proof,
)
from control_tower.synthetic.network import NETWORK

EXPECTED_TAXONOMY = (
    "PORT_STRIKE",
    "CORRIDOR_CLOSURE_DGT",
    "MARINE_STORM",
    "REFINERY_OUTAGE",
    "CARRIER_CAPACITY_DROP",
    "DEMAND_SPIKE",
    "FUEL_PRICE_SHOCK",
    "CONTRACT_ADDENDUM",
    "WAREHOUSE_FAULT",
    "CUSTOMS_INSPECTION",
)
EXPECTED_S1_DIGEST = "0bbce67db55689b3af4c3fb735249b42082d0ea2571aacd6e6727fcdbe75ef88"
PRIMARY_CASCADES = {
    EventType.PORT_STRIKE: EventType.CARRIER_CAPACITY_DROP,
    EventType.CORRIDOR_CLOSURE_DGT: EventType.CARRIER_CAPACITY_DROP,
    EventType.MARINE_STORM: EventType.CORRIDOR_CLOSURE_DGT,
    EventType.REFINERY_OUTAGE: EventType.CARRIER_CAPACITY_DROP,
    EventType.CARRIER_CAPACITY_DROP: EventType.DEMAND_SPIKE,
    EventType.DEMAND_SPIKE: EventType.CARRIER_CAPACITY_DROP,
    EventType.FUEL_PRICE_SHOCK: EventType.CONTRACT_ADDENDUM,
    EventType.CONTRACT_ADDENDUM: EventType.DEMAND_SPIKE,
    EventType.WAREHOUSE_FAULT: EventType.CARRIER_CAPACITY_DROP,
    EventType.CUSTOMS_INSPECTION: EventType.CORRIDOR_CLOSURE_DGT,
}


def test_closed_taxonomy_has_exact_ten_types() -> None:
    assert tuple(event_type.value for event_type in EventType) == EXPECTED_TAXONOMY
    assert tuple(event_type.value for event_type in EVENT_TYPES) == EXPECTED_TAXONOMY
    assert len(EVENT_TYPES) == 10


def test_seeded_generation_is_byte_exact_and_seed_sensitive() -> None:
    first = generate_events(202701, "s1", 1.0)
    second = generate_events(202701, "s1", 1.0)
    assert [event.model_dump_json() for event in first] == [
        event.model_dump_json() for event in second
    ]
    assert compute_events_sha256(first) == EXPECTED_S1_DIGEST

    other_seed = generate_events(202702, "s1", 1.0)
    other_scenario = generate_events(202701, "s2", 1.0)
    other_rate = generate_events(202701, "s1", 1.5)
    for alternative in (other_seed, other_scenario, other_rate):
        assert compute_events_sha256(alternative) != EXPECTED_S1_DIGEST
        assert alternative[0].stream_id != first[0].stream_id


def test_taxonomy_events_include_curves_triggers_proofs_and_cascades() -> None:
    events = generate_events(202701, "events-dev", 1.0)
    assert len(events) == 10
    assert {event.event_type for event in events} == set(EventType)
    assert [event.sequence for event in events] == list(range(1, 11))
    assert len({event.stream_id for event in events}) == 1
    assert [event.occurred_at for event in events] == sorted(
        event.occurred_at for event in events
    )
    assert all(event.occurred_at >= DEFAULT_BASE_TIME for event in events)
    assert all(
        (event.occurred_at - DEFAULT_BASE_TIME).total_seconds() / 3600.0
        + event.duration_hours
        <= 72.0 + 1e-6
        for event in events
    )

    known_nodes = {node.node_id for node in NETWORK.nodes}
    known_edges = {edge.edge_id for edge in NETWORK.edges}
    known_skus = {sku.sku_id for sku in NETWORK.skus}
    default_nodes = {
        *DEFAULT_TOPOLOGY.terminal_ids,
        *DEFAULT_TOPOLOGY.hub_ids,
        *DEFAULT_TOPOLOGY.customer_ids,
        *DEFAULT_TOPOLOGY.vip_customer_ids,
        *DEFAULT_TOPOLOGY.coastal_node_ids,
    }
    assert default_nodes == known_nodes
    assert {edge.edge_id for edge in DEFAULT_TOPOLOGY.edges} == known_edges

    for event in events:
        assert 0.0 < event.duration_hours <= 72.0
        assert event.severity in {"low", "medium", "high", "critical"}
        curve = event.severity_curve
        assert curve[0].offset_hours == 0.0
        assert curve[-1].offset_hours == event.duration_hours
        assert [point.offset_hours for point in curve] == sorted(
            point.offset_hours for point in curve
        )
        assert len({point.offset_hours for point in curve}) == len(curve)
        assert all(0.0 <= point.severity_pct <= 100.0 for point in curve)
        assert max(point.severity_pct for point in curve) == event.severity_score

        assert event.affected_node_ids
        assert set(event.affected_node_ids) <= known_nodes
        assert event.affected_edge_ids
        assert set(event.affected_edge_ids) <= known_edges
        assert event.affected_modes
        assert event.affected_sku_ids
        assert set(event.affected_sku_ids) <= known_skus

        trigger = event.legal_trigger
        assert trigger.clause_id
        assert trigger.title
        if trigger.requires_written_notice:
            assert trigger.notice_window_hours is not None
        assert event.telemetry_measurements
        assert re.fullmatch(r"[0-9a-f]{64}", event.telemetry_proof_sha256)
        assert verify_event_telemetry_proof(event)

        tainted = event.model_copy(update={"telemetry_proof_sha256": "0" * 64})
        assert not verify_event_telemetry_proof(tainted)

        assert event.cascades
        assert len({cascade.cascade_id for cascade in event.cascades}) == len(
            event.cascades
        )
        cascade_targets = {cascade.target_event_type for cascade in event.cascades}
        assert PRIMARY_CASCADES[event.event_type] in cascade_targets
        for cascade in event.cascades:
            assert cascade.source_event_type == event.event_type
            assert cascade.target_event_type in EventType
            assert 0.25 <= cascade.delay_hours <= 168.0
            assert 0.0 <= cascade.severity_pct <= 100.0
            assert 0.0 <= cascade.impact_pct <= 100.0
            assert cascade.affected_node_ids == event.affected_node_ids
            assert cascade.affected_edge_ids == event.affected_edge_ids
            assert cascade.rationale


def test_prng_stream_derivation_and_rate_scaling() -> None:
    assert derive_stream_seed(202701, "s1", 1.0) == derive_stream_seed(
        202701, " s1 ", 1.0
    )
    assert derive_stream_seed(202701, "s1", 1.0) != derive_stream_seed(
        202701, "s1", 2.0
    )

    first = DeterministicPRNG(derive_stream_seed(202701, "s1", 1.0))
    second = DeterministicPRNG(derive_stream_seed(202701, "s1", 1.0))
    assert [first.next_uint64() for _ in range(8)] == [
        second.next_uint64() for _ in range(8)
    ]

    assert event_count_for(1.0, 72) == 10
    assert event_count_for(0.5, 72) == 5
    assert event_count_for(2.0, 72) == 20
    assert event_count_for(1.0, 144) == 20
    assert len(generate_events(202701, "s1", 0.5)) == 5
    high_rate = generate_events(202701, "s1", 2.0)
    assert len(high_rate) == 20
    counts = dict.fromkeys(EventType, 0)
    for event in high_rate:
        counts[event.event_type] += 1
    assert set(counts.values()) == {2}

    with pytest.raises(ValueError):
        event_count_for(0.0, 72)
    with pytest.raises(ValueError):
        event_count_for(1.0, 0)
    with pytest.raises(ValueError):
        generate_events(202701, "   ", 1.0)


def test_event_ids_are_unique_across_all_generation_inputs() -> None:
    base = generate_events(202701, "events-dev", 1.0)
    base_ids = {event.event_id for event in base}
    base_stream = base[0].stream_id
    variants = (
        generate_events(202701, "events-dev", 1.0, horizon_hours=24),
        generate_events(
            202701,
            "events-dev",
            1.0,
            reference_time=DEFAULT_BASE_TIME + timedelta(hours=1),
        ),
        generate_events(
            202701,
            "events-dev",
            1.0,
            topology=DEFAULT_TOPOLOGY.model_copy(
                update={"sku_ids": DEFAULT_TOPOLOGY.sku_ids[:-1]}
            ),
        ),
    )
    for variant in variants:
        assert variant[0].stream_id != base_stream
        assert base_ids.isdisjoint({event.event_id for event in variant})

    repeated = generate_events(202701, "events-dev", 1.0)
    assert [event.event_id for event in repeated] == [event.event_id for event in base]
    assert [event.model_dump_json() for event in repeated] == [
        event.model_dump_json() for event in base
    ]
