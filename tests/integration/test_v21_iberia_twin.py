"""E2E contract tests for V21-01 Red Iberia 18-20 hubs, sea-lanes and S6-S10."""

from __future__ import annotations

import json
from pathlib import Path

from control_tower.evals.runner import contract_specs_from_ground_truth
from control_tower.external.open_meteo import OpenMeteoClient
from control_tower.external.sea_lanes import (
    SEA_LANES_FILENAME,
    load_sea_lanes,
    sea_lane_status_by_node_weather,
)
from control_tower.external.snapshots import load_manifest, verify_all_snapshots
from control_tower.synthetic.generator import generate_dataset
from control_tower.synthetic.network import NETWORK, Hub, Terminal
from control_tower.synthetic.pdf_factory import (
    build_contract_corpus,
    verify_manifest,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "external" / "snapshots"


def test_iberia_network_is_18_to_20_hubs_es_pt_with_35_to_40_contracts(
    tmp_path: Path,
) -> None:
    """Digital twin has 18-20 industrial hubs, 35-40 clients and real PDFs."""
    hub_count = len(NETWORK.terminals) + len(NETWORK.hubs)
    assert 18 <= hub_count <= 20
    assert 35 <= len(NETWORK.customers) <= 40
    assert len({*NETWORK.terminals, *NETWORK.hubs}) == hub_count

    industrial: tuple[Terminal | Hub, ...] = (*NETWORK.terminals, *NETWORK.hubs)
    cities = {node.city for node in industrial} | {
        node.city for node in NETWORK.customers
    }
    assert {"Sines", "Lisboa", "Porto"} <= cities
    portuguese_hubs = [
        node for node in industrial if node.province in {"Setúbal", "Lisboa", "Porto"}
    ]
    assert len(portuguese_hubs) >= 4

    dataset = generate_dataset(seed=202701)
    documents = dataset.ground_truth.contract_documents
    assert len(documents) == len(NETWORK.customers) * 2 + 3
    for customer in NETWORK.customers:
        key = customer.node_id.removeprefix("CUST-")
        assert f"CTR-{key}-2026-MSA.pdf" in {doc.pdf_id for doc in documents}
        assert f"CTR-{key}-2026-ADD.pdf" in {doc.pdf_id for doc in documents}

    manifest = build_contract_corpus(
        tmp_path,
        contract_specs_from_ground_truth(documents),
    )
    report = verify_manifest(manifest, tmp_path)
    assert report.valid, f"PDF manifest verification issues: {report.issues}"
    assert len(manifest.pdfs) == len(documents)


def test_cached_versioned_sea_lanes_geojson_and_open_meteo_marine() -> None:
    """Every SEA edge has a SHA-verified offshore GeoJSON corridor + storms."""
    manifest = load_manifest(SNAPSHOT_DIR)
    entry = manifest.snapshots[SEA_LANES_FILENAME]
    assert entry.feed == "sea_lanes"
    assert entry.sha256 in {item.sha256 for item in verify_all_snapshots(SNAPSHOT_DIR)}

    collection = load_sea_lanes(snapshot_dir=SNAPSHOT_DIR)
    sea_edge_ids = {edge.edge_id for edge in NETWORK.edges if edge.mode == "SEA"}
    assert set(collection.by_edge_id) == sea_edge_ids
    assert collection.version == "2026.1"
    for feature in collection.features:
        coords = feature.geometry.coordinates
        assert len(coords) >= 3, f"{feature.id} needs offshore waypoints"
        # Reject straight-line chord routing between endpoints.
        assert coords[1] not in {coords[0], coords[-1]}

    snapshot = json.loads(
        (SNAPSHOT_DIR / "open_meteo_weather.json").read_text(encoding="utf-8")
    )
    assert snapshot["payload"]["marine"].keys() == snapshot["payload"]["weather"].keys()
    weather = OpenMeteoClient(snapshot_dir=SNAPSHOT_DIR).fetch("snapshot")
    assert len(weather.records) == len(NETWORK.terminals) + len(NETWORK.hubs)
    assert {record.node_id for record in weather.records if record.coastal} >= {
        "TERM-SIN",
        "TERM-POR",
        "TERM-ALG",
        "HUB-BAR",
        "HUB-SEV",
        "HUB-LIS",
    }

    calm = {
        record.node_id: {
            "wave_height_m": record.wave_height_m,
            "wind_gusts_kmh": record.wind_gusts_kmh,
        }
        for record in weather.records
    }
    assert not all(sea_lane_status_by_node_weather(collection, calm).values())
    storm = dict(calm)
    storm["HUB-LIS"] = {"wave_height_m": 4.2, "wind_gusts_kmh": 45.0}
    status = sea_lane_status_by_node_weather(collection, storm)
    closed = {edge_id for edge_id in sea_edge_ids if "HUB-LIS" in edge_id}
    assert closed
    assert all(status[edge_id] for edge_id in closed)


def test_five_new_seed_reproducible_scenarios_s6_to_s10() -> None:
    """S6-S10 cover port strike, Atlantic storm, refinery, rail and demand."""
    first = generate_dataset(seed=202701)
    second = generate_dataset(seed=202701)
    codes = {
        incident.scenario_code: incident
        for incident in first.incidents
        if incident.scenario_code is not None
    }
    assert {"S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10"} <= set(codes)
    same = tuple(
        codes[code].model_dump_json() for code in ("S6", "S7", "S8", "S9", "S10")
    )
    again = {
        incident.scenario_code: incident
        for incident in second.incidents
        if incident.scenario_code in {"S6", "S7", "S8", "S9", "S10"}
    }
    assert same == tuple(
        again[code].model_dump_json() for code in ("S6", "S7", "S8", "S9", "S10")
    )

    expected_tags = {
        "S6": "port_strike",
        "S7": "atlantic_storm",
        "S8": "refinery_outage",
        "S9": "rail_closure",
        "S10": "demand_spike",
    }
    for code, tag in expected_tags.items():
        assert tag in codes[code].feature_tags
        assert codes[code].disrupted_node_ids

    other = generate_dataset(seed=202702)
    other_codes = {
        incident.scenario_code: incident
        for incident in other.incidents
        if incident.scenario_code in {"S6", "S7", "S8", "S9", "S10"}
    }
    first_labels = {label.incident_id: label for label in first.ground_truth.incidents}
    other_labels = {label.incident_id: label for label in other.ground_truth.incidents}
    assert any(
        other_labels[other_codes[code].incident_id].model_dump_json()
        != first_labels[codes[code].incident_id].model_dump_json()
        for code in ("S6", "S7", "S8", "S9", "S10")
    )
