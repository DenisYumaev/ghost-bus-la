# Quiz 069 · The event and outbox tables

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this check prevent?

```sql
CONSTRAINT alert_outbox_dedupe_key_form CHECK (
    dedupe_key = commute_id::text || ':' || cancellation_event_id::text || ':' || alert_type
)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

A key built any other way. The unique constraint on `dedupe_key` is what makes one alert per commute per event, but only if every writer builds the key the same way. If one code path added a timestamp, or formatted the id differently, two rows for the same commute and event would have different keys and both would be sent. With the check, such a row is refused at insert.

</details>

## 2. The detector has `UPDATE (status, suppress_reason)` on the outbox. Why can't it mark an alert sent?

**Your answer:**

>

<details>
<summary>Model answer</summary>

`alert_outbox_sent_has_time` requires `sent_at` to be set exactly when the status is `sent`, and the detector has no right to update `sent_at`. Setting the status alone fails the check; setting `sent_at` fails the grant. Its INSERT is column-level too, without `status` or `sent_at`, so it can't insert a row that already looks sent. Only the worker, which will have that column, can do it.

</details>

## 3. Why does deleting an event with alerts fail, while deleting a rider removes their alerts?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The outbox's foreign key to the event has no cascade, so the default (no action) refuses the delete: an event is the record of what Metro announced, and the alerts refer to it. The keys to the user and the commute are `ON DELETE CASCADE`, because account deletion is a hard delete of everything personal (API spec section 6). The cascade runs with the table owner's rights, so the `api` role needs no DELETE on the outbox.

</details>

## 4. Why add `claimed_at`, when `next_attempt_at` already exists?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The sweeper returns rows stuck in `sending` for more than 2 minutes, a worker that died mid-send. That needs when the row was claimed. `next_attempt_at` means "when it may be tried next"; reusing it for the claim time would mix two meanings in one column, and a later change to the retry schedule would silently change the sweeper.

</details>

## 5. Why create the role NOLOGIN?

**Your answer:**

>

<details>
<summary>Model answer</summary>

A migration never holds a password (0002 does the same). Login is turned on by `python -m ghostbus_api.roles` from a password in SSM, which the detector's deploy will add. If this PR also required that password, the next API deploy would fail, because SSM doesn't have it yet. NOLOGIN means the role exists, with its grants testable, but nothing can use it until it's meant to.

</details>
