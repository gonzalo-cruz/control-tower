-- Valid DGT DATEX II incidents; malformed/unmappable XML stays quarantined.

with ranked as (
    select
        *,
        row_number() over (
            partition by incident_id
            order by fetched_at desc, ingested_at desc
        ) as row_num
    from {{ ref('stg_external_dgt_incidents') }}
    where rejection_rule is null
        and validity_status = 'active'
)

select
    incident_id,
    situation_id,
    record_type,
    road_name,
    corridor_id,
    distance_to_corridor_km,
    latitude,
    longitude,
    province,
    municipality,
    kilometer_point,
    cause_type,
    management_type,
    lane_usage,
    severity,
    alert_level,
    is_closure,
    is_full_closure,
    force_majeure_eligible,
    validity_status,
    started_at,
    ends_at,
    updated_at,
    telemetry_sha256,
    source,
    source_url,
    fetched_at,
    ingested_at
from ranked
where row_num = 1
