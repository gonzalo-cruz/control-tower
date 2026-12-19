-- Guardrail: all injected corrupt ERP rows and malformed DGT XML must be quarantined.

with expected(source_table, rejection_rule) as (
    values
        ('inventory', 'negative_stock'),
        ('orders', 'duplicate_primary_key'),
        ('orders', 'null_required_field'),
        ('shipments', 'invalid_enum_mode'),
        ('inventory', 'negative_reserved'),
        ('shipments', 'eta_before_depart'),
        ('external_dgt_incidents_raw', 'malformed_xml_unclosed_element'),
        ('external_dgt_incidents_raw', 'missing_coordinates')
),

found as (
    select distinct source_table, rejection_rule
    from {{ ref('quarantine_records') }}
)

select
    'missing_quarantine_rule' as violation,
    expected.source_table || ':' || expected.rejection_rule as detail
from expected
left join found
    on expected.source_table = found.source_table
    and expected.rejection_rule = found.rejection_rule
where found.source_table is null

union all

select
    'quarantine_total_below_expected',
    cast(count(*) as varchar)
from {{ ref('quarantine_records') }}
having count(*) < 8

union all

select
    'quarantine_id_prefix_missing',
    quarantine_id
from {{ ref('quarantine_records') }}
where quarantine_id not like 'QUAR-%'
