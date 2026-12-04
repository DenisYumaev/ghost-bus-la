# Quiz 056 · The withdrawal rule and the email provider

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```sql
CASE
    WHEN reinstated_at < sched_start_utc THEN '1 scheduled again before the start'
    WHEN reinstated_at IS NOT NULL THEN '2 scheduled again after the start'
    WHEN last_seen_at < sched_start_utc - INTERVAL 5 MINUTE
        THEN '3 left the stream before the start, never scheduled again'
    ...
END AS ending
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It sorts each cancellation by how it ended. A `CASE` takes the first branch that is true, so the order matters. Branch 1: the feed showed the trip `SCHEDULED` again before it was due to leave. Branch 2 only sees rows that failed branch 1, so "reinstated at all" there means "reinstated at or after the start". Branch 3 only sees rows never reinstated: the cancellation was last restated more than 5 minutes before the start, so it went quiet without being taken back. When `reinstated_at` is NULL, the comparison in branch 1 is NULL, which counts as not true, so the row falls through. That is why branch 2 can use `IS NOT NULL` safely.

</details>

## 2. Why is absence from a snapshot not treated as a withdrawal?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Because of what each mistake costs, and what the data shows. Withdrawing an event suppresses its alert, so a wrong withdrawal is a real cancellation the rider never hears about. Metro restates every cancellation at every fetch, so if one is missing the likeliest cause is on our side: a dropped connection or a partial snapshot. In 15 service dates, no cancellation went permanently quiet before departure without being scheduled again, so the rule would never have fired for a real withdrawal. A return to `SCHEDULED` is an explicit statement: 134 of 145 such returns stuck, and all 134 trips ran. The other 11 were canceled again, which is why a withdrawal is reversible: a second `CANCELED` clears `withdrawn_at` and revives the suppressed alert.

</details>

## 3. The site and the alerts each need a definition of "withdrawn". What goes wrong if they differ, and how does the ADR prevent it?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The same trip would be told two ways. Under the old alerts wording, a trip that left the stream before its start was withdrawn, so its alert was suppressed, while the pipeline still counted it as an announced cancellation in the published numbers. A rider could look at the line page, see a cancellation they were subscribed to, and have no email. ADR-031 picks one rule for both, and the detector PR must include a test that feeds the same sequence of states to both and compares the answers.

</details>

## 4. The outbox already prevents duplicate alerts. What does Resend's `Idempotency-Key` add?

**Your answer:**

>

<details>
<summary>Model answer</summary>

It closes one remaining window. The worker marks a row `sending`, commits, calls Resend, then marks it `sent`. If the worker dies after Resend accepted the email but before `sent` is written, the sweeper puts the row back and it is sent again. Our database can't know the first send succeeded. With the outbox row's `dedupe_key` as the idempotency key, Resend recognises the retry and returns the first result without sending a second email. Keys last 24 hours, and the retry schedule gives up after about 80 minutes, so no retry happens after its key has expired. The email is rendered once and stored, because Resend rejects the same key with a different body (a 409).

</details>

## 5. Why does the adapter call Resend with `httpx` and not Resend's own Python SDK, and what is the free plan's real limit for this product?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Sending an email is one JSON POST. The SDK would be a new dependency inside the API's request path for that one call, and the project's rule is that anything outside the stack list needs a measured reason. `httpx` is already there, and its transport can be replaced in tests, so no test can reach the network. The limit that matters is 100 emails a day for the whole account, counted per recipient on a UTC day. That is plenty for building and the first riders, and not enough for the launch-week target of 100 riders, since sign-in links count too. Going over returns a 429, which is treated as a failed send and raises an ops alert, so it is seen instead of silently dropping alerts.

</details>
