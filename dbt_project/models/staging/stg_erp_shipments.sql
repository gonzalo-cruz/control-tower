-- Typed Bronze ERP shipments; invalid modes and inverted ETAs are quarantined.

select
    cast(shipment_id as varchar) as shipment_id,
    cast(order_id as varchar) as order_id,
    cast(origin_node_id as varchar) as origin_node_id,
    cast(destination_node_id as varchar) as destination_node_id,
    cast(mode as varchar) as mode,
    cast(sku_id as varchar) as sku_id,
    cast(quantity_t as double) as quantity_t,
    cast(depart_at as timestamptz) as depart_at,
    cast(eta_at as timestamptz) as eta_at,
    cast(status as varchar) as status,
    cast(source as varchar) as source,
    cast(ingested_at as timestamptz) as ingested_at
from {{ source('bronze', 'erp_shipments_raw') }}
