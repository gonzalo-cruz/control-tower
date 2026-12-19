-- Typed MITECO provincial Gasoleo A retail prices.

select
    cast(province_id as varchar) as province_id,
    cast(province_name as varchar) as province_name,
    cast(product_id as varchar) as product_id,
    cast(product_name as varchar) as product_name,
    cast(price_eur_per_l as double) as price_eur_per_l,
    cast(min_price_eur_per_l as double) as min_price_eur_per_l,
    cast(max_price_eur_per_l as double) as max_price_eur_per_l,
    cast(station_count as integer) as station_count,
    cast(observed_at as timestamptz) as observed_at,
    cast(source as varchar) as source,
    cast(source_url as varchar) as source_url,
    cast(requested_mode as varchar) as requested_mode,
    cast(fetch_mode as varchar) as fetch_mode,
    cast(degraded as boolean) as degraded,
    cast(snapshot_sha256 as varchar) as snapshot_sha256,
    cast(fetched_at as timestamptz) as fetched_at,
    cast(ingested_at as timestamptz) as ingested_at
from {{ source('bronze', 'external_fuel_prices_raw') }}
