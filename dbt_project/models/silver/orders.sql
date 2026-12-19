-- Typed, deduplicated ERP orders promoted from Bronze.

with ranked as (
    select
        *,
        row_number() over (
            partition by order_id
            order by ingested_at asc, customer_id, sku_id, quantity_t, due_at
        ) as row_num
    from {{ ref('stg_erp_orders') }}
    where order_id is not null
        and customer_id is not null
        and sku_id is not null
        and quantity_t is not null
        and quantity_t > 0
        and due_at is not null
)

select
    order_id,
    customer_id,
    sku_id,
    quantity_t,
    due_at,
    coalesce(status, 'OPEN') as status,
    source,
    ingested_at
from ranked
where row_num = 1
