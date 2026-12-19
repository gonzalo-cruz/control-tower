"""Tests for the DGT DATEX II connector, Force Majeure and quarantine (D14)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from control_tower.external.dgt_datex2 import (
    DEFAULT_FEED_URL,
    DEFAULT_SNAPSHOT_DIR,
    FEED_NAME,
    MANIFEST_FILENAME,
    SNAPSHOT_FILENAME,
    SOURCE_TABLE,
    DgtFeedFetchError,
    DgtSnapshotIntegrityError,
    DgtSnapshotNotFoundError,
    DgtTrafficClient,
    load_raw_snapshot,
    map_point_to_corridor,
    parse_datex2_xml,
    sha256_bytes,
    write_raw_snapshot,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
REAL_SAMPLE_XML = FIXTURES_DIR / "dgt_datex2_real_sample.xml"
SNAPSHOT_DIR = REPO_ROOT / "data" / "external" / "snapshots"
FETCHED_AT = datetime(2026, 12, 19, 10, 15, tzinfo=UTC)


def _minimal_xml(
    records: list[dict[str, Any]],
    *,
    root: str = "payload",
) -> bytes:
    body: list[str] = []
    for record in records:
        record_id = record.get("id")
        id_attr = f' id="{record_id}"' if record_id is not None else ""
        severity = record.get("severity")
        severity_xml = (
            f"<severity>{severity}</severity>" if severity is not None else ""
        )
        status = record.get("status", "active")
        management = record.get("management", "roadClosed")
        lane = record.get("lane", "allLanesCompleteCarriageway")
        road = record.get("road", "A-3")
        latitude = record.get("latitude", 40.423)
        longitude = record.get("longitude", -3.561)
        if record.get("include_coordinates", True):
            coordinates_xml = (
                "<tpegLinearLocation><to><pointCoordinates>"
                f"<latitude>{latitude}</latitude>"
                f"<longitude>{longitude}</longitude>"
                "</pointCoordinates></to></tpegLinearLocation>"
            )
        else:
            coordinates_xml = ""
        body.append(
            f'<situation id="S-{record_id or "missing"}">'
            f'<situationRecord{id_attr} xsi:type="sit:'
            'RoadOrCarriagewayOrLaneManagement">'
            "<validity><validityStatus>"
            f"{status}</validityStatus>"
            "<validityTimeSpecification>"
            "<overallStartTime>2026-12-19T09:00:00+01:00</overallStartTime>"
            "</validityTimeSpecification></validity>"
            "<cause><causeType>roadMaintenance</causeType>"
            "<detailedCauseType><roadMaintenanceType>roadworks"
            "</roadMaintenanceType></detailedCauseType></cause>"
            f"{severity_xml}"
            "<locationReference>"
            "<supplementaryPositionalDescription>"
            f"<roadInformation><roadName>{road}</roadName></roadInformation>"
            "<carriageway><lane>"
            f"<laneUsage>{lane}</laneUsage>"
            "</lane></carriageway>"
            "</supplementaryPositionalDescription>"
            f"{coordinates_xml}"
            "</locationReference>"
            f"<roadOrCarriagewayOrLaneManagementType>{management}"
            "</roadOrCarriagewayOrLaneManagementType>"
            "</situationRecord></situation>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<{root} xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<publicationTime>2026-12-19T10:00:00+01:00</publicationTime>"
        f"{''.join(body)}"
        f"</{root}>"
    ).encode()


def _handler(response: httpx.Response) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == DEFAULT_FEED_URL
        if response.status_code == 200:
            return httpx.Response(
                200,
                content=response.content,
                headers={"Content-Type": "text/xml; charset=utf-8"},
            )
        return httpx.Response(response.status_code)

    return httpx.MockTransport(handle)


def test_real_dgt_sample_maps_active_corridors_and_force_majeure() -> None:
    raw_xml = REAL_SAMPLE_XML.read_bytes()
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert result.telemetry_sha256 == sha256_bytes(raw_xml)
    assert result.publication_time is not None
    assert result.incidents

    by_id = {incident.incident_id: incident for incident in result.incidents}
    closed_ap7 = by_id["30415629"]
    assert closed_ap7.road_name == "A-7"
    assert closed_ap7.corridor_id == "AP-7"
    assert closed_ap7.alert_level == "NEGRO"
    assert closed_ap7.is_closure
    assert closed_ap7.is_full_closure
    assert closed_ap7.force_majeure_eligible
    assert closed_ap7.telemetry_sha256 == sha256_bytes(raw_xml)

    lane_closure_a3 = by_id["24670022"]
    assert lane_closure_a3.corridor_id == "A-3"
    assert lane_closure_a3.alert_level == "AMARILLO"
    assert lane_closure_a3.is_closure
    assert not lane_closure_a3.is_full_closure
    assert not lane_closure_a3.force_majeure_eligible

    non_closure = by_id["26045636"]
    assert non_closure.corridor_id == "AP-7"
    assert not non_closure.is_closure
    assert not non_closure.force_majeure_eligible

    assert {incident.incident_id for incident in result.force_majeure_incidents} == {
        "26045634",
        "30415629",
    }

    quarantine_by_pk = {
        record.record_pk: record for record in result.quarantine_records
    }
    assert quarantine_by_pk["27721450"].rejection_rule == "unmappable_corridor"
    assert quarantine_by_pk["27721450"].source_table == SOURCE_TABLE
    payload = json.loads(quarantine_by_pk["27721450"].raw_payload_json)
    assert payload["record_id"] == "27721450"
    assert "A-393" in payload["raw_xml"]
    assert quarantine_by_pk["27721450"].detected_at == FETCHED_AT


def test_committed_real_snapshot_verifies_hash_and_parses() -> None:
    raw_xml, manifest = load_raw_snapshot(SNAPSHOT_DIR)
    assert manifest.feed == FEED_NAME
    assert manifest.filename == SNAPSHOT_FILENAME
    assert manifest.sha256 == sha256_bytes(raw_xml)
    assert manifest.bytes == len(raw_xml)
    assert (SNAPSHOT_DIR / MANIFEST_FILENAME).exists()

    result = parse_datex2_xml(raw_xml, fetched_at=manifest.fetched_at)
    assert result.telemetry_sha256 == manifest.sha256
    assert len(result.incidents) > 100
    assert result.force_majeure_incidents
    assert all(incident.corridor_id for incident in result.incidents)
    assert any(
        record.rejection_rule == "unmappable_corridor"
        for record in result.quarantine_records
    )


def test_malformed_xml_is_quarantined_without_raising() -> None:
    raw_xml = b"<payload><situation id='1'><situationRecord"
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert result.incidents == ()
    assert len(result.quarantine_records) == 1
    quarantine = result.quarantine_records[0]
    assert quarantine.rejection_rule == "malformed_xml"
    assert quarantine.record_pk == "feed"
    assert quarantine.source_table == SOURCE_TABLE
    assert quarantine.quarantine_id.startswith("QUAR-")
    payload = json.loads(quarantine.raw_payload_json)
    assert payload["raw_xml"] == raw_xml.decode("utf-8")
    assert result.telemetry_sha256 == sha256_bytes(raw_xml)


def test_invalid_root_is_quarantined() -> None:
    result = parse_datex2_xml(
        b"<notDatex><situation id='1'/></notDatex>",
        fetched_at=FETCHED_AT,
    )

    assert result.incidents == ()
    assert len(result.quarantine_records) == 1
    assert result.quarantine_records[0].rejection_rule == "invalid_root"
    assert json.loads(result.quarantine_records[0].raw_payload_json)["root_tag"] == (
        "notDatex"
    )


def test_doctype_entity_declarations_are_quarantined() -> None:
    raw_xml = (
        b'<?xml version="1.0"?><!DOCTYPE payload [<!ENTITY x "boom">]>'
        b"<payload><feedDescription>&x;</feedDescription></payload>"
    )
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert result.incidents == ()
    assert len(result.quarantine_records) == 1
    assert result.quarantine_records[0].rejection_rule == "malicious_xml_declaration"


def test_cdata_doctype_text_is_not_mistaken_for_a_dtd() -> None:
    raw_xml = (
        b"<payload><feedDescription><![CDATA[literal <!DOCTYPE text]]>"
        b"</feedDescription></payload>"
    )
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert result.incidents == ()
    assert result.quarantine_records == ()
    assert result.telemetry_sha256 == sha256_bytes(raw_xml)


def test_empty_record_id_attribute_is_quarantined() -> None:
    raw_xml = _minimal_xml([{"id": ""}])
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert result.incidents == ()
    assert len(result.quarantine_records) == 1
    quarantine = result.quarantine_records[0]
    assert quarantine.rejection_rule == "missing_record_id"
    assert quarantine.record_pk == "S-missing#1"
    assert json.loads(quarantine.raw_payload_json)["record_id"] == ""


def test_high_severity_closure_is_rojo_force_majeure_eligible() -> None:
    raw_xml = _minimal_xml(
        [
            {
                "id": "R-HIGH-CLOSURE",
                "management": "laneClosures",
                "lane": "leftLane",
                "severity": "high",
            }
        ]
    )
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert len(result.incidents) == 1
    incident = result.incidents[0]
    assert incident.alert_level == "ROJO"
    assert incident.is_closure
    assert not incident.is_full_closure
    assert incident.force_majeure_eligible
    assert [item.incident_id for item in result.force_majeure_incidents] == [
        "R-HIGH-CLOSURE"
    ]


def test_missing_invalid_coordinates_and_ids_are_quarantined() -> None:
    raw_xml = _minimal_xml(
        [
            {"id": "R-MISSING-COORDS", "include_coordinates": False},
            {"id": "R-BAD-LAT", "latitude": "not-a-number"},
            {"id": "R-OUT-OF-RANGE", "latitude": 95.0, "longitude": -3.5},
            {"id": None},
            {"id": "R-REMOTE", "latitude": 28.1, "longitude": -15.4},
        ]
    )
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert result.incidents == ()
    rules = {
        record.record_pk: record.rejection_rule for record in result.quarantine_records
    }
    assert rules == {
        "R-MISSING-COORDS": "missing_coordinates",
        "R-BAD-LAT": "invalid_coordinates",
        "R-OUT-OF-RANGE": "invalid_coordinates",
        "S-missing#1": "missing_record_id",
        "R-REMOTE": "unmappable_corridor",
    }
    assert len({record.quarantine_id for record in result.quarantine_records}) == 5


def test_inactive_records_are_skipped_and_active_non_closures_not_fm() -> None:
    raw_xml = _minimal_xml(
        [
            {
                "id": "R-INACTIVE",
                "status": "suspended",
                "severity": "highest",
            },
            {
                "id": "R-OPEN-HIGHEST",
                "management": "narrowLanes",
                "lane": "allLanesCompleteCarriageway",
                "severity": "highest",
            },
        ]
    )
    result = parse_datex2_xml(raw_xml, fetched_at=FETCHED_AT)

    assert len(result.incidents) == 1
    incident = result.incidents[0]
    assert incident.incident_id == "R-OPEN-HIGHEST"
    assert incident.corridor_id == "A-3"
    assert incident.alert_level == "NEGRO"
    assert not incident.is_closure
    assert not incident.force_majeure_eligible
    assert result.force_majeure_incidents == ()
    assert result.quarantine_records == ()


def test_corridor_proximity_mapping_and_alias_preference() -> None:
    match = map_point_to_corridor(40.423, -3.561)
    assert match is not None
    assert match[1] < 1.0

    assert map_point_to_corridor(45.0, -25.0) is None

    alias_match = map_point_to_corridor(
        38.39,
        -0.61,
        proximity_km=40.0,
        road_name="AP-7",
    )
    assert alias_match is not None
    assert alias_match[0].corridor_id == "AP-7"


def test_snapshot_mode_never_calls_http(tmp_path: Path) -> None:
    raw_xml = REAL_SAMPLE_XML.read_bytes()
    write_raw_snapshot(
        snapshot_dir=tmp_path,
        raw_xml=raw_xml,
        source_url=DEFAULT_FEED_URL,
        fetched_at=FETCHED_AT,
        publication_time=FETCHED_AT,
    )

    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Snapshot mode must not perform HTTP: {request.url}")

    client = DgtTrafficClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(unexpected),
    )
    snapshot = client.fetch("snapshot")

    assert snapshot.mode == "snapshot"
    assert snapshot.requested_mode == "snapshot"
    assert not snapshot.degraded
    assert snapshot.attempts == 0
    assert snapshot.snapshot_sha256 == sha256_bytes(raw_xml)
    assert snapshot.incidents
    assert snapshot.force_majeure_incidents


def test_live_mode_persists_hashed_snapshot(tmp_path: Path) -> None:
    raw_xml = REAL_SAMPLE_XML.read_bytes()
    client = DgtTrafficClient(
        snapshot_dir=tmp_path,
        transport=_handler(httpx.Response(200, content=raw_xml)),
    )
    snapshot = client.fetch("live")

    assert snapshot.mode == "live"
    assert snapshot.requested_mode == "live"
    assert not snapshot.degraded
    assert snapshot.attempts == 1
    assert snapshot.snapshot_sha256 == sha256_bytes(raw_xml)
    assert snapshot.incidents

    stored, manifest = load_raw_snapshot(tmp_path)
    assert stored == raw_xml
    assert manifest.sha256 == snapshot.snapshot_sha256
    assert manifest.bytes == len(raw_xml)
    assert manifest.source_url == DEFAULT_FEED_URL
    assert manifest.feed == FEED_NAME

    raw_manifest = json.loads((tmp_path / MANIFEST_FILENAME).read_text("utf-8"))
    assert raw_manifest["sha256"] == sha256_bytes(raw_xml)
    assert not list(tmp_path.glob("*.tmp"))
    assert not list(tmp_path.glob(".*.tmp"))


def test_live_mode_retries_then_falls_back_to_snapshot(tmp_path: Path) -> None:
    raw_xml = REAL_SAMPLE_XML.read_bytes()
    write_raw_snapshot(
        snapshot_dir=tmp_path,
        raw_xml=raw_xml,
        source_url=DEFAULT_FEED_URL,
        fetched_at=FETCHED_AT,
        publication_time=FETCHED_AT,
    )
    calls: list[str] = []
    delays: list[float] = []

    def failing(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(500)

    client = DgtTrafficClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(failing),
        max_attempts=3,
        backoff_base_seconds=0.5,
        sleep=delays.append,
    )
    snapshot = client.fetch("live")

    assert len(calls) == 3
    assert delays == [0.5, 1.0]
    assert snapshot.mode == "snapshot"
    assert snapshot.requested_mode == "live"
    assert snapshot.degraded
    assert snapshot.attempts == 3
    assert snapshot.error is not None
    assert "500" in snapshot.error
    assert snapshot.snapshot_sha256 == sha256_bytes(raw_xml)
    assert snapshot.incidents


def test_live_fetch_error_and_tampered_snapshot_fail_closed(tmp_path: Path) -> None:
    raw_xml = REAL_SAMPLE_XML.read_bytes()
    write_raw_snapshot(
        snapshot_dir=tmp_path,
        raw_xml=raw_xml,
        source_url=DEFAULT_FEED_URL,
        fetched_at=FETCHED_AT,
        publication_time=FETCHED_AT,
    )
    snapshot_path = tmp_path / SNAPSHOT_FILENAME
    snapshot_path.write_bytes(raw_xml + b"<!-- tampered -->")

    with pytest.raises(DgtSnapshotIntegrityError):
        load_raw_snapshot(tmp_path)

    tampered_client = DgtTrafficClient(snapshot_dir=tmp_path)
    with pytest.raises(DgtSnapshotIntegrityError):
        tampered_client.fetch("snapshot")

    failing_client = DgtTrafficClient(
        snapshot_dir=tmp_path,
        transport=httpx.MockTransport(lambda _request: httpx.Response(503)),
        max_attempts=1,
    )
    with pytest.raises(DgtFeedFetchError):
        failing_client._fetch_live_raw()


def test_missing_snapshot_raises_clear_error(tmp_path: Path) -> None:
    client = DgtTrafficClient(snapshot_dir=tmp_path)
    with pytest.raises(DgtSnapshotNotFoundError):
        client.fetch("snapshot")


def test_default_snapshot_dir_is_committed_location() -> None:
    assert Path("data/external/snapshots") == DEFAULT_SNAPSHOT_DIR
    assert (SNAPSHOT_DIR / SNAPSHOT_FILENAME).exists()
    assert (SNAPSHOT_DIR / MANIFEST_FILENAME).exists()
