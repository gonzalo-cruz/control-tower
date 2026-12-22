-- Guardrail: D2/D14/D16 health metrics present and consistent with Silver/Gold.

with metrics as (
    select * from {{ ref('lakehouse_health_metrics') }}
),

required_groups as (
    select * from (
        values
            ('D2_DELTA_TIME_TRAVEL'),
            ('D14_FEED_PROVENANCE'),
            ('D16_SCOPE3_CARBON')
    ) as groups(metric_group)
),

present_groups as (
    select distinct metric_group from metrics
)

select
    'missing_metric_group' as violation,
    required_groups.metric_group as detail
from required_groups
left join present_groups
    on required_groups.metric_group = present_groups.metric_group
where present_groups.metric_group is null

union all

select
    'bronze_table_metrics_count_mismatch',
    cast(count(*) as varchar)
from metrics
where metric_name = 'bronze_delta_latest_version'
having count(*) <> 10

union all

select
    'bronze_latest_version_not_2',
    dimension
from metrics
where metric_name = 'bronze_delta_latest_version'
    and metric_value <> 2

union all

select
    'feed_metrics_count_mismatch',
    cast(count(*) as varchar)
from metrics
where metric_name = 'feed_row_count'
having count(*) <> 5

union all

select
    'feed_missing_rows',
    dimension
from metrics
where metric_name = 'feed_row_count'
    and metric_value <= 0

union all

select
    'missing_status_present',
    metric_name || ':' || dimension
from metrics
where metric_status = 'missing'

union all

select
    'quarantine_total_below_expected',
    cast(metric_value as varchar)
from metrics
where metric_name = 'silver_quarantine_records_total'
    and metric_value < 8

union all

select
    'quarantine_corrupt_erp_below_expected',
    cast(metric_value as varchar)
from metrics
where metric_name = 'quarantine_corrupt_erp_records'
    and metric_value < 6

union all

select
    'quarantine_malformed_dgt_below_expected',
    cast(metric_value as varchar)
from metrics
where metric_name = 'quarantine_malformed_dgt_xml'
    and metric_value < 2

union all

select
    'enriched_osrm_edges_low',
    cast(metric_value as varchar)
from metrics
where metric_name = 'edges_with_osrm_geometry'
    and metric_value < 45

union all

select
    'rail_carbon_missing',
    cast(metric_value as varchar)
from metrics
where metric_name = 'rail_co2_kg_per_t_km'
    and metric_value <= 0

union all

select
    'missing_evaluated_at',
    metric_name
from metrics
where evaluated_at is null
