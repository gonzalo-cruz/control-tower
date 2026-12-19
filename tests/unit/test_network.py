"""Acceptance tests for the synthetic two-echelon Iberian network (F1-01)."""

from __future__ import annotations

import math
from collections import deque

import pytest
from pydantic import ValidationError

from control_tower.synthetic.network import (
    MODE_CO2_KG_PER_T_KM,
    MODE_COST_EUR_PER_T_KM,
    MODE_HANDLING_EUR_PER_T,
    NETWORK,
    RAIL_MIN_LOT_TONNES,
    Customer,
    IberianNetwork,
    NetworkEdge,
    Sku,
    TransportMode,
    build_network,
)

TERMINAL_COORDS = {
    "TERM-CAR": (37.605, -0.986),
    "TERM-TAR": (41.118, 1.245),
    "TERM-HUE": (37.261, -6.944),
    "TERM-PUE": (38.687, -4.107),
    "TERM-BIL": (43.263, -2.935),
}
HUB_COORDS = {
    "HUB-MAD": (40.423, -3.561),
    "HUB-VAL": (39.654, -0.228),
    "HUB-ZAR": (41.648, -0.889),
}
SKU_IDS = {"PP-HOMO-25", "HDPE-BLOW-10", "SOLV-IND-90", "ADD-LUB-40"}


def _haversine_km(first: tuple[float, float], second: tuple[float, float]) -> float:
    lat1, lon1 = map(math.radians, first)
    lat2, lon2 = map(math.radians, second)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def _shortest_path(
    network: IberianNetwork,
    target: str,
    *,
    banned_edges: frozenset[str] = frozenset(),
    banned_nodes: frozenset[str] = frozenset(),
) -> list[NetworkEdge] | None:
    """BFS from any active terminal to ``target`` over directed lanes."""
    if target in banned_nodes:
        return None
    sources = [t.node_id for t in network.terminals if t.node_id not in banned_nodes]
    queue: deque[str] = deque(sources)
    visited: set[str] = set(sources)
    previous: dict[str, tuple[str, NetworkEdge]] = {}

    while queue:
        current = queue.popleft()
        if current == target:
            break
        for edge in network.outgoing_edges(current):
            destination = edge.target_node_id
            if (
                edge.edge_id in banned_edges
                or destination in banned_nodes
                or destination in visited
            ):
                continue
            visited.add(destination)
            previous[destination] = (current, edge)
            queue.append(destination)

    if target not in visited or target in sources:
        return None
    path: list[NetworkEdge] = []
    cursor = target
    while cursor not in sources:
        source, edge = previous[cursor]
        path.append(edge)
        cursor = source
    path.reverse()
    return path


def test_topology_matches_required_ib_inventory() -> None:
    network = build_network()

    assert network == NETWORK
    assert build_network() == network

    terminals = {t.node_id: (t.latitude, t.longitude) for t in network.terminals}
    hubs = {h.node_id: (h.latitude, h.longitude) for h in network.hubs}
    assert terminals == TERMINAL_COORDS
    assert hubs == HUB_COORDS

    assert len(network.customers) == 18
    tiers = [c.tier for c in network.customers]
    assert tiers.count("VIP") == 5
    assert tiers.count("STANDARD") == 8
    assert tiers.count("SPOT") == 5
    assert {sku.sku_id for sku in network.skus} == SKU_IDS


def test_vip_furnace_cliffs_and_sla_ranges() -> None:
    network = build_network()
    vips = network.vip_customers

    assert len(vips) == 5
    for vip in vips:
        assert 55_000.0 <= vip.stoppage_cliff_eur <= 95_000.0
        assert 24 <= vip.stoppage_threshold_hours <= 36
        assert 1500.0 <= vip.sla_penalty_eur_per_hour <= 4500.0
        assert vip.served_sku_ids

    for non_vip in (c for c in network.customers if c.tier != "VIP"):
        assert non_vip.stoppage_cliff_eur == 0.0

    iberplast = network.node_by_id["CUST-IBERPLAST"]
    assert isinstance(iberplast, Customer)
    assert iberplast.sla_penalty_eur_per_hour == 3400.0
    assert iberplast.stoppage_cliff_eur == 85_000.0
    assert iberplast.stoppage_threshold_hours == 36


def test_sku_adr_class_3_and_coload_segregation() -> None:
    network = build_network()
    skus = network.sku_by_id

    solvent = skus["SOLV-IND-90"]
    polymer = skus["PP-HOMO-25"]
    assert solvent.hazardous is True
    assert solvent.adr_class == 3
    assert solvent.packing_group == "II"

    assert polymer.food_grade is True
    assert polymer.hazardous is False
    assert "SOLV-IND-90" in polymer.incompatible_sku_ids
    assert "PP-HOMO-25" in solvent.incompatible_sku_ids

    for sku_id in ("HDPE-BLOW-10", "ADD-LUB-40"):
        assert skus[sku_id].hazardous is False
        assert skus[sku_id].adr_class is None
    assert "PP-HOMO-25" not in skus["HDPE-BLOW-10"].incompatible_sku_ids


def test_multimodal_edges_have_consistent_geography_economics_and_modes() -> None:
    network = build_network()
    coords = {node.node_id: (node.latitude, node.longitude) for node in network.nodes}

    assert {edge.mode for edge in network.edges} == {"TRUCK", "RAIL", "SEA"}
    assert len(network.edges) >= 60

    for edge in network.edges:
        straight = _haversine_km(
            coords[edge.source_node_id], coords[edge.target_node_id]
        )
        ratio = edge.distance_km / straight
        if edge.mode == "SEA":
            assert 1.05 <= ratio <= 2.5, edge.edge_id
            speed = edge.distance_km / edge.transit_hours
            assert 12.0 <= speed <= 32.0, edge.edge_id
        else:
            assert 1.05 <= ratio <= 1.85, edge.edge_id
            speed = edge.distance_km / edge.transit_hours
            if edge.mode == "TRUCK":
                assert 45.0 <= speed <= 100.0, edge.edge_id
            else:
                assert 35.0 <= speed <= 70.0, edge.edge_id

        expected_cost = round(
            MODE_HANDLING_EUR_PER_T[edge.mode]
            + edge.distance_km * MODE_COST_EUR_PER_T_KM[edge.mode],
            2,
        )
        expected_co2 = round(edge.distance_km * MODE_CO2_KG_PER_T_KM[edge.mode], 2)
        assert edge.cost_eur_per_tonne == expected_cost
        assert edge.co2_kg_per_tonne == expected_co2

        if edge.mode == "RAIL":
            assert edge.min_lot_tonnes == RAIL_MIN_LOT_TONNES == 60.0
        else:
            assert edge.min_lot_tonnes is None

    # Long-haul modal hierarchy: sea and rail emit less per tonne-km than truck.
    long_edges: dict[TransportMode, list[NetworkEdge]] = {
        mode: [e for e in network.edges if e.mode == mode and e.distance_km >= 200]
        for mode in ("TRUCK", "RAIL", "SEA")
    }
    for mode, lanes in long_edges.items():
        assert lanes, f"expected long-haul {mode} lanes"
        for edge in lanes:
            assert edge.co2_kg_per_tonne / edge.distance_km == pytest.approx(
                MODE_CO2_KG_PER_T_KM[mode], abs=1e-2
            )


def test_graph_is_connected_and_directed_from_terminals() -> None:
    network = build_network()

    # Undirected connectivity across every node.
    adjacency = network.undirected_neighbors()
    start = network.nodes[0].node_id
    visited = {start}
    queue = deque([start])
    while queue:
        current = queue.popleft()
        for peer in adjacency[current]:
            if peer not in visited:
                visited.add(peer)
                queue.append(peer)
    assert visited == set(network.node_by_id)

    # Every node reachable following directed supply lanes from a terminal.
    for network_node in network.nodes:
        if network_node.node_type == "terminal":
            continue
        if network_node.node_type == "customer":
            assert _shortest_path(network, network_node.node_id), network_node.node_id
            continue
        reachable = False
        for terminal in network.terminals:
            frontier = [terminal.node_id]
            seen = {terminal.node_id}
            while frontier and not reachable:
                current = frontier.pop()
                for edge in network.outgoing_edges(current):
                    if edge.target_node_id not in seen:
                        seen.add(edge.target_node_id)
                        frontier.append(edge.target_node_id)
            if network_node.node_id in seen:
                reachable = True
                break
        assert reachable, network_node.node_id


def _assert_path_serves_demand(path: list[NetworkEdge], demand_t: float) -> None:
    """Every lane on a serving path must carry the customer's daily demand."""
    for edge in path:
        assert edge.capacity_t_per_day >= demand_t, edge.edge_id
        if edge.mode == "RAIL":
            assert edge.min_lot_tonnes is not None, edge.edge_id
            assert edge.min_lot_tonnes <= demand_t, edge.edge_id


def test_topology_resilience_highlights() -> None:
    network = build_network()
    node_types = {node.node_id: node.node_type for node in network.nodes}

    # Every hub is directly fed by at least three distinct terminals.
    for hub in network.hubs:
        sources = {
            edge.source_node_id
            for edge in network.incoming_edges(hub.node_id)
            if node_types[edge.source_node_id] == "terminal"
        }
        assert len(sources) >= 3, hub.node_id

    # Every terminal feeds at least two hubs using at least two transport modes.
    for terminal in network.terminals:
        outbound = network.outgoing_edges(terminal.node_id)
        hub_targets = {
            edge.target_node_id
            for edge in outbound
            if node_types[edge.target_node_id] == "hub"
        }
        assert len(hub_targets) >= 2, terminal.node_id
        assert len({edge.mode for edge in outbound}) >= 2, terminal.node_id


def test_every_vip_has_non_trivial_edge_disjoint_alternative_routes() -> None:
    network = build_network()
    node_types = {node.node_id: node.node_type for node in network.nodes}

    for vip in network.vip_customers:
        inbound_hubs = {
            edge.source_node_id
            for edge in network.incoming_edges(vip.node_id)
            if node_types[edge.source_node_id] == "hub"
        }
        assert len(inbound_hubs) >= 2, vip.node_id

        primary = _shortest_path(network, vip.node_id)
        assert primary is not None, vip.node_id
        assert len(primary) >= 2
        _assert_path_serves_demand(primary, vip.nominal_daily_demand_t)

        primary_edge_ids = frozenset(edge.edge_id for edge in primary)
        alternate = _shortest_path(network, vip.node_id, banned_edges=primary_edge_ids)
        assert alternate is not None, f"{vip.node_id} lacks an alternate route"
        assert len(alternate) >= 2
        assert primary_edge_ids.isdisjoint(edge.edge_id for edge in alternate)
        assert primary[-1].source_node_id != alternate[-1].source_node_id
        _assert_path_serves_demand(alternate, vip.nominal_daily_demand_t)


def test_every_vip_survives_any_single_hub_or_terminal_outage() -> None:
    network = build_network()

    for vip in network.vip_customers:
        for hub in network.hubs:
            alternate = _shortest_path(
                network, vip.node_id, banned_nodes=frozenset({hub.node_id})
            )
            assert alternate is not None, f"{vip.node_id} lost on {hub.node_id} outage"
            _assert_path_serves_demand(alternate, vip.nominal_daily_demand_t)

        for terminal in network.terminals:
            alternate = _shortest_path(
                network,
                vip.node_id,
                banned_nodes=frozenset({terminal.node_id}),
            )
            assert alternate is not None, (
                f"{vip.node_id} isolated by {terminal.node_id} outage"
            )
            _assert_path_serves_demand(alternate, vip.nominal_daily_demand_t)


def test_customer_inbound_lanes_can_serve_nominal_daily_demand() -> None:
    network = build_network()

    for customer in network.customers:
        inbound = network.incoming_edges(customer.node_id)
        assert inbound, customer.node_id
        for edge in inbound:
            assert edge.capacity_t_per_day >= customer.nominal_daily_demand_t, (
                edge.edge_id
            )
            if edge.mode == "RAIL":
                assert edge.min_lot_tonnes is not None, edge.edge_id
                assert edge.min_lot_tonnes <= customer.nominal_daily_demand_t, (
                    edge.edge_id
                )


def test_models_reject_invalid_contract_and_lane_terms() -> None:
    network = build_network()
    vip_payload = network.vip_customers[0].model_dump()
    vip_payload["stoppage_cliff_eur"] = 100_000.0
    with pytest.raises(ValidationError, match="cliff"):
        Customer.model_validate(vip_payload)

    rail_edge = next(edge for edge in network.edges if edge.mode == "RAIL")
    rail_payload = rail_edge.model_dump()
    rail_payload["min_lot_tonnes"] = None
    with pytest.raises(ValidationError, match="minimum lot"):
        NetworkEdge.model_validate(rail_payload)

    sku_payload = network.sku_by_id["HDPE-BLOW-10"].model_dump()
    sku_payload["flash_point_c"] = 12.0
    with pytest.raises(ValidationError, match="ADR fields"):
        Sku.model_validate(sku_payload)

    payload = network.model_dump()
    payload["edges"] = [
        edge.model_dump()
        for edge in network.edges
        if edge.target_node_id != "CUST-TECNOPACK"
    ]
    with pytest.raises(ValidationError, match="no inbound lane"):
        IberianNetwork.model_validate(payload)

    payload = network.model_dump()
    payload["edges"] = [
        edge.model_dump()
        for edge in network.edges
        if not (
            edge.source_node_id.startswith("TERM-") and edge.target_node_id == "HUB-ZAR"
        )
    ]
    with pytest.raises(ValidationError, match="distinct terminals"):
        IberianNetwork.model_validate(payload)

    direct_lane = {
        "edge_id": "EDGE-TERM-CAR-CUST-IBERPLAST-TRUCK",
        "source_node_id": "TERM-CAR",
        "target_node_id": "CUST-IBERPLAST",
        "mode": "TRUCK",
        "corridor": "A-7",
        "distance_km": 420.0,
        "transit_hours": 4.6,
        "capacity_t_per_day": 80.0,
        "cost_eur_per_tonne": 74.9,
        "co2_kg_per_tonne": 44.1,
        "min_lot_tonnes": None,
    }
    payload = network.model_dump()
    payload["edges"] = [edge.model_dump() for edge in network.edges] + [direct_lane]
    with pytest.raises(ValidationError, match="terminal->customer"):
        IberianNetwork.model_validate(payload)

    payload = network.model_dump()
    for customer in payload["customers"]:
        if customer["node_id"] == "CUST-IBERPLAST":
            customer["served_sku_ids"] = ["PP-HOMO-25", "SOLV-IND-90"]
    with pytest.raises(ValidationError, match="incompatible SKUs"):
        IberianNetwork.model_validate(payload)

    payload = network.model_dump()
    payload["edges"] = [
        edge.model_dump()
        for edge in network.edges
        if "TERM-HUE" not in {edge.source_node_id, edge.target_node_id}
    ]
    with pytest.raises(ValidationError, match="TERM-HUE"):
        IberianNetwork.model_validate(payload)

    spot_payload = next(
        customer for customer in network.customers if customer.tier == "SPOT"
    ).model_dump()
    spot_payload["sla_penalty_eur_per_hour"] = 9999.0
    with pytest.raises(ValidationError, match="SPOT"):
        Customer.model_validate(spot_payload)
