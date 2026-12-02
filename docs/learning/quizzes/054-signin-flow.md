# Quiz 054 · The sign-in flow

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```sql
UPDATE app.magic_link SET consumed_at = now()
WHERE token_hash = :h AND consumed_at IS NULL AND expires_at > now()
RETURNING email::text
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It marks a sign-in link as used and returns its email, in one statement, only if the link exists, hasn't been used and hasn't expired. Zero rows back means "no": the caller can't tell which of the three reasons applied, so a client can't either. Because the check and the write are the same statement, two simultaneous attempts can't both succeed.

</details>

## 2. What does this do?

```sql
SELECT pg_advisory_xact_lock(hashtextextended(lower(:email), 1))
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It takes an advisory lock, a lock on a number instead of a row, held until the transaction ends. The number is a hash of the lowercased email. Two requests for the same email then run one after the other: the second waits, and when it counts the last hour's links it sees the first one's insert (each statement takes a fresh snapshot under READ COMMITTED). A row lock couldn't do this, because before the first link there is no row to lock.

</details>

## 3. What breaks if…

…`verify` first ran `SELECT … FROM magic_link WHERE token_hash = :h`, checked `consumed_at` in Python, and then ran the `UPDATE`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Two requests arriving together (a double click, or an email scanner and the rider) could both read the row before either updates it, both see it unused, and both create a session. The link would no longer be single use. `test_a_second_verification_waits_for_the_first_and_then_fails` holds the first attempt's transaction open, shows the second is waiting on a lock, commits, and requires the second to get nothing.

</details>

## 4. What breaks if…

…`request_link` sent the email itself, inside the transaction?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Two things. A slow or hanging email provider would keep the transaction, its connection and the advisory locks open, so other sign-in requests for that address would queue behind it. And if the transaction rolled back after the send, the rider would hold an email whose link was never stored. Returning the message and sending after commit avoids both; the remaining failure (committed but not sent) costs the rider one of their three hourly requests.

</details>

## 5. How would you change it to…

…add "sign out of all devices"?

**Your answer:**

>

<details>
<summary>Model answer</summary>

`DELETE FROM app.session WHERE user_id = :u`, in `repos/accounts.py`, using the existing index on `session (user_id)`. It works immediately because sessions are rows the server looks up on every request. With signed, self-contained tokens (JWTs) there would be nothing to delete, which is why ADR-009 rejected them.

</details>
