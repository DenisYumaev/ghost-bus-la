# ADR-008: Alerts go through a transactional outbox: at-least-once, made effectively-once by keys

- **Status:** Accepted
- **Date:** 2026-12-27
- **Supersedes:** nothing. Writes out `docs/SPEC.md` section 5, row 008 (alerts spec sections 3 and 5; CLAUDE.md hard rule 4).
- **Evidence:**
  - Migration 0005 created `app.alert_outbox` with a unique `dedupe_key` that must equal `<commute_id>:<cancellation_event_id>:<alert_type>` (PR #90).
  - Resend takes an `Idempotency-Key` header and keeps keys for 24 hours (ADR-032).
  - The retry schedule is 15 s, 60 s, 4 min, 15 min, 1 h, then `dead` (alerts spec section 5.4): about 1 h 20 min from the first attempt to the last.

## Context

An alert involves two systems that can't share a transaction: Postgres, where the cancellation and the commutes are, and the email provider. A process can crash between any two steps. If the detector sent email itself, a crash after the send and before the commit would send again on restart, and a crash after the commit and before the send would lose the alert. Hard rule 4 forbids both.

## Decision

1. **The event and its alerts are written in one transaction, with the cursor.** For each snapshot the detector upserts events, inserts one outbox row per matched (commute, event), and advances `ops.consumer_cursor`, then commits. A crash anywhere redoes the whole snapshot; unique keys make the redo harmless (alerts spec section 3.3).
2. **Delivery is a separate worker that never holds a transaction across a network call.** It claims due rows with `FOR UPDATE SKIP LOCKED`, marks them `sending`, commits, and only then calls the provider. The result is written in a new transaction (alerts spec section 5.2).
3. **At-least-once, made effectively-once by two keys.**
   - `dedupe_key` is unique, and inserts use `ON CONFLICT DO NOTHING`, so a replayed snapshot or a reverse match adds no second row.
   - The same key is the provider's idempotency key. A worker that dies after the provider accepted an email retries it, and the provider absorbs the retry.
4. **Every row ends in a final state, decided by the worker:** `sent`, `suppressed` with a reason, or `dead`, which pages the owner. A sweeper returns rows stuck in `sending` for 2 minutes, so a worker that died mid-send can't strand one. The full state machine and suppression rules are in alerts spec section 5.
5. **No broker.** The outbox table is the queue; the worker polls it.

## Why

The outbox makes "the alert exists" part of the same commit as "the cancellation was seen", so the database can't say one without the other. Everything after that commit can be retried safely, because every step is keyed. This is the standard answer when a database write and a message must both happen or neither: the message becomes a row first.

Retries stay inside the provider's 24-hour key window: the last retry is about 1 h 20 min after the first attempt, and a row past its `too_late` cutoff is suppressed instead of sent.

## Alternatives considered

- **Send inline from the detector:** lost or duplicated on a crash, as above.
- **A broker between detector and worker** (SQS, Kafka): delivers the message, but the event write and the publish are again two systems, so it needs an outbox anyway to be safe, plus a service to run for one consumer.
- **`LISTEN`/`NOTIFY` instead of polling:** lower latency, but a notification sent while no worker listens is lost. It could be added later as a wake-up on top of polling, never instead of it.
- **Exactly-once delivery:** not achievable across two systems without a shared transaction. Stating at-least-once plus idempotency is the honest guarantee.

## Consequences

- The worker polls. At the planned volume a query every few seconds costs nothing measurable, and the partial index on due rows keeps it cheap.
- Correctness depends on the keys being right, so the database checks the `dedupe_key` format rather than trusting the code (migration 0005).
- One rider can have two rows for one event (overlapping commutes); the worker suppresses the second as `duplicate` (alerts spec section 5.3, owner decision 2026-12-27), so delivery stays one email per rider per trip.
- If the provider ever stops honoring idempotency keys, the window "accepted, then crashed before marking `sent`" can send twice. The replay and crash tests (alerts spec section 10) are where that would show.

## Would change if

- More than one consumer needs the events, or volume outgrows polling one table: put SQS between detector and workers, keeping the outbox as the source (SPEC section 5's scale-up path).
- The provider drops idempotency keys: track provider message IDs and check before resending.
