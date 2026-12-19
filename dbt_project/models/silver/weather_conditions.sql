-- Open-Meteo weather/marine conditions per network node, latest fetch.

with ranked as (
    select
        *,
        row_number() over (
            partition by node_id
            order by fetched_at desc, ingested_at desc, observed_at desc
        ) as row_num
    from {{ ref('stg_external_weather') }}
    where node_id is not null
        and latitude is not null
        and longitude is not null
)

select
    node_id,
    node_name,
    province,
    latitude,
    longitude,
    coastal,
    observed_at,
    temperature_c,
    wind_speed_kmh,
    wind_gusts_kmh,
    precipitation_mm,
    rain_mm,
    wave_height_m,
    wind_wave_height_m,
    swell_wave_height_m,
    wave_period_s,
    raw_weather_json,
    raw_marine_json,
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
