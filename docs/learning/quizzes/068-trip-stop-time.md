# Quiz 068 · Stop times for commute matching

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this keep?

```sql
where v.ever_in_force
    and (v.valid_to is null or v.valid_to >= n.service_date - 1)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

Schedule versions that were ever in force (not one that lost to a newer ZIP before starting, whose range is empty) and that were still in force on the day before the newest service date or later: yesterday's version, today's, and any that start later. `valid_to is null` is the newest version, which has no end yet.

</details>

## 2. Why `- 1`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A service date runs past midnight: a trip at 26:30 on Saturday's service date departs at 02:30 on Sunday. On the first day of a new schedule, the old schedule's Saturday trips are still running, so a cancellation of one of them needs the old version's stop times. Without `- 1`, the old version is dropped on the new one's first day and those cancellations match nothing. The unit test "keeps yesterday's version on a new schedule's first day" fails without it.

</details>

## 3. Why is `departure_s` not converted to a timestamp in SQL?

**Your answer:**

>

<details>
<summary>Model answer</summary>

GTFS times count from noon minus 12 hours on the service date and can pass 24:00, and on daylight-saving days that isn't midnight. The conversion needs the service date of the trip, which the detector knows when it sees the cancellation. Doing it once, in `ghostbus_core.service_date` (property-tested), keeps one implementation of the rule.

</details>

## 4. The table doubles when a new ZIP lands. Why is the publish row-count guard off for it?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The guard refuses a publish whose row count changes by more than a limit, to catch a broken build. Here a doubling (a new version waiting to start) and a halving (the old one ended) are both normal, so a guard would refuse legitimate publishes and teach operators to force them. Its emptiness check still applies: a build with no stop times is refused.

</details>

## 5. What goes wrong if the warehouse isn't refreshed for two weeks and a new schedule starts in the meantime?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Nothing for the new version, if its ZIP was loaded before that build: "any later version" keeps it. If the ZIP arrived after the last build, the serving table doesn't have it, and cancellations on the new schedule match no commute. That is one more reason the pipeline must run on a schedule (SPEC section 10); the detector should count unmatched trips so this shows up as a number, not silence.

</details>
