-- Typed OSRM road routing geometry, distance and duration.

select
    cast(route_id as varchar) as route_id,
    cast(source_node_id as varchar) as source_node_id,
    cast(target_node_id as varchar) as target_node_id,
    cast(corridor as varchar) as corridor,
    cast(distance_km as double) as distance_km,
    cast(duration_hours as double) as duration_hours,
    cast(geometry_geojson as varchar) as geometry_geojson,
    cast(source as varchar) as source,
    cast(source_url as varchar) as source_url,
    cast(requested_mode as varchar) as requested_mode,
    cast(fetch_mode as varchar) as fetch_mode,
    cast(degraded as boolean) as degraded,
    cast(snapshot_sha256 as varchar) as snapshot_sha256,
    cast(fetched_at as timestamptz) as fetched_at,
    cast(ingested_at as timestamptz) as ingested_at
from {{ source('bronze', 'external_osrm_routes_raw') }}
