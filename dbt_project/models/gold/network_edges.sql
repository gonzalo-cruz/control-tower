-- Gold multimodal network edges enriched with real Iberian telemetry:
-- OSRM km/hours/GeoJSON, MITECO provincial diesel EUR/km, Open-Meteo marine
-- storm risk, DGT active corridor incidents, and REData grid carbon (D14/D16).

{% set storm_wave_threshold_m = 3.5 %}
{% set severe_wind_gust_kmh = 90.0 %}
{% set truck_liters_per_km = 0.28 %}
{% set rail_kwh_per_t_km = 0.2 %}

with base as (
    select
        cast(edge_id as varchar) as edge_id,
        cast(source_node_id as varchar) as source_node_id,
        cast(target_node_id as varchar) as target_node_id,
        cast(mode as varchar) as mode,
        cast(corridor as varchar) as corridor,
        cast(distance_km as double) as distance_km,
        cast(transit_hours as double) as transit_hours,
        cast(capacity_t_per_day as double) as capacity_t_per_day,
        cast(cost_eur_per_tonne as double) as cost_eur_per_tonne,
        cast(co2_kg_per_tonne as double) as co2_kg_per_tonne,
        try_cast(min_lot_tonnes as double) as min_lot_tonnes
    from {{ ref('ref_network_edges') }}
),

nodes as (
    select
        cast(node_id as varchar) as node_id,
        cast(province_id as varchar) as province_id
    from {{ ref('ref_network_nodes') }}
),

osrm_ranked as (
    select
        *,
        row_number() over (
            partition by source_node_id, target_node_id
            order by fetched_at desc, route_id asc
        ) as row_num
    from {{ ref('stg_external_osrm_routes') }}
),

osrm as (
    select
        source_node_id,
        target_node_id,
        route_id as osrm_route_id,
        distance_km as osrm_distance_km,
        duration_hours as osrm_duration_hours,
        corridor as osrm_corridor,
        geometry_geojson,
        snapshot_sha256 as osrm_snapshot_sha256
    from osrm_ranked
    where row_num = 1
),

fuel as (
    select
        province_id,
        price_eur_per_l as fuel_price_eur_per_l,
        snapshot_sha256 as fuel_snapshot_sha256,
        fetched_at as fuel_fetched_at,
        province_name as fuel_province_name
    from {{ ref('fuel_prices') }}
    where product_id = '4' or lower(product_name) like '%gas%leo a%'
),

fuel_default as (
    -- Portuguese hubs have no MITECO price (Spanish-only public feed); use the
    -- Spanish national average as an explicit Iberian fallback so every lane
    -- carries a deterministic diesel cost.
    select
        avg(price_eur_per_l) as default_fuel_price_eur_per_l,
        max(snapshot_sha256) as default_fuel_snapshot_sha256,
        max(fetched_at) as default_fuel_fetched_at
    from {{ ref('fuel_prices') }}
    where product_id = '4' or lower(product_name) like '%gas%leo a%'
),

weather as (
    select
        node_id,
        temperature_c,
        wind_speed_kmh,
        wind_gusts_kmh,
        precipitation_mm,
        wave_height_m,
        observed_at as weather_observed_at,
        snapshot_sha256 as weather_snapshot_sha256
    from {{ ref('weather_conditions') }}
),

grid as (
    select
        avg(carbon_intensity_gco2_kwh) as grid_carbon_gco2_kwh,
        avg(electricity_price_eur_mwh) as electricity_price_eur_mwh,
        max(snapshot_sha256) as grid_snapshot_sha256,
        max(fetched_at) as grid_fetched_at
    from {{ ref('grid_carbon') }}
),

dgt_by_corridor as (
    select
        corridor_id,
        count(*) as active_dgt_incidents,
        sum(case when is_closure then 1 else 0 end) as dgt_closure_count,
        sum(case when is_full_closure then 1 else 0 end) as dgt_full_closure_count,
        sum(case when force_majeure_eligible then 1 else 0 end)
            as dgt_force_majeure_count,
        max(snapshot_sha256) as dgt_snapshot_sha256
    from (
        select
            i.*,
            i.telemetry_sha256 as snapshot_sha256
        from {{ ref('dgt_incidents') }} as i
    ) as incidents
    group by corridor_id
),

enriched as (
    select
        b.*,
        coalesce(o.osrm_distance_km, b.distance_km) as effective_distance_km,
        coalesce(o.osrm_duration_hours, b.transit_hours) as effective_transit_hours,
        o.osrm_route_id,
        o.osrm_distance_km,
        o.osrm_duration_hours,
        o.osrm_corridor,
        o.geometry_geojson,
        o.osrm_snapshot_sha256,
        n.province_id as fuel_province_id,
        coalesce(f.fuel_province_name, 'Iberia-ES-average') as fuel_province_name,
        coalesce(
            f.fuel_price_eur_per_l,
            fd.default_fuel_price_eur_per_l
        ) as fuel_price_eur_per_l,
        coalesce(
            f.fuel_snapshot_sha256,
            fd.default_fuel_snapshot_sha256
        ) as fuel_snapshot_sha256,
        coalesce(f.fuel_fetched_at, fd.default_fuel_fetched_at) as fuel_fetched_at,
        case
            when b.mode = 'TRUCK'
                then coalesce(
                    f.fuel_price_eur_per_l,
                    fd.default_fuel_price_eur_per_l
                ) * {{ truck_liters_per_km }}
        end as diesel_eur_per_km,
        w.temperature_c,
        w.wind_speed_kmh,
        w.wind_gusts_kmh,
        w.precipitation_mm,
        w.wave_height_m,
        w.weather_observed_at,
        w.weather_snapshot_sha256,
        g.grid_carbon_gco2_kwh,
        g.electricity_price_eur_mwh,
        g.grid_snapshot_sha256,
        g.grid_fetched_at,
        (
            coalesce(w.wave_height_m, 0.0) >= {{ storm_wave_threshold_m }}
            or coalesce(w.wind_gusts_kmh, 0.0) >= {{ severe_wind_gust_kmh }}
        ) as weather_severe,
        t.active_dgt_incidents,
        t.dgt_closure_count,
        t.dgt_full_closure_count,
        t.dgt_force_majeure_count,
        t.dgt_snapshot_sha256
    from base as b
    left join nodes as n
        on b.source_node_id = n.node_id
    left join osrm as o
        on b.source_node_id = o.source_node_id
        and b.target_node_id = o.target_node_id
        and b.mode = 'TRUCK'
    left join fuel as f
        on n.province_id = f.province_id
    cross join fuel_default as fd
    left join weather as w
        on b.source_node_id = w.node_id
    cross join grid as g
    left join lateral (
        select
            coalesce(sum(d.active_dgt_incidents), 0) as active_dgt_incidents,
            coalesce(sum(d.dgt_closure_count), 0) as dgt_closure_count,
            coalesce(sum(d.dgt_full_closure_count), 0) as dgt_full_closure_count,
            coalesce(sum(d.dgt_force_majeure_count), 0) as dgt_force_majeure_count,
            max(d.dgt_snapshot_sha256) as dgt_snapshot_sha256
        from dgt_by_corridor as d
        where list_contains(string_split(b.corridor, '/'), d.corridor_id)
    ) as t on true
)

select
    edge_id,
    source_node_id,
    target_node_id,
    mode,
    corridor,
    distance_km,
    transit_hours,
    capacity_t_per_day,
    cost_eur_per_tonne,
    co2_kg_per_tonne,
    min_lot_tonnes,
    effective_distance_km,
    effective_transit_hours,
    osrm_route_id,
    osrm_distance_km,
    osrm_duration_hours,
    osrm_corridor,
    geometry_geojson,
    osrm_snapshot_sha256,
    fuel_province_id,
    fuel_province_name,
    fuel_price_eur_per_l,
    diesel_eur_per_km,
    fuel_snapshot_sha256,
    fuel_fetched_at,
    temperature_c,
    wind_speed_kmh,
    wind_gusts_kmh,
    precipitation_mm,
    wave_height_m,
    weather_observed_at,
    weather_snapshot_sha256,
    weather_severe,
    (
        mode = 'SEA' and weather_severe
    ) as sea_lane_closed,
    (
        mode <> 'SEA' or not weather_severe
    ) as lane_operational,
    grid_carbon_gco2_kwh,
    electricity_price_eur_mwh,
    grid_snapshot_sha256,
    grid_fetched_at,
    grid_carbon_gco2_kwh * {{ rail_kwh_per_t_km }} as rail_gco2_per_t_km,
    case
        when mode = 'RAIL' then
            effective_distance_km * (grid_carbon_gco2_kwh * {{ rail_kwh_per_t_km }}) / 1000.0
        else
            effective_distance_km * (co2_kg_per_tonne / nullif(distance_km, 0))
    end as co2_kg_per_tonne_enriched,
    active_dgt_incidents,
    dgt_closure_count,
    dgt_full_closure_count,
    dgt_force_majeure_count,
    dgt_closure_count > 0 as corridor_disrupted,
    dgt_snapshot_sha256
from enriched
