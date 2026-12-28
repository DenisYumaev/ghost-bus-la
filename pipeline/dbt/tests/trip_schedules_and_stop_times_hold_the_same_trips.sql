-- serving.trip and serving.trip_stop_time are read together by commute matching: a trip in one
-- and not the other is a cancellation with times and no stops to match, or stops with no line.
-- Fails with the trips found on only one side.
with stops as (
    select distinct schedule_version, trip_id from {{ ref('dim_trip_stop_time') }}
),

trips as (
    select schedule_version, trip_id from {{ ref('dim_trip_schedule') }}
)

select
    coalesce(s.schedule_version, t.schedule_version) as schedule_version,
    coalesce(s.trip_id, t.trip_id) as trip_id,
    case when t.trip_id is null then 'stop times only' else 'trip only' end as problem
from stops as s
full outer join trips as t
    on s.schedule_version = t.schedule_version and s.trip_id = t.trip_id
where s.trip_id is null or t.trip_id is null
