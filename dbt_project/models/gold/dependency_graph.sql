-- Dependency graph across source terminal -> hub -> shipment -> order -> customer,
-- with hop distance and hours to buffer depletion (D16).

with shipments as (
    select
        s.*,
        row_number() over (
            partition by s.order_id
            order by s.depart_at asc, s.shipment_id asc
        ) as computed_hop_index
    from {{ ref('shipments') }} as s
),

order_source as (
    select
        order_id,
        origin_node_id as source_node_id
    from shipments
    where computed_hop_index = 1
),

hub_coverage as (
    select
        target_node_id as customer_id,
        count(distinct source_node_id) as hub_count
    from {{ ref('network_edges') }}
    where source_node_id like 'HUB-%'
        and target_node_id like 'CUST-%'
    group by target_node_id
),

joined as (
    select
        s.shipment_id,
        s.order_id,
        o.customer_id,
        src.source_node_id,
        s.origin_node_id,
        s.destination_node_id,
        case
            when s.destination_node_id like 'HUB-%' then s.destination_node_id
            when s.origin_node_id like 'HUB-%' then s.origin_node_id
        end as hub_id,
        s.computed_hop_index as hop_index,
        s.mode,
        s.sku_id,
        s.quantity_t,
        s.depart_at,
        s.eta_at,
        e.edge_id,
        e.effective_distance_km as hop_distance,
        e.effective_distance_km as hop_distance_km,
        e.effective_transit_hours as hop_transit_hours,
        e.cost_eur_per_tonne as hop_cost_eur_per_tonne,
        e.co2_kg_per_tonne_enriched as hop_co2_kg_per_tonne,
        hb.stock_t as hub_stock_t,
        hb.daily_flow_t as hub_daily_flow_t,
        hb.hours_to_buffer_depletion
    from shipments as s
    inner join {{ ref('orders') }} as o
        on s.order_id = o.order_id
    inner join order_source as src
        on s.order_id = src.order_id
    left join {{ ref('network_edges') }} as e
        on s.origin_node_id = e.source_node_id
        and s.destination_node_id = e.target_node_id
        and s.mode = e.mode
    left join {{ ref('hub_buffer_depletion') }} as hb
        on (case
            when s.destination_node_id like 'HUB-%' then s.destination_node_id
            when s.origin_node_id like 'HUB-%' then s.origin_node_id
        end) = hb.hub_id
        and s.sku_id = hb.sku_id
)

select
    j.shipment_id,
    j.order_id,
    j.customer_id,
    j.source_node_id,
    j.origin_node_id,
    j.destination_node_id,
    j.hub_id,
    j.hop_index,
    j.mode,
    j.sku_id,
    j.quantity_t,
    j.depart_at,
    j.eta_at,
    j.edge_id,
    j.hop_distance,
    j.hop_distance_km,
    j.hop_transit_hours,
    j.hop_cost_eur_per_tonne,
    j.hop_co2_kg_per_tonne,
    coalesce(j.hub_stock_t, 0.0) as hub_stock_t,
    coalesce(j.hub_daily_flow_t, 0.0) as hub_daily_flow_t,
    j.hours_to_buffer_depletion,
    coalesce(hc.hub_count = 1, false) as is_single_point_of_failure
from joined as j
left join hub_coverage as hc
    on j.customer_id = hc.customer_id
