-- Gold order exposure: customer SLA/cliff terms, hub buffer depletion,
-- route distance/cost/Scope 3 carbon and live corridor telemetry signals (D16).

with route_by_order as (
    select
        s.order_id,
        count(*) as leg_count,
        sum(e.effective_distance_km) as route_distance_km,
        sum(e.effective_transit_hours) as route_transit_hours,
        sum(s.quantity_t * e.cost_eur_per_tonne) as route_cost_eur,
        sum(s.quantity_t * e.co2_kg_per_tonne_enriched) as route_co2_kg,
        coalesce(sum(e.active_dgt_incidents), 0) as corridor_dgt_incidents,
        coalesce(max(case when e.weather_severe then 1 else 0 end), 0) = 1
            as weather_severe_exposed,
        coalesce(max(case when e.sea_lane_closed then 1 else 0 end), 0) = 1
            as sea_lane_closed,
        coalesce(max(case when e.corridor_disrupted then 1 else 0 end), 0) = 1
            as corridor_disrupted
    from {{ ref('shipments') }} as s
    left join {{ ref('network_edges') }} as e
        on s.origin_node_id = e.source_node_id
        and s.destination_node_id = e.target_node_id
        and s.mode = e.mode
    group by s.order_id
),

order_hub as (
    select distinct
        order_id,
        case
            when destination_node_id like 'HUB-%' then destination_node_id
            when origin_node_id like 'HUB-%' then origin_node_id
        end as hub_id
    from {{ ref('shipments') }}
),

customers as (
    select
        cast(node_id as varchar) as customer_id,
        cast(node_name as varchar) as customer_name,
        cast(tier as varchar) as customer_tier,
        cast(city as varchar) as city,
        cast(province as varchar) as province,
        cast(sla_penalty_eur_per_hour as double) as sla_penalty_eur_per_hour,
        cast(stoppage_cliff_eur as double) as stoppage_cliff_eur,
        cast(stoppage_threshold_hours as integer) as stoppage_threshold_hours
    from {{ ref('ref_network_nodes') }}
    where cast(node_type as varchar) = 'customer'
)

select
    o.order_id,
    o.customer_id,
    c.customer_name,
    c.customer_tier,
    o.sku_id,
    o.quantity_t,
    o.due_at,
    c.sla_penalty_eur_per_hour,
    c.stoppage_cliff_eur,
    c.stoppage_threshold_hours,
    oh.hub_id,
    coalesce(hb.stock_t, 0.0) as hub_stock_t,
    coalesce(hb.daily_flow_t, 0.0) as hub_daily_flow_t,
    hb.hours_to_buffer_depletion,
    coalesce(hb.hours_to_buffer_depletion < c.stoppage_threshold_hours, false)
        as buffer_below_cliff_threshold,
    coalesce(r.leg_count, 0) as leg_count,
    coalesce(r.route_distance_km, 0.0) as route_distance_km,
    coalesce(r.route_transit_hours, 0.0) as route_transit_hours,
    coalesce(r.route_cost_eur, 0.0) as route_cost_eur,
    coalesce(r.route_co2_kg, 0.0) as route_co2_kg,
    coalesce(r.route_co2_kg, 0.0) / 1000.0 as scope3_tco2e,
    coalesce(r.corridor_dgt_incidents, 0) as corridor_dgt_incidents,
    coalesce(r.weather_severe_exposed, false) as weather_severe_exposed,
    coalesce(r.sea_lane_closed, false) as sea_lane_closed,
    coalesce(r.corridor_disrupted, false) as corridor_disrupted,
    round(
        coalesce(r.route_cost_eur, 0.0)
        + greatest(coalesce(c.stoppage_cliff_eur, 0.0), 0.0),
        2
    ) as exposure_eur
from {{ ref('orders') }} as o
left join customers as c
    on o.customer_id = c.customer_id
left join order_hub as oh
    on o.order_id = oh.order_id
left join {{ ref('hub_buffer_depletion') }} as hb
    on oh.hub_id = hb.hub_id
    and o.sku_id = hb.sku_id
left join route_by_order as r
    on o.order_id = r.order_id
