# ADR-032: Resend is the email provider, called over HTTPS

- **Status:** Accepted (owner decision, 2026-12-04)
- **Date:** 2026-12-04
- **Supersedes:** nothing. Fills in the provider that ADR-018 left open, and adds Resend to the stack list (CLAUDE.md, "Stack").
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
3. **Alerts send `Idempotency-Key` set to the outbox row's `dedupe_key`.** Sign-in links send no key: a retried request for a link should produce a new email.
4. **A `429` for the daily or monthly quota is a send failure like any other:** 503 for sign-in, backoff and retry from the outbox for alerts. It also raises an ops alert, because it means the free plan is too small.
5. **The API key lives in SSM Parameter Store** and reaches the container as an environment variable (infra spec section 4). It is scoped to sending only.
6. **Mail is sent from a subdomain of `labusreliability.com`** with the SPF and DKIM records Resend asks for, and a DMARC record on the domain.

## Why

Deliverability is the reason to use a provider at all (ADR-018), and the three candidates all provide it. The choice came down to what else each one costs. Resend costs nothing at launch volume, needs no approval before it can send to real riders, and has the idempotency key that makes "retry after a crash" safe on the provider's side as well as ours. The outbox already prevents duplicates when our worker crashes before the provider answers; the key covers the remaining case, where the provider accepted the message and we never saw the answer.

## Alternatives considered

- **Amazon SES.** No new vendor and no API key, since the VM's role could send. But a new SES account can only send to verified addresses until AWS reviews a request for production access, which puts sign-in behind someone else's queue.
- **Postmark.** A provider built for transactional mail. Not compared in depth: Resend's free plan already covers launch, and nothing measured says its delivery is a problem.
- **Resend's Python SDK.** Fewer lines in the adapter, but a new dependency in the API's request path for one HTTP call.

## Consequences

- **The free plan caps alerts at 100 a day.** That is enough for launch (a handful of riders) and far too little for a bad service day with many subscribers. The `user_rate_limit` and `too_late` rules don't protect the account-wide quota.
- Resend is the one processor that sees riders' addresses; the privacy page names it (infra spec section 12).
- The idempotency window is 24 hours. An alert is suppressed as `too_late` minutes after departure, so no retry can outlive its key.
- Still to do in the adapter PR: the API key, the DNS records, and a live check that a sign-in link lands in the inbox.

## Would change if

- Daily sends pass about 50 (half the quota): move to the paid plan, which is more than half of today's monthly bill, or compare SES on price in a new ADR.
- Mail lands in spam after the domain is authenticated: compare providers on measured delivery.
- Resend proves unreliable: add a second adapter as failover behind the same interface (ADR-018).
