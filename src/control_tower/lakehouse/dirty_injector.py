"""Bronze dirty-data and JSON schema-drift injector plus v0->v1->v2 builder.

Builds deterministic raw Bronze tables from the seeded synthetic dataset
(F1-02) and commits three explicit Delta Lake versions:

* ``v0`` -- clean ERP baseline raw dumps (external feed tables exist empty).
* ``v1`` -- deterministic cached Iberian external feed snapshots ingested.
* ``v2`` -- canonical S3 schema drift (``delay_mins -> eta_slip_minutes``),
  duplicate/null orders, negative stock (``-450 t`` at ``TERM-PUE``), invalid
  shipment mode, negative reserved stock, inverted ETA and malformed DGT XML.

Every corruption injected in ``v2`` mirrors the exact ``SchemaFaultLabel``
ground truth emitted by the generator for scenario ``S3`` so downstream
Silver quarantine and counterfactual accounting can be verified 1:1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pyarrow as pa
from pydantic import BaseModel, ConfigDict

from control_tower.lakehouse.delta_io import DeltaCommit, write_versioned_tables
from control_tower.synthetic.generator import (
    ErpBaseline,
    IncidentFamily,
    SchemaFaultLabel,
    SyntheticDataset,
    generate_dataset,
)
from control_tower.synthetic.network import NETWORK, Hub, Terminal

logger = logging.getLogger(__name__)

Row = dict[str, object]

ERP_TABLES: tuple[str, ...] = (
    "erp_orders_raw",
    "erp_inventory_raw",
    "erp_shipments_raw",
    "telemetry_events_raw",
    "contracts_manifest_raw",
)
EXTERNAL_TABLES: tuple[str, ...] = (
    "external_fuel_prices_raw",
    "external_weather_raw",
    "external_osrm_routes_raw",
    "external_dgt_incidents_raw",
    "external_grid_carbon_raw",
)
BRONZE_TABLES: tuple[str, ...] = ERP_TABLES + EXTERNAL_TABLES

_SOURCE = "control_tower.synthetic.generator"
_DGT_SOURCE = "DGT DATEX II"
_DGT_SOURCE_URL = "https://nap.dgt.es/datex2/v3/dgt/SituationPublication/datex2_v37.xml"
_FUEL_SOURCE_URL = (
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestresHist/15-12-2026"
)
_WEATHER_SOURCE_URL = (
    "https://api.open-meteo.com/v1/forecast + "
    "https://marine-api.open-meteo.com/v1/marine"
)
_OSRM_SOURCE_URL = "https://router.project-osrm.org/route/v1/driving"
_REDATA_SOURCE_URL = (
    "https://apidatos.ree.es/es/datos/generacion/"
    "no-renovables-detalle-emisiones-CO2 + "
    "https://apidatos.ree.es/es/datos/mercados/precios-mercados-tiempo-real"
)

_UTC_TS = pa.timestamp("us", tz="UTC")

_PROVINCE_IDS: dict[str, str] = {
    "Murcia": "30",
    "Tarragona": "43",
    "Huelva": "21",
    "Ciudad Real": "13",
    "Bizkaia": "48",
    "Madrid": "28",
    "Valencia": "46",
    "Zaragoza": "50",
}
_COASTAL_NODE_IDS = frozenset(
    {"TERM-CAR", "TERM-TAR", "TERM-HUE", "TERM-BIL", "HUB-VAL"}
)
_OSRM_ROUTE_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("ROUTE-CAR-VAL", "TERM-CAR", "HUB-VAL", "A-30/AP-7"),
    ("ROUTE-CAR-MAD", "TERM-CAR", "HUB-MAD", "A-30/A-4"),
    ("ROUTE-TAR-ZAR", "TERM-TAR", "HUB-ZAR", "AP-2/AP-68"),
    ("ROUTE-TAR-VAL", "TERM-TAR", "HUB-VAL", "AP-7"),
    ("ROUTE-TAR-MAD", "TERM-TAR", "HUB-MAD", "A-2/AP-2"),
    ("ROUTE-HUE-MAD", "TERM-HUE", "HUB-MAD", "A-66/A-5"),
    ("ROUTE-PUE-MAD", "TERM-PUE", "HUB-MAD", "A-41/A-4"),
    ("ROUTE-PUE-VAL", "TERM-PUE", "HUB-VAL", "A-43/AP-7"),
    ("ROUTE-PUE-ZAR", "TERM-PUE", "HUB-ZAR", "A-43/AP-68"),
    ("ROUTE-BIL-ZAR", "TERM-BIL", "HUB-ZAR", "AP-68"),
    ("ROUTE-BIL-MAD", "TERM-BIL", "HUB-MAD", "AP-68/A-1"),
    ("ROUTE-MAD-VAL", "HUB-MAD", "HUB-VAL", "A-3"),
    ("ROUTE-VAL-MAD", "HUB-VAL", "HUB-MAD", "A-3"),
    ("ROUTE-MAD-ZAR", "HUB-MAD", "HUB-ZAR", "A-2"),
    ("ROUTE-ZAR-MAD", "HUB-ZAR", "HUB-MAD", "A-2"),
    ("ROUTE-VAL-ZAR", "HUB-VAL", "HUB-ZAR", "A-23"),
    ("ROUTE-ZAR-VAL", "HUB-ZAR", "HUB-VAL", "A-23"),
)

BRONZE_SCHEMAS: dict[str, pa.Schema] = {
    "erp_orders_raw": pa.schema(
        [
            pa.field("order_id", pa.string()),
            pa.field("customer_id", pa.string()),
            pa.field("sku_id", pa.string()),
            pa.field("quantity_t", pa.float64()),
            pa.field("due_at", _UTC_TS),
            pa.field("status", pa.string()),
            pa.field("source", pa.string()),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "erp_inventory_raw": pa.schema(
        [
            pa.field("node_id", pa.string()),
            pa.field("sku_id", pa.string()),
            pa.field("quantity_t", pa.float64()),
            pa.field("reserved_t", pa.float64()),
            pa.field("source", pa.string()),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "erp_shipments_raw": pa.schema(
        [
            pa.field("shipment_id", pa.string()),
            pa.field("order_id", pa.string()),
            pa.field("origin_node_id", pa.string()),
            pa.field("destination_node_id", pa.string()),
            pa.field("mode", pa.string()),
            pa.field("sku_id", pa.string()),
            pa.field("quantity_t", pa.float64()),
            pa.field("depart_at", _UTC_TS),
            pa.field("eta_at", _UTC_TS),
            pa.field("status", pa.string()),
            pa.field("source", pa.string()),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "telemetry_events_raw": pa.schema(
        [
            pa.field("event_id", pa.string()),
            pa.field("shipment_id", pa.string()),
            pa.field("node_id", pa.string()),
            pa.field("observed_at", _UTC_TS),
            pa.field("payload_json", pa.string()),
            pa.field("source", pa.string()),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "contracts_manifest_raw": pa.schema(
        [
            pa.field("pdf_id", pa.string()),
            pa.field("doc_type", pa.string()),
            pa.field("entity_id", pa.string()),
            pa.field("title", pa.string()),
            pa.field("page_count", pa.int64()),
            pa.field("content_sha256", pa.string()),
            pa.field("source", pa.string()),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "external_fuel_prices_raw": pa.schema(
        [
            pa.field("province_id", pa.string()),
            pa.field("province_name", pa.string()),
            pa.field("product_id", pa.string()),
            pa.field("product_name", pa.string()),
            pa.field("price_eur_per_l", pa.float64()),
            pa.field("min_price_eur_per_l", pa.float64()),
            pa.field("max_price_eur_per_l", pa.float64()),
            pa.field("station_count", pa.int64()),
            pa.field("observed_at", _UTC_TS),
            pa.field("source", pa.string()),
            pa.field("source_url", pa.string()),
            pa.field("requested_mode", pa.string()),
            pa.field("fetch_mode", pa.string()),
            pa.field("degraded", pa.bool_()),
            pa.field("snapshot_sha256", pa.string()),
            pa.field("fetched_at", _UTC_TS),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "external_weather_raw": pa.schema(
        [
            pa.field("node_id", pa.string()),
            pa.field("node_name", pa.string()),
            pa.field("province", pa.string()),
            pa.field("latitude", pa.float64()),
            pa.field("longitude", pa.float64()),
            pa.field("coastal", pa.bool_()),
            pa.field("observed_at", _UTC_TS),
            pa.field("temperature_c", pa.float64()),
            pa.field("wind_speed_kmh", pa.float64()),
            pa.field("wind_gusts_kmh", pa.float64()),
            pa.field("precipitation_mm", pa.float64()),
            pa.field("rain_mm", pa.float64()),
            pa.field("wave_height_m", pa.float64()),
            pa.field("wind_wave_height_m", pa.float64()),
            pa.field("swell_wave_height_m", pa.float64()),
            pa.field("wave_period_s", pa.float64()),
            pa.field("raw_weather_json", pa.string()),
            pa.field("raw_marine_json", pa.string()),
            pa.field("source", pa.string()),
            pa.field("source_url", pa.string()),
            pa.field("requested_mode", pa.string()),
            pa.field("fetch_mode", pa.string()),
            pa.field("degraded", pa.bool_()),
            pa.field("snapshot_sha256", pa.string()),
            pa.field("fetched_at", _UTC_TS),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "external_osrm_routes_raw": pa.schema(
        [
            pa.field("route_id", pa.string()),
            pa.field("source_node_id", pa.string()),
            pa.field("target_node_id", pa.string()),
            pa.field("corridor", pa.string()),
            pa.field("distance_km", pa.float64()),
            pa.field("duration_hours", pa.float64()),
            pa.field("geometry_geojson", pa.string()),
            pa.field("source", pa.string()),
            pa.field("source_url", pa.string()),
            pa.field("requested_mode", pa.string()),
            pa.field("fetch_mode", pa.string()),
            pa.field("degraded", pa.bool_()),
            pa.field("snapshot_sha256", pa.string()),
            pa.field("fetched_at", _UTC_TS),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "external_dgt_incidents_raw": pa.schema(
        [
            pa.field("record_pk", pa.string()),
            pa.field("situation_id", pa.string()),
            pa.field("record_id", pa.string()),
            pa.field("raw_xml", pa.string()),
            pa.field("source", pa.string()),
            pa.field("source_url", pa.string()),
            pa.field("requested_mode", pa.string()),
            pa.field("fetch_mode", pa.string()),
            pa.field("degraded", pa.bool_()),
            pa.field("snapshot_sha256", pa.string()),
            pa.field("fetched_at", _UTC_TS),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
    "external_grid_carbon_raw": pa.schema(
        [
            pa.field("timestamp_utc", _UTC_TS),
            pa.field("carbon_date", pa.date32()),
            pa.field("carbon_intensity_gco2_kwh", pa.float64()),
            pa.field("electricity_price_eur_mwh", pa.float64()),
            pa.field("carbon_resolution_hours", pa.int64()),
            pa.field("price_interval_minutes", pa.int64()),
            pa.field("source", pa.string()),
            pa.field("source_url", pa.string()),
            pa.field("requested_mode", pa.string()),
            pa.field("fetch_mode", pa.string()),
            pa.field("degraded", pa.bool_()),
            pa.field("snapshot_sha256", pa.string()),
            pa.field("fetched_at", _UTC_TS),
            pa.field("ingested_at", _UTC_TS),
        ]
    ),
}


class InjectedCorruptRow(BaseModel):
    """One corrupt Bronze row injected in ``v2`` and expected in quarantine."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_table: str
    record_pk: str
    rejection_rule: str
    corrupt_value: float | None = None


class InjectedMalformedXmlRow(BaseModel):
    """One malformed DGT XML row injected in ``v2`` Bronze."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record_pk: str
    rejection_rule: str


class BronzeDirtyReport(BaseModel):
    """Evidence describing every dirty row and schema drift applied in ``v2``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_drift_from: str
    schema_drift_to: str
    schema_drift_promoted_count: int
    corrupt_rows: tuple[InjectedCorruptRow, ...]
    malformed_xml_rows: tuple[InjectedMalformedXmlRow, ...]
    expected_quarantined_total: int
    phantom_shortfall_tonnes: float
    prevented_misallocation_eur: float


@dataclass(frozen=True, slots=True)
class BronzeHistoryResult:
    """Result of building and committing all Bronze v0/v1/v2 Delta tables."""

    bronze_dir: Path
    commits: tuple[DeltaCommit, ...]
    dirty_report: BronzeDirtyReport
    row_counts: dict[int, dict[str, int]]


def _canonical_json(payload: object) -> str:
    """Serialize a payload with sorted keys and compact deterministic JSON."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )


def _json_default(value: object) -> str:
    """Serialize datetime/date values deterministically inside JSON strings."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _sha256_text(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rows_to_table(rows: list[Row], schema: pa.Schema) -> pa.Table:
    """Build a PyArrow table from row dictionaries enforcing the Bronze schema."""
    return pa.Table.from_pylist(rows, schema=schema)


def canonical_schema_faults(dataset: SyntheticDataset) -> SchemaFaultLabel:
    """Return the canonical S3 schema-drift/quarantine ground-truth label."""
    for incident in dataset.ground_truth.incidents:
        if incident.scenario_code == "S3" and incident.schema_faults is not None:
            return incident.schema_faults
    for incident in dataset.ground_truth.incidents:
        if (
            incident.family == IncidentFamily.SCHEMA_DRIFT_QUARANTINE
            and incident.schema_faults is not None
        ):
            return incident.schema_faults
    raise ValueError("Dataset has no schema-drift/quarantine ground-truth label")


def _clean_erp_rows(
    dataset: SyntheticDataset,
) -> dict[str, list[Row]]:
    """Map the generated ERP baseline and contract manifest to Bronze rows."""
    baseline: ErpBaseline = dataset.erp_baseline
    base_time = baseline.base_time

    orders: list[Row] = []
    for order in sorted(baseline.orders, key=lambda item: item.order_id):
        orders.append(
            {
                "order_id": order.order_id,
                "customer_id": order.customer_id,
                "sku_id": order.sku_id,
                "quantity_t": order.quantity_t,
                "due_at": order.due_at,
                "status": order.status,
                "source": _SOURCE,
                "ingested_at": base_time,
            }
        )

    inventory: list[Row] = []
    for item in sorted(baseline.inventory, key=lambda row: (row.node_id, row.sku_id)):
        inventory.append(
            {
                "node_id": item.node_id,
                "sku_id": item.sku_id,
                "quantity_t": item.quantity_t,
                "reserved_t": item.reserved_t,
                "source": _SOURCE,
                "ingested_at": base_time,
            }
        )

    shipments_sorted = sorted(baseline.shipments, key=lambda item: item.shipment_id)
    shipments: list[Row] = []
    for shipment in shipments_sorted:
        shipments.append(
            {
                "shipment_id": shipment.shipment_id,
                "order_id": shipment.order_id,
                "origin_node_id": shipment.origin_node_id,
                "destination_node_id": shipment.destination_node_id,
                "mode": shipment.mode,
                "sku_id": shipment.sku_id,
                "quantity_t": shipment.quantity_t,
                "depart_at": shipment.depart_at,
                "eta_at": shipment.eta_at,
                "status": shipment.status,
                "source": _SOURCE,
                "ingested_at": base_time,
            }
        )

    telemetry: list[Row] = []
    for index, shipment in enumerate(shipments_sorted, start=1):
        delay_mins = 10 + (index * 7) % 170
        payload_json = _canonical_json(
            {
                "delay_mins": delay_mins,
                "mode": shipment.mode,
                "shipment_id": shipment.shipment_id,
            }
        )
        telemetry.append(
            {
                "event_id": f"TEL-{shipment.shipment_id}",
                "shipment_id": shipment.shipment_id,
                "node_id": shipment.origin_node_id,
                "observed_at": shipment.depart_at,
                "payload_json": payload_json,
                "source": _SOURCE,
                "ingested_at": base_time,
            }
        )

    contracts: list[Row] = []
    for document in sorted(
        dataset.ground_truth.contract_documents, key=lambda item: item.pdf_id
    ):
        payload = document.model_dump(mode="json")
        contracts.append(
            {
                "pdf_id": document.pdf_id,
                "doc_type": document.doc_type,
                "entity_id": document.entity_id,
                "title": document.title,
                "page_count": document.page_count,
                "content_sha256": _sha256_text(_canonical_json(payload)),
                "source": _SOURCE,
                "ingested_at": base_time,
            }
        )

    return {
        "erp_orders_raw": orders,
        "erp_inventory_raw": inventory,
        "erp_shipments_raw": shipments,
        "telemetry_events_raw": telemetry,
        "contracts_manifest_raw": contracts,
    }


def _haversine_km(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    """Return great-circle distance between two WGS84 points in kilometres."""
    radius_km = 6371.0088
    phi_a = math.radians(lat_a)
    phi_b = math.radians(lat_b)
    d_phi = math.radians(lat_b - lat_a)
    d_lambda = math.radians(lon_b - lon_a)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi_a) * math.cos(phi_b) * math.sin(d_lambda / 2) ** 2
    )
    return radius_km * 2 * math.asin(math.sqrt(a))


def _provenance(
    *,
    source: str,
    source_url: str,
    snapshot_sha256: str,
    base_time: datetime,
) -> dict[str, object]:
    """Build the common deterministic snapshot provenance fields."""
    return {
        "source": source,
        "source_url": source_url,
        "requested_mode": "snapshot",
        "fetch_mode": "snapshot",
        "degraded": False,
        "snapshot_sha256": snapshot_sha256,
        "fetched_at": base_time,
        "ingested_at": base_time,
    }


def _dgt_row(
    *,
    record_pk: str,
    situation_id: str | None,
    raw_xml: str,
    snapshot_sha256: str,
    base_time: datetime,
    source: str = _DGT_SOURCE,
    source_url: str = _DGT_SOURCE_URL,
    requested_mode: str = "snapshot",
    fetch_mode: str = "snapshot",
    degraded: bool = False,
    ingested_at: datetime | None = None,
) -> Row:
    """Build one raw DGT DATEX II Bronze row with feed-level provenance."""
    return {
        "record_pk": record_pk,
        "situation_id": situation_id,
        "record_id": record_pk,
        "raw_xml": raw_xml,
        "source": source,
        "source_url": source_url,
        "requested_mode": requested_mode,
        "fetch_mode": fetch_mode,
        "degraded": degraded,
        "snapshot_sha256": snapshot_sha256,
        "fetched_at": base_time,
        "ingested_at": ingested_at or base_time,
    }


def build_external_fixture_rows(base_time: datetime) -> dict[str, list[Row]]:
    """Build deterministic v1 rows for the five Iberian zero-key feeds."""
    nodes: list[Terminal | Hub] = sorted(
        [*NETWORK.terminals, *NETWORK.hubs], key=lambda node: node.node_id
    )

    province_by_id = {_PROVINCE_IDS[node.province]: node.province for node in nodes}
    fuel_records: list[dict[str, object]] = []
    for index, (province_id, province_name) in enumerate(
        sorted(province_by_id.items())
    ):
        price = round(1.58 + index * 0.0125, 4)
        fuel_records.append(
            {
                "province_id": province_id,
                "province_name": province_name,
                "product_id": "4",
                "product_name": "Gasóleo A",
                "price_eur_per_l": price,
                "min_price_eur_per_l": round(price - 0.08, 4),
                "max_price_eur_per_l": round(price + 0.09, 4),
                "station_count": 40 + index * 3,
                "observed_at": base_time.isoformat(),
            }
        )
    fuel_sha = _sha256_text(_canonical_json(fuel_records))
    fuel_provenance = _provenance(
        source="MITECO",
        source_url=_FUEL_SOURCE_URL,
        snapshot_sha256=fuel_sha,
        base_time=base_time,
    )
    fuel_rows: list[Row] = []
    for record in fuel_records:
        fuel_rows.append(
            {
                **record,
                "observed_at": base_time,
                **fuel_provenance,
            }
        )

    weather_records: list[dict[str, object]] = []
    for index, node in enumerate(nodes):
        coastal = node.node_id in _COASTAL_NODE_IDS
        temperature = round(15.0 + index * 0.75, 2)
        wind_speed = round(12.0 + (index * 3) % 18, 2)
        wind_gusts = round(wind_speed * 1.8, 2)
        wave_height = round(0.85 + index * 0.07, 2) if coastal else None
        weather_payload = {
            "node_id": node.node_id,
            "temperature_c": temperature,
            "wind_speed_kmh": wind_speed,
            "wind_gusts_kmh": wind_gusts,
        }
        marine_payload = {
            "node_id": node.node_id,
            "coastal": coastal,
            "wave_height_m": wave_height,
        }
        weather_records.append(
            {
                "node_id": node.node_id,
                "node_name": node.name,
                "province": node.province,
                "latitude": node.latitude,
                "longitude": node.longitude,
                "coastal": coastal,
                "observed_at": base_time.isoformat(),
                "temperature_c": temperature,
                "wind_speed_kmh": wind_speed,
                "wind_gusts_kmh": wind_gusts,
                "precipitation_mm": 0.0,
                "rain_mm": 0.0,
                "wave_height_m": wave_height,
                "wind_wave_height_m": (
                    round(wave_height * 0.6, 2) if wave_height is not None else None
                ),
                "swell_wave_height_m": (
                    round(wave_height * 0.8, 2) if wave_height is not None else None
                ),
                "wave_period_s": 5.6 if coastal else None,
                "raw_weather_json": _canonical_json(weather_payload),
                "raw_marine_json": _canonical_json(marine_payload),
            }
        )
    weather_sha = _sha256_text(_canonical_json(weather_records))
    weather_provenance = _provenance(
        source="Open-Meteo",
        source_url=_WEATHER_SOURCE_URL,
        snapshot_sha256=weather_sha,
        base_time=base_time,
    )
    weather_rows: list[Row] = []
    for record in weather_records:
        weather_rows.append(
            {
                **record,
                "observed_at": base_time,
                **weather_provenance,
            }
        )

    node_by_id = {node.node_id: node for node in nodes}
    osrm_records: list[dict[str, object]] = []
    for route_id, source_id, target_id, corridor in _OSRM_ROUTE_SPECS:
        source = node_by_id[source_id]
        target = node_by_id[target_id]
        direct_km = _haversine_km(
            source.latitude,
            source.longitude,
            target.latitude,
            target.longitude,
        )
        distance_km = round(direct_km * 1.22, 1)
        duration_hours = round(distance_km / 80.0 + 0.25, 2)
        geometry = {
            "type": "LineString",
            "coordinates": [
                [source.longitude, source.latitude],
                [target.longitude, target.latitude],
            ],
        }
        osrm_records.append(
            {
                "route_id": route_id,
                "source_node_id": source_id,
                "target_node_id": target_id,
                "corridor": corridor,
                "distance_km": distance_km,
                "duration_hours": duration_hours,
                "geometry_geojson": _canonical_json(geometry),
            }
        )
    osrm_sha = _sha256_text(_canonical_json(osrm_records))
    osrm_provenance = _provenance(
        source="OSRM",
        source_url=_OSRM_SOURCE_URL,
        snapshot_sha256=osrm_sha,
        base_time=base_time,
    )
    osrm_rows: list[Row] = [{**record, **osrm_provenance} for record in osrm_records]

    dgt_valid_xml = (
        '<situationRecord id="DGT-SNAP-001">'
        "<situationRecord><severity>high</severity>"
        "<pointCoordinates><latitude>40.423</latitude>"
        "<longitude>-3.561</longitude></pointCoordinates></situationRecord>"
        "</situationRecord>"
    )
    dgt_valid_xml_2 = (
        '<situationRecord id="DGT-SNAP-002">'
        "<situationRecord><severity>highest</severity>"
        "<pointCoordinates><latitude>39.654</latitude>"
        "<longitude>-0.228</longitude></pointCoordinates></situationRecord>"
        "</situationRecord>"
    )
    dgt_valid_raws = [dgt_valid_xml, dgt_valid_xml_2]
    dgt_snapshot_sha = _sha256_text(_canonical_json(dgt_valid_raws))
    dgt_rows: list[Row] = [
        _dgt_row(
            record_pk="DGT-SNAP-001",
            situation_id="DGT-SIT-001",
            raw_xml=dgt_valid_xml,
            snapshot_sha256=dgt_snapshot_sha,
            base_time=base_time,
        ),
        _dgt_row(
            record_pk="DGT-SNAP-002",
            situation_id="DGT-SIT-002",
            raw_xml=dgt_valid_xml_2,
            snapshot_sha256=dgt_snapshot_sha,
            base_time=base_time,
        ),
    ]

    grid_records: list[dict[str, object]] = []
    for hour in range(24):
        timestamp = base_time + timedelta(hours=hour)
        carbon_intensity = round(140.0 + (hour * 5) % 45, 2)
        price = round(80.0 + (hour * 3) % 28, 2)
        grid_records.append(
            {
                "timestamp_utc": timestamp.isoformat(),
                "carbon_date": timestamp.date().isoformat(),
                "carbon_intensity_gco2_kwh": carbon_intensity,
                "electricity_price_eur_mwh": price,
                "carbon_resolution_hours": 1,
                "price_interval_minutes": 15,
            }
        )
    grid_sha = _sha256_text(_canonical_json(grid_records))
    grid_provenance = _provenance(
        source="ree_redata",
        source_url=_REDATA_SOURCE_URL,
        snapshot_sha256=grid_sha,
        base_time=base_time,
    )
    grid_rows: list[Row] = []
    for record in grid_records:
        timestamp = datetime.fromisoformat(str(record["timestamp_utc"])).astimezone(UTC)
        carbon_date = date.fromisoformat(str(record["carbon_date"]))
        grid_rows.append(
            {
                **record,
                "timestamp_utc": timestamp,
                "carbon_date": carbon_date,
                **grid_provenance,
            }
        )

    return {
        "external_fuel_prices_raw": fuel_rows,
        "external_weather_raw": weather_rows,
        "external_osrm_routes_raw": osrm_rows,
        "external_dgt_incidents_raw": dgt_rows,
        "external_grid_carbon_raw": grid_rows,
    }


def _find_row(rows: list[Row], **criteria: object) -> Row:
    """Return the first row matching every criterion or fail loudly."""
    for row in rows:
        if all(row.get(key) == value for key, value in criteria.items()):
            return row
    raise ValueError(f"Could not find Bronze row matching {criteria!r}")


def _split_record_pk(record_pk: str) -> tuple[str, str]:
    """Split a composite ``node:sku`` or ``order:NULL_CUSTOMER`` record PK."""
    if ":" not in record_pk:
        raise ValueError(f"Composite record_pk expected, got {record_pk!r}")
    left, right = record_pk.split(":", 1)
    return left, right


_RULE_SOURCE_TABLES: dict[str, str] = {
    "negative_stock": "inventory",
    "duplicate_primary_key": "orders",
    "null_required_field": "orders",
    "invalid_enum_mode": "shipments",
    "negative_reserved": "inventory",
    "eta_before_depart": "shipments",
}


def _apply_corrupt_record(
    erp_rows: dict[str, list[Row]],
    *,
    source_table: str,
    record_pk: str,
    rejection_rule: str,
    corrupt_value: float | None,
    detail: str,
) -> None:
    """Apply one ground-truth corruption rule in place to copied ERP rows."""
    expected_table = _RULE_SOURCE_TABLES.get(rejection_rule)
    if expected_table is None:
        raise ValueError(
            f"Unsupported corrupt record rule {rejection_rule!r} for "
            f"{source_table}/{record_pk}"
        )
    if source_table != expected_table:
        raise ValueError(
            f"Rule {rejection_rule!r} expects source_table={expected_table!r}, "
            f"got {source_table!r} for {record_pk}"
        )
    orders = erp_rows["erp_orders_raw"]
    inventory = erp_rows["erp_inventory_raw"]
    shipments = erp_rows["erp_shipments_raw"]

    if rejection_rule == "negative_stock":
        node_id, sku_id = _split_record_pk(record_pk)
        row = _find_row(inventory, node_id=node_id, sku_id=sku_id)
        row["quantity_t"] = corrupt_value if corrupt_value is not None else -450.0
        return
    if rejection_rule == "duplicate_primary_key":
        original = _find_row(orders, order_id=record_pk)
        orders.append(dict(original))
        return
    if rejection_rule == "null_required_field":
        base_order_id, _ = _split_record_pk(record_pk)
        original = _find_row(orders, order_id=base_order_id)
        corrupted = dict(original)
        corrupted["order_id"] = record_pk
        corrupted["customer_id"] = None
        orders.append(corrupted)
        return
    if rejection_rule == "invalid_enum_mode":
        original = _find_row(shipments, shipment_id=record_pk)
        match = re.search(r"mode='([^']+)'", detail)
        if match is None:
            raise ValueError(
                f"invalid_enum_mode detail for {record_pk} lacks mode='...': {detail!r}"
            )
        # Append a corrupt duplicate so Silver quarantines the bad row without
        # destroying the clean shipment route needed by Gold analytics.
        corrupted = dict(original)
        corrupted["mode"] = match.group(1)
        shipments.append(corrupted)
        return
    if rejection_rule == "negative_reserved":
        node_id, sku_id = _split_record_pk(record_pk)
        row = _find_row(inventory, node_id=node_id, sku_id=sku_id)
        row["reserved_t"] = corrupt_value if corrupt_value is not None else -25.0
        return
    if rejection_rule == "eta_before_depart":
        original = _find_row(shipments, shipment_id=record_pk)
        depart_at = original.get("depart_at")
        if not isinstance(depart_at, datetime):
            raise TypeError(
                f"Shipment {record_pk} depart_at is not a datetime: {depart_at!r}"
            )
        corrupted = dict(original)
        corrupted["eta_at"] = depart_at - timedelta(hours=2)
        shipments.append(corrupted)
        return
    raise AssertionError(f"Unhandled corrupt record rule {rejection_rule!r}")


def _apply_schema_drift(
    telemetry_rows: list[Row],
    *,
    from_key: str,
    to_key: str,
    promoted_count: int,
) -> None:
    """Rename the JSON delay key in the first ``promoted_count`` events."""
    ordered = sorted(telemetry_rows, key=lambda row: str(row["event_id"]))
    if not 0 <= promoted_count <= len(ordered):
        raise ValueError(f"promoted_count={promoted_count} outside 0..{len(ordered)}")
    target_ids = {str(row["event_id"]) for row in ordered[:promoted_count]}
    for row in telemetry_rows:
        if str(row["event_id"]) not in target_ids:
            continue
        payload_raw = row.get("payload_json")
        if not isinstance(payload_raw, str):
            raise TypeError(f"telemetry payload_json must be str: {payload_raw!r}")
        payload = json.loads(payload_raw)
        if not isinstance(payload, dict) or from_key not in payload:
            raise ValueError(
                f"telemetry event {row['event_id']} lacks JSON key {from_key!r}"
            )
        payload[to_key] = payload.pop(from_key)
        row["payload_json"] = _canonical_json(payload)


def _malformed_dgt_xml(record_pk: str, rejection_rule: str) -> str:
    """Build raw DATEX II XML that fails the requested quarantine rule."""
    if "unclosed" in rejection_rule:
        return f'<situationRecord id="{record_pk}"><sit>'
    if "coordinates" in rejection_rule:
        return (
            f'<situationRecord id="{record_pk}">'
            "<situationRecord><severity>high</severity>"
            "<management><roadClosed>true</roadClosed></management>"
            "</situationRecord></situationRecord>"
        )
    raise ValueError(
        f"Unsupported malformed DGT XML rule {rejection_rule!r} for {record_pk}"
    )


def inject_bronze_dirt(
    erp_rows: Mapping[str, list[Row]],
    external_rows: Mapping[str, list[Row]],
    schema_faults: SchemaFaultLabel,
    *,
    dgt_snapshot_sha256: str | None = None,
) -> tuple[dict[str, list[Row]], dict[str, list[Row]], BronzeDirtyReport]:
    """Return deep-copied dirty ERP/external rows plus a dirty-injection report.

    Args:
        erp_rows: Clean ERP Bronze rows before injection.
        external_rows: Clean external-feed Bronze rows (v1 snapshot).
        schema_faults: Canonical S3 schema-fault label to apply in ``v2``.
        dgt_snapshot_sha256: Optional feed-level DGT snapshot digest to preserve
            for all DGT rows; when omitted the fixture digest is recomputed as
            before for deterministic test fixtures.
    """
    dirty_erp = {table: [dict(row) for row in rows] for table, rows in erp_rows.items()}
    dirty_external = {
        table: [dict(row) for row in rows] for table, rows in external_rows.items()
    }

    injected_corrupt: list[InjectedCorruptRow] = []
    for spec in schema_faults.corrupt_records:
        _apply_corrupt_record(
            dirty_erp,
            source_table=spec.source_table,
            record_pk=spec.record_pk,
            rejection_rule=spec.rejection_rule,
            corrupt_value=spec.corrupt_value,
            detail=spec.detail,
        )
        injected_corrupt.append(
            InjectedCorruptRow(
                source_table=spec.source_table,
                record_pk=spec.record_pk,
                rejection_rule=spec.rejection_rule,
                corrupt_value=spec.corrupt_value,
            )
        )

    _apply_schema_drift(
        dirty_erp["telemetry_events_raw"],
        from_key=schema_faults.schema_drift_from,
        to_key=schema_faults.schema_drift_to,
        promoted_count=schema_faults.schema_drift_valid_promoted_count,
    )

    injected_malformed: list[InjectedMalformedXmlRow] = []
    dgt_rows = dirty_external["external_dgt_incidents_raw"]
    if not dgt_rows:
        raise ValueError("DGT Bronze rows must exist before injecting malformed XML")
    base_time = dgt_rows[0]["fetched_at"]
    if not isinstance(base_time, datetime):
        raise TypeError(f"DGT fetched_at must be datetime, got {base_time!r}")
    malformed_payloads: list[tuple[str, str, str]] = []
    for xml_spec in schema_faults.malformed_dgt_xml_records:
        raw_xml = _malformed_dgt_xml(xml_spec.record_pk, xml_spec.rejection_rule)
        malformed_payloads.append(
            (xml_spec.record_pk, xml_spec.rejection_rule, raw_xml)
        )
        injected_malformed.append(
            InjectedMalformedXmlRow(
                record_pk=xml_spec.record_pk,
                rejection_rule=xml_spec.rejection_rule,
            )
        )
    if dgt_snapshot_sha256 is None:
        feed_raw_xmls = [str(row["raw_xml"]) for row in dgt_rows] + [
            raw_xml for _, _, raw_xml in malformed_payloads
        ]
        feed_snapshot_sha = _sha256_text(_canonical_json(feed_raw_xmls))
    else:
        feed_snapshot_sha = dgt_snapshot_sha256
    for row in dgt_rows:
        row["snapshot_sha256"] = feed_snapshot_sha
    provenance_row = dgt_rows[0]
    source = str(provenance_row.get("source") or _DGT_SOURCE)
    source_url = str(provenance_row.get("source_url") or _DGT_SOURCE_URL)
    requested_mode = str(provenance_row.get("requested_mode") or "snapshot")
    fetch_mode = str(provenance_row.get("fetch_mode") or "snapshot")
    degraded = bool(provenance_row.get("degraded") is True)
    for record_pk, _, raw_xml in malformed_payloads:
        dgt_rows.append(
            _dgt_row(
                record_pk=record_pk,
                situation_id=None,
                raw_xml=raw_xml,
                snapshot_sha256=feed_snapshot_sha,
                base_time=base_time,
                source=source,
                source_url=source_url,
                requested_mode=requested_mode,
                fetch_mode=fetch_mode,
                degraded=degraded,
            )
        )

    impact = schema_faults.counterfactual_impact
    report = BronzeDirtyReport(
        schema_drift_from=schema_faults.schema_drift_from,
        schema_drift_to=schema_faults.schema_drift_to,
        schema_drift_promoted_count=(schema_faults.schema_drift_valid_promoted_count),
        corrupt_rows=tuple(injected_corrupt),
        malformed_xml_rows=tuple(injected_malformed),
        expected_quarantined_total=(len(injected_corrupt) + len(injected_malformed)),
        phantom_shortfall_tonnes=impact.phantom_shortfall_tonnes,
        prevented_misallocation_eur=impact.prevented_misallocation_eur,
    )
    return dirty_erp, dirty_external, report


def _tables_for_version(
    erp_rows: Mapping[str, list[Row]],
    external_rows: Mapping[str, list[Row]],
) -> dict[str, pa.Table]:
    """Materialize all Bronze tables for one lakehouse snapshot version."""
    tables: dict[str, pa.Table] = {}
    for table_name in ERP_TABLES:
        tables[table_name] = _rows_to_table(
            erp_rows[table_name], BRONZE_SCHEMAS[table_name]
        )
    for table_name in EXTERNAL_TABLES:
        tables[table_name] = _rows_to_table(
            external_rows[table_name], BRONZE_SCHEMAS[table_name]
        )
    return tables


def build_bronze_history(
    bronze_dir: Path,
    *,
    dataset: SyntheticDataset | None = None,
    external_rows: Mapping[str, Sequence[Row]] | None = None,
    dgt_snapshot_sha256: str | None = None,
    overwrite: bool = False,
) -> BronzeHistoryResult:
    """Build Bronze raw tables and commit explicit v0, v1 and v2 Delta versions.

    All commits are written into a sibling staging directory and swapped into
    place only after every table reaches ``v2``. A failed or interrupted build
    therefore never leaves mixed table versions, and an existing lakehouse can
    be replaced intentionally with ``overwrite=True`` (CLI ``--force``).

    Args:
        bronze_dir: Target Bronze Delta directory.
        dataset: Optional generated dataset; defaults to ``generate_dataset()``.
        external_rows: Optional v1 external-feed rows keyed by Bronze table
            name (from the real cached snapshot connectors). When omitted the
            deterministic in-repo fixture rows are used.
        dgt_snapshot_sha256: Optional feed-level DGT snapshot digest to keep on
            every DGT row (v1 and v2) instead of recomputing a fixture digest.
        overwrite: Atomically replace an existing Bronze lakehouse.
    """
    target = Path(bronze_dir)
    if target.exists() and any(target.iterdir()) and not overwrite:
        raise FileExistsError(
            f"Bronze lakehouse already exists at {target}; pass overwrite=True "
            "or rerun the CLI with --force"
        )

    resolved = dataset if dataset is not None else generate_dataset()
    schema_faults = canonical_schema_faults(resolved)
    base_time = resolved.erp_baseline.base_time

    clean_erp = _clean_erp_rows(resolved)
    if external_rows is None:
        external_v1 = build_external_fixture_rows(base_time)
    else:
        missing_tables = sorted(set(EXTERNAL_TABLES) - set(external_rows))
        if missing_tables:
            msg = "Missing external Bronze tables: " + ", ".join(missing_tables)
            raise ValueError(msg)
        external_v1 = {
            table_name: [dict(row) for row in external_rows[table_name]]
            for table_name in EXTERNAL_TABLES
        }
    external_v0: dict[str, list[Row]] = {
        table_name: [] for table_name in EXTERNAL_TABLES
    }
    dirty_erp, dirty_external, report = inject_bronze_dirt(
        clean_erp,
        external_v1,
        schema_faults,
        dgt_snapshot_sha256=dgt_snapshot_sha256,
    )

    snapshots: dict[int, dict[str, pa.Table]] = {
        0: _tables_for_version(clean_erp, external_v0),
        1: _tables_for_version(clean_erp, external_v1),
        2: _tables_for_version(dirty_erp, dirty_external),
    }

    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.build-", dir=target.parent))
    try:
        staging_commits: list[DeltaCommit] = []
        row_counts: dict[int, dict[str, int]] = {}
        for version in (0, 1, 2):
            version_tables = snapshots[version]
            row_counts[version] = {
                name: version_tables[name].num_rows for name in sorted(version_tables)
            }
            staging_commits.extend(
                write_versioned_tables(
                    staging,
                    version_tables,
                    expected_version=version,
                )
            )

        backup: Path | None = None
        try:
            if target.exists():
                backup = Path(
                    tempfile.mkdtemp(
                        prefix=f".{target.name}.backup-", dir=target.parent
                    )
                )
                backup.rmdir()
                target.rename(backup)
            staging.rename(target)
        except Exception:
            if backup is not None and backup.exists() and not target.exists():
                backup.rename(target)
            raise
        if backup is not None:
            shutil.rmtree(backup)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    final_commits = tuple(
        DeltaCommit(
            table_name=commit.table_name,
            version=commit.version,
            table_path=str(target / commit.table_name),
            log_file=str(
                target / commit.table_name / "_delta_log" / Path(commit.log_file).name
            ),
            row_count=commit.row_count,
        )
        for commit in staging_commits
    )
    return BronzeHistoryResult(
        bronze_dir=target,
        commits=final_commits,
        dirty_report=report,
        row_counts=row_counts,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point building the versioned Bronze lakehouse."""
    parser = argparse.ArgumentParser(
        description="Build Bronze Delta tables with explicit v0 -> v1 -> v2 commits."
    )
    parser.add_argument(
        "--delta-root",
        type=Path,
        default=Path("data/delta"),
        help="Delta lake root; Bronze tables are written under <root>/bronze.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Atomically replace an existing Bronze lakehouse.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        result = build_bronze_history(
            args.delta_root / "bronze",
            overwrite=args.force,
        )
    except FileExistsError as exc:
        logger.error("%s", exc)
        return 1
    logger.info(
        "Built Bronze lakehouse at %s (%d commits, quarantined=%d)",
        result.bronze_dir,
        len(result.commits),
        result.dirty_report.expected_quarantined_total,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
