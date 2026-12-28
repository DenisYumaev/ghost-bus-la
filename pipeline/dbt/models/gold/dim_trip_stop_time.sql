-- One row per stop of each trip, kept only for the schedule versions commute matching can
-- still need (int_matching_versions: in force on the newest service date built or the day
-- before, or starting later). Older versions can't match a live cancellation (alerts spec
-- section 4).
-- departure_s stays in GTFS seconds (it can pass 24:00); the detector converts it to a time
-- with the service-date rule. A stop with no departure time uses its arrival time.
select
    st.schedule_version,
    st.trip_id,
    st.stop_sequence,
    st.stop_id,
    coalesce(st.departure_s, st.arrival_s) as departure_s
from {{ ref('dim_stop_times') }} as st
inner join {{ ref('int_matching_versions') }} as k on st.schedule_version = k.schedule_version
