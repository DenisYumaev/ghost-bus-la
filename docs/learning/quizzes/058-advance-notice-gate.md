# Quiz 058 · The advance-notice gate

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this compute, and why the join to `dim_stop_times` without the crosswalk?

```sql
SELECT a.*, st.stop_sequence,
       a.notice_min + (st.departure_s - e.start_s) / 60.0 AS stop_notice_min
FROM announced a
JOIN int_schedule_expanded e USING (service_date, schedule_version, trip_id)
JOIN dim_stop_times st USING (schedule_version, trip_id)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

One row per announced cancellation per stop of that trip, with the notice a rider waiting at that stop had: the notice at the first stop plus the stop's scheduled offset from the first stop. A stop 40 minutes down the route has 40 more minutes of notice. The crosswalk (hard rule 6) is for joining a realtime trip to a scheduled one. Here both sides are already scheduled trips in the same schedule version, so `(schedule_version, trip_id)` is the table's own key and the join is exact.

</details>

## 2. What does the cluster bootstrap in `research_advance_notice.py` resample, and what does its interval of 3.0 to 56.0 minutes mean?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It resamples whole service dates with replacement: draw 15 dates from the 15, pool every cancellation on the drawn dates, take the median, and repeat 5,000 times with a fixed seed. The interval is the middle 95% of those medians. It says how much the pooled median would move if a different set of days had been observed. Days are the unit because cancellations on one day share causes, so they come in correlated batches. The interval is wide because two days hold half the cancellations, so which days a draw happens to include changes the mix of early and late cancellations a great deal.

</details>

## 3. What breaks if the bootstrap resamples the 712 cancellations one by one instead?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Nothing fails, which is the problem. The interval narrows to 20 to 44 minutes and looks comfortably above the 10-minute threshold. It is wrong because it treats the 247 cancellations of Nov 15 as 247 independent observations, when they are closer to one event (one bad day). The gate would look safely passed when 8 of 15 days had a median under 10 minutes.

</details>

## 4. What breaks if the detector drops every cancellation announced after the trip's scheduled start?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Riders further along the route lose alerts that could still help them. 39% of cancellations are announced after the first-stop departure, and all 254 `partial` trips are in that group: a bus pulled mid-route. A rider whose stop is 30 minutes downstream still has time to act. The alerts spec already handles lateness per rider: an alert is suppressed as `too_late` only when the time is more than 2 minutes past the departure at that rider's stop. Measured per stop, an alert could still be sent for 83% of trip-stop pairs, against 62% of trips at the first stop (both in `docs/research/advance-notice.md`).

</details>

## 5. How would you change the analysis to estimate the share of riders, not stops, who get a useful alert?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Weight each stop by how many riders board there. The stop-level table counts every stop equally, so a terminal with hundreds of boardings counts the same as a stop with two. Metro publishes ridership by line and, less often, by stop; with boardings per stop and hour, each trip-stop pair gets a weight and the shares become rider-weighted. Until that data is in the warehouse, the honest wording is "83% of stops", and the production metric (the share of matched alerts suppressed as `too_late`) measures real commutes directly.

</details>
