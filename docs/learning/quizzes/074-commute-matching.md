# Quiz 074 · Matching a canceled trip to commutes

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. Matching runs as a SQL query for candidates and then a Python function. Why not one SQL statement?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The day and window test needs the trip's departure as a local clock time, which means applying the service-date rule (GTFS seconds from noon minus 12 hours, in Los Angeles). In one statement that rule would be written again in Postgres, beside the Python `to_utc` and the dbt macro. The Python function is one implementation, property-tested, and shared with the API's reverse match. The cost is that candidate rows cross into Python: commutes on one line and direction, a small set.

</details>

## 2. A trip is scheduled at a stop at exactly 08:00. A rider has commutes 07:00–08:00 and 08:00–09:00 there. How many outbox rows, and why?

**Your answer:**

>

<details>
<summary>Model answer</summary>

One, for the 08:00–09:00 commute. The window includes its start and excludes its end (`start <= departure < end`), so touching windows never both match a departure. A property test checks that for any departure and any split point.

</details>

## 3. A trip leaves a stop at 25:10 on Friday's service date. Which commute matches: Friday 01:00–02:00 or Saturday 01:00–02:00?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Saturday. Matching compares the local calendar day and time at the rider's stop, not the service date. 25:10 on Friday's service date is 01:10 on Saturday's clock, which is when the rider would be standing there.

</details>

## 4. The insert is `INSERT ... SELECT ... FROM app.commute WHERE id = :commute_id AND active`, not `INSERT ... VALUES`. What does that buy?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Between reading the candidates and inserting, a rider can pause or delete the commute (another transaction commits). With `VALUES`, a deleted commute raises a foreign-key error, which aborts the transaction, and the transaction holds the whole snapshot: every event and alert in it would be retried because of one click. Selecting from the commute writes no row when it is gone or paused. `ON CONFLICT (dedupe_key) DO NOTHING` then handles the other repeat, a replayed snapshot.

</details>

## 5. `trip_in_schedule` returns nothing for a trip that is in `serving.trip` but has no rows in `serving.trip_stop_time`. Why not return it and let matching find no commutes?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Because the two outcomes mean different things. "No commute matches" is normal: nobody saved that stop. "The stop times aren't there" is a fault: publish swaps the two tables separately, so one can be newer than the other. Returning nothing makes the event unmatched, which is counted (`cancellation_events_unmatched`) and so visible, instead of silently alerting nobody.

</details>
