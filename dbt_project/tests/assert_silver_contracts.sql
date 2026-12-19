-- Guardrail: promoted Silver rows must obey typed business contracts.

select 'orders_invalid' as violation, order_id as record_pk
from {{ ref('orders') }}
where quantity_t is null
    or quantity_t <= 0
    or customer_id is null
    or sku_id is null
    or due_at is null
    or status <> 'OPEN'

union all

select 'inventory_invalid', node_id || ':' || sku_id
from {{ ref('inventory') }}
where quantity_t < 0
    or reserved_t < 0

union all

select 'inventory_duplicate_key', node_id || ':' || sku_id
from {{ ref('inventory') }}
group by node_id, sku_id
having count(*) > 1

union all

select 'shipments_invalid', shipment_id
from {{ ref('shipments') }}
where mode not in ('TRUCK', 'RAIL', 'SEA')
    or eta_at < depart_at
    or quantity_t <= 0

union all

select 'telemetry_unparsed', event_id
from {{ ref('telemetry_events') }}
where eta_slip_minutes is null

union all

select 'fuel_price_invalid', province_id || ':' || product_id
from {{ ref('fuel_prices') }}
where price_eur_per_l <= 0
    or station_count <= 0

union all

select 'fuel_price_duplicate_key', province_id || ':' || product_id
from {{ ref('fuel_prices') }}
group by province_id, product_id
having count(*) > 1

union all

select 'weather_invalid', node_id
from {{ ref('weather_conditions') }}
where latitude not between -90.0 and 90.0
    or longitude not between -180.0 and 180.0

union all

select 'dgt_incident_invalid', incident_id
from {{ ref('dgt_incidents') }}
where latitude not between -90.0 and 90.0
    or longitude not between -180.0 and 180.0
    or corridor_id is null

union all

select 'grid_carbon_invalid', cast(timestamp_utc as varchar)
from {{ ref('grid_carbon') }}
where carbon_intensity_gco2_kwh <= 0
    or electricity_price_eur_mwh <= -1000
