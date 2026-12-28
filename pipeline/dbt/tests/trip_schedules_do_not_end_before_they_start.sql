-- scheduled_trips_end_after_they_start checks the expanded schedule, which holds only versions
-- already in force on a built service date. dim_trip_schedule also keeps a version that
-- starts tomorrow, and the detector would give its trips' times to cancellation events.
-- An end equal to the start passes (a one-stop trip); the detector stores such a trip with a
-- usable end (alerts spec section 4). Metro's shortest trip is 480 s.
select schedule_version, trip_id, start_s, end_s
from {{ ref('dim_trip_schedule') }}
where end_s < start_s
