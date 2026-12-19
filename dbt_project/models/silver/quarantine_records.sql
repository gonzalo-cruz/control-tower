-- Unified quarantine ledger: corrupted ERP rows + malformed/unmappable DGT XML.

with orders_ranked as (
    select
        *,
        row_number() over (
            partition by order_id
            order by ingested_at asc, customer_id, sku_id, quantity_t, due_at
        ) as row_num
    from {{ ref('stg_erp_orders') }}
),

orders_quarantine as (
    select
        'orders' as source_table,
        coalesce(order_id, '<NULL_ORDER_ID>') as record_pk,
        case
            when order_id is null
                or customer_id is null
                or sku_id is null
                or quantity_t is null
                or quantity_t <= 0
                or due_at is null then 'null_required_field'
            when row_num > 1 then 'duplicate_primary_key'
        end as rejection_rule,
        json_object(
            'order_id', order_id,
            'customer_id', customer_id,
            'sku_id', sku_id,
            'quantity_t', quantity_t,
            'due_at', due_at,
            'status', status
        ) as raw_payload_json,
        ingested_at as detected_at
    from orders_ranked
    where order_id is null
        or customer_id is null
        or sku_id is null
        or quantity_t is null
        or quantity_t <= 0
        or due_at is null
        or row_num > 1
),

inventory_ranked as (
    select
        *,
        row_number() over (
            partition by node_id, sku_id
            order by ingested_at asc
        ) as row_num
    from {{ ref('stg_erp_inventory') }}
),

inventory_quarantine as (
    select
        'inventory' as source_table,
        coalesce(node_id, '<NULL_NODE>') || ':' || coalesce(sku_id, '<NULL_SKU>')
            as record_pk,
        case
            when node_id is null
                or sku_id is null
                or quantity_t is null
                or reserved_t is null then 'null_required_field'
            when quantity_t < 0 then 'negative_stock'
            when reserved_t < 0 then 'negative_reserved'
            when row_num > 1 then 'duplicate_primary_key'
        end as rejection_rule,
        json_object(
            'node_id', node_id,
            'sku_id', sku_id,
            'quantity_t', quantity_t,
            'reserved_t', reserved_t
        ) as raw_payload_json,
        ingested_at as detected_at
    from inventory_ranked
    where node_id is null
        or sku_id is null
        or quantity_t is null
        or reserved_t is null
        or quantity_t < 0
        or reserved_t < 0
        or row_num > 1
),

shipments_ranked as (
    select
        *,
        row_number() over (
            partition by shipment_id
            order by ingested_at asc, coalesce(eta_at, depart_at)
        ) as row_num
    from {{ ref('stg_erp_shipments') }}
),

shipments_quarantine as (
    select
        'shipments' as source_table,
        coalesce(shipment_id, '<NULL_SHIPMENT_ID>') as record_pk,
        case
            when shipment_id is null
                or order_id is null
                or origin_node_id is null
                or destination_node_id is null
                or sku_id is null
                or quantity_t is null
                or quantity_t <= 0
                or depart_at is null
                or eta_at is null then 'null_required_field'
            when mode is null or mode not in ('TRUCK', 'RAIL', 'SEA') then 'invalid_enum_mode'
            when eta_at < depart_at then 'eta_before_depart'
            when row_num > 1 then 'duplicate_primary_key'
        end as rejection_rule,
        json_object(
            'shipment_id', shipment_id,
            'order_id', order_id,
            'origin_node_id', origin_node_id,
            'destination_node_id', destination_node_id,
            'mode', mode,
            'sku_id', sku_id,
            'quantity_t', quantity_t,
            'depart_at', depart_at,
            'eta_at', eta_at
        ) as raw_payload_json,
        ingested_at as detected_at
    from shipments_ranked
    where shipment_id is null
        or order_id is null
        or origin_node_id is null
        or destination_node_id is null
        or sku_id is null
        or quantity_t is null
        or quantity_t <= 0
        or depart_at is null
        or eta_at is null
        or mode is null
        or mode not in ('TRUCK', 'RAIL', 'SEA')
        or eta_at < depart_at
        or row_num > 1
),

telemetry_quarantine as (
    select
        'telemetry_events' as source_table,
        coalesce(event_id, '<NULL_EVENT_ID>') as record_pk,
        'invalid_payload_json' as rejection_rule,
        json_object(
            'event_id', event_id,
            'shipment_id', shipment_id,
            'payload_json', raw_payload_json
        ) as raw_payload_json,
        ingested_at as detected_at
    from {{ ref('stg_telemetry_events') }}
    where not coalesce(is_valid_payload, false) or eta_slip_minutes is null
),

dgt_quarantine as (
    select
        'external_dgt_incidents_raw' as source_table,
        record_pk,
        rejection_rule,
        json_object(
            'record_pk', record_pk,
            'raw_xml', raw_xml
        ) as raw_payload_json,
        coalesce(fetched_at, ingested_at) as detected_at
    from {{ ref('stg_external_dgt_incidents') }}
    where rejection_rule is not null
),

unified as (
    select * from orders_quarantine
    union all
    select * from inventory_quarantine
    union all
    select * from shipments_quarantine
    union all
    select * from telemetry_quarantine
    union all
    select * from dgt_quarantine
),

deduplicated as (
    select
        *,
        row_number() over (
            partition by source_table, record_pk, rejection_rule
            order by detected_at asc
        ) as dedup_num
    from unified
)

select
    'QUAR-' || substr(
        sha256(
            source_table || '|' || record_pk || '|' || rejection_rule
            || '|' || raw_payload_json
        ),
        1,
        16
    ) as quarantine_id,
    source_table,
    record_pk,
    rejection_rule,
    raw_payload_json,
    detected_at
from deduplicated
where dedup_num = 1
