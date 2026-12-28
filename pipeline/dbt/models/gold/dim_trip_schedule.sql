-- One row per trip in the schedule versions commute matching can still need
-- (int_matching_versions): (schedule_version, trip_id). Feeds serving.trip.
-- The detector reads it when the feed announces a cancellation: the event's line, direction
-- and scheduled start and end come from the schedule, never from the feed, whose route and
-- direction are optional (alerts spec section 4). line is the name a commute stores
-- (dim_routes), so the two compare equal.
-- start_s and end_s are GTFS seconds (they can pass 24:00), computed exactly as
-- int_schedule_expanded computes them, so an event's times equal the trip's sched_start_utc and
-- sched_end_utc in the outcome tables: the first stop's departure and the last stop's arrival,
-- each falling back to the stop's other time.
with stop_times as (
    select st.*
    from {{ ref('dim_stop_times') }} as st
    inner join {{ ref('int_matching_versions') }} as k
        on st.schedule_version = k.schedule_version
),

trip_bounds as (
    select schedule_version, trip_id,
           min(stop_sequence) as first_seq, max(stop_sequence) as last_seq
    from stop_times
    group by schedule_version, trip_id
),

trip_times as (
    -- The first and last stops by stop_sequence, joined directly: arg_min/arg_max skip NULL
    -- values and would silently take the second stop's time if the first had none
    -- (tests/first_and_last_stops_have_times.sql refuses that case).
    select
        b.schedule_version,
        b.trip_id,
        coalesce(f.departure_s, f.arrival_s) as start_s,
        coalesce(l.arrival_s, l.departure_s) as end_s
    from trip_bounds as b
    join stop_times as f
        on f.schedule_version = b.schedule_version and f.trip_id = b.trip_id
        and f.stop_sequence = b.first_seq
    join stop_times as l
        on l.schedule_version = b.schedule_version and l.trip_id = b.trip_id
        and l.stop_sequence = b.last_seq
)

-- Inner joins: a trip with no stop times has no start or end (every_trip_has_stop_times
-- refuses one), and a trip's route is always in the same version's routes.
select
    t.schedule_version,
    t.trip_id,
    r.line,
    t.direction_id,
    s.start_s,
    s.end_s
from {{ ref('dim_trips') }} as t
join trip_times as s
    on s.schedule_version = t.schedule_version and s.trip_id = t.trip_id
join {{ ref('dim_routes') }} as r
    on r.schedule_version = t.schedule_version and r.route_id = t.route_id
