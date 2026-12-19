{{ config(materialized='ephemeral') }}

-- Hub buffer depletion hours derived from promoted Silver inventory and
-- demand: hours = hub stock / daily outbound flow * 24 (D16).

with order_hubs as (
    select distinct
        s.order_id,
        case
            when s.destination_node_id like 'HUB-%' then s.destination_node_id
            when s.origin_node_id like 'HUB-%' then s.origin_node_id
        end as hub_id,
        o.sku_id,
        o.quantity_t
    from {{ ref('shipments') }} as s
    inner join {{ ref('orders') }} as o
        on s.order_id = o.order_id
),

hub_demand as (
    select
        hub_id,
        sku_id,
        sum(quantity_t) as horizon_demand_t,
        sum(quantity_t) / ({{ var('horizon_hours') }} / 24.0) as daily_flow_t
    from order_hubs
    where hub_id is not null
    group by hub_id, sku_id
),

hub_inventory as (
    select
        node_id as hub_id,
        sku_id,
        quantity_t as stock_t,
        reserved_t
    from {{ ref('inventory') }}
    where node_id like 'HUB-%'
)

select
    i.hub_id,
    i.sku_id,
    i.stock_t,
    i.reserved_t,
    coalesce(d.horizon_demand_t, 0.0) as horizon_demand_t,
    coalesce(d.daily_flow_t, 0.0) as daily_flow_t,
    case
        when d.daily_flow_t > 0
            then round(i.stock_t / d.daily_flow_t * 24.0, 1)
        else null
    end as hours_to_buffer_depletion
from hub_inventory as i
left join hub_demand as d
    on i.hub_id = d.hub_id
    and i.sku_id = d.sku_id
