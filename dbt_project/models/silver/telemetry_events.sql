-- Normalized telemetry events; both delay_mins and eta_slip_minutes promote.

with ranked as (
    select
        *,
        row_number() over (
            partition by event_id
            order by ingested_at asc, observed_at asc
        ) as row_num
    from {{ ref('stg_telemetry_events') }}
    where event_id is not null
        and shipment_id is not null
        and is_valid_payload
        and eta_slip_minutes is not null
        and payload_shipment_id = shipment_id
)

select
    event_id,
    shipment_id,
    node_id,
    observed_at,
    mode,
    eta_slip_minutes,
    raw_payload_json,
    source,
    ingested_at
from ranked
where row_num = 1
