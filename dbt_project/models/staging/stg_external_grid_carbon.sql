-- Typed REData grid carbon intensity (gCO2/kWh) and spot electricity price.

select
    cast(timestamp_utc as timestamptz) as timestamp_utc,
    cast(carbon_date as date) as carbon_date,
    cast(carbon_intensity_gco2_kwh as double) as carbon_intensity_gco2_kwh,
    cast(electricity_price_eur_mwh as double) as electricity_price_eur_mwh,
    cast(carbon_resolution_hours as integer) as carbon_resolution_hours,
    cast(price_interval_minutes as integer) as price_interval_minutes,
    cast(source as varchar) as source,
    cast(source_url as varchar) as source_url,
    cast(requested_mode as varchar) as requested_mode,
    cast(fetch_mode as varchar) as fetch_mode,
    cast(degraded as boolean) as degraded,
    cast(snapshot_sha256 as varchar) as snapshot_sha256,
    cast(fetched_at as timestamptz) as fetched_at,
    cast(ingested_at as timestamptz) as ingested_at
from {{ source('bronze', 'external_grid_carbon_raw') }}
