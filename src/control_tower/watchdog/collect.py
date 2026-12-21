"""Deterministic observation collection for the Proactive Watchdog (D23).

Reads the five public Iberian feeds through their normalizing connectors
(snapshot mode by default, live mode with SHA-256 snapshot fallback) and the
PostgreSQL ``erp.*`` tables, producing bounded typed observations.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from control_tower.config import Settings
from control_tower.db.postgres import connect
from control_tower.domain.watchdog import (
    WatchdogObservation,
    canonical_json_sha256,
)
from control_tower.external.dgt_datex2 import DgtTrafficClient
from control_tower.external.miteco import MitecoFuelClient
from control_tower.external.open_meteo import OpenMeteoClient
from control_tower.external.osrm import OsrmRouteClient
from control_tower.external.ree_redata import ReeRedataClient

FeedsMode = Literal["live", "snapshot"]


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _collect_feed_observations(
    *,
    snapshot_dir: Path,
    mode: FeedsMode,
) -> list[WatchdogObservation]:
    """Collect one or more bounded observations from each of the five feeds."""
    observations: list[WatchdogObservation] = []

    fuel_snapshot = MitecoFuelClient(snapshot_dir=snapshot_dir).fetch(mode)
    if fuel_snapshot.records:
        peak_fuel = max(
            fuel_snapshot.records,
            key=lambda item: (item.price_eur_per_l, item.province_id),
        )
        observations.append(
            WatchdogObservation(
                source=fuel_snapshot.feed,
                entity_id=peak_fuel.province_id,
                metric="fuel_price_eur_per_l",
                value=round(float(peak_fuel.price_eur_per_l), 4),
                unit="EUR/L",
                observed_at=_normalize_utc(fuel_snapshot.fetched_at),
                telemetry_sha256=fuel_snapshot.snapshot_sha256,
                details={
                    "province_name": peak_fuel.province_name,
                    "product_id": peak_fuel.product_id,
                    "product_name": peak_fuel.product_name,
                    "station_count": str(peak_fuel.station_count),
                    "mode": fuel_snapshot.mode,
                },
            )
        )

    weather_snapshot = OpenMeteoClient(snapshot_dir=snapshot_dir).fetch(mode)
    wave_candidates = [
        (float(record.wave_height_m), record)
        for record in weather_snapshot.records
        if record.wave_height_m is not None
    ]
    if wave_candidates:
        peak_wave_value, peak_wave = max(
            wave_candidates,
            key=lambda item: (item[0], item[1].node_id),
        )
        observations.append(
            WatchdogObservation(
                source=weather_snapshot.feed,
                entity_id=peak_wave.node_id,
                metric="max_wave_height_m",
                value=round(peak_wave_value, 4),
                unit="m",
                observed_at=_normalize_utc(weather_snapshot.fetched_at),
                telemetry_sha256=weather_snapshot.snapshot_sha256,
                details={
                    "node_name": peak_wave.node_name,
                    "coastal": str(peak_wave.coastal).lower(),
                    "mode": weather_snapshot.mode,
                },
            )
        )
    gust_candidates = [
        (float(record.wind_gusts_kmh), record)
        for record in weather_snapshot.records
        if record.wind_gusts_kmh is not None
    ]
    if gust_candidates:
        peak_gust_value, peak_gust = max(
            gust_candidates,
            key=lambda item: (item[0], item[1].node_id),
        )
        observations.append(
            WatchdogObservation(
                source=weather_snapshot.feed,
                entity_id=peak_gust.node_id,
                metric="max_wind_gust_kmh",
                value=round(peak_gust_value, 4),
                unit="km/h",
                observed_at=_normalize_utc(weather_snapshot.fetched_at),
                telemetry_sha256=weather_snapshot.snapshot_sha256,
                details={
                    "node_name": peak_gust.node_name,
                    "coastal": str(peak_gust.coastal).lower(),
                    "mode": weather_snapshot.mode,
                },
            )
        )

    osrm_snapshot = OsrmRouteClient(snapshot_dir=snapshot_dir).fetch(mode)
    if osrm_snapshot.records:
        slowest_route = max(
            osrm_snapshot.records,
            key=lambda route: (route.duration_hours, route.route_id),
        )
        observations.append(
            WatchdogObservation(
                source=osrm_snapshot.feed,
                entity_id=slowest_route.route_id,
                metric="max_route_duration_hours",
                value=round(float(slowest_route.duration_hours), 4),
                unit="h",
                observed_at=_normalize_utc(osrm_snapshot.fetched_at),
                telemetry_sha256=osrm_snapshot.snapshot_sha256,
                details={
                    "corridor": slowest_route.corridor,
                    "distance_km": f"{slowest_route.distance_km:.2f}",
                    "mode": osrm_snapshot.mode,
                },
            )
        )

    dgt_snapshot = DgtTrafficClient(snapshot_dir=snapshot_dir).fetch(mode)
    fm_incidents = dgt_snapshot.force_majeure_incidents
    dgt_observed_at = (
        _normalize_utc(dgt_snapshot.publication_time)
        if dgt_snapshot.publication_time is not None
        else _normalize_utc(dgt_snapshot.fetched_at)
    )
    observations.append(
        WatchdogObservation(
            source=dgt_snapshot.feed,
            entity_id="iberia-network",
            metric="force_majeure_closures",
            value=float(len(fm_incidents)),
            unit="closures",
            observed_at=dgt_observed_at,
            telemetry_sha256=dgt_snapshot.snapshot_sha256,
            details={
                "total_incidents": str(len(dgt_snapshot.incidents)),
                "force_majeure_count": str(len(fm_incidents)),
                "quarantined_records": str(len(dgt_snapshot.quarantine_records)),
                "mode": dgt_snapshot.mode,
            },
        )
    )

    grid_snapshot = ReeRedataClient(snapshot_dir=snapshot_dir).fetch(mode)
    if grid_snapshot.records:
        peak_carbon = max(
            grid_snapshot.records,
            key=lambda record: (
                record.carbon_intensity_gco2_kwh,
                record.timestamp_utc,
            ),
        )
        observations.append(
            WatchdogObservation(
                source=grid_snapshot.feed,
                entity_id="grid-peninsula",
                metric="max_carbon_intensity_gco2_kwh",
                value=round(float(peak_carbon.carbon_intensity_gco2_kwh), 4),
                unit="gCO2/kWh",
                observed_at=_normalize_utc(grid_snapshot.fetched_at),
                telemetry_sha256=grid_snapshot.snapshot_sha256,
                details={
                    "series_timestamp_utc": peak_carbon.timestamp_utc.isoformat(),
                    "mode": grid_snapshot.mode,
                },
            )
        )
        peak_price = max(
            grid_snapshot.records,
            key=lambda record: (
                record.electricity_price_eur_mwh,
                record.timestamp_utc,
            ),
        )
        observations.append(
            WatchdogObservation(
                source=grid_snapshot.feed,
                entity_id="grid-peninsula",
                metric="max_electricity_price_eur_mwh",
                value=round(float(peak_price.electricity_price_eur_mwh), 4),
                unit="EUR/MWh",
                observed_at=_normalize_utc(grid_snapshot.fetched_at),
                telemetry_sha256=grid_snapshot.snapshot_sha256,
                details={
                    "series_timestamp_utc": peak_price.timestamp_utc.isoformat(),
                    "mode": grid_snapshot.mode,
                },
            )
        )

    return observations


def _collect_erp_observations(
    *,
    database_url: str,
    now: datetime,
) -> list[WatchdogObservation]:
    """Collect bounded ``erp.inventory`` and ``erp.orders`` observations."""
    observations: list[WatchdogObservation] = []
    scan_time = _normalize_utc(now)
    with connect(database_url) as conn:
        inventory_rows = conn.execute(
            "SELECT node_id, sku_id, quantity_t, reserved_t "
            "FROM erp.inventory "
            "ORDER BY node_id, sku_id"
        ).fetchall()
        order_rows = conn.execute(
            "SELECT order_id, due_at, status "
            "FROM erp.orders "
            "WHERE status = 'OPEN' "
            "ORDER BY order_id"
        ).fetchall()

    inventory_payload: list[list[Any]] = [
        [
            str(row[0]),
            str(row[1]),
            format(float(row[2]), ".6f"),
            format(float(row[3]), ".6f"),
        ]
        for row in inventory_rows
    ]
    if inventory_rows:
        min_index, min_row = min(
            enumerate(inventory_rows),
            key=lambda item: (
                float(item[1][2]) - float(item[1][3]),
                str(item[1][0]),
                str(item[1][1]),
            ),
        )
        node_id = str(min_row[0])
        sku_id = str(min_row[1])
        available = float(min_row[2]) - float(min_row[3])
        observations.append(
            WatchdogObservation(
                source="erp.inventory",
                entity_id="erp-network",
                metric="min_available_tonnes",
                value=round(available, 4),
                unit="t",
                observed_at=scan_time,
                telemetry_sha256=canonical_json_sha256(inventory_payload),
                details={
                    "node_id": node_id,
                    "sku_id": sku_id,
                    "row_index": str(min_index),
                    "rows": str(len(inventory_rows)),
                },
            )
        )

    order_payload: list[list[Any]] = [
        [
            str(row[0]),
            _normalize_utc(row[1]).isoformat(),
            str(row[2]),
        ]
        for row in order_rows
    ]
    overdue = [row for row in order_rows if _normalize_utc(row[1]) < scan_time]
    observations.append(
        WatchdogObservation(
            source="erp.orders",
            entity_id="erp-network",
            metric="overdue_open_orders",
            value=float(len(overdue)),
            unit="orders",
            observed_at=scan_time,
            telemetry_sha256=canonical_json_sha256(order_payload),
            details={
                "open_orders": str(len(order_rows)),
                "overdue_orders": str(len(overdue)),
                "reference_time": scan_time.isoformat(),
            },
        )
    )
    return observations


def collect_watchdog_observations(
    settings: Settings,
    *,
    database_url: str,
    snapshot_dir: Path,
    now: datetime,
) -> tuple[WatchdogObservation, ...]:
    """Collect all watchdog observations in deterministic source order."""
    mode: FeedsMode = settings.external_feeds_mode
    observations: list[WatchdogObservation] = []
    observations.extend(
        _collect_feed_observations(snapshot_dir=snapshot_dir, mode=mode)
    )
    observations.extend(_collect_erp_observations(database_url=database_url, now=now))
    return tuple(
        sorted(
            observations,
            key=lambda item: (item.source, item.metric, item.entity_id),
        )
    )


__all__ = [
    "FeedsMode",
    "collect_watchdog_observations",
]
