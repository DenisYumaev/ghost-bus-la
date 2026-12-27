-- Commute matching needs stop times for the version in force on the newest service date and
-- the day before (dim_trip_stop_time). Fails if there is no newest date at all (an empty sync
-- range would silently keep only the open-ended version) or if either version has no rows.
with newest as (
    select max(service_date) as service_date from {{ ref('int_service_dates') }}
),

needed as (
    select distinct s.schedule_version
    from {{ ref('int_service_dates') }} as s
    cross join newest as n
    where s.service_date >= n.service_date - 1 and s.schedule_version is not null
)

select 'no service dates in the build' as problem
from newest
where service_date is null

union all

select 'no stop times for version ' || nd.schedule_version
from needed as nd
where not exists (
    select 1 from {{ ref('dim_trip_stop_time') }} as t
    where t.schedule_version = nd.schedule_version
)
