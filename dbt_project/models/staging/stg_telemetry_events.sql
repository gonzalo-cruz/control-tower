-- Normalize the Bronze telemetry JSON schema drift (delay_mins -> eta_slip_minutes).

select
    cast(event_id as varchar) as event_id,
    cast(shipment_id as varchar) as shipment_id,
    cast(node_id as varchar) as node_id,
    cast(observed_at as timestamptz) as observed_at,
    json_valid(payload_json) as is_valid_payload,
    coalesce(
        try_cast(json_extract_string(payload_json, '$.eta_slip_minutes') as double),
        try_cast(json_extract_string(payload_json, '$.delay_mins') as double)
    ) as eta_slip_minutes,
    json_extract_string(payload_json, '$.mode') as mode,
    json_extract_string(payload_json, '$.shipment_id') as payload_shipment_id,
    cast(payload_json as varchar) as raw_payload_json,
    cast(source as varchar) as source,
    cast(ingested_at as timestamptz) as ingested_at
from {{ source('bronze', 'telemetry_events_raw') }}
