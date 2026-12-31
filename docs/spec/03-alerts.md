# 03 · Alert engine

The hot path: from a new cancellation in Metro's feed to an email in a rider's inbox. This is the strongest software-engineering story in the project, so it is specified tightly.

## 1. Goals

| Goal | Target |
| --- | --- |
| **Never duplicate:** one outbox row per commute per canceled trip, and one email per rider per canceled trip (section 5.3, `duplicate`), under any crash, retry, or replay | Zero duplicates; proven by tests |
| **Never silently drop:** every match becomes `sent`, `suppressed` (with a reason), or `dead` (and pages the owner) | No row stays `pending` or `failed` past 15 minutes |
| **Fast:** p95 of `sent_at − first_seen_at` | ≤ 120 s |
| **Honest:** say what Metro announced, when, and where the data comes from | Every email |

Latency is measured from when this system first saw the cancellation in a snapshot. Trip-update snapshots are cut every 60 seconds, so a cancellation can be up to a minute old when first seen, plus whatever delay Metro's own systems add. Say so on the method page.

## 2. Services

- **`detector`**: turns cancellation snapshots into events and outbox rows. One instance.
- **`alert-worker`**: delivers outbox rows. Written so that several instances could run safely, even though one is enough.

Both use Postgres only. No message broker (ADR-008).

## 3. Detection

### 3.1 Input

`detector` watches the spool directory for new `trip_updates` snapshot files (written atomically by `ingest`). Announced cancellations are the trips in a snapshot whose `scheduleRelationship` is `CANCELED`; Metro's separate canceled-service API is dead (`docs/research/day1-probe.md`). It processes them in filename order and stores its position in `ops.consumer_cursor`. On restart it resumes after the last committed file. If the spool has been cleaned past the cursor, it catches up from S3.

It never calls Metro itself. This keeps one source of truth for what was fetched and makes every run replayable.

**As built (2026-12-31):** `ghostbus_detector/spool.py` lists `<spool>/trip_updates/<cut>_<sha16>.ndjson.gz` after the cursor, which is the last committed file's name (fixed-width names sort in time order; the cursor's own file may be gone). A snapshot's `fetched_at` is the cut time in its name: the fetch log's `fetched_at` truncated to the second, exactly equal for cuts on the grid (only ingest's final cut at shutdown is off it). `snapshot.py` reads one file with the shared parser and line reader, `ghostbus_core.frames` (moved there from `ghostbus_decode` so both paths read frames the same way, ADR-006 decision 3). **Before the detector deploys:** ingest's janitor today deletes any uploaded spool file older than 48 hours without looking at the cursor (`ghostbus_ingest/uploader.py`), so either it learns to read the cursor (pipeline spec section 2.4, step 5) or the S3 catch-up above is built. Without one of them, a detector stopped for two days would skip snapshots.

### 3.2 Stable key

`source_key` is the stream's `tripId`, and `service_date` is its `startDate`. Together they identify one run of one trip and stay the same across snapshots. `source` is `trip_update`. Write a test that proves two snapshots of the same cancellation produce one event.

### 3.3 Diff, per snapshot

A trip's state in a snapshot is its chosen report: the newest by Metro's timestamp, then the one with a vehicle, then entity key, the same order as `stg_trip_reports` (ADR-031 decision 1). Metro sometimes publishes a trip twice in one snapshot, and the stale copy can still say `SCHEDULED`.

For each trip whose state in the snapshot is `CANCELED`:

1. Compute `source_key` and `service_date`.
2. Upsert into `app.cancellation_event` on `(source, source_key, service_date)`: insert with `first_seen_at = fetched_at`, or update `last_seen_at`. If the event was withdrawn, clear `withdrawn_at` and return its outbox rows suppressed as `withdrawn` to `pending`: the trip was canceled a second time (ADR-031 decision 4; 11 of 145 returns to `SCHEDULED` in `docs/research/cancellation-withdrawals.md`).
3. If the row was inserted (a new event), run matching (section 4) **in the same transaction**.

Then, for open events:

4. If the trip's state is `SCHEDULED` in this snapshot and the snapshot's `fetched_at` is before the event's `scheduled_start`, set `withdrawn_at` (the cancellation was pulled; P1 sends a "may be running again" follow-up). An event with no `scheduled_start` is never withdrawn. A trip that is merely absent from a snapshot is not withdrawn either: the event stays open until step 5 closes it. ADR-031 is the source of this rule, and `rt_canceled` in the pipeline follows the same one (pipeline spec section 6.2), so alerts and outcomes agree.
5. If the trip's scheduled end has passed, close the event. An event with no scheduled times (its trip isn't in the schedule version in force) closes once 30:00 on its service date has passed (the service-date rule, pipeline spec section 5), so unmatched events don't stay open for ever. Canceled entries stay in the stream for hours after the trip's time, so events close by time, never by absence.

On its first run the detector sees cancellations that were announced before it started. It records them as events with `first_seen_at` set to that snapshot, and the `too_late` rule keeps stale ones from being sent.

Commit the event upserts, the outbox inserts, and the cursor advance in **one transaction per snapshot**. A crash anywhere means the whole snapshot is redone, and the unique keys make the redo harmless.

### 3.4 Fail closed

If a snapshot fails to parse, or its schema fingerprint isn't approved, the detector does not guess. "Fails to parse" means the file as a whole: it can't be read, isn't complete gzip, or its content doesn't match the hash in its name. A single frame that fails validation is skipped and counted (`n_quarantined`), and so is a frame without `startDate` (`n_no_service_date`). If the trip has no other report in the snapshot, that only delays an alert, because absence never withdraws (ADR-031 decision 3). If Metro sent the trip twice and the newer copy is the bad one, the stale copy becomes the trip's state and can withdraw or reopen an event; the batch decode skips the same frame, so alerts and the site still agree. Failing the snapshot instead would stop every alert for one bad frame. **Owed before the detector deploys:** an alert when trip-update snapshots have `n_quarantined` or `n_no_service_date` above zero, so a repeated bad shape is seen rather than silently flipping states. Feed shape changes are what the fingerprint check is for. The approved set (`config/approved_schemas.toml`, pipeline spec section 7) doesn't exist yet; the detector computes the fingerprint and the check arrives with the per-snapshot transaction or the schema-drift work, whichever is first. It leaves the cursor where it is, raises a `detector_blocked` alert, and retries the same file every minute. Raw data keeps landing through `ingest` regardless. A snapshot logged as partial is processed like any other: absence never withdraws an event (ADR-031), so a dropped connection can't be read as "everything was reinstated", and an explicit `SCHEDULED` report still counts.

## 4. Matching events to commutes

A commute matches an event when the canceled trip is scheduled to depart the commute's stop, on one of the commute's days, inside the commute's time window. The window includes its start and excludes its end (`window_start <= departure < window_end`; owner, 2026-12-27): a trip at 08:00 belongs to an 08:00–09:00 commute, not to a 07:00–08:00 one.

**Overlapping commutes** (07:00–08:00 and 07:30–08:30 at the same stop) each get their own outbox row; the duplicate is suppressed at claim time (section 5.3), so the rider gets one email per canceled trip. The rule keys on rider and event, not stop: a rider with commutes at two stops of the same trip also gets one email, naming the earliest departure (owner's choice, 2026-12-27: one email per rider per canceled trip).

A window must end before 24:00 (API spec section 4.3), so with the half-open rule a departure in the last minute before midnight (23:59:xx) matches no commute. Accepted: it is one minute a day, and a rider who needs it creates a commute starting at 00:00 the next day. The detector's match and the API's reverse match (below) use the same `>= start and < end` predicate.

- The event's line, direction and scheduled start and end come from the schedule, never from the feed: the detector looks the trip up in `serving.trip` by (version in force on the service date, `trip_id`). The feed's `routeId` and `directionId` are optional, and a missing or wrong one would silently match no commute; the schedule's `line` is also the exact name a commute stores. The feed's route is used only to name the line of an unmatched event (below), which alerts nobody.
  - The two tables hold the same trips in the warehouse (a dbt test), but publish swaps each table in its own transaction, so in Postgres they can disagree during a publish, or until the next one if one table fails. A trip found in `serving.trip` with no rows at all in `serving.trip_stop_time` for that version is therefore treated as unmatched (recorded, counted, no alert), never as "no commute matches".
  - `app.cancellation_event` requires `scheduled_end > scheduled_start`. A trip whose `end_s` equals its `start_s` (a one-stop trip; none in Metro's schedules so far, where the shortest trip is 480 s) is stored with its end one second after its start, so one odd trip can't fail a snapshot's transaction. dbt refuses an end before the start.
- Resolve the trip's departure time at the rider's stop from `serving.trip_stop_time` for the schedule version in force. Convert with the service-date rule (pipeline spec, section 5) to a UTC timestamp, then to local calendar date and time in `America/Los_Angeles`.
- **A trip that serves the rider's stop twice** (loop routes: 986 trip-stop pairs in the Nov 15 schedule): the earliest visit that matches the commute's day and window is the one alerted, so `stop_departure_at` is deterministic. Still one alert per (commute, event): the `dedupe_key` has no stop sequence.
- **At a service change** the trips of yesterday's service date (up to about 27:00) still belong to yesterday's version, so `serving.trip_stop_time` and `serving.trip` keep the version in force on the newest service date built and on the day before, plus any later one (one rule for both, dbt `int_matching_versions`).
- Compare **local calendar day and time at the rider's stop**, not the service date. A trip at 25:10 on Friday's service date departs at 01:10 on Saturday, and matches a Saturday commute.
- Trip IDs in the stream matched the schedule exactly in the probe, so matching is by `trip_id`. If a canceled trip's ID isn't in the schedule version in force, don't guess: record the event, send no alert, and count it in `cancellation_events_unmatched`. A rising count usually means a new schedule version hasn't been loaded.

`serving.trip_stop_time` holds `departure_s` (GTFS seconds), not a UTC time. The detector reads the candidate rows for (version, trip, rider's stop), converts each with `ghostbus_core.service_date.to_utc` and the event's service date, and applies the day and window there, so the service-date rule has one implementation. In the sketch below, `departure_utc` stands for that converted value; the real insert takes it as a parameter.

**As built (2026-12-28).** Three pieces:

- `ghostbus_core.commute_match.match_departure`: the pure predicate (days, half-open window, earliest matching visit). In `ghostbus_core` because the detector and the API's reverse match must use the same one.
- `ghostbus_detector.schedule.trip_in_schedule`: the trip in the version in force on its service date, from `serving.schedule_version` and `serving.trip`, or nothing (unmatched). A trip with no rows in `serving.trip_stop_time` for that version, or with any value matching can't use (a NULL line, direction or time, a time out of range, an end before its start), is unmatched too: dbt refuses each of these, but one that slipped through must not fail the same snapshot every minute.
- `ghostbus_detector.matching`: `match_event` reads the candidates (active commutes on the trip's line and direction, joined to the trip's passes of each commute's stop) and applies the predicate; `insert_alerts` writes the rows. The insert selects from `app.commute` (still there, still active) instead of inserting bare values, so a commute already paused or deleted gets no row. A delete still in flight passes that check and then fails the foreign key when it commits; each insert runs in a savepoint, and that one error means "no row", so one rider's click can't undo the snapshot. The payload is passed in by the caller (the email render, a later PR).

The sketch below is the idea in one statement; the real code splits it as above.

Sketch:

```sql
insert into app.alert_outbox
  (user_id, commute_id, cancellation_event_id, alert_type, dedupe_key, stop_departure_at, payload)
select c.user_id, c.id, :event_id, 'announced_cancellation',
       c.id || ':' || :event_id || ':announced_cancellation',
       st.departure_utc,
       jsonb_build_object(...)
from app.commute c
join serving.trip_stop_time st
  on st.schedule_version = :version and st.trip_id = :trip_id and st.stop_id = c.stop_id
where c.active
  and c.line = :line and c.direction_id = :direction_id
  and (extract(isodow from st.departure_utc at time zone 'America/Los_Angeles')::int - 1) = any (c.days_of_week)
  and (st.departure_utc at time zone 'America/Los_Angeles')::time >= c.window_start
  and (st.departure_utc at time zone 'America/Los_Angeles')::time <  c.window_end
on conflict (dedupe_key) do nothing;
```

**The reverse direction:** when a rider creates or edits a commute, match it against all open events in the same transaction, so a cancellation announced an hour ago still produces an alert.

**The two directions take one lock.** Without it a pair can vanish: the detector writes an event and can't see a commute still being saved, the API can't see the event, both commit, and nothing matches them again. The lock is `ghostbus_core.commute_match.MATCHING_LOCK`, a transaction-scoped advisory lock.

- The detector takes it exclusively before its first event write in a snapshot (`matching.hold_matching_lock`; built and tested, called by the per-snapshot transaction).
- The API takes it shared when a commute is created, edited or re-activated, **before** it writes the commute (to be built with the reverse match). Taking it after could deadlock: an edit locks the commute's row, and the detector's insert waits for that row. The edit must also retry once on a deadlock (`once_more_on_deadlock`): its alert insert needs the rider's row, which an account deletion may hold while waiting for the commute.

**Rules for the per-snapshot transaction** (SQL review, 2026-12-31):

- Parse the snapshot, and do any other work that needs no database, before taking the lock. Commute saves wait while it is held, and give up after 5 seconds.
- Insert all of the snapshot's alerts before returning any withdrawn alert to `pending` (section 3.3 step 2). In the other order, a rider deleting that commute can deadlock with the detector, and the snapshot is lost and redone.

**Open, to fix before the detector deploys:** publish swaps `schedule_version`, `trip_stop_time` and `trip` one at a time. If a publish is the first to include a version already in force, then between the first swap and the last (minutes, or until the next publish if one fails) every trip looks unmatched. Events are matched only when created, so those riders would never be alerted. The three tables must swap in one transaction.

## 5. Delivery

### 5.1 State machine

```text
pending ──claim──► sending ──ok──► sent
   ▲                  │
   │                  ├─ transient error ─► failed ──(backoff)──► claimed again
   │                  └─ permanent error or 6th attempt ─► dead   (pages the owner)
   └─ suppressed (decided at claim time, with a reason)
```

### 5.2 Claiming work

```sql
select id from app.alert_outbox
where status in ('pending', 'failed') and next_attempt_at <= now()
order by stop_departure_at, id
limit 20
for update skip locked;
```

`SKIP LOCKED` lets several workers pull different rows without blocking each other. Order by departure time so the most urgent alerts go first. Mark claimed rows `sending` and commit before calling the email provider, so no database transaction is held open across a network call.

A sweeper returns rows stuck in `sending` for more than 2 minutes to `failed`. That covers a worker that died mid-send.

### 5.3 Suppression, checked at claim time

| Reason | Rule |
| --- | --- |
| `too_late` | Now is more than 2 minutes past `stop_departure_at` |
| `commute_inactive` | The commute was paused or deleted |
| `withdrawn` | The event was withdrawn before sending |
| `user_rate_limit` | More than 20 alerts to this user today (protects against a feed glitch) |
| `duplicate` | The same rider has another row for the same event and alert type that is `sending`, `sent` or `failed`, or that is `pending` and sorts before this one by `(stop_departure_at, id)`: two overlapping commutes matched one trip (owner, 2026-12-27). `failed` counts because a timeout can follow a send the provider accepted, and the retry carries the other row's idempotency key. Rows are judged in claim order inside the claim transaction, so of two rows in one batch the first becomes `sending` and the second then sees it. Two workers are kept apart by `pg_try_advisory_xact_lock` on (rider, event): a worker that can't take it skips the row this round, so no lock order can deadlock. A `duplicate` row is final: if the row that was sent later goes `dead` or `too_late`, the duplicate isn't revived (overlapping commutes at one stop share a departure and so a fate; `dead` pages the owner). Needs a migration adding the reason to `alert_outbox_suppress_reason` |

Suppressed rows are kept. The share suppressed as `too_late` is a product metric: how often Metro's announcement arrives too late to act on.

### 5.4 Sending

- One provider behind an interface, the `Mailer` of ADR-018 as extended by ADR-032: `send(message) -> message_id`, where the message carries an optional idempotency key. One real adapter (Resend) and a file-writing adapter for local development and tests.
- The email is rendered once, when the outbox row is written, and stored in `payload`. Every attempt sends those same bytes: Resend answers a repeated key with a different body with a 409 (ADR-032 decision 5).
- Pass `dedupe_key` as the provider's idempotency key. Checked 2026-12-04: Resend takes an `Idempotency-Key` header and keeps keys for 24 hours (ADR-032). If a worker crashes after the provider accepts the email but before the row is marked `sent`, the retry is then absorbed by the provider.
- Retry schedule for transient failures (timeouts, 429, 5xx): 15 s, 60 s, 4 min, 15 min, 1 h. Then `dead`.
- Permanent failures (invalid address, hard bounce): `dead` at once, and pause the user's commutes after two hard bounces.

**Delivery semantics, stated plainly:** at-least-once from detector to provider, made effectively-once by the outbox unique key and the provider idempotency key.

### 5.5 Digesting (P1)

If more than two outbox rows for the same commute become due within 60 seconds, send one email listing all affected trips.

## 6. Email content

Plain, short, readable on a phone lock screen. Text and simple HTML versions.

```text
Subject: Line 720 · 7:40 AM trip canceled (Wilshire / Western)

Metro's realtime feed marks this trip as canceled:

  Line 720 to Santa Monica
  Scheduled at Wilshire / Western: 7:40 AM, Thu Dec 3
  Next scheduled trips at your stop: 7:52 AM, 8:04 AM

First seen in LA Metro's realtime feed at 6:58 AM.
Your commute "Morning to work" has run 94% of its trips over the past 28 days.

Manage alerts: https://<domain>/account
Unsubscribe from this commute: <one-click link>

LA Bus Reliability is an independent project and is not affiliated with LA Metro.
```

The example values are illustrative. Rules: the subject carries line, time, and stop; "next scheduled trips" excludes other trips already announced as canceled; the reliability line appears only when the cell isn't suppressed; times are local; no tracking pixels.

Sender domain is authenticated with SPF, DKIM, and DMARC before the first real send.

## 7. Failure modes

| Failure | What happens | Why it is safe |
| --- | --- | --- |
| Detector crashes mid-snapshot | Transaction rolls back; snapshot is reprocessed | Upserts and `on conflict do nothing` are idempotent |
| Snapshot replayed 10 times | No new outbox rows | Unique `dedupe_key` |
| Worker crashes after claim, before send | Sweeper returns the row to `failed`; it is retried | No send happened |
| Worker crashes after send, before marking `sent` | Row retried | Provider idempotency key |
| Email provider down for an hour | Rows back off; many become `too_late` and are suppressed | Riders don't get stale alerts |
| Postgres down | Detector and worker stop and retry; `ingest` keeps archiving | Spool and S3 hold the snapshots for catch-up |
| Feed returns garbage or changes shape | Detector fails closed and pages | No false "all clear" |
| Feed outage, then recovery | Catch-up processes snapshots in order; late ones are suppressed | `too_late` rule |
| Two detectors started by mistake | Second one can't take the advisory lock and exits | `pg_try_advisory_lock` at startup |
| Clock skew | Send-time comparisons (`too_late`, retries) use database time (`now()`); the detector's withdrawal test uses the snapshot's `fetched_at` so a replay gives the same events (ADR-031 decision 2) | One clock per question |

## 8. Likely-missing flags (P1) and alerts from them (P2, gated)

Unplanned misses are the rider's worst case, and Metro's feed can't warn about them. The design below is recorded as ADR-005 when this work starts.

**Signal.** A trip is flagged **likely missing** when its scheduled start plus a grace period (10 minutes to begin with) passes with no vehicle observed on it. If a vehicle appears later, the flag is **retracted**. Trips already announced as canceled aren't flagged.

**Baseline detector (P1, M5).** A second loop in `detector` runs once a minute over the realtime snapshots in the spool, matched through the crosswalk against today's scheduled trips in `serving`. It writes flag and retract events to `app.ghost_flag`, keyed on `(trip_id, service_date, detector_version, event_type)`, so a replay is a no-op. The site shows the live list, "Likely missing right now", labeled as an estimate with its measured precision. A nightly job copies the events to gold as `fct_ghost_alerts`.

**Scoring, nightly (M6).** Once a service date is final in `fct_trip_outcomes`, score every flag, per detector version:

- **Precision:** flags whose trip ended `missed`, over flags whose trip ended `missed`, `ran`, or `partial`. Flags on `unknown` and `likely_untracked` trips are left out and reported separately.
- **Recall:** share of missed trips flagged within 15 minutes of scheduled start.
- **Detection latency:** from the deadline (start plus grace) to the flag.
- **Retraction rate.**

**Alerts from flags (P2).** Riders opt in per commute. Ship only if precision is at least 0.85 over 14 or more service days, with the lower bound of a cluster-bootstrap interval at least 0.75. Be honest about lead time: the flag fires 10 minutes after the trip should have left its first stop, so riders boarding near the start of a line get little or no warning, and the `too_late` rule suppresses those alerts. Report the share suppressed and the median lead time for the rest.

Shipping this needs a migration: the outbox gains a nullable `ghost_flag_id`, and `cancellation_event_id` becomes nullable with a check that exactly one of the two is set.

Write the result up in `docs/research/likely-missing-scoring.md` with a go/no-go. A well-argued "no-go" is as good a portfolio piece as a shipped feature.

**If it ships:** the email says "Likely not running (our estimate)", states the measured precision in plain words ("about 9 in 10 of these warnings have been right"), and a follow-up is sent if the flag is retracted.

**Streaming is not built in this plan.** A streaming version (a faster feed into Redpanda, with event-time timers and replay) is adopted only if the baseline misses its bars: p95 detection latency over 2 minutes, or precision under 0.8 at the chosen grace period, over at least 7 service days. Record the measured numbers and the decision in ADR-005 either way. "I measured the simple version and it was enough" is a stronger answer to "why not Kafka?" than adopting it by default.

## 9. Metrics

| Metric | Type |
| --- | --- |
| `alerts_detect_to_send_seconds` | Histogram |
| `alerts_outbox_rows{status}` | Gauge |
| `alerts_suppressed_total{reason}` | Counter |
| `alerts_send_attempts_total{result}` | Counter |
| `detector_lag_seconds` (now minus newest processed snapshot) | Gauge |
| `detector_blocked` | Gauge (0 or 1) |
| `cancellation_events_open` | Gauge |
| `cancellation_events_absent` (open events, start still ahead, missing from the newest snapshot; ADR-031 decision 8) | Gauge |

Alert rules and their runbook entries are in the infra spec.

## 10. Tests

- **Unit:** stable key; a departure at exactly `window_end` doesn't match, and touching windows (07:00–08:00, 08:00–09:00) each take only their own trips; `duplicate` suppression (a `failed` sibling, two siblings in one claim batch, siblings at two stops); diff logic (new, seen again, withdrawn, canceled again after a withdrawal, a stale `SCHEDULED` duplicate, expired); local day and time matching across midnight and on DST change dates; suppression rules; retry schedule.
- **Integration (real Postgres):** snapshot to outbox in one transaction; commute created after an event still matches; account deletion removes pending alerts.
- **Property-based (Hypothesis):** generate random sequences of snapshots, replays, detector crashes (abort at a random statement), and worker crashes. Invariants: at most one `sent` row per `dedupe_key`, and at most one `sent` row per (rider, event, alert type); every matched (commute, event) pair has exactly one outbox row; no row is `sent` after its `too_late` cutoff; for any sequence of states, the event's final withdrawn flag equals `not rt_canceled` as the pipeline computes it (ADR-031 decision 7).
- **Replay test:** a recorded day of real cancellation snapshots runs through detector and worker with the file adapter; the set of emails is identical across three runs.
- **Concurrency:** two workers against 500 pending rows, some of them overlapping commutes of one rider; every row is sent exactly once or suppressed as `duplicate`, and every (rider, event) gets exactly one email.
