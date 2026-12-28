# Quiz 072 · The detector's diff logic: one report per trip, one event per run

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. One snapshot holds two reports for trip T1: a SCHEDULED one with a vehicle, stamped 15:00:00, and a CANCELED one without a vehicle, stamped 15:00:30. What is T1's state, and why does the order matter for alerts?

**Your answer:**

>

<details>
<summary>Model answer</summary>

CANCELED: the newest entity timestamp wins first, before the vehicle rule (`reports.choose`, the same order as `stg_trip_reports`). It matters because if the detector picked the stale SCHEDULED copy, a trip canceled earlier would read as returned to service and its alert would be withdrawn, while the site still counted it as canceled. Picking the same report as the pipeline keeps alerts and statistics telling the same story (ADR-031 decision 1).

</details>

## 2. A trip is canceled at 7:10, shows SCHEDULED at 7:30, and is canceled again at 7:35. Its scheduled start is 7:40. What does the event look like after each snapshot, and what happens to an alert that was suppressed as `withdrawn`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

7:10: created (first and last seen 7:10), and the caller matches it to commutes. 7:30: before the start, so withdrawn at 7:30. 7:35: CANCELED again, so last seen 7:35 and the withdrawal is cleared (`REOPENED`); the caller returns outbox rows suppressed as `withdrawn` to `pending` in the same transaction (ADR-031 decision 4). Had the SCHEDULED come at 7:40 or later, nothing would have changed: a return at or after the start isn't a withdrawal.

</details>

## 3. Why does the event logic take the snapshot's `fetched_at` as its clock instead of `now()`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

So the result depends only on the data. After an outage the detector catches up on old snapshots; with `now()`, a SCHEDULED seen at 7:30 but processed at 8:00 would be judged after the 7:40 start and wouldn't withdraw, while live it would have. With `fetched_at`, catch-up and live give the same events, and a crash that redoes a snapshot gives the same result (ADR-031 decision 2). Send-time questions like `too_late` are different: they're about the real present, so the worker uses database `now()`.

</details>

## 4. The property test compares the detector to `rt_canceled` "written out from the SQL". What does that test prove, and what can't it prove?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It proves that for any sequence of states Hypothesis generates (with fetches deliberately at and around the start and end), the detector's final withdrawn flag equals `not rt_canceled` as the Python transliteration computes it: first SCHEDULED after the last CANCELED, counted only if strictly before the start. It can't prove the transliteration matches the real SQL: if someone changes `stg_cancellations` and not the test's reference, both sides can agree while the warehouse disagrees. ADR-006 names that as a review duty. Also, the first version of the test missed a planted `<=` bug because random minutes rarely land exactly on the start; drawing the edges on purpose fixed it.

</details>

## 5. Why does a canceled trip close by time instead of when it disappears from the feed, and when does a trip that isn't in the schedule close?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Metro keeps canceled entries in the stream for hours after the trip's time (SPEC section 10), and our own feed gaps make "absent" unreliable, so absence can't mean anything (ADR-031 decision 3). An event closes in the first snapshot fetched after its scheduled end. An unmatched trip has no scheduled end, so it closes after 30:00 on its service date, computed with the service-date rule (noon minus 12 hours), which lands at 06:00 local the next morning on ordinary days and on both DST change days.

</details>
