-- Typed Bronze ERP inventory; negative stock/reserved rows are quarantined.

select
    cast(node_id as varchar) as node_id,
    cast(sku_id as varchar) as sku_id,
    cast(quantity_t as double) as quantity_t,
    cast(reserved_t as double) as reserved_t,
    cast(source as varchar) as source,
    cast(ingested_at as timestamptz) as ingested_at
from {{ source('bronze', 'erp_inventory_raw') }}
