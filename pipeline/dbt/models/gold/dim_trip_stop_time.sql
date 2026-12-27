-- One row per stop of each trip, kept only for the schedule versions commute matching can
-- still need: those in force on the newest service date built or the day before (yesterday's
-- service date still runs past midnight, up to about 27:00, so on a new schedule's first day
-- the old one is still needed), and any that start later (a ZIP whose valid_from is tomorrow).
-- Older versions can't match a live cancellation (alerts spec section 4).
-- departure_s stays in GTFS seconds (it can pass 24:00); the detector converts it to a time
-- with the service-date rule. A stop with no departure time uses its arrival time.
with newest as (
    select max(service_date) as service_date from {{ ref('int_service_dates') }}
),

kept as (
    select v.version_id
    from {{ ref('dim_schedule_version') }} as v
    cross join newest as n
    where v.ever_in_force
        and (v.valid_to is null or v.valid_to >= n.service_date - 1)
)

select
    st.schedule_version,
    st.trip_id,
    st.stop_sequence,
    st.stop_id,
    coalesce(st.departure_s, st.arrival_s) as departure_s
from {{ ref('dim_stop_times') }} as st
inner join kept as k on st.schedule_version = k.version_id
