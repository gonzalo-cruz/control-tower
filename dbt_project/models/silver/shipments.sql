-- Typed ERP shipments with invalid modes and inverted ETAs isolated.

with ranked as (
    select
        *,
        row_number() over (
            partition by shipment_id
            order by ingested_at asc, coalesce(eta_at, depart_at)
        ) as row_num
    from {{ ref('stg_erp_shipments') }}
    where shipment_id is not null
        and order_id is not null
        and origin_node_id is not null
        and destination_node_id is not null
        and sku_id is not null
        and quantity_t is not null
        and quantity_t > 0
        and depart_at is not null
        and eta_at is not null
        and eta_at >= depart_at
        and mode in ('TRUCK', 'RAIL', 'SEA')
)

select
    shipment_id,
    order_id,
    origin_node_id,
    destination_node_id,
    mode,
    sku_id,
    quantity_t,
    depart_at,
    eta_at,
    coalesce(status, 'PLANNED') as status,
    source,
    ingested_at
from ranked
where row_num = 1
