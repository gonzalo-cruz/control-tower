"""E2E contract tests for the local Plugin Kit and 4 core plugins (V21-02, D25)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from pydantic import ValidationError

from control_tower.config import DEFAULT_ENABLED_PLUGINS, Settings
from control_tower.domain.events import generate_events
from control_tower.plugins import (
    CsvTopologyConfig,
    CsvTopologyImportPlugin,
    CsvTopologyRequest,
    MockErpODataConfig,
    MockErpODataPlugin,
    MockErpODataRequest,
    PdfFolderWatcherConfig,
    PdfFolderWatcherPlugin,
    PdfFolderWatchRequest,
    PluginExecutionError,
    WebhookEventsConfig,
    WebhookEventsPlugin,
    WebhookEventsRequest,
    discover_plugins,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BUNDLED_PLUGINS = {
    "csv_topology_import",
    "webhook_events",
    "pdf_folder_watcher",
    "mock_erp_odata",
}


def _plugins_cli(
    *args: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    script = Path(sys.executable).parent / "plugins"
    command = (
        [str(script), *args]
        if script.exists()
        else [sys.executable, "-m", "control_tower.plugins.cli", *args]
    )
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        cwd=PROJECT_ROOT,
        env=env,
    )


def _write_pdf(path: Path, text: str) -> None:
    document = pymupdf.open()  # type: ignore[no-untyped-call]
    page = document.new_page()
    page.insert_text((72, 72), text)
    document.save(path)  # type: ignore[no-untyped-call]
    document.close()  # type: ignore[no-untyped-call]


def test_cli_lists_and_validates_all_four_bundled_plugins() -> None:
    registry = discover_plugins()
    assert BUNDLED_PLUGINS.issubset(registry)

    listed = _plugins_cli("list")
    assert listed.returncode == 0, listed.stderr
    for name in BUNDLED_PLUGINS:
        assert name in listed.stdout
        assert f"{name}\t1.0.0\tyes\t" in listed.stdout

    validated = _plugins_cli("validate")
    assert validated.returncode == 0, validated.stderr
    assert "validated=4 passed=4" in validated.stdout
    for name in BUNDLED_PLUGINS:
        assert f"OK\t{name}\t1.0.0\tenabled\t" in validated.stdout


def test_cli_respects_enabled_plugins_and_fails_invalid_config() -> None:
    partial = _plugins_cli(
        "list",
        extra_env={"ENABLED_PLUGINS": "csv_topology_import,mock_erp_odata"},
    )
    assert partial.returncode == 0, partial.stderr
    assert "csv_topology_import\t1.0.0\tyes\t" in partial.stdout
    assert "mock_erp_odata\t1.0.0\tyes\t" in partial.stdout
    assert "webhook_events\t1.0.0\tno\t" in partial.stdout
    assert "pdf_folder_watcher\t1.0.0\tno\t" in partial.stdout

    invalid_config = _plugins_cli(
        "validate",
        extra_env={
            "ENABLED_PLUGINS": "webhook_events",
            "PLUGIN_WEBHOOK_EVENTS_CONFIG": '{"max_events_per_batch": 0}',
        },
    )
    assert invalid_config.returncode == 1
    assert "FAIL\twebhook_events" in invalid_config.stdout

    unknown_enabled = _plugins_cli(
        "validate",
        extra_env={"ENABLED_PLUGINS": "not_a_plugin"},
    )
    assert unknown_enabled.returncode == 1
    assert "unknown plugin" in unknown_enabled.stderr.lower()

    unknown_list = _plugins_cli(
        "list",
        extra_env={"ENABLED_PLUGINS": "not_a_plugin"},
    )
    assert unknown_list.returncode == 1
    assert "unknown plugin" in unknown_list.stderr.lower()

    invalid_name = _plugins_cli(
        "list",
        extra_env={"ENABLED_PLUGINS": "Bad-Name"},
    )
    assert invalid_name.returncode == 1
    assert invalid_name.stderr.startswith("ERROR ")
    assert "Traceback" not in invalid_name.stderr


def test_settings_pydantic_config_parses_enabled_plugins() -> None:
    defaults = Settings(enabled_plugins="")
    assert defaults.enabled_plugin_names == DEFAULT_ENABLED_PLUGINS

    configured = Settings(
        enabled_plugins=" csv_topology_import, webhook_events,csv_topology_import "
    )
    assert configured.enabled_plugin_names == (
        "csv_topology_import",
        "webhook_events",
    )
    with pytest.raises(ValidationError):
        Settings(enabled_plugins="Bad-Name")


def test_csv_topology_import_accepts_non_iberian_topology() -> None:
    csv_text = (
        "record_type,node_id,node_type,city,province,latitude,longitude,tier,"
        "edge_id,source_node_id,target_node_id,mode,distance_km,transit_hours,"
        "capacity_t_per_day,cost_eur_per_tonne,co2_kg_per_tonne\n"
        "node,TERM-RTM,terminal,Rotterdam,Zuid-Holland,51.95,4.14,,,,,,,,,,,\n"
        "node,HUB-ANR,hub,Antwerp,Antwerp,51.22,4.40,,,,,,,,,,,\n"
        "node,CUST-BXL,customer,Brussels,Brussels,50.85,4.35,VIP,,,,,,,,,,\n"
        "edge,,,,-,-,,,EDGE-RTM-ANR,TERM-RTM,HUB-ANR,TRUCK,120,2.5,900,42.0,9.5\n"
    )
    plugin = CsvTopologyImportPlugin()
    result = plugin.execute(CsvTopologyRequest(csv_text=csv_text))
    assert result.plugin == "csv_topology_import"
    assert result.node_count == 3
    assert result.edge_count == 1
    assert {node.node_id for node in result.nodes} == {
        "TERM-RTM",
        "HUB-ANR",
        "CUST-BXL",
    }
    assert result.edges[0].edge_id == "EDGE-RTM-ANR"

    iberia_only = CsvTopologyConfig(
        min_latitude=35.0,
        max_latitude=44.5,
        min_longitude=-10.0,
        max_longitude=5.0,
    )
    with pytest.raises(PluginExecutionError, match="latitude"):
        plugin.execute(
            CsvTopologyRequest(csv_text=csv_text),
            config=iberia_only,
        )

    dangling = csv_text.replace("HUB-ANR,TRUCK", "HUB-XXX,TRUCK")
    with pytest.raises(PluginExecutionError, match="unknown target node"):
        plugin.execute(CsvTopologyRequest(csv_text=dangling))


def test_webhook_events_ingests_typed_verified_batch() -> None:
    events = generate_events(202701, "plugin-e2e", 1.0, horizon_hours=12)
    assert events
    first = events[0]
    tampered_proof = "0" * 64 if first.telemetry_proof_sha256 != "0" * 64 else "1" * 64
    tampered = first.model_copy(
        update={
            "event_id": f"{first.event_id}-tampered",
            "telemetry_proof_sha256": tampered_proof,
        }
    )
    plugin = WebhookEventsPlugin()
    result = plugin.execute(
        WebhookEventsRequest(
            source="carrier-webhook",
            events=(first, first, tampered),
        )
    )
    assert result.plugin == "webhook_events"
    assert result.source == "carrier-webhook"
    assert result.accepted_event_ids == (first.event_id,)
    assert result.duplicate_event_ids == (first.event_id,)
    assert result.rejected_event_ids == (f"{first.event_id}-tampered",)
    assert result.rejection_reasons
    assert len(result.events_sha256) == 64

    tampered_same_id = first.model_copy(
        update={"telemetry_proof_sha256": tampered_proof}
    )
    tampered_first = plugin.execute(
        WebhookEventsRequest(
            source="carrier-webhook",
            events=(tampered_same_id, first),
        )
    )
    assert tampered_first.accepted_event_ids == (first.event_id,)
    assert tampered_first.rejected_event_ids == (first.event_id,)
    assert tampered_first.duplicate_event_ids == ()
    valid_first = plugin.execute(
        WebhookEventsRequest(
            source="carrier-webhook",
            events=(first, tampered_same_id),
        )
    )
    assert valid_first.accepted_event_ids == (first.event_id,)
    assert valid_first.rejected_event_ids == (first.event_id,)
    assert valid_first.duplicate_event_ids == ()

    with pytest.raises(PluginExecutionError, match="max_events_per_batch"):
        plugin.execute(
            WebhookEventsRequest(source="carrier-webhook", events=events[:2]),
            config=WebhookEventsConfig(max_events_per_batch=1),
        )


def test_pdf_folder_watcher_detects_addendum_and_changes(tmp_path: Path) -> None:
    folder = tmp_path / "contracts"
    folder.mkdir()
    _write_pdf(folder / "master_agreement.pdf", "Master supply agreement 1.1")
    _write_pdf(
        folder / "contract_addendum_2.pdf",
        "ADDENDUM No. 2 to master agreement 7.2",
    )
    state_file = tmp_path / "watcher_state.json"
    plugin = PdfFolderWatcherPlugin()
    config = PdfFolderWatcherConfig(state_file=state_file)

    first = plugin.execute(PdfFolderWatchRequest(folder=folder), config=config)
    assert first.plugin == "pdf_folder_watcher"
    assert first.new_count == 2
    assert first.addendum_count == 1
    by_name = {item.filename: item for item in first.detected}
    assert by_name["master_agreement.pdf"].doc_type == "CONTRACT"
    assert by_name["contract_addendum_2.pdf"].doc_type == "ADDENDUM"
    assert by_name["contract_addendum_2.pdf"].is_addendum is True
    assert state_file.is_file()

    second = plugin.execute(PdfFolderWatchRequest(folder=folder), config=config)
    assert second.new_count == 0
    assert second.modified_count == 0
    assert all(item.status == "unchanged" for item in second.detected)

    _write_pdf(
        folder / "contract_addendum_2.pdf",
        "ADDENDUM No. 2 revised clause 7.2",
    )
    third = plugin.execute(PdfFolderWatchRequest(folder=folder), config=config)
    assert third.modified_count == 1
    assert third.addendum_count == 1

    state_file.write_text("{truncated", encoding="utf-8")
    recovered = plugin.execute(PdfFolderWatchRequest(folder=folder), config=config)
    assert recovered.errors
    assert "state file" in recovered.errors[0]
    assert recovered.new_count == 2
    assert json.loads(state_file.read_text(encoding="utf-8"))


def test_mock_erp_odata_reads_and_proposes_without_mutating(tmp_path: Path) -> None:
    dataset_path = tmp_path / "erp_dataset.json"
    dataset = {
        "customers": [
            {"customer_id": "CUST-A", "tier": "VIP", "city": "Madrid"},
            {"customer_id": "CUST-B", "tier": "STANDARD", "city": "Bilbao"},
        ],
        "orders": [{"order_id": "ORD-1", "customer_id": "CUST-A"}],
    }
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")
    original_bytes = dataset_path.read_bytes()
    plugin = MockErpODataPlugin()
    config = MockErpODataConfig(dataset_path=dataset_path, default_page_size=1)

    query = plugin.execute(
        MockErpODataRequest(
            operation="query",
            entity_set="customers",
            filter={"tier": "VIP"},
        ),
        config=config,
    )
    assert query.plugin == "mock_erp_odata"
    assert query.operation == "query"
    assert query.row_count == 1
    assert query.rows[0]["customer_id"] == "CUST-A"

    paged = plugin.execute(
        MockErpODataRequest(operation="query", entity_set="customers"),
        config=config,
    )
    assert paged.row_count == 1

    proposal_request = MockErpODataRequest(
        operation="propose_write",
        entity_set="customers",
        record={"customer_id": "CUST-C", "tier": "VIP", "city": "Valencia"},
        requested_by="ops",
    )
    first_proposal = plugin.execute(proposal_request, config=config)
    second_proposal = plugin.execute(proposal_request, config=config)
    assert first_proposal.dry_run is True
    assert first_proposal.proposal is not None
    assert first_proposal.proposal.applied is False
    assert first_proposal.proposal.requires_hitl is True
    assert first_proposal.proposal.proposal_id == (
        second_proposal.proposal.proposal_id
        if second_proposal.proposal is not None
        else ""
    )
    assert dataset_path.read_bytes() == original_bytes

    after = plugin.execute(
        MockErpODataRequest(
            operation="query",
            entity_set="customers",
            filter={"customer_id": "CUST-C"},
        ),
        config=config,
    )
    assert after.row_count == 0
    with pytest.raises(ValidationError):
        MockErpODataRequest(
            operation="query",
            entity_set="customers",
            record={"customer_id": "CUST-C"},
        )


def test_execute_honors_plugin_env_config_for_all_four_plugins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csv_text = (
        "record_type,node_id,node_type,city,province,latitude,longitude\n"
        "node,TERM-RTM,terminal,Rotterdam,Zuid-Holland,51.95,4.14\n"
        "node,HUB-ANR,hub,Antwerp,Antwerp,51.22,4.40\n"
    )
    monkeypatch.setenv(
        "PLUGIN_CSV_TOPOLOGY_IMPORT_CONFIG",
        json.dumps({"max_rows": 1}),
    )
    with pytest.raises(PluginExecutionError, match="max_rows"):
        CsvTopologyImportPlugin().execute(CsvTopologyRequest(csv_text=csv_text))

    events = generate_events(202701, "plugin-env", 1.0, horizon_hours=12)
    monkeypatch.setenv(
        "PLUGIN_WEBHOOK_EVENTS_CONFIG",
        json.dumps({"max_events_per_batch": 1}),
    )
    with pytest.raises(PluginExecutionError, match="max_events_per_batch"):
        WebhookEventsPlugin().execute(
            WebhookEventsRequest(source="carrier-webhook", events=events[:2])
        )

    folder = tmp_path / "contracts"
    folder.mkdir()
    _write_pdf(folder / "master_agreement.pdf", "Master supply agreement 1.1")
    monkeypatch.setenv(
        "PLUGIN_PDF_FOLDER_WATCHER_CONFIG",
        json.dumps({"extensions": [".nomatch"]}),
    )
    watcher_result = PdfFolderWatcherPlugin().execute(
        PdfFolderWatchRequest(folder=folder)
    )
    assert watcher_result.detected == ()

    dataset_path = tmp_path / "erp_dataset.json"
    dataset_path.write_text(
        json.dumps(
            {
                "customers": [
                    {"customer_id": "CUST-A", "tier": "VIP"},
                    {"customer_id": "CUST-B", "tier": "STANDARD"},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "PLUGIN_MOCK_ERP_ODATA_CONFIG",
        json.dumps({"dataset_path": str(dataset_path), "default_page_size": 1}),
    )
    erp_result = MockErpODataPlugin().execute(
        MockErpODataRequest(operation="query", entity_set="customers")
    )
    assert erp_result.row_count == 1


def test_plugin_validation_result_is_json_serializable() -> None:
    result = WebhookEventsPlugin().validate_config({"max_events_per_batch": 5})
    payload: dict[str, Any] = result.model_dump(mode="json")
    assert payload["max_events_per_batch"] == 5
