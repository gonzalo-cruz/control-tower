-- Typed Bronze ERP orders; corrupt rows are filtered/quarantined in silver.

select
    cast(order_id as varchar) as order_id,
    cast(customer_id as varchar) as customer_id,
    cast(sku_id as varchar) as sku_id,
    cast(quantity_t as double) as quantity_t,
    cast(due_at as timestamptz) as due_at,
    cast(status as varchar) as status,
    cast(source as varchar) as source,
    cast(ingested_at as timestamptz) as ingested_at
from {{ source('bronze', 'erp_orders_raw') }}
