-- MITECO provincial Gasoleo A prices, typed and deduplicated to latest fetch.

with ranked as (
    select
        *,
        row_number() over (
            partition by province_id, product_id
            order by fetched_at desc, ingested_at desc, observed_at desc
        ) as row_num
    from {{ ref('stg_external_fuel_prices') }}
    where province_id is not null
        and product_id is not null
        and price_eur_per_l is not null
        and price_eur_per_l > 0
        and station_count > 0
)

select
    province_id,
    province_name,
    product_id,
    product_name,
    price_eur_per_l,
    min_price_eur_per_l,
    max_price_eur_per_l,
    station_count,
    observed_at,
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
