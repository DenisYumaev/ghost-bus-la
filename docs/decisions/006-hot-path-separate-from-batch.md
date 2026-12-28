# ADR-006: The alert hot path is separate from the batch pipeline

- **Status:** Accepted
- **Date:** 2026-12-27
- **Supersedes:** nothing. Writes out `docs/SPEC.md` section 5, row 006, for the detector (alerts spec sections 2 and 3).
- **Evidence:**
  - The alerts goal is p95 of 120 s from first sighting to send (alerts spec section 1).
  - The batch path today: the open-date build sees data up to about an hour old, because the fetch log uploads when each hour closes (ADR-029, Consequences), and the full build of 41 service dates took 479 s on the laptop (CLAUDE.md, Dec 27). It is built and published by hand until M4.
  - Trip-update snapshots land in the spool every 60 s, written atomically by `ingest` (pipeline spec section 3).

## Context

Two consumers read the same trip updates. The site's statistics need correctness over whole service dates: reconciled, reproducible, rebuilt when a rule changes. Alerts need seconds: a rider waiting for a 7:40 bus is helped by an email at 7:15, not by a table rebuilt at 8:30. One path can't meet both without one of them paying for the other.

## Decision

1. **Two paths from the same raw bytes.** `ingest` writes each snapshot to the spool and then to bronze. The batch path (compact, decode, dbt, publish) reads bronze for statistics. The hot path, the `detector`, reads the spool directly and writes `app.cancellation_event` and `app.alert_outbox` in Postgres. Neither waits for the other.
2. **The detector depends on nothing from the batch path.** Its inputs are the spool, Postgres and `ghostbus-core`; no DuckDB, dbt or derived output, so a slow or broken batch build can't stop alerts. If the spool has been cleaned past its cursor, it catches up from S3 (alerts spec section 3.1) with a read-only S3 client, the same library `ingest` uses; that read is of bronze, the raw snapshots, never of batch output.
3. **The two paths agree on what Metro said, by sharing rules and testing them against each other.**
   - A trip's state in a snapshot is its chosen report, in the order of `stg_trip_reports` (ADR-031 decision 1): `ghostbus_detector.reports.choose`.
   - Withdrawal follows ADR-031, and a property test checks that the detector's final withdrawn flag equals `not rt_canceled`, written out from the SQL, for any generated sequence of states (`services/detector/tests/test_detector_events.py`).
   - Service-date math has one implementation, `ghostbus_core.service_date`, used by both.
4. **The hot path reads one batch product: the schedule.** Matching needs each trip's departure at the rider's stop, and the detector reads it from `serving.trip_stop_time` (published by the batch path, alerts spec section 4) rather than parsing the GTFS ZIP itself. A trip missing from it is recorded as an event and counted as unmatched, never guessed.

## Why

Alerts are the product's latency-sensitive promise, statistics its correctness promise, and they fail differently. A dbt build that hits a memory limit, or a publish waiting on a dropped tunnel (the Dec 27 refresh), should delay a chart, not an alert. Keeping the detector small also keeps its failure modes few: it can fail closed on a snapshot it can't parse (alerts spec section 3.4) without anything else depending on it.

Agreement is the price of two paths. Rather than hoping two implementations stay in step, the rules that decide "was this trip canceled" are written once where possible and checked against each other where not.

## Alternatives considered

- **Alerts from the batch path** (the open-date build every 10 minutes): one implementation, but at least 10 minutes of build cadence, and today up to an hour of data lag (ADR-029). That is 5 times the 120 s goal at the planned cadence, and about 30 times with today's hour of lag.
- **One streaming pipeline for both** (a broker and a stream processor computing alerts and statistics): solves both latencies, but adds a service to run and makes reproducible backfills harder. ADR-003 and CLAUDE.md's stack rule adopt new tools only on a measured need, and there isn't one; `docs/SPEC.md` section 5, row 005, names the test that would show one.
- **The detector parses the GTFS ZIP for stop times:** no dependency on the batch path at all, but GTFS parsing and versioning would live in two places, and the warehouse already builds and tests it (interview decision 15as).

## Consequences

- **A new schedule version matches only after it is published.** Until the pipeline runs on a schedule (M4), a service change can leave cancellations unmatched until the next `make publish-vm`. `cancellation_events_unmatched` makes it visible.
- The property test is only as good as its transliteration of the SQL. If `stg_cancellations` or `int_trip_observations` changes how withdrawal works, the reference in the test must change with it; a change to one without the other is a review finding.
- Several reports without an entity ID for one trip in one snapshot are collapsed by SQL into one `_noid` report, with `any_value` per column (so its fields can come from different frames), while Python keeps them separate and breaks the tie on state. The two could then differ on that trip. How often Metro sends unkeyed trip updates isn't measured yet; the fetch log's `n_unkeyed` is where to look.

## Would change if

- Batch latency drops to near the alert budget (a streaming pipeline adopted on evidence, ADR-005's path): one path could serve both.
- The two paths disagree on a real trip despite the tests: move the shared rule into `ghostbus-core` and have both call it, or have the batch path read the detector's events.
