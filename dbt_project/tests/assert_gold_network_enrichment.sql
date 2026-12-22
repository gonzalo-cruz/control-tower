-- Guardrail: Gold network edges must be enriched by all five real feeds.

with edges as (
    select * from {{ ref('network_edges') }}
)

select
    'edge_count_mismatch' as violation,
    cast(count(*) as varchar) as detail
from edges
having count(*) <> 139

union all

select
    'truck_missing_diesel',
    cast(count(*) as varchar)
from edges
where mode = 'TRUCK'
    and diesel_eur_per_km is null
having count(*) > 0

union all

select
    'truck_diesel_mismatch',
    cast(count(*) as varchar)
from edges
where mode = 'TRUCK'
    and abs(diesel_eur_per_km - fuel_price_eur_per_l * 0.28) > 0.0001
having count(*) > 0

union all

select
    'missing_fuel_price',
    cast(count(*) as varchar)
from edges
where fuel_price_eur_per_l is null
having count(*) > 0

union all

select
    'missing_weather',
    cast(count(*) as varchar)
from edges
where temperature_c is null
having count(*) > 0

union all

select
    'missing_grid_carbon',
    cast(count(*) as varchar)
from edges
where grid_carbon_gco2_kwh is null
    or rail_gco2_per_t_km is null
having count(*) > 0

union all

select
    'osrm_coverage_low',
    cast(count(*) as varchar)
from edges
where geometry_geojson is not null
having count(*) < 45

union all

select
    'osrm_applied_to_non_truck',
    edge_id
from edges
where mode <> 'TRUCK'
    and geometry_geojson is not null

union all

select
    'rail_carbon_mismatch',
    edge_id
from edges
where mode = 'RAIL'
    and abs(
        co2_kg_per_tonne_enriched
        - effective_distance_km * rail_gco2_per_t_km / 1000.0
    ) > 0.01

union all

select
    'sea_closed_without_storm',
    edge_id
from edges
where mode = 'SEA'
    and sea_lane_closed
    and not weather_severe
