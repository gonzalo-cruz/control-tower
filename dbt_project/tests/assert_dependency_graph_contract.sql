-- Guardrail: dependency graph carries exact D16 hub depletion and SPOF flags.

with expected(hub_id, sku_id, expected_hours) as (
    values
        ('HUB-MAD', 'PP-HOMO-25', 24.0),
        ('HUB-MAD', 'HDPE-BLOW-10', 18.0),
        ('HUB-MAD', 'SOLV-IND-90', 27.0),
        ('HUB-MAD', 'ADD-LUB-40', 21.0),
        ('HUB-VAL', 'PP-HOMO-25', 18.0),
        ('HUB-VAL', 'HDPE-BLOW-10', 21.0),
        ('HUB-VAL', 'SOLV-IND-90', 24.0),
        ('HUB-VAL', 'ADD-LUB-40', 24.0),
        ('HUB-ZAR', 'PP-HOMO-25', 30.0),
        ('HUB-ZAR', 'HDPE-BLOW-10', 24.0),
        ('HUB-ZAR', 'ADD-LUB-40', 18.0),
        ('HUB-BAR', 'PP-HOMO-25', 24.0),
        ('HUB-SEV', 'PP-HOMO-25', 27.0),
        ('HUB-LIS', 'PP-HOMO-25', 24.0),
        ('HUB-POR', 'PP-HOMO-25', 21.0),
        ('HUB-VLL', 'PP-HOMO-25', 30.0),
        ('HUB-BAD', 'PP-HOMO-25', 27.0)
),

actual as (
    select distinct
        hub_id,
        sku_id,
        hours_to_buffer_depletion
    from {{ ref('dependency_graph') }}
)

select
    'hub_depletion_mismatch' as violation,
    expected.hub_id || ':' || expected.sku_id as detail
from expected
left join actual
    on expected.hub_id = actual.hub_id
    and expected.sku_id = actual.sku_id
where actual.hours_to_buffer_depletion is null
    or abs(actual.hours_to_buffer_depletion - expected.expected_hours) > 0.11

union all

select
    'dependency_row_count_mismatch',
    cast(count(*) as varchar)
from {{ ref('dependency_graph') }}
having count(*) <> 1776

union all

select
    'vip_spof_violation',
    customer_id
from {{ ref('dependency_graph') }}
where customer_id in (
        'CUST-IBERPLAST',
        'CUST-POLI-EBRO',
        'CUST-TECNOPACK',
        'CUST-ENVASENORTE',
        'CUST-POLISUR',
        'CUST-LUSOPLAST',
        'CUST-ATLANTIPOL',
        'CUST-BETIPLAST',
        'CUST-MEDIPOL'
    )
    and is_single_point_of_failure

union all

select
    'single_hub_customer_not_flagged',
    customer_id
from {{ ref('dependency_graph') }}
where customer_id in (
        'CUST-ALICANTE',
        'CUST-ARRABAL',
        'CUST-CARTONAJES',
        'CUST-LAMANCHA',
        'CUST-TAJO'
    )
    and not is_single_point_of_failure
