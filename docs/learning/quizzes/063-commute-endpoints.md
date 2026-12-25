# Quiz 063 · The commute endpoints

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do, and why is it the first statement of `create`?

```sql
SELECT pg_advisory_xact_lock(3, hashtext(CAST(:u AS text)))
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It takes a lock that exists only by agreement: any transaction asking for the same number waits until the holder's transaction ends ("xact" means it is released at commit or rollback). The key is two numbers: 3, a class for "commute writes", and a hash of the rider's id. Two-number keys live in a separate key space from the single 64-bit keys the sign-in limits use, so the two kinds of lock can never be mistaken for each other. (An earlier draft used `hashtextextended(..., 3)` and called the 3 a namespace; it is only a hash seed, and all such keys share one space.) It comes first because everything after it (count the rider's commutes, refuse an 11th, insert) must happen as one step. Without it, two requests at 9 commutes could each count 9 and each insert.

</details>

## 2. What does this do?

```sql
INSERT INTO app.commute (...) VALUES (...)
ON CONFLICT ON CONSTRAINT commute_one_per_window DO NOTHING RETURNING id
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It inserts the commute unless the rider already has one with the same line, direction, stop and window (the unique constraint from migration 0004), in which case it does nothing and returns no row. The router turns "no row" into a 409. Unlike catching the unique-violation error, nothing fails inside the transaction, so it stays usable.

</details>

## 3. What breaks if `get` looked a commute up by `id` alone?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Any signed-in rider could read, edit or delete anyone's commute by putting its id in the URL: an insecure direct object reference. Commutes reveal where someone waits for a bus and when. Ids are random UUIDs, which makes guessing hard but isn't access control; an id can leak through a shared screenshot or a log. Every query includes `user_id = :u` with the rider taken from the session, and another rider's id gets the same 404 as a missing one.

</details>

## 4. Why can't a PATCH change the line or stop, when it can change the window?

**Your answer:**

>

<details>
<summary>Model answer</summary>

The line, direction and stop decide which trips the commute matches; the window and days only narrow that. Changing the stop is a different commute: different trips, a different line to validate, and alerts already matched to the old one would describe the wrong place. Requiring delete-and-save keeps "this commute id" meaning one place for its whole life, which the alert history will rely on.

</details>

## 5. How would you change it to let a rider have overlapping windows at one stop without getting two alerts for one cancellation?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Keep the commutes as they are and de-duplicate at the alert. Matching would produce one row per commute, but the outbox's dedupe key would be per rider and event (`user_id:event_id:type`) instead of per commute, or the claim step would suppress a second pending alert for the same rider and event. The alternative, refusing overlapping windows when saving, is simpler for alerts but surprising for riders, who may keep a "morning" and an "early start" commute on purpose. It is logged in `docs/ideas.md` for the matching PR.

</details>
