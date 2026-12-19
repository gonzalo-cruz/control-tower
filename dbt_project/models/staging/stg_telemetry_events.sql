-- Normalize the Bronze telemetry JSON schema drift (delay_mins -> eta_slip_minutes).

with raw as (
    select
        cast(event_id as varchar) as event_id,
        cast(shipment_id as varchar) as shipment_id,
        cast(node_id as varchar) as node_id,
        cast(observed_at as timestamptz) as observed_at,
        cast(payload_json as varchar) as payload_json,
        cast(source as varchar) as source,
        cast(ingested_at as timestamptz) as ingested_at,
        json_valid(payload_json) as is_valid_payload
    from {{ source('bronze', 'telemetry_events_raw') }}
)

select
    event_id,
    shipment_id,
    node_id,
    observed_at,
    is_valid_payload,
    case
        when is_valid_payload then coalesce(
            try_cast(
                json_extract_string(payload_json, '$.eta_slip_minutes') as double
            ),
            try_cast(json_extract_string(payload_json, '$.delay_mins') as double)
        )
    end as eta_slip_minutes,
    case
        when is_valid_payload then json_extract_string(payload_json, '$.mode')
    end as mode,
    case
        when is_valid_payload then json_extract_string(payload_json, '$.shipment_id')
    end as payload_shipment_id,
    payload_json as raw_payload_json,
    source,
    ingested_at
from raw
