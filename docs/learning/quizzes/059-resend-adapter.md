# Quiz 059 · The Resend adapter

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do, and why three outcomes instead of one?

```python
status, code = response.status_code, _code(response)
if code in _QUOTA_CODES:
    return MailQuotaError(status, code)
if code in _NEVER_RETRY_CODES:
    return MailPermanentError(status, code)
if status in _RETRY_STATUSES or status >= 500:
    return MailTemporaryError(status, code)
return MailPermanentError(status, code)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It turns a refused request into the error the caller acts on. The provider's error code is checked before the status because one status can mean two things: a 429 is either a rate limit (retry soon) or a used-up quota (retry, and tell the owner), and a 409 is either "the first request with this key is still running" (retry) or "this key was already used with a different body" (a bug; retrying can never work). After the codes, the status decides: 408, 409, 429 and any 5xx are temporary, everything else is permanent.

</details>

## 2. What does `raise MailTemporaryError(0, type(error).__name__) from None` do, and why `from None`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

When the request never got an answer (a timeout, no connection), it raises the adapter's own error with status 0 and the class name of the `httpx` error, for example `ConnectTimeout`. `from None` removes the original exception from the chain. Without it, a traceback would print the `httpx` error too, and that object holds the request: the rider's address, the sign-in link in the body, and the `Authorization` header with the API key.

</details>

## 3. What breaks if `send` retried a failed request three times before raising?

**Your answer:**

>

<details>
<summary>Model answer</summary>

For sign-in, the request thread would be held for up to four timeouts (40 seconds) while the rider waits, and with a small thread pool a provider outage would stall unrelated requests. For alerts, the outbox already has a retry schedule (15 s, 60 s, 4 min, 15 min, 1 h); a second, hidden schedule inside the adapter would multiply the attempts and make "how many times was this tried?" unanswerable from the outbox row. Sign-in links carry no idempotency key, so a retry after a lost answer could also send the same link twice.

</details>

## 4. What breaks if the error message included the provider's `message` field?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Riders' email addresses would reach the logs. Resend's validation errors can quote the recipient ("Invalid `to`: rider@example.org"), and the router logs the error text. The deploy log is public (ADR-030), and the API's logging rule is no emails and no tokens. So the error keeps only the status and the provider's error code, and the code is reduced to letters, digits and underscores in case the body isn't what the documentation says.

</details>

## 5. How would you change the adapter to add a second provider as a failover?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Write a second class with the same `send(message) -> str` and the same three errors, then a small `FailoverMailer` that holds both: it calls the first and, on `MailTemporaryError` only, calls the second. Permanent errors don't fail over, since a bad address is bad everywhere. The catch is idempotency: the key only deduplicates within one provider, so if the first provider accepted the email and the answer was lost, the second sends a duplicate. For alerts that would need the outbox row to record which provider was tried. ADR-018 names this as the scale-up path; nothing measured asks for it yet.

</details>
