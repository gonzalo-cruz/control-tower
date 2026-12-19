-- Lakehouse health metrics spanning D2 (Delta Time Travel / Medallion),
-- D14 (5 real feed provenance/freshness) and D16 (diesel/grid carbon).

{% set bronze_tables = [
    'erp_orders_raw',
    'erp_inventory_raw',
    'erp_shipments_raw',
    'telemetry_events_raw',
    'contracts_manifest_raw',
    'external_fuel_prices_raw',
    'external_weather_raw',
    'external_osrm_routes_raw',
    'external_dgt_incidents_raw',
    'external_grid_carbon_raw'
] %}
{% set bronze_dir = env_var('BRONZE_DELTA_DIR', '../data/delta/bronze') %}

with delta_logs as (
    select
        regexp_extract(filename, '/([^/]+)/_delta_log/([0-9]+)\.json$', 1) as table_name,
        cast(
            regexp_extract(filename, '/([^/]+)/_delta_log/([0-9]+)\.json$', 2)
            as integer
        ) as version
    from read_text('{{ bronze_dir }}/*/_delta_log/*.json')
),

delta_summary as (
    select
        table_name,
        count(*) as delta_commit_count,
        max(version) as delta_latest_version
    from delta_logs
    group by table_name
),

bronze_counts as (
    {% for table_name in bronze_tables %}
    select
        '{{ table_name }}' as table_name,
        count(*) as bronze_row_count
    from {{ source('bronze', table_name) }}
    {% if not loop.last %}
    union all
    {% endif %}
    {% endfor %}
),

bronze_metrics as (
    select
        'D2_DELTA_TIME_TRAVEL' as metric_group,
        'bronze_delta_latest_version' as metric_name,
        c.table_name as dimension,
        cast(coalesce(d.delta_latest_version, -1) as double) as metric_value,
        'version' as metric_unit,
        case when d.delta_latest_version is not null then 'ok' else 'missing' end
            as metric_status,
        'commits=' || cast(coalesce(d.delta_commit_count, 0) as varchar) as details
    from bronze_counts as c
    left join delta_summary as d
        on c.table_name = d.table_name

    union all

    select
        'D2_DELTA_TIME_TRAVEL',
        'bronze_delta_commit_count',
        c.table_name,
        cast(coalesce(d.delta_commit_count, 0) as double),
        'commits',
        case when d.delta_commit_count > 0 then 'ok' else 'missing' end,
        'latest_version=' || cast(coalesce(d.delta_latest_version, -1) as varchar)
    from bronze_counts as c
    left join delta_summary as d
        on c.table_name = d.table_name

    union all

    select
        'D2_DELTA_TIME_TRAVEL',
        'bronze_row_count',
        c.table_name,
        cast(c.bronze_row_count as double),
        'rows',
        'ok',
        null
    from bronze_counts as c
),

quarantine_summary as (
    select
        count(*) as quarantine_total_records,
        sum(case when source_table in ('orders', 'inventory', 'shipments')
            then 1 else 0 end) as quarantine_corrupt_erp_records,
        sum(case when source_table = 'external_dgt_incidents_raw'
            then 1 else 0 end) as quarantine_malformed_dgt_xml
    from {{ ref('quarantine_records') }}
),

quarantine_metrics as (
    select
        'D2_DELTA_TIME_TRAVEL' as metric_group,
        'silver_quarantine_records_total' as metric_name,
        'global' as dimension,
        cast(quarantine_total_records as double) as metric_value,
        'records' as metric_unit,
        'ok' as metric_status,
        'corrupt_erp=' || cast(quarantine_corrupt_erp_records as varchar)
            || ';malformed_dgt_xml='
            || cast(quarantine_malformed_dgt_xml as varchar) as details
    from quarantine_summary

    union all

    select
        'D2_DELTA_TIME_TRAVEL',
        'quarantine_corrupt_erp_records',
        'global',
        cast(quarantine_corrupt_erp_records as double),
        'records',
        'ok',
        null
    from quarantine_summary

    union all

    select
        'D2_DELTA_TIME_TRAVEL',
        'quarantine_malformed_dgt_xml',
        'global',
        cast(quarantine_malformed_dgt_xml as double),
        'records',
        'ok',
        null
    from quarantine_summary
),

feed_metrics as (
    select
        'miteco_fuel_prices' as feed_name,
        cast(count(*) as double) as row_count,
        max(fetched_at) as latest_fetched_at,
        max(ingested_at) as latest_ingested_at,
        cast(sum(case when degraded then 1 else 0 end) as double) as degraded_rows,
        cast(count(distinct snapshot_sha256) as double) as snapshot_hash_count,
        cast(sum(case when fetch_mode = 'snapshot' then 1 else 0 end) as double)
            as snapshot_rows
    from {{ ref('fuel_prices') }}

    union all

    select
        'open_meteo_weather',
        cast(count(*) as double),
        max(fetched_at),
        max(ingested_at),
        cast(sum(case when degraded then 1 else 0 end) as double),
        cast(count(distinct snapshot_sha256) as double),
        cast(sum(case when fetch_mode = 'snapshot' then 1 else 0 end) as double)
    from {{ ref('weather_conditions') }}

    union all

    select
        'osrm_routes',
        cast(count(*) as double),
        max(fetched_at),
        max(ingested_at),
        cast(sum(case when degraded then 1 else 0 end) as double),
        cast(count(distinct snapshot_sha256) as double),
        cast(sum(case when fetch_mode = 'snapshot' then 1 else 0 end) as double)
    from {{ ref('stg_external_osrm_routes') }}

    union all

    select
        'dgt_datex2',
        cast(count(*) as double),
        max(fetched_at),
        max(ingested_at),
        cast(0 as double),
        cast(count(distinct telemetry_sha256) as double),
        cast(count(*) as double)
    from {{ ref('dgt_incidents') }}

    union all

    select
        'ree_redata_grid',
        cast(count(*) as double),
        max(fetched_at),
        max(ingested_at),
        cast(sum(case when degraded then 1 else 0 end) as double),
        cast(count(distinct snapshot_sha256) as double),
        cast(sum(case when fetch_mode = 'snapshot' then 1 else 0 end) as double)
    from {{ ref('grid_carbon') }}
),

feed_health_metrics as (
    select
        'D14_FEED_PROVENANCE' as metric_group,
        'feed_row_count' as metric_name,
        feed_name as dimension,
        row_count as metric_value,
        'rows' as metric_unit,
        case
            when row_count = 0 then 'missing'
            when degraded_rows > 0 then 'degraded'
            else 'ok'
        end as metric_status,
        'sha256_distinct=' || cast(snapshot_hash_count as integer) as details
    from feed_metrics

    union all

    select
        'D14_FEED_PROVENANCE',
        'feed_snapshot_hash_count',
        feed_name,
        snapshot_hash_count,
        'hashes',
        case when snapshot_hash_count > 0 then 'ok' else 'missing' end,
        'snapshot_rows=' || cast(snapshot_rows as integer)
    from feed_metrics

    union all

    select
        'D14_FEED_PROVENANCE',
        'feed_degraded_rows',
        feed_name,
        degraded_rows,
        'rows',
        case when degraded_rows = 0 then 'ok' else 'degraded' end,
        null
    from feed_metrics

    union all

    select
        'D14_FEED_PROVENANCE',
        'feed_ingestion_lag_hours',
        feed_name,
        coalesce(
            round(
                datediff('minute', latest_fetched_at, latest_ingested_at) / 60.0,
                2
            ),
            0.0
        ),
        'hours',
        'ok',
        'latest_fetched_at=' || cast(latest_fetched_at as varchar)
    from feed_metrics
),

edge_summary as (
    select
        count(*) as total_network_edges,
        sum(case when geometry_geojson is not null then 1 else 0 end)
            as edges_with_osrm_geometry,
        sum(case when fuel_price_eur_per_l is not null then 1 else 0 end)
            as edges_with_fuel_price,
        sum(case when temperature_c is not null then 1 else 0 end)
            as edges_with_weather,
        sum(case when grid_carbon_gco2_kwh is not null then 1 else 0 end)
            as edges_with_grid_carbon,
        sum(case when sea_lane_closed then 1 else 0 end) as closed_sea_lanes,
        sum(case when corridor_disrupted then 1 else 0 end)
            as edges_with_corridor_disruption,
        avg(case when mode = 'TRUCK'
            then co2_kg_per_tonne_enriched / nullif(effective_distance_km, 0)
        end) as truck_co2_kg_per_t_km,
        avg(case when mode = 'RAIL'
            then co2_kg_per_tonne_enriched / nullif(effective_distance_km, 0)
        end) as rail_co2_kg_per_t_km
    from {{ ref('network_edges') }}
),

carbon_summary as (
    select
        avg(fuel_price_eur_per_l) as avg_fuel_price_eur_per_l,
        avg(grid_carbon_gco2_kwh) as avg_grid_carbon_gco2_kwh,
        avg(electricity_price_eur_mwh) as avg_electricity_price_eur_mwh
    from {{ ref('network_edges') }}
),

dgt_force_majeure as (
    select
        count(*) filter (where force_majeure_eligible) as force_majeure_incidents,
        count(*) as active_incidents
    from {{ ref('dgt_incidents') }}
),

carbon_metrics as (
    select
        'D16_SCOPE3_CARBON' as metric_group,
        'avg_fuel_price_eur_per_l' as metric_name,
        'network' as dimension,
        coalesce(c.avg_fuel_price_eur_per_l, 0.0) as metric_value,
        'EUR/L' as metric_unit,
        'ok' as metric_status,
        null as details
    from carbon_summary as c

    union all

    select
        'D16_SCOPE3_CARBON',
        'avg_grid_carbon_gco2_kwh',
        'network',
        coalesce(c.avg_grid_carbon_gco2_kwh, 0.0),
        'gCO2/kWh',
        'ok',
        null
    from carbon_summary as c

    union all

    select
        'D16_SCOPE3_CARBON',
        'avg_electricity_price_eur_mwh',
        'network',
        coalesce(c.avg_electricity_price_eur_mwh, 0.0),
        'EUR/MWh',
        'ok',
        null
    from carbon_summary as c

    union all

    select
        'D16_SCOPE3_CARBON',
        'truck_co2_kg_per_t_km',
        'network',
        coalesce(e.truck_co2_kg_per_t_km, 0.0),
        'kgCO2/t-km',
        'ok',
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'rail_co2_kg_per_t_km',
        'network',
        coalesce(e.rail_co2_kg_per_t_km, 0.0),
        'kgCO2/t-km',
        'ok',
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'rail_vs_truck_carbon_ratio',
        'network',
        case
            when e.truck_co2_kg_per_t_km > 0
                then e.rail_co2_kg_per_t_km / e.truck_co2_kg_per_t_km
            else 0.0
        end,
        'ratio',
        'ok',
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'gold_total_network_edges',
        'network',
        cast(e.total_network_edges as double),
        'edges',
        'ok',
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'edges_with_osrm_geometry',
        'network',
        cast(e.edges_with_osrm_geometry as double),
        'edges',
        case when e.edges_with_osrm_geometry > 0 then 'ok' else 'missing' end,
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'edges_with_fuel_price',
        'network',
        cast(e.edges_with_fuel_price as double),
        'edges',
        case when e.edges_with_fuel_price > 0 then 'ok' else 'missing' end,
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'edges_with_weather',
        'network',
        cast(e.edges_with_weather as double),
        'edges',
        case when e.edges_with_weather > 0 then 'ok' else 'missing' end,
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'edges_with_grid_carbon',
        'network',
        cast(e.edges_with_grid_carbon as double),
        'edges',
        case when e.edges_with_grid_carbon > 0 then 'ok' else 'missing' end,
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'closed_sea_lanes',
        'network',
        cast(e.closed_sea_lanes as double),
        'edges',
        'ok',
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'edges_with_corridor_disruption',
        'network',
        cast(e.edges_with_corridor_disruption as double),
        'edges',
        'ok',
        null
    from edge_summary as e

    union all

    select
        'D16_SCOPE3_CARBON',
        'active_dgt_incidents',
        'network',
        cast(d.active_incidents as double),
        'incidents',
        'ok',
        null
    from dgt_force_majeure as d

    union all

    select
        'D16_SCOPE3_CARBON',
        'force_majeure_eligible_incidents',
        'network',
        cast(d.force_majeure_incidents as double),
        'incidents',
        'ok',
        null
    from dgt_force_majeure as d
),

all_metrics as (
    select * from bronze_metrics
    union all
    select * from quarantine_metrics
    union all
    select * from feed_health_metrics
    union all
    select * from carbon_metrics
),

evaluated as (
    select max(fetched_at) as evaluated_at
    from {{ ref('grid_carbon') }}
)

select
    m.metric_group,
    m.metric_name,
    m.dimension,
    m.metric_value,
    m.metric_unit,
    m.metric_status,
    m.details,
    e.evaluated_at
from all_metrics as m
cross join evaluated as e
