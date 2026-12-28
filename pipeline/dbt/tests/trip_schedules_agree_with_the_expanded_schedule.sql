-- dim_trip_schedule computes a trip's line, direction, start and end with the same SQL as
-- int_schedule_expanded, in a second place. If one copy changes, a cancellation event's times
-- would stop matching the trip's times in the outcome tables. Fails with every trip on which
-- the two differ. Trips only in dim_trip_schedule (their service hasn't run in the built
-- range) have nothing to compare with and pass.
with expanded as (
    select distinct schedule_version, trip_id, line, direction_id, start_s, end_s
    from {{ ref('int_schedule_expanded') }}
)

select t.schedule_version, t.trip_id
from {{ ref('dim_trip_schedule') }} as t
join expanded as e
    on e.schedule_version = t.schedule_version and e.trip_id = t.trip_id
where e.line is distinct from t.line
   or e.direction_id is distinct from t.direction_id
   or e.start_s is distinct from t.start_s
   or e.end_s is distinct from t.end_s
