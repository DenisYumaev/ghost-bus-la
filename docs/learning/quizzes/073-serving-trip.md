# Quiz 073 · The trip table the detector reads

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. The feed's trip descriptor carries a route and a direction. Why doesn't the detector use them to match a cancellation to commutes?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Both fields are optional in GTFS-realtime, and the failure is silent: an event with a missing or wrong direction matches no commute, no alert is written, and nothing errors. The trip ID matches the schedule exactly, so the schedule can supply the line and direction, and its `line` is the same text a commute stores (`dim_routes.line`), so the two compare equal. The feed's route is kept only to name the line of an event whose trip isn't in the schedule, which alerts nobody.

</details>

## 2. `serving.trip_stop_time` already has every stop of every trip. Why not read the trip's start and end from its first and last rows there?

**Your answer:**

>

<details>
<summary>Model answer</summary>

That table stores one time per stop, the departure (falling back to the arrival). The outcome tables define a trip's end as the last stop's arrival (falling back to the departure). Usually they are equal at a last stop, but they are two definitions, and the detector's "closed" and the site's "scheduled end" could disagree. `dim_trip_schedule` computes start and end exactly as `int_schedule_expanded` does, and a test compares the two on the test world.

</details>

## 3. What does `int_matching_versions` hold, and why is it a model of its own?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The schedule versions a live cancellation can still match: those in force on the newest service date built or the day before (yesterday's service date runs past midnight), and any that start later. It was a CTE inside `dim_trip_stop_time`. Now two tables need the same rule, and a copy in each could drift, leaving trips with no stops or stops with no trip. One model, read by both, and the rule's unit tests sit on it.

</details>

## 4. The model finds the first and last stop by joining on `min(stop_sequence)` and `max(stop_sequence)`. Why not `arg_min(departure_s, stop_sequence)`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

`arg_min` and `arg_max` skip rows where the value is NULL. If the first stop had no departure time, `arg_min` would quietly return the second stop's, and the trip would start late with no error. Joining the first row itself and then applying `coalesce(departure_s, arrival_s)` takes that stop's other time instead, and a separate test refuses a first or last stop with neither.

</details>

## 5. The dbt test `trip_schedules_and_stop_times_hold_the_same_trips` uses a full outer join. What would an inner or left join miss?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The test must find trips on either side only. An inner join returns only trips in both, so it can never fail. A left join from stop times finds stops without a trip but not a trip without stops. A full outer join keeps unmatched rows from both sides; the test returns those where either side is NULL.

</details>
