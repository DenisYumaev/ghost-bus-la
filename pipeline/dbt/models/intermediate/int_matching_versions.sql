-- The schedule versions commute matching can still need, one row each: those in force on the
-- newest service date built or the day before (yesterday's service date still runs past
-- midnight, up to about 27:00, so on a new schedule's first day the old one is still needed),
-- and any that start later (a ZIP whose valid_from is tomorrow). Older versions can't match a
-- live cancellation (alerts spec section 4). dim_trip_stop_time and dim_trip_schedule both read
-- this, so the stop times and the trips they belong to are always kept for the same versions.
-- A view: a handful of rows, and a model of its own so its rule has its own unit tests.
{{ config(materialized='view') }}

with newest as (
    select max(service_date) as service_date from {{ ref('int_service_dates') }}
)

select v.version_id as schedule_version
from {{ ref('dim_schedule_version') }} as v
cross join newest as n
where v.ever_in_force
    and (v.valid_to is null or v.valid_to >= n.service_date - 1)
