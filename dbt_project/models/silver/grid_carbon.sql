-- REData hourly peninsular grid carbon intensity and spot price.

with ranked as (
    select
        *,
        row_number() over (
            partition by timestamp_utc
            order by fetched_at desc, ingested_at desc
        ) as row_num
    from {{ ref('stg_external_grid_carbon') }}
    where timestamp_utc is not null
        and carbon_intensity_gco2_kwh > 0
        and electricity_price_eur_mwh > -1000
)

select
    timestamp_utc,
    carbon_date,
    carbon_intensity_gco2_kwh,
    electricity_price_eur_mwh,
    carbon_resolution_hours,
    price_interval_minutes,
    source,
    source_url,
    requested_mode,
    fetch_mode,
    degraded,
    snapshot_sha256,
    fetched_at,
    ingested_at
from ranked
where row_num = 1
