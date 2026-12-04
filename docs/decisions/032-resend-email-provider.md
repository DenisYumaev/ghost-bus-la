# ADR-032: Resend is the email provider, called over HTTPS

- **Status:** Accepted (owner decision, 2026-12-04)
- **Date:** 2026-12-04
- **Supersedes:** nothing. Fills in the provider that ADR-018 left open, extends its `Mailer` interface (decision 3), and adds Resend to the stack list (CLAUDE.md, "Stack").
- **Evidence:** Resend's documentation, read 2026-12-04: account quotas (`resend.com/docs/knowledge-base/account-quotas-and-limits`), idempotency keys (`resend.com/docs/dashboard/emails/idempotency-keys`), and the send endpoint (`resend.com/docs/api-reference/emails/send-email`). This records the `VERIFY` from `docs/SPEC.md` section 10.

## Context

ADR-018 put email behind a `Mailer` interface and left the provider to the owner. Until one is configured, sign-in answers 503 in production. The provider has to deliver sign-in links and cancellation alerts to riders' inboxes, cost little or nothing at launch volume, and let an alert be retried without sending it twice (hard rule 4).

What the documentation says:

| Question | Answer |
| --- | --- |
| Free plan volume | 100 emails a day and 3,000 a month. The day is a UTC calendar day. Each recipient counts as one email |
| Over the quota | A `429` with `daily_quota_exceeded` or `monthly_quota_exceeded` |
| Request rate | 10 requests a second per team; a `429` above it |
| Idempotency | An `Idempotency-Key` header on `POST /emails`, up to 256 characters, kept 24 hours. A repeat returns the first successful response. A failed request isn't stored, so it can be retried with the same key. The same key with a different body, or while the first request is still running, is a `409` |
| Domains on the free plan | 3 verified domains |
| First paid plan | $20 a month for 50,000 emails, with no daily limit |

## Decision

1. **Resend sends all production email.**
2. **The adapter calls `POST https://api.resend.com/emails` with `httpx`.** No SDK: the call is one JSON request, `httpx` is already in the stack, and tests can mock its transport.
3. **The interface is ADR-018's `Mailer`, extended, not a second one.** `Message` gains an optional `idempotency_key` and an optional HTML part, and `send` returns the provider's message id. The alerts spec's `EmailProvider` is this interface under its older name (section 5.4 is updated here). The code stays in `services/api` (`mail.py`) while the API is its only user, and moves to `ghostbus_core` in the PR that adds the alert worker, since shared logic lives there (SPEC section 4).
4. **Alerts send `Idempotency-Key` set to the outbox row's `dedupe_key`.** Sign-in links send no key: a retried request for a link should produce a new email.
5. **An alert's email is rendered once and stored in the outbox row's `payload`,** so every attempt sends identical bytes. Parts of the email can change between attempts (the next scheduled trips, the reliability line), and Resend answers the same key with a different body with a `409`. A `409` for a body mismatch is therefore a bug: the row goes `dead` and raises an ops alert. A `409` because the first request is still running is transient and follows the retry schedule.
6. **A `429` for the daily or monthly quota is a send failure like any other:** 503 for sign-in, the normal retry schedule for alerts. It also raises an ops alert, because it means the free plan is too small.
7. **The API key lives in SSM Parameter Store** and reaches the container as an environment variable (infra spec section 4). It is scoped to sending only.
8. **Mail is sent from a subdomain of `labusreliability.com`** with the SPF and DKIM records Resend asks for, and a DMARC record on the domain.

## Why

Deliverability is the reason to use a provider at all (ADR-018), and the three candidates all provide it. The choice came down to what else each one costs. Resend costs nothing at launch volume, needs no approval before it can send to real riders, and has the idempotency key that makes "retry after a crash" safe on the provider's side as well as ours. The outbox already prevents duplicates when our worker crashes before the provider answers; the key covers the remaining case, where the provider accepted the message and we never saw the answer.

## Alternatives considered

- **Amazon SES.** No new vendor and no API key, since the VM's role could send. But a new SES account can only send to verified addresses until AWS reviews a request for production access, which puts sign-in behind someone else's queue.
- **Postmark.** A provider built for transactional mail. Not compared in depth: Resend's free plan already covers launch, and nothing measured says its delivery is a problem.
- **Resend's Python SDK.** Fewer lines in the adapter, but a new dependency in the API's request path for one HTTP call.

## Consequences

- **The free plan caps all email at 100 a day,** sign-in links and alerts together. That covers building and the first riders. It does not cover the launch-week target of 100 riders (SPEC section 1): 100 sign-in links alone would use the day's quota. The `user_rate_limit` and `too_late` rules don't protect the account-wide quota.
- **An alert that hits the quota is lost, on purpose.** The retry schedule gives up after about 80 minutes (alerts spec section 5.4), well before the quota resets at midnight UTC, and an alert for a departure that has passed is worthless anyway. The ops alert is the signal to move to the paid plan.
- Resend is the one processor that sees riders' addresses; the privacy page names it (infra spec section 12).
- The idempotency window is 24 hours. The retry schedule ends about 80 minutes after the first attempt (15 s, 60 s, 4 min, 15 min, 1 h, then `dead`), so no retry can outlive its key.
- Still to do in the adapter PR: the API key, the DNS records, and a live check that a sign-in link lands in the inbox.

## Would change if

- Daily sends pass about 50 (half the quota), or the public launch is a week away, whichever comes first: move to the paid plan, which is more than half of today's monthly bill, or compare SES on price in a new ADR.
- Mail lands in spam after the domain is authenticated: compare providers on measured delivery.
- Resend proves unreliable: add a second adapter as failover behind the same interface (ADR-018).
