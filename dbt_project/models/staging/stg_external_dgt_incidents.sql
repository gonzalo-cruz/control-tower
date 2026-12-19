-- Parse DGT DATEX II XML rows from Bronze into typed incident fields and a
-- deterministic rejection_rule for malformed/unmappable records (D14).
-- Bronze rows may be per-record snippets or full publications; regexes accept
-- optional namespace prefixes and pick the first occurrence of each element.

with raw as (
    select
        cast(record_pk as varchar) as record_pk,
        cast(situation_id as varchar) as situation_id,
        cast(record_id as varchar) as record_id,
        cast(raw_xml as varchar) as raw_xml,
        trim(cast(raw_xml as varchar)) as trimmed_xml,
        cast(source as varchar) as source,
        cast(source_url as varchar) as source_url,
        cast(snapshot_sha256 as varchar) as telemetry_sha256,
        cast(fetched_at as timestamptz) as fetched_at,
        cast(ingested_at as timestamptz) as ingested_at,
        (
            regexp_matches(cast(raw_xml as varchar), '</[A-Za-z0-9_:.-]+>\s*$')
            or regexp_matches(cast(raw_xml as varchar), '/>\s*$')
        ) as well_formed
    from {{ source('bronze', 'external_dgt_incidents_raw') }}
),

extracted as (
    select
        *,
        regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?latitude>([^<]+)<', 1) as lat_text,
        regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?longitude>([^<]+)<', 1) as lon_text,
        lower(nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?severity>([^<]+)<', 1)), '')) as severity,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?validityStatus>([^<]+)<', 1)), '') as validity_status,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?roadName>([^<]+)<', 1)), '') as road_name,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?province>([^<]+)<', 1)), '') as province,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?municipality>([^<]+)<', 1)), '') as municipality,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?kilometerPoint>([^<]+)<', 1)), '') as kilometer_point_text,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?causeType>([^<]+)<', 1)), '') as cause_type,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?roadOrCarriagewayOrLaneManagementType>([^<]+)<', 1)), '') as management_type,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?laneUsage>([^<]+)<', 1)), '') as lane_usage,
        regexp_matches(
            raw_xml,
            '<(?:[A-Za-z0-9_]+:)?laneUsage>\s*[^<\s]'
        ) as has_nonempty_lane_usage,
        regexp_matches(
            raw_xml,
            '<(?:[A-Za-z0-9_]+:)?laneUsage>\s*allLanesCompleteCarriageway\s*<'
        ) as has_all_lanes_closed,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?overallStartTime>([^<]+)<', 1)), '') as started_text,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?overallEndTime>([^<]+)<', 1)), '') as ends_text,
        nullif(trim(regexp_extract(raw_xml, '<(?:[A-Za-z0-9_]+:)?situationRecordVersionTime>([^<]+)<', 1)), '') as updated_text,
        nullif(trim(regexp_extract(raw_xml, 'xsi:type="(?:[^"]*:)?([^"]+)"', 1)), '') as record_type
    from raw
),

typed as (
    select
        *,
        try_cast(nullif(trim(lat_text), '') as double) as latitude,
        try_cast(nullif(trim(lon_text), '') as double) as longitude,
        try_cast(nullif(trim(kilometer_point_text), '') as double) as kilometer_point,
        try_cast(nullif(trim(started_text), '') as timestamptz) as started_at,
        try_cast(nullif(trim(ends_text), '') as timestamptz) as ends_at,
        try_cast(nullif(trim(updated_text), '') as timestamptz) as updated_at,
        coalesce(lower(nullif(trim(validity_status), '')), 'active') as normalized_validity
    from extracted
),

located as (
    select
        t.*,
        corridor.corridor_id,
        corridor.distance_to_corridor_km
    from typed as t
    left join lateral (
        -- Point-to-polyline distance mirroring dgt_datex2.distance_to_waypoints_km.
        with segments as (
            select
                a.corridor_id,
                a.road_aliases,
                cast(a.latitude as double) as lat_start,
                cast(a.longitude as double) as lon_start,
                cast(b.latitude as double) as lat_end,
                cast(b.longitude as double) as lon_end
            from {{ ref('ref_dgt_corridor_waypoints') }} as a
            inner join {{ ref('ref_dgt_corridor_waypoints') }} as b
                on a.corridor_id = b.corridor_id
                and cast(b.waypoint_index as integer)
                    = cast(a.waypoint_index as integer) + 1
        ),

        projected as (
            select
                corridor_id,
                road_aliases,
                radians(lon_start - t.longitude)
                    * cos(radians(t.latitude))
                    * 6371.0088 as ax,
                radians(lat_start - t.latitude) * 6371.0088 as ay,
                radians(lon_end - t.longitude)
                    * cos(radians(t.latitude))
                    * 6371.0088 as ex,
                radians(lat_end - t.latitude) * 6371.0088 as ey
            from segments
            where t.latitude is not null and t.longitude is not null
        ),

        vectors as (
            select
                *,
                ex - ax as dx,
                ey - ay as dy,
                power(ex - ax, 2) + power(ey - ay, 2) as length_sq
            from projected
        ),

        interpolated as (
            select
                *,
                case
                    when length_sq = 0 then 0.0
                    else least(
                        1.0,
                        greatest(0.0, -(ax * dx + ay * dy) / length_sq)
                    )
                end as t_param
            from vectors
        ),

        corridor_distances as (
            select
                corridor_id,
                road_aliases,
                round(
                    min(
                        sqrt(
                            power(ax + t_param * dx, 2)
                            + power(ay + t_param * dy, 2)
                        )
                    ),
                    3
                ) as distance_to_corridor_km
            from interpolated
            group by corridor_id, road_aliases
        )

        select
            corridor_id,
            distance_to_corridor_km
        from corridor_distances
        where distance_to_corridor_km <= 40.0
        order by
            case
                when t.road_name is not null
                    and list_contains(
                        string_split(upper(road_aliases), '|'),
                        upper(trim(t.road_name))
                    ) then 0
                else 1
            end,
            distance_to_corridor_km asc,
            corridor_id asc
        limit 1
    ) as corridor on true
),

classified as (
    -- Mirror dgt_datex2._classify_incident exactly: closure is driven by
    -- management_type only, full closures escalate to NEGRO, and
    -- force_majeure_eligible is closure AND NEGRO/ROJO.
    select
        *,
        coalesce(
            nullif(trim(record_id), ''),
            record_pk
        ) as incident_id,
        coalesce(record_type, 'UnknownSituationRecord') as normalized_record_type,
        coalesce(
            management_type in (
                'roadClosed',
                'carriagewayClosures',
                'laneClosures',
                'intermittentShortTermClosures'
            ),
            false
        ) as is_closure,
        coalesce(
            management_type in ('roadClosed', 'carriagewayClosures'),
            false
        )
            and (
                management_type = 'roadClosed'
                or has_all_lanes_closed
                or not has_nonempty_lane_usage
            ) as is_full_closure,
        case
            when severity = 'highest' then 'NEGRO'
            when severity = 'high' then 'ROJO'
            when coalesce(
                management_type in ('roadClosed', 'carriagewayClosures'),
                false
            )
                and (
                    management_type = 'roadClosed'
                    or has_all_lanes_closed
                    or not has_nonempty_lane_usage
                ) then 'NEGRO'
            when severity in ('medium', 'moderate') then 'NARANJA'
            when severity = 'low' then 'AMARILLO'
            else 'AMARILLO'
        end as computed_alert_level
    from located
)

select
    incident_id,
    record_pk,
    situation_id,
    normalized_record_type as record_type,
    coalesce(road_name, '') as road_name,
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
    computed_alert_level as alert_level,
    is_closure,
    is_full_closure,
    is_closure and computed_alert_level in ('NEGRO', 'ROJO') as force_majeure_eligible,
    normalized_validity as validity_status,
    started_at,
    ends_at,
    updated_at,
    telemetry_sha256,
    raw_xml,
    source,
    source_url,
    fetched_at,
    ingested_at,
    case
        when raw_xml is null or trimmed_xml = '' then 'empty_xml'
        when not well_formed then 'malformed_xml_unclosed_element'
        when latitude is null or longitude is null then 'missing_coordinates'
        when latitude not between -90.0 and 90.0
            or longitude not between -180.0 and 180.0 then 'invalid_coordinates'
        when corridor_id is null or distance_to_corridor_km > 40.0 then 'unmappable_corridor'
        else null
    end as rejection_rule
from classified
