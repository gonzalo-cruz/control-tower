-- Typed ERP inventory with negative stock/reserved rows isolated.

with ranked as (
    select
        *,
        row_number() over (
            partition by node_id, sku_id
            order by ingested_at asc
        ) as row_num
    from {{ ref('stg_erp_inventory') }}
    where node_id is not null
        and sku_id is not null
        and quantity_t is not null
        and quantity_t >= 0
        and reserved_t is not null
        and reserved_t >= 0
)

select
    node_id,
    sku_id,
    quantity_t,
    reserved_t,
    source,
    ingested_at
from ranked
where row_num = 1
