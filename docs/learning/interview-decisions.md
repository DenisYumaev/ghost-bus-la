# Interview decisions

The trade-offs in Ghost Bus LA you should be able to defend out loud. Each entry gives the decision, why, the main alternative rejected, and what would change it, with a link to the full record. Claude adds or updates an entry in every PR that makes a decision (ADR-022).

**How to practise:** cover everything below a heading and explain it in 60 seconds. Then answer "what would you do at 100 times the scale?"

## Built

### 1. Archive first, before the product exists

- **Decision:** start recording Metro's realtime feeds on day 1, before any schedule, pipeline or UI work.
- **Why:** the realtime stream only shows the present. Every day not recorded is history you can never get back, and every reliability number depends on that history.
- **Rejected:** building the product first and archiving later. You lose the days you skip, for good.
- **Record:** ADR-001 context; `docs/SPEC.md` M0.

### 2. WebSocket snapshots as the realtime source

- **Decision:** keep one long-lived WebSocket connection per stream (vehicle positions, trip updates). Keep the latest message per vehicle or trip in memory, and cut a snapshot every 30 s (vehicles) or 60 s (trips).
- **Why:** the day-1 probe found Metro's REST realtime endpoints empty and its canceled-service API dead since 2022. The WebSocket is live and needs no key. The server re-sends the whole fleet every 3 to 4 s, so storing every message would be roughly 10 to 20 times the volume (a 30 or 60 s cut versus a 3 to 4 s loop) for no new information.
- **Rejected:** waiting for a Swiftly key (loses days of history); writing every message (10 to 20 times the volume, and every reader would have to rebuild snapshots); several connections per stream (undocumented limits on someone else's server).
- **Measured (2026-11-14):** 100% of scheduled cuts attempted (4 trip-update minutes came back empty because Metro sent nothing; they count as `unknown`, not missed); 0.49 GB a day gzipped across both feeds (raw is about 7 GB, so gzip saves 9 to 16×); about 15 GB of storage a month. The measurement set the cadences, not a guess.
- **Would change if:** Metro throttles long connections, or a Swiftly key arrives and this stream proves unreliable.
- **Record:** ADR-021; `docs/research/day1-probe.md`; `docs/research/measured-day-2026-11-14.md`.

### 3. Raw bytes in bronze, never parsed at ingest

- **Decision:** bronze stores each message exactly as received. Parsing happens downstream.
- **Why:** parsers have bugs. If you parse at ingest, a bug corrupts the data forever. With raw bytes you fix the parser and re-run over the full history. This is what makes "rebuild everything from bronze" true.
- **Rejected:** parsing to JSON or Parquet at ingest. It's easier to query on day 1, but it can't be undone.
- **Record:** ADR-001 decision 2; ADR-021 decision 2 (what "raw" means for a stream).

### 4. Content-addressed keys plus conditional writes for idempotency

- **Decision:** the S3 key is a hash of the content (`bronze/<feed>/dt=…/<sha16>.ndjson.gz`), written with `If-None-Match: *`. A `412` response means "already stored" and counts as success.
- **Why:** the same bytes always land on the same key, and S3 checks for an existing key and writes in one atomic step. A retry, a restart or a second writer can't create a duplicate or overwrite anything.
- **Rejected:** fetch time in the key with a list-before-write check. That's two requests, so two writers can both see nothing and both write: a race.
- **Know the edge case:** a 16-hex-character hash could in theory collide. At most 2,880 snapshots per feed per day (vehicle positions; trip updates is 1,440), the chance is at most about 2 in 10 trillion per day, and the full hash in the fetch log would reveal it.
- **Record:** ADR-004 decisions 1 and 2.

### 5. "Bronze is sacred" is enforced by AWS, not by code

- **Decision:** the bucket policy denies deletes on `bronze/*` and any write without `If-None-Match`, for every principal including admins. The bucket also has versioning and `prevent_destroy` in Terraform.
- **Why:** rules in a README don't stop a bug or a tired human at a terminal; a bucket policy does. Verified on 2026-11-12: an unconditional write to `selftest/`, covered by the same policy statement as `bronze/`, returned `403` even for an administrator. Deletes on `bronze/` weren't tested directly.
- **Rejected:** S3 Object Lock. It's stronger, but it can never be turned off once enabled.
- **Know the limit (an interviewer will probe this):** the deny policy stops bugs and accidents, not a determined admin. An administrator, and always the root user, can delete the bucket policy outside Terraform. That residual risk is accepted for a one-person project; if insiders were the threat, Object Lock in compliance mode is the answer.
- **Record:** ADR-004 decision 3 and its `VERIFY` results.

### 6. Spool to local disk first, then upload

- **Decision:** ingest writes each snapshot to a local spool, and a separate uploader thread sends it to S3. Local files get time-ordered names, while S3 keys use hashes.
- **Why:** an S3 outage must not lose data; the spool drains when S3 comes back (that's the M0 chaos drill). Spool files are written atomically: write to `.tmp`, `fsync` the file, rename, then `fsync` the directory. A crash therefore never leaves a half-written file that looks complete.
- **Why different names:** the spool needs time order (the detector processes oldest first), and two identical snapshots at different times must not overwrite each other. In S3, deduplication is the goal, so the key is the hash.
- **Rejected:** writing straight to S3. Simpler, but any S3 or network hiccup loses snapshots.
- **Proven (drill 2, 2026-11-16):** S3 blocked for about 10 minutes; 17 upload errors, 38 snapshots kept spooling, uploads resumed on the first retry after the block (9 s later), pending count 0 at the next check, nothing lost, no restart.
- **Record:** `docs/spec/01-data-pipeline.md` section 2.4; quizzes 010 and 012.

### 7. The uploader is paranoid about what counts as success

- **Decision:** only a `200` or a real `412` marks a file as uploaded. Before uploading, the uploader checks that a file's bytes match the hash in its name, and sets mismatches aside as `.corrupt`. Local files are deleted only after 48 hours, and only if they have an upload marker.
- **Why:** if an error such as `403` were ever misclassified as a duplicate, the janitor would delete files that never reached S3, while the fetch log said they were stored. That is silent, permanent data loss with a perfect-looking SLO. Treat every error class explicitly.
- **Record:** quizzes 011 and 012.

### 8. Completeness judged by connection uptime

- **Decision:** a snapshot is complete if the connection stayed up for the whole interval, and partial otherwise (`partial = true`, plus `connected_s` in the fetch log). Nothing is written if the connection was down for the whole interval.
- **Why:** the stream has no end-of-loop marker. Measurement showed every entity reappears within 6.74 s, well under the shortest interval of 30 s, so "connected the whole time" means "saw everything".
- **Why it matters downstream:** the fetch log lets the pipeline tell a feed outage from a quiet feed. That is what keeps an outage from being counted as missed trips.
- **Record:** ADR-021 decision 4; `docs/research/ws-cycle-timing.md`.

### 8a. The schedule download: store only new bytes, reject what isn't a ZIP

- **Decision:** fetch Metro's GTFS ZIP on start and daily at 03:00 Los Angeles time. Store it, byte for byte, only when its hash changes; each new hash is a schedule version. Refuse a body that isn't a ZIP, and wait a day instead of retrying on a permanent 4xx.
- **Why:** the hash is the only reliable version signal (Metro leaves `feed_version` empty). Bronze can never be deleted, so a stored HTML error page would become a permanent fake schedule version. Retrying a 404 every minute would hammer someone else's server for nothing.
- **It can't hurt the streams:** a bug in the download is logged and retried, never raised; the body is capped at 64 MB because it's held in memory under a 512 MB container limit; the 120 s timeout covers the whole request (httpx's timeout is per read, so a trickling server could otherwise hold it forever); and a stop signal cancels a download in flight, so a deploy restart stays fast.
- **Restarts don't duplicate:** the last stored hash is kept on disk. The S3 key includes the UTC date, so without it a restart on a new day would store the same 22 MB again, and bronze can't be deleted.
- **The DST detail:** the next run is built from tomorrow's local date at 03:00, not "last run plus 24 hours". Otherwise it would drift to 02:00 or 04:00 after a clock change.
- **Rejected:** downloading on a fixed 24-hour timer (drifts); polling hourly with full downloads (22 MB each for a file that changes about weekly). Conditional requests (`ETag`, `304`) are the upgrade if same-day freshness ever matters.
- **Record:** `docs/spec/01-data-pipeline.md` sections 2.3 and 4; quiz 018.

### 9. Watching the watcher: an external heartbeat

- **Decision:** after each good cut, ping an external heartbeat service, but only while every feed is healthy. `/healthz` on localhost reports per-feed health.
- **Why:** if the VM dies, any alerting that runs on it dies too. An outside service notices when the pings stop. Gating on every feed means a dead trip-updates stream stops the pings even while vehicle positions look fine.
- **Proven (drill 1, 2026-11-17):** ingest stopped gracefully for an hour; the DOWN email arrived about 4 minutes later (1-minute period plus 3 minutes' grace), the fetch log showed zero events for the hour, and the UP email came 2 s after the first cut on restart.
- **Record:** `docs/spec/01-data-pipeline.md` section 2.6; quiz 015.

### 10. Clean shutdown makes a final cut

- **Decision:** on SIGTERM, each stream makes a final cut, closes its socket cleanly, and the uploader makes a final pass, including the still-open fetch-log hour.
- **Why:** deploys restart the container. Without a final cut and upload, every deploy would lose up to one interval of data plus part of an hour of logs.
- **Record:** quiz 014.

### 11. One VM, SSM only, an instance role, no keys

- **Decision:** a single t4g.small with no inbound ports, reached only through SSM Session Manager. It uses an IAM instance role for short-lived credentials and requires IMDSv2.
- **Why:** about $33 a month all in, and one person can run and explain all of it. No SSH port to attack, and no long-lived keys to leak (an AWS key leaked on 2026-11-10, so this is a real story).
- **Rejected:** ECS or EKS (cost and complexity with no benefit at this load); serverless (a bad fit for a process that holds a connection open 24/7); access keys on the VM.
- **Would change if:** there's more than one API instance, or uptime needs beat what one VM can give. Then ECS behind a load balancer.
- **Record:** ADR-004 decision 5; SPEC decision register row 011.

### 12. Deploys: immutable SHA tags, health-gated, automatic rollback

- **Decision:** CI builds an image tagged with the full git SHA. The laptop deploy tool sends the deploy through SSM. The VM waits up to 180 s for Docker's health check to report healthy, records the SHA only if it's healthy, and otherwise rolls back to the previous good SHA.
- **Why full SHAs:** a moving tag like `main` makes rollback ambiguous ("previous" would mean whatever `main` points to now). The deploy tool accepts only exactly 40 lowercase hex characters, because the value is put into a shell command that runs as root on the VM. That allow-list blocks command injection. It uses `fullmatch`, because `re.match` with `$` also accepts a trailing newline (the review caught this; fixed in PR #22).
- **Rejected:** deploying a moving tag such as `main` or `latest`.
- **Record:** quizzes 016 and 017; `docs/runbook.md`.

### 13. Terraform with remote state, applies only after a reviewed plan

- **Decision:** a small bootstrap configuration creates the state bucket and keeps its own state locally. The main configuration uses S3 state with native lock files, so there's no DynamoDB table. Every `apply` follows a `plan` the owner has reviewed.
- **Why:** a bucket can't hold the state that creates it. Native S3 locking removes one resource. The resources the scrapped repo had created were imported into Terraform, not destroyed, so nothing was left unmanaged.
- **Record:** ADR-004 decision 6; `infra/bootstrap/`.

### 14. Times in UTC; service date by the GTFS rule

- **Decision:** store UTC. GTFS times count from "noon minus 12 hours" on the service date in `America/Los_Angeles`, and can pass 24:00. A trip at 25:10 on service date D runs at 01:10 local on D+1.
- **Why:** local time is ambiguous during the daylight-saving change (1:30 a.m. happens twice). Using the calendar date puts every after-midnight trip on the wrong day.
- **The DST trap:** on a clock-change day, "noon minus 12 hours" is 23:00 or 01:00, not midnight. So "seconds since local midnight" is wrong; compute from noon minus 12 hours.
- **How it's computed:** take local noon on the service date as a UTC instant, subtract 12 real hours, add the GTFS seconds. Everything after the first step is UTC arithmetic, so GTFS differences are real elapsed time: a 01:30–03:30 trip on spring-forward day takes 2 hours although the clock moves 3.
- **How it's proven:** 16 hand-checked cases in `tests/fixtures/dbt_seeds/gtfs_time_cases.csv`, including pre-03:00 times on both switch days and owl trips on the eve of each (25:30 on Oct 31 is the *first* 01:30 on Nov 1), plus Hypothesis properties with clock-change days mixed in deliberately (uniform dates hit one only about 2 days in 365). Two plausible wrong versions, "seconds since local midnight" and "wall clock with day rollover", each fail several tests. The CSV is shared so the dbt SQL version will be pinned to the same values.
- **Rejected:** a wall-clock conversion (`combine(date + h // 24, time(h % 24, …))`). It's right on 361 days a year, which is why it's easy to ship.
- **Record:** ADR-001 decision 5; `docs/spec/01-data-pipeline.md` section 5; `packages/ghostbus_core/src/ghostbus_core/service_date.py` (PR #25); quiz 021.

### 15. Never join on `trip_id` directly; use a crosswalk

- **Decision:** link sources through a crosswalk keyed on `(trip_id, service_date, schedule_version)`. Try an exact match first, then a fallback on route, direction and start time, and count whatever stays unmatched.
- **Why:** Metro's trip IDs embed a service-change tag, so every ID changes at each service change. A direct join breaks overnight, and the misses look like fake missed trips. The match rate is a tracked metric.
- **Record:** ADR-001 decision 4.

### 15a. Which schedule is in force: versions by content hash

- **Decision:** every GTFS ZIP with a new SHA-256 is a version. It's valid from the later of its `feed_start_date` and the Los Angeles date it was first seen, until the day before the next version's start. "Next" means by start date, not download order. Same-day ties go to the later sighting; the loser keeps a row with an empty range.
- **Why:** Metro's `feed_version` is empty, so the hash is the only reliable signal. Ordering by start date lets a service change published a week early wait for its date. Keeping superseded rows means anything already matched against them (an alert sent that morning) still resolves.
- **Known limits, recorded rather than guessed:** a revert to an older ZIP's exact bytes isn't detected, and a postponed service change still takes effect on its original date (SPEC section 10; the Dec 13 service change is the live test).
- **How it's proven:** hand-checked cases, plus a brute-force oracle property and a property that every hash gets exactly one row. The first draft's structure-only properties would have passed a function returning `[]`. A mutation to the UTC date fails two tests.
- **Loading it from bronze:** the bronze listing says which ZIPs exist; the earliest `written` fetch-log line says when each was first seen. A `duplicate` line's `object_key` is never used, because ingest builds it from the duplicate's own day, where nothing is stored (true of both duplicates in the real bucket). A ZIP with no `written` line stops the load instead of getting a guessed date, since that date decides the schedule in force. The pipeline's S3 wrapper refuses any write under `bronze/`, a second layer behind the bucket policy.
- **Record:** `docs/spec/01-data-pipeline.md` section 4; `packages/ghostbus_core/src/ghostbus_core/schedule_versions.py`; `pipeline/decode/src/ghostbus_decode/gtfs_versions.py`; quizzes 022 and 023.

### 15b. Schedule extraction: strict, refuse the whole version

- **Decision:** each GTFS version's tables become typed Parquet. Any value that doesn't match an exact pattern, a missing required column, a duplicate header, or a malformed row refuses the whole version, with an example. Realtime decode quarantines bad rows instead.
- **Why the difference:** a realtime row that's bad affects one observation. A schedule with gaps affects every trip resolved against it: a dropped stop time makes a real trip look missed. The previous version stays in force while a refused one is fixed.
- **Why exact patterns:** measured on DuckDB 2.0, `TRY_CAST('2.5' AS INTEGER)` is 3, `'1e2'` is 100, `'NaN'` is a valid DOUBLE, and with auto-detection a short CSV row makes the sniffer pick a different delimiter, while a row starting with `#` is dropped as a comment. All silent. Each case is now a test that fails without the fix.
- **Rebuildable:** `_SUCCESS` records the extractor version, so a stricter extractor redoes old versions rather than leaving a mix of schemas.
- **Record:** `docs/spec/01-data-pipeline.md` sections 3 and 4; `pipeline/decode/src/ghostbus_decode/gtfs_tables.py`; quiz 024.

### 15c. Compaction: rows from the fetch log, bounded files

- **Decision:** each closed UTC day's snapshots become Parquet files under `derived/compacted/`, one row per `written` or `duplicate` fetch, with the exact stored bytes. 200 snapshots per file.
- **Why rows come from the fetch log, not the bucket listing:** content addressing stores identical bytes once, but the same bytes cut at two times are two observations. Those minutes of coverage are what let the pipeline say `unknown` instead of `missed`. Fetches whose object never arrived are listed, not dropped.
- **Why bounded files:** measured, DuckDB 2.0's Parquet writer allocated one buffer the size of the whole BLOB column: 512 MiB for a day of trip updates, failing at a 512 MB limit whatever the row-group setting. Two hundred snapshots (or 64 MB) per file caps memory (peak 750 MB for the whole run, with downloads in flight) no matter how big a day gets.
- **Why a marker, not a glob:** each run writes a new `run=<id>/` folder, then `_SUCCESS` listing its files, then deletes older runs. A crash at any point leaves the previous marker pointing at a complete run, so a reader never sees a mixed or half-written day (the review found the in-place version could silently lose a row). The marker records missing fetch-log hours too, so an incomplete log is visible.
- **Proof:** Nov 14 compacted to 2,880 + 1,436 rows with 129.46 MB + 363.98 MB of payload, matching the measured-day report.
- **Record:** `docs/spec/01-data-pipeline.md` section 3; `pipeline/decode/src/ghostbus_decode/compact.py`; quiz 025.

### 15d. Decode: strict typing, quarantine, and what counts as schema drift

- **Decision:** decode is Python (one tested place): each frame is typed strictly (an integer must be a JSON integer, not `0.5` or `true`; coordinates finite and in range; timestamps epoch digits). A failing frame goes to `_quarantine` with a reason naming the field and its exact bytes. Unknown extra fields are tolerated and show up in the snapshot's schema fingerprint.
- **Why quarantine here but refuse for the schedule:** a bad realtime frame affects one observation of one vehicle; refusing a whole day of realtime data for one bad frame would create a day of `unknown` outcomes. A bad schedule row affects every trip matched against it (entry 15b).
- **What drift means, from data:** the plan said a new fingerprint triggers the drift alert. On Nov 14, 34 overnight trip-update snapshots had a different fingerprint only because an optional field was absent when few trips run. So drift is defined as a field path or type *not in the approved set*; absences don't count. Otherwise the alert would fire every night and be ignored.
- **Proof:** Nov 14 decoded to 3,331,689 vehicle rows and 42,417,214 trip-update rows, 0 quarantined; 563 distinct trips flagged `CANCELED`.
- **Record:** `docs/spec/01-data-pipeline.md` sections 3 and 10; `pipeline/decode/src/ghostbus_decode/{frames,decode}.py`; quiz 026.

### 15e. dbt reads a local, marker-filtered copy

- **Decision:** `make dbt-sync` copies only marker-listed files (decoded parts, fetch-log hours, extracted schedule versions) into a gitignored `data/`. dbt-duckdb builds there, with a thin `src_*` view over each external source.
- **Why:** a glob over S3 could read a half-written run. The local copy can be globbed safely, and DuckDB needs no S3 credentials. The views exist because dbt unit tests can't mock an external source.
- **Tested end to end:** `test_dbt.py` pushes a synthetic world through the real GTFS load, compaction, decode and sync, then runs `dbt build` with every grain, data and unit test, offline, in 2 seconds.
- **What real data caught on day one:** the G Line and J Line have no `route_short_name` (1,274 trips would have had no line). And a check query in a Los Angeles-time session shifted counts by 8 hours, which led to a rule: SQL converts time zones explicitly.
- **Record:** `docs/spec/01-data-pipeline.md` sections 5 and 6; `pipeline/dbt/`; quiz 027.

### 15f. Which report wins, and one state per fetch

- **Decision:** silver keeps one row per GTFS-rt *report* of a trip (`stg_trip_reports`). When one snapshot has two reports of the same trip, the newest by Metro's timestamp is the trip's state for that fetch. Cancellation history is that one state per fetch, ordered by fetch time. Advance notice runs from the start of the final cancellation episode.
- **Why, from data:** in 266 snapshots the two reports disagreed. In 227 of them the newer one was a cancellation without a vehicle, next to an older report still carrying the bus. "Prefer the report with a vehicle" would have hidden real cancellations. I first ordered raw reports by Metro's timestamp across fetches, expecting lingering cancellations to be stale. A VERIFY query showed the opposite: Metro re-stamps them every fetch (1,107 of 1,111). And with two live entities refreshing, raw ordering invented episodes: 5 of 11 "later final episodes" on Nov 15 were artifacts. One chosen state per fetch fixed both. The lesson: measure the assumption the rule depends on before trusting the rule.
- **What's left to the next layer:** the alerts spec withdraws a cancellation only while the trip's start is still ahead, which needs the schedule. Silver exposes `reinstated_at` and `int_trip_observations` applies the cutoff (4 of 121 reinstatements on Nov 15 came after the start).
- **Record:** `docs/research/duplicate-trip-reports.md`; `pipeline/dbt/models/staging/stg_trip_reports.sql`, `stg_cancellations.sql`; quiz 028.

### 15g. Schedule expansion, checked two ways

- **Decision:** `int_schedule_expanded` lists every trip that should run on each service date: the version in force, then `calendar` (weekday flag within its dates), plus `calendar_dates` additions, minus removals; first and last stop times converted with the noon-minus-12-hours rule.
- **How it's proven:** the SQL time macro is tested against the same 16 hand-checked cases as the Python rule (one CSV, used as a dbt seed). A mutation to a midnight anchor fails 10 of them. The day's count was re-derived independently in plain Python from the raw GTFS (`scripts/check_schedule_expansion.py`): 9,534 trips on Sunday 2026-11-15 in both.
- **Scope:** only service dates the local copy covers completely (`_sync.json`), because the UTC days around the range are partial.
- **Record:** `pipeline/dbt/models/intermediate/`, `pipeline/dbt/macros/gtfs_to_utc.sql`; quiz 029.

### 15h. Observations: what counts as "seen running"

- **Decision:** a scheduled trip is observed running if, inside its window (start −30 min to end +60 min), a vehicle position with a SCHEDULED descriptor matched it through the crosswalk, or a chosen SCHEDULED trip update carried a vehicle. Furthest progress comes from vehicle positions, not trip-update predictions. A cancellation counts only if not withdrawn before the scheduled start.
- **Why each piece:** trip updates predict the *remaining* stops, so their maximum stop sequence is always near the end; only positions show progress. Non-chosen duplicate reports can be stale vehicle assignments next to a newer cancellation. The alerts spec withdraws a cancellation only while the start is still ahead.
- **What data showed** (`docs/research/observations.md`): on Nov 15, 121 trips were both "observed" and canceled. Most were mid-trip cancellations: 76 had positions after the start, with median progress 0.21 of the route, and 84 of the 88 with positions were canceled after the last one. Twelve only waited before departure. Calling them `ran` would be wrong, so outcomes need the coverage rule (`partial`) from day one.
- **A correction worth remembering:** my first write-up said "117 canceled after the last position, median coverage 0.15". The reviewer noticed 121/117 matched an unrelated pair (the reinstatement counts) and that 0.15 didn't fit "first stop". A committed script showed the real breakdown. Ad-hoc numbers in docs are how wrong stories survive, hence hard rule 11.
- **Record:** `pipeline/dbt/models/intermediate/int_trip_crosswalk.sql`, `int_trip_observations.sql`; quiz 030.

### 15i. Outcomes v1: four labels, and the reconciliation identity

- **Decision (ADR-024):** every scheduled trip gets exactly one outcome, by section 8's table, first match wins: `ran` (observed, coverage ≥ 0.80), `partial` (observed, coverage below that or unknown), `unknown` (not observed and feeds healthy in under 90% of the trip's 5-minute buckets), `missed` (everything else). `likely_untracked` (block neighbours) waits for M4.
- **Why `partial` is in M1:** mid-trip cancellations would otherwise count as `ran` (76 of the 121 observed-and-canceled trips on Nov 15). **Why "observed" needs evidence after the scheduled start:** a bus waiting at the first stop in the 30 minutes before departure isn't running the trip; requiring a sighting after the start moved 25 trips from `partial` to `missed`. **Why updates-only trips are `partial`:** a vehicle was assigned but never reported a position, so claiming `ran` would overstate service, and `unknown` would misreport feed health.
- **The identity:** scheduled = ran + partial + missed + unknown for every service date, enforced by a dbt test. If a join drops or doubles a trip, the build fails.
- **M1 acceptance:** `scripts/line_day_summary.py 754 2026-11-15`: 110 scheduled, 105 ran, 4 partial, 1 missed (announced), reconciliation ok. The script exits non-zero on a mismatch or an empty line, so it can't report a false "ok". These are internal numbers: M1's `missed` still includes trips M4 may call `likely_untracked`, and nothing is quoted until M5 checks against Metro's report.
- **Record:** ADR-024; `pipeline/dbt/models/gold/`; quiz 031.

### 15j. Serving data: precomputed tables, swapped atomically

- **Decision (ADR-007):** the API reads only Postgres. The pipeline precomputes every number and `publish` swaps whole tables into the `serving` schema: load `__new`, validate, then rename it into place inside one transaction.
- **Who owns which schema:** `publish` owns the serving table definitions. Serving tables hold no history (each load rebuilds them from gold), so a migration chain has nothing to preserve, and keeping the DDL next to the query that fills it means a column change is one code change. Alembic owns the durable schemas (`ops` now, `app` from M3), where rows must survive deploys.
- **Why not query DuckDB from the API:** DuckDB is a batch engine. Building one service date reads about 137 million decoded rows from three UTC days, and sync plus the build take about 4 minutes (drill 3). The API needs an indexed lookup over a small table, even while the files are being rebuilt.
- **Rejected:**
  - Alembic defines the tables and `publish` copies them with `LIKE`: every column change becomes a migration plus a code change, deployed in lockstep.
  - Truncate-and-insert: `TRUNCATE` locks the table, so API reads wait for the whole load; `DELETE` instead leaves dead rows after every publish.
  - Materialized views: the raw outcomes would have to live in Postgres too.
- **Roles:** `pipeline` creates, and so owns, the serving tables; only the owner can rename them during the swap. Grants vanish with each new table, so `api`'s read access comes from default privileges.
- **Constraints carry the rules:** `ops.publish_run` can't record a success without a row count, or a failure without an error. `ops.feed_status` can't be written by `ingest`, which keeps hard rule 3 visible in the schema. Each rule has a test against a real Postgres 16.
- **Record:** ADR-007; `services/api/src/ghostbus_api/alembic/versions/0001_serving_and_ops.py`; quiz 033.

### 15k. Reliability cells: day type from the schedule, windows from the data

- **Decision:** `fct_reliability` has one row per line × direction × day type × local hour × window (`28d`, `90d`, `all`), with the section 8 rates. `n_trips` = scheduled − unknown, because a trip we couldn't see is neither ran nor missed.
- **Day type from the schedule, not the calendar:** Metro runs Sunday service on holidays. The 2026 schedule adds its `…_Sunday` service IDs on Thanksgiving. Counting Thanksgiving as a weekday would mix Sunday operations into weekday cells. So each date takes the weekly pattern most of its scheduled trips come from.
- **Windows end at the data, not the clock:** the last service date with outcomes anchors every window, so rebuilding the same data gives the same table (drill 3) and a backfill is reproducible.
- **Suppression (ADR-025):** a cell with fewer than 30 trips publishes counts but no rate, and so does one with too few service days: 10 for weekdays, 4 for weekends. A rate from three trips is noise presented as a fact. Ten weekend days can never fit in a 28-day window, so a single 10-day rule would have hidden every weekend number in the default view. The owner chose 4, with bootstrap intervals showing the extra uncertainty.
- **Checked:** dbt tests confirm every trip is counted once in the `all` window, the counts in each cell add up, and windows nest. On real data (Nov 15 only) every cell is suppressed, as expected with one service date.
- **Holidays, from evidence:** the schedule removes the weekday services and adds Sunday ones on Thanksgiving and Labor Day (`docs/research/holiday-service.md`).
- **Record:** ADR-025; `pipeline/dbt/models/gold/fct_reliability.sql`, `int_service_day_types.sql`; quiz 034.

### 15l. Line tables: headsigns from stop headsigns, stop order from position

- **Decision:** three line tables, built for every schedule version ever in force: `dim_line`, `dim_line_direction` (headsign, main pattern) and `dim_line_stop` (every stop served, in order). The API serves the version in force on the rider's own date, so commute validation is right across a service change. A first draft used only the last synced day's version: a backfill or a new schedule would then have accepted removed stops, whose alerts never fire, and rejected new ones.
- **Headsigns:** Metro's `trips.txt` leaves `trip_headsign` empty for all 33,614 trips, but every stop time carries `stop_headsign` ("754 - Vermont / Athens Station"). The headsign is the most common one at the trips' first stops, without the line prefix. On combined lines (`14/37`) the prefix says which sub-line runs that direction, so it stays.
- **Stop order:** a direction runs several stop patterns (branches, short turns). Main-pattern stops keep their index. Every other stop is interpolated between the main-pattern stops before and after it in its own trip, then averaged. A first draft averaged each trip's own 0..1 position, and review showed a peak short turn starting mid-route would drag a trunk stop ahead of earlier ones. A dbt test now checks that main-pattern stops stay in route order. Rejected: the main pattern only, which drops branch stops riders board at; a full pattern merge, which is complex for a stop picker.
- **Record:** `pipeline/dbt/models/gold/dim_line*.sql`; quiz 035.

### 15m. One set of trips behind every number

- **Decision:** the home-page summary, the weekly trend and the reliability grid all read the same `int_trip_cells` (each trip with its day type, local hour and Metro-operated scope) and the same `int_windows`. dbt tests check that the summary equals the sum of the grid in every window, and that the trend sums to the `all` window.
- **Why:** if the home page says one rate and a line page implies another, a reader trusts neither. Sharing the inputs makes agreement structural, and the tests make it checked.
- **Suppression (ADR-026):** line and system summaries need 30 trips and 10 service days, the stricter minimum, because headlines are what people quote. A trend week needs 30 trips and 4 service days. The first draft had no day floor for weeks, and review showed a single Monday could become a full-looking weekly point.
- **Line headlines live in dbt:** `fct_line_summary`, built from the same trips, so the API never pools cells or invents a suppression rule. Both directions are pooled, never averaged.
- **Record:** `pipeline/dbt/models/gold/fct_system_summary.sql`, `fct_line_trend.sql`; quiz 036.

### 15n. Bootstrap intervals in SQL

- **Decision (ADR-027):** the cluster bootstrap over service dates (2,000 replicates, 95% percentile) runs as three nightly dbt models in DuckDB, not as a Python job. Dates are redrawn within day-type strata, so a 28-day replicate always has 20 weekdays and 4 of each weekend day. Each replicate re-weights every cell's daily counts by how often its date was drawn, so cells, line summaries and the system summary come from the same resampled days in one pass.
- **Why resample days, not trips:** trips on one day share causes (an operator shortage, a freeway closure). Treating them as independent would make intervals too narrow. The "cluster" is the day.
- **Reproducible randomness, and a trap:** draws come from hashing fixed inputs, so a rebuild is identical. The first draft used `hash(seed, window, r, k) % n`. Review found, and a query confirmed, that DuckDB's multi-argument hash XORs the last argument in without a final mix. For 16, 32 or 64 dates, every replicate was then the same pattern relabelled: identical counts of distinct dates, standard deviation 0. `hash(hash(...))` fixes it, and a test checks the draw function's randomness for 13 sizes.
- **Scale, measured:** at 90 days (858,000 trips) the replicate step is 75 million rows in 62–68 s and the percentiles 20–24 s on a laptop (`scripts/bench_bootstrap.py`). A first version using DuckDB's `quantile_cont` ran out of memory at 3 GB because it can't spill. Ranking and interpolating can spill; `--check` matched `quantile_cont` on 25,236 keys to 1.1 × 10⁻¹⁶ at 5 days. Peak memory was 4.2 GB, so a VERIFY in pipeline spec section 11 requires measuring the VM and a container memory cap before M4.
- **No interval at 0:** a percentile bootstrap of a rate that is 0 on every day gives [0, 0]. Publishing that would claim certainty, so no interval is shown at 0, or at a share of 0 or 1.
- **Rejected:** numpy (not on the stack); pure Python (hours); the delta method (poor near 0 with few days, exactly the weekend cells).
- **Record:** ADR-027; quiz 037.

### 15o. Publish: load beside, validate, swap in one transaction

- **Decision (ADR-007, pipeline spec section 13):** each serving table loads into `serving.<t>__new` with `COPY`, gets its key and indexes, is validated, and then replaces the live table. The swap renames live to `__old` and `__new` to live, drops `__old`, and records `ops.publish_run`, all in one transaction.
- **Why one transaction:** Postgres DDL is transactional. Readers see the old table until the commit and the new one after, never a missing or half-filled table. If anything inside fails, even the bookkeeping insert, the renames roll back too. A test forces that by making the `publish_run` insert fail.
- **Guards:**
  - a load more than 20% away from the last successful one, or an empty load, is refused unless `--force`;
  - NULL keys are refused;
  - a refused table keeps serving yesterday's data and is recorded as failed.
- **Details that bite:**
  - index names stay with a renamed table, so a fixed name would collide on the next load; names carry a per-run suffix;
  - a crash can leave a `__new` table, so it's dropped first;
  - an unmapped DuckDB type fails loudly rather than becoming text.
- **Record:** `services/publish/src/ghostbus_publish/engine.py`; quiz 038.

### 15p. The serving tables, and proving publish end to end

- **Decision:** ten serving tables so far (`services/publish/.../tables.py`; the method thresholds and current cancellations come with their endpoints), each a DuckDB query over a gold model with the key and indexes its endpoint needs. Trip outcomes keep 35 days and feed health 7, counted back from the newest data, not the clock.
- **Proved on a real build:** an integration test builds the dbt test world, publishes every table into Postgres 16, and checks each row count against DuckDB. A second publish leaves every table's content digest unchanged (hard rule 2). The real warehouse publishes all ten tables in under a second.
- **Credentials:** the database URL is read from `GHOSTBUS_DATABASE_URL`, never from the command line, where it would land in shell history and process listings (hard rule 9). Review found that libpq's parse errors quote the URL, password included (checked: a bad percent-escape gives `invalid percent-encoded token: "<password>"`), so the publish CLI and `make migrate` catch connection errors and print a fixed message. A test with a sentinel password proves it, and it fails if the handler is removed.
- **Guard policy per table:** the 20% row-count guard is off for tables that grow in steps (every schedule version ever in force; a young weekly trend). Otherwise a new schedule ZIP would make every run fail, and forcing would switch the guard off for reliability too.
- **Record:** `services/publish/src/ghostbus_publish/tables.py`, `__main__.py`; quiz 039.
### 15q. Line slugs in URLs

- **Decision (ADR-028):** URLs name a line by a slug computed in dbt: `720` stays `720`, `10/48` becomes `10-48`, and `Dodger Stadium Express` becomes `dodger-stadium-express`.
- **Why:** a slash can't sit in a path segment, and encoding it as `%2F` doesn't help, because the framework decodes it before routing. Eight combined lines and six named services in Metro's schedule would otherwise have no working URL.
- **Stability:** dbt tests make the slug unique per version and one-to-one with the line across all versions, so a bookmarked URL can't come to mean a different line.

### 15r. The first endpoint end to end

- **Decision (ADR-013):** plain `def` FastAPI endpoints over a pooled SQLAlchemy Core engine (psycopg 3), served by uvicorn. Routers hold no SQL; repositories own every parameterized query (hard rule 7).
- **Timeouts that protect publish:** every API connection sets `statement_timeout` 5 s and `idle_in_transaction_session_timeout` 10 s. A connection that forgets to end its transaction can't hold the `serving` table lock that the publish swap waits for. The swap's own `lock_timeout` is the other half.
- **Caching:** `Cache-Control: public, max-age=300, stale-while-revalidate=600`, and an ETag from `data_as_of` plus the query, with 304 on a match. A browser or CDN revalidates cheaply until a new publish changes the tag.
- **Errors:** RFC 9457 problem documents with the request ID for every error, including validation (422 listing the fields), 404s and 503s; never a stack trace.
- **Which schedule version:** the line and headsign come from the version in force on the rider's local date in Los Angeles (ADR-028); the rates come from the reliability table, which is by line.
- **Proved end to end:** the integration test builds the dbt test world, publishes it into Postgres 16, and calls the endpoint through the real app.
- **Record:** ADR-013; `services/api/src/ghostbus_api/`; quiz 040.

### 15s. One conditional-response helper for every endpoint

- **Decision:** every public data endpoint calls one helper. It reads `data_as_of` for each table the response shows, builds the ETag from the newest stamp plus the query and any extra key (the schedule version in force, today's date), and answers 304 on a match. Endpoints differ only in their queries and shapes.
- **Why:** a cache bug in one endpoint would be a cache bug in all of them, so it lives in one tested place. Each endpoint's tag covers exactly what its body shows.
- **Record:** `services/api/src/ghostbus_api/routers/_http.py`; quiz 041.

### 15t. Keyset pagination and empty trend weeks

- **Trip outcomes paginate by key, not offset (API spec section 3):** each page asks for rows after the last `(sched_start_utc, trip_id)`, a row-value comparison the index `(line, service_date, sched_start_utc, trip_id)` serves as a range scan. Offset pagination would skip or repeat rows when a publish lands between pages and would get slower page by page. The trip ID breaks ties between trips with the same start, and the cursor is opaque base64 of that pair, so clients can't build or depend on it. A property test checks it round-trips.
- **Trend weeks are a generated series, left-joined to the data:** the last N Mondays counted back from the newest week across all lines (ADR-026), so a week without trips shows as a gap instead of the chart silently joining its neighbours.
- **Record:** `services/api/src/ghostbus_api/cursor.py`, `repos/trips.py`; quiz 042.

### 15u. The method page reads the build's own thresholds

- **Decision:** a dbt model renders the thresholds from the build's own vars into rows (name, value, unit, description, the ADR that set it). Publish copies them to `serving.method_param`, and `GET /v1/meta/method` returns them with the outcome and rate definitions.
- **Why:** a method page with hand-typed thresholds drifts the first time someone runs a sensitivity build or tunes a value. Rendered from the same build, it can't (hard rule 11).
- **Record:** `pipeline/dbt/models/gold/dim_method_params.sql`, `services/api/src/ghostbus_api/routers/meta.py`; quiz 043.

### 15v. Current cancellations before the detector exists

- **Decision (ADR-029):** in M2, "currently announced cancellations" come from the open-date build. These are trips still canceled at the newest decoded trip-update fetch, whose scheduled end is still ahead, returned with `as_of`. M3 switches the same endpoint to the detector's sub-minute events.
- **Why "now" is the newest decoded fetch, not the clock or the fetch log:** a delayed build would otherwise list trips that already ended, and two builds of the same data would differ. The fetch log can list fetches not yet decoded, so it would overstate how current the list is.
- **`as_of` lives in its own one-row table,** so an empty list still says "nothing canceled as of 4:52 PM". A dbt test fails the build when there is no decoded fetch, so a broken sync can't masquerade as a quiet day.
- **Only the open-date build publishes it** (`default=False`, published with `--only`). A nightly close or backfill sees every trip already ended and would wipe the live list.
- **Honest freshness:** the fetch log uploads hourly today, so the lag is up to about an hour, not 10 minutes. The API sets `stale` after 90 minutes and caches the list for 60 s.
- **Publish detail:** this table is legitimately empty overnight, so it is the one table allowed to publish empty (`allow_empty`); every other empty load is still refused.
- **Record:** ADR-029; `pipeline/dbt/models/gold/fct_current_cancellations.sql`; quiz 044.

### 15w. A committed OpenAPI document as the API contract

- **Decision:** commit the generated OpenAPI document (`services/api/openapi.json`) and fail an offline test when the code's document differs. `make openapi` regenerates it.
- **Why:** an API change (a renamed field, a new required parameter) becomes a visible diff in review instead of a silent break for the web client, which is generated from the same file. A runtime-only document would show the change only after deploy.
- **Rejected:** schema snapshot testing per endpoint (more files, same signal), or a contract-testing tool such as Schemathesis (a new dependency for a problem a diff already solves).
- **Detail worth knowing:** FastAPI documents every body as `application/json` and its own validation error shape. The app rewrites error responses to `application/problem+json` with the real problem schema, so the document doesn't lie about what clients get.
- **Record:** API spec section 9; `services/api/tests/test_openapi.py`; quiz 046.

### 15x. One typed GET over generated API types

- **Decision:** the web app's response types are generated from the committed OpenAPI document, and the only API call is `apiGet(path, {params, query})`, whose arguments are derived from the same types. CI regenerates the types and fails on a diff.
- **Why:** the chain from Pydantic model → `openapi.json` → `schema.ts` → page code means a renamed API field fails `tsc` in the web app, in the same PR. A path that needs `{line}` can't be called without it; that is a compile error, not a runtime 404.
- **Rejected:** a generated client library (openapi-fetch and friends): another dependency for what one 20-line function does. Hand-written types: they drift silently.
- **Versions:** TypeScript 5.9, not 7: the native compiler isn't supported yet by typescript-eslint (caps below 6.1) or openapi-typescript (5.x). ESLint 9, because the React and import plugins don't support 10.
- **Record:** web spec section 2; `web/lib/api/client.ts`; quiz 047.

### 15y. The line page: server-rendered, answer first, no JavaScript of its own

- **Decision:** `/lines/[line]` is a server component generated on first request and cached (ISR). The cancellations fetch revalidates every 60 s, and the lowest fetch revalidate sets the page's, so the page regenerates each minute while the detail and grid fetches come from the fetch cache (300 s). It opens with one sentence ("Over the past 28 days, 5% of line 720's trips never ran", or "over the 17 days tracked so far" while the archive is younger), then the range and the counts behind it, then announced cancellations, then each direction's heatmap.
- **Heatmap:** server-rendered SVG. Each cell is focusable and carries a text label ("Weekdays, 5 PM: 5% of 412 trips never ran, range 4 to 7%"). Suppressed cells are hatched and say "not enough data". A `<details>` table repeats every cell, which needs no JavaScript to toggle.
- **Partial failure:** a 404 or 503 for one direction or for cancellations shows "unavailable" in that section, never an empty list that looks like a quiet day. Only a 404 for the line itself is "not found"; a 503 (database down) reaches the error page, whose retry calls `router.refresh()` so the server render actually runs again. The review caught the first version mapping 503 to not-found.
- **Measured trade-off:** the page ships 179 KB of gzipped JavaScript, about 1.2 KB of it ours. The Next.js runtime alone broke the spec's 120 KB budget. That went to the owner as an open question instead of being fixed quietly, and he raised the budget to 180 KB on 2026-12-04.
- **Record:** web spec sections 3, 4 and 7; `web/app/lines/[line]/page.tsx`; quiz 048.

### 15z. The web build never needs the API

- **Decision:** home, method and status render per request (`force-dynamic`); line pages are ISR with no pages built ahead (`generateStaticParams` returns `[]`). The API responses are cached on the Next server (fetch `revalidate` 60 or 300 s), so per-request rendering costs HTML work, not API calls.
- **Why:** prerendering at build time makes every web deploy depend on the VM being up and published. A web deploy that fails because of a database blip is a coupling with no benefit at this scale.
- **Measured:** 8 page loads made 3 API requests on a production build, so the fetch cache still holds under `force-dynamic`.
- **Trade-off:** no CDN-cached HTML for those three pages, so each visit runs a server render. If the M5 load test shows that matters, add `use cache` (cache components) or an on-demand revalidation hook from publish.
- **Also:** the home page shows no system-wide percentage until M5 validates it against Metro's report; the API itself labels those numbers internal.
- **Record:** web spec section 3; quiz 049.

### 15aa. Deploying the API stack without touching the archive

- **Decision:** the API, Postgres and Caddy are a separate Compose project from ingest, deployed by `make deploy-app` over SSM. A broken app deploy can't restart ingest (hard rule 3), and ingest keeps its own health-gated deploy.
- **Secrets:** generated once into SSM Parameter Store (`make init-secrets`), read on the VM with the instance role and written to a root-only `.env`. They never travel in the SSM command, because SSM keeps command history.
- **Least privilege (ADR-007):** a migration creates NOLOGIN `pipeline` and `api` roles. `pipeline` owns the serving tables it creates (only an owner can rename or drop them in the swap). `api` reads through default privileges, which survive every swap; a test publishes twice as `pipeline` and reads as `api` after each.
- **Health gate:** the deploy passes when the API is healthy and `/readyz` says ready or "stale". Stale means the database answered; failing a deploy because the pipeline hasn't published yet would block every fix to the pipeline's own consumer.
- **Failure handling the review caught:** bash ignores `set -e` inside a function called from `if` or `&&`, so a failed migration would have counted as a successful deploy. Every step now ends in `|| return 1`. And a rollback skips migrations: migrations are expand-only, so the old code runs on the new schema, while the old image's Alembic wouldn't recognise the new revision. A test runs the real script with fake `docker` and `aws` binaries.
- **Passwords are hashed client-side (SCRAM)** before `ALTER ROLE`, so the plaintext never reaches the server, its activity view or its logs.
- **Interim data path (M2):** dbt still runs on the laptop. The warehouse as built doesn't fit the VM: a full DuckDB rebuild is 2.6 GB for two days, and the bootstrap peaks at 4.2 GB. So `make publish-vm` opens an SSM port-forwarding tunnel to Postgres on the VM's loopback and publishes as `pipeline`. Nothing new is open to the internet, and the honest cost is freshness as of the last manual run (aimed at daily) instead of 15 minutes, with no current-cancellations list until the open-day build exists. The tunnel script refuses a port that's already taken, fails fast if the tunnel dies, stops the plugin's whole process group, and insists on SCRAM (`require_auth`), so the password can't reach a wrong server in cleartext. Moving the pipeline onto the VM is an open M4 decision (SPEC section 10).
- **Deploy on merge:** entry 15ab.
- **Record:** infra spec sections 3 and 6; `deploy/remote-deploy-app.sh`; migration 0002; quiz 051.

### 15ab. Deploy on merge without a stored key (ADR-030)

- **Decision:** a merge to `main` that changes the API or its deploy files builds the image, then a GitHub Actions job deploys that exact SHA through SSM Run Command. The VM-side health gate and rollback are the ones from 15aa.
- **How GitHub gets AWS access:** OIDC. GitHub signs a token per job naming the repository and branch; an IAM role trusts exactly `repo:DenisYumaev@153458646/ghost-bus-la@1454848228:ref:refs/heads/main` and hands back credentials that expire within the hour. No access key exists anywhere. Rejected: a key in GitHub secrets (valid until someone notices it leaked).
- **Where the security boundary really is:** the role's trust policy, an exact `StringEquals`. A workflow's `if:` can be edited in a pull request; the trust policy needs a Terraform apply. Pull requests and forks carry a different token subject, so AWS refuses them. A Terraform test fails if the condition ever becomes a wildcard.
- **The honest trade-off:** the IAM policy is two actions on one instance, but `AWS-RunShellScript` is root on the VM, so the role's reach is the VM's reach. I accepted that because anyone who can merge to `main` can already ship an image the VM runs; the role adds a path, not a party. The narrower design (a custom SSM document that only takes a SHA) is the planned change when a second person can merge.
- **A bug class I designed out:** cancelling a GitHub run doesn't stop the script on the VM. So a running deploy is never cancelled, and the VM script takes an atomic `mkdir` lock, which also covers a laptop deploy that never passes through GitHub's queue. The review found two holes in my first version. The lock sat on the persistent disk, so after a reboot its pid would usually belong to an unrelated process and block every deploy; it's now on `/run`, which a reboot clears. And the lock couldn't protect the script file itself: bash reads a script as it runs, so a second deploy rewriting one shared path could corrupt the first one's rollback. Each deploy now runs from its own `mktemp` copy.
- **What the first real run taught me:** AWS refused the token. I had written the subject in the name-only form (`repo:owner/name:ref:…`); this repository uses the immutable format, with the account's and repository's numeric IDs after each name. The ADR had listed the subject as unverified, so the failure was expected to be possible, cost nothing (no deploy ran), and CloudTrail showed the exact subject sent. The ID form is also safer: a renamed-away name can be claimed by someone else, and their token would carry different IDs.
- **Proved by a drill (drill 4, 2026-12-10):** an image whose `/healthz` answers 500 was deployed on purpose. It went unhealthy at the gate's 50 s poll, the VM put the previous image back, and the command exited non-zero, 104 s in all. A probe about every 3 s saw riders' requests fail exactly twice, once per container swap. What the drill didn't cover: it ran from the laptop, so GitHub's red run wasn't seen; no migration was involved, so rolling back across one is unproven; and a build that is healthy but wrong would pass the gate.
- **Why ingest isn't included:** a deploy restarts the archive (hard rule 3). That stays a deliberate, manual act.
- **Side effect worth knowing:** the repository is public, so deploy output is public. The remote script never prints secrets, and the API's no-emails-no-tokens logging rule now guards a public log.
- **Record:** ADR-030; `infra/github_deploy.tf` and its test; `tests/test_workflows.py`; quiz 052.

### 15ac. Sign-in secrets: random, hashed, one spelling (M3)

- **Decision:** a sign-in token and a session ID are the same primitive: 32 random bytes given to the rider once and stored only as a SHA-256 hash. A copy of the database holds nothing that can be presented as a login.
- **Why SHA-256 and not argon2 or bcrypt:** slow hashes make guessing human-chosen secrets expensive. These are 256 random bits, so there is nothing to guess, and the hash runs on every authenticated request. Using a password hash here would cost latency and buy nothing.
- **Timing attacks:** the spec first said "constant-time comparison"; as built there is no comparison of secrets to protect. The lookup is by hash as a primary key. Learning how many leading bytes of a hash matched doesn't help find a secret that produces it, so there's no secret-dependent comparison to protect.
- **A bug the property test found the shape of:** 43 base64 characters carry 258 bits and the secret is 256, so the last character has 2 unused bits, and Python's decoder ignores them. Without a re-encoding check, 4 different strings would open the same session. `hash_token` accepts exactly one spelling, and a Hypothesis test asserts any text either hashes to 32 bytes or raises one specific error, never a 500.
- **In the database:** checks make wrong rows impossible, not just untested. A hash column only accepts 32 bytes, which rejects the 43-character token text and anything else of the wrong size. It can't tell a digest from the 32 raw secret bytes, so it's a guard against one mistake, not proof of hashing. An expiry must follow its creation. `citext` makes email uniqueness case-insensitive in the database, so no query can forget to lowercase.
- **Links are keyed by email, not user:** the account is created at verification. Requesting a link then does the same work whether or not the email has an account, which is what "never reveal whether an email has an account" needs.
- **Least privilege:** `api` can change rows in the account tables but not their structure; `pipeline` can't read `app` at all.
- **Record:** API spec sections 5 and 6; migration 0003; `security/tokens.py`; quiz 053.

### 15ad. The sign-in flow: single use under concurrency, limits that can't be raced (M3)

- **Single use is one SQL statement.** `UPDATE magic_link SET consumed_at = now() WHERE token_hash = … AND consumed_at IS NULL AND expires_at > now() RETURNING email`. Two simultaneous attempts both find the row, but the second waits on the first's row lock, then re-checks the `WHERE` and matches nothing. Rejected: read the row, check it in Python, then update. That is a check-then-act race, and a scanner racing the rider could get a second session. The test is deterministic, not a thread storm: one connection consumes the link and holds its transaction open, a second attempt is started and shown to be waiting on a lock (`pg_stat_activity`), then the first commits and the second must get nothing. The first version of the test fired 8 threads at once; the review pointed out it would usually pass even with the racy code, because the first thread finished before the others had a connection.
- **Rate limits are counted in the database, under a lock.** 3 links an hour per email, 10 per address. Counting then inserting has the same race, so the request first takes a transaction-scoped advisory lock keyed on the email and on the address. An advisory lock is a lock on a number rather than a row, which is what's needed here because there may be no row yet. It depends on READ COMMITTED: the count after the wait takes a fresh snapshot and sees the other request's insert. Under REPEATABLE READ it wouldn't. Rejected: the in-memory limiter, which forgets everything on each deploy.
- **What "an address" means:** an IPv4 address is itself; an IPv6 client is its /64, because a home connection is handed a whole /64 and per-address counting would give it 2^64 tries.
- **A refused request looks identical.** It stores nothing and returns nothing to send; the HTTP layer answers 202 either way. The request never reads `app.users`, so its work doesn't depend on whether an account exists.
- **Email is sent after commit, never inside the transaction.** The function returns the message; the caller commits, then sends. A slow provider can't hold a transaction open, and a rollback can't leave a sent email pointing at a link that doesn't exist. The cost: if sending fails after commit, the link exists unsent and counts toward the limit.
- **One clock.** Every timestamp is the database's `now()`. Tests simulate elapsed time by ageing stored rows, not by faking a clock the code doesn't read.
- **Sessions slide cheaply.** Most requests only read the session; `last_seen_at` and the 30-day expiry are rewritten at most once an hour.
- **Deletion is complete.** Sessions cascade; links are keyed by email, so one statement deletes the user and that email's links together.
- **Record:** API spec sections 5 and 6; `repos/accounts.py`; `security/signin.py`; `tests/test_signin.py`; quiz 054.

### 15ae. The sign-in endpoints: what only the HTTP layer can decide (M3; ADR-009, ADR-010, ADR-018)

- **No passwords, and sessions in Postgres.** The product needs a working inbox anyway, because alerts go there, so a link in that inbox proves the one thing that matters. Sessions are rows so that logout and account deletion take effect on the next request on every device. Rejected: JWTs, which can't be revoked before they expire without a deny-list, which is the lookup again.
- **CSRF is stopped by two headers, with nothing stored.** Every write must be `application/json` and carry an `Origin` from the allowlist. A cross-site form can't send JSON without a preflight we refuse, and no page can forge `Origin`. A missing `Origin` is a 403. With `SameSite=Lax` that covers it. Rejected: a CSRF token, which is for apps that post forms.
- **A GET never signs anyone in.** Mail scanners fetch links. The link opens a page; the page POSTs the token from the URL fragment. The fragment never reaches a server, so the token isn't in any access log.
- **One answer, whatever the truth.** Asking for a link is a 202 with the same body for a known email, an unknown one, and one over the limit. A bad link is one 400 whether used, expired or invented. A request stuck behind the per-email lock until the statement timeout is also a 202 that sends nothing.
- **The honest exception is 503.** If no mailer is configured, or the send fails, the API says so for every email alike instead of promising a link. The unsent link is deleted: otherwise three failed sends would use up the hourly limit, and the fourth try would get a 202 and no email (found in review). The public data endpoints start without a mailer; the development mailer, which writes links to a file, stops a public deployment from starting.
- **The cookie is a holder; the row is the authority.** `__Host-session`, `HttpOnly; Secure; SameSite=Lax`, kept 400 days by the browser. The `__Host-` prefix makes the browser refuse any version of the cookie that has a `Domain`, so another subdomain can't plant one. The server ends the session 30 days after last use, so sliding the expiry is one `UPDATE` an hour and never a new `Set-Cookie`.
- **A bug that tests could easily miss:** the session lookup also writes (the hourly slide). On a connection that never commits, everything works and the write is silently rolled back, so sessions would die 30 days after sign-in. The test reads the new expiry from a second connection.
- **The client's address comes from the proxy, safely.** uvicorn trusts `X-Forwarded-For` only because Caddy, the single thing that can reach it, overwrites that header with the address it accepted the connection from. Checked by running the real Caddyfile and sending a forged header.
- **Found in review, and why the tests missed it:** the deploy configured the apex domain as the only allowed origin while riders are on `www`, so every sign-in request would have been a 403. The tests used one made-up origin for both sides. The deploy now lists both hosts, and a test reads the compose file.
- **A risk accepted on purpose:** a link signs in whoever opens it, so an attacker can send someone a link to the attacker's own account. Binding links to the requesting browser would stop that and break "ask on the laptop, open on the phone".
- **Record:** ADR-009, ADR-010, ADR-018; API spec sections 4.2, 5 and 6; `routers/auth.py`; `deps.py`; `tests/test_auth_endpoints.py`; quiz 055.

### 15af. When a cancellation counts as withdrawn (M3; ADR-031)

- **Decision:** an announced cancellation is withdrawn only when the feed shows the trip `SCHEDULED` again before its scheduled start. A trip that is just missing from a snapshot stays canceled until its scheduled end. A withdrawal is reversible: a second `CANCELED` reopens the event and revives its suppressed alert.
- **Why:** withdrawing an event suppresses an alert, so a false withdrawal is an alert that vanishes. A return to `SCHEDULED` is Metro saying something; absence is Metro saying nothing, and the likely cause is a gap on our side.
- **The evidence:** over service dates Nov 15–29, no cancellation went permanently quiet before departure without being scheduled again. Of 145 returns to `SCHEDULED` before departure, 134 stuck and every one of those trips ran; 11 were canceled again, up to 106 minutes later, and none of those ran in full (`docs/research/cancellation-withdrawals.md`).
- **Found in review:** the first query only counted returns that stuck (it used `reinstated_at`, defined after the *last* cancellation), which made the signal look perfect: survivorship bias. Counting every return found the 11, and a one-way withdrawal would have silenced those alerts for good.
- **One clock per question:** the withdrawal test compares the snapshot's fetch time with the scheduled start, not `now()`, so replaying old snapshots gives the same events as reading them live.
- **Why it was a real question:** the pipeline and the alerts spec had different rules. A rider could have had an alert suppressed for a trip the site counts as an announced cancellation. The fix was to pick one rule, with data, and make both sides share it.
- **Rejected:** absence as a withdrawal (every feed gap suppresses alerts); absence after N snapshots (a threshold for an event never observed); never withdrawing (wrong advice for the 134).
- **Record:** ADR-031; alerts spec section 3.3; `scripts/research_withdrawals.py`; quiz 056.

### 15ag. Resend as the email provider, without its SDK (M3; ADR-032)

- **Decision:** Resend sends sign-in links and alerts. The adapter is one `httpx` call to `POST /emails` behind the `Mailer` interface from ADR-018.
- **Why Resend:** free at launch volume (100 emails a day, 3,000 a month), no approval wait before sending to real addresses, and an `Idempotency-Key` header.
- **What the idempotency key adds to the outbox:** the outbox stops duplicates when our worker crashes before the provider answers. The key covers the last gap: the provider accepted the email and we never saw the reply. The retry sends the same key, and Resend returns the first result instead of sending again. Keys last 24 hours; the retry schedule gives up after about 80 minutes, so a retry never outlives its key. The email is rendered once and stored, because the same key with a different body is a 409.
- **Why no SDK:** it would be a new dependency in the API's request path for one JSON request, and `httpx` can be mocked at the transport in tests.
- **The limit to be honest about:** 100 emails a day across the whole account, sign-in links included. Fine for building and the first riders, not for the launch-week target of 100 riders. Hitting the quota is a 429, which the worker treats as a failed send and which raises an ops alert; that alert is the signal to pay for the next plan.
- **Rejected:** Amazon SES (new accounts send only to verified addresses until AWS approves a request); Postmark (not compared in depth, since the free plan here covers launch); running a mail server (ADR-018).
- **Record:** ADR-032; ADR-018; alerts spec section 5; quiz 056.

### 15ah. The coverage floor is measured where every test can run

- **Decision:** the 85% floor is enforced by the CI job that has Postgres and runs every test. The offline job prints coverage and doesn't gate on it.
- **Why:** repository code (the SQL) is reached only by tests that need a real database, and those are skipped offline. Offline coverage was 85.33% against an 85% floor; with Postgres, and so nothing skipped, the suite covers 96.34%. The offline number measured which tests could run, not how well the code is tested, and the next repository-heavy PR would have failed CI for no real reason.
- **Rejected:** combining coverage files from two jobs (artifact plumbing and a third job, to avoid running the offline tests twice); lowering the floor (hides real drops); `# pragma: no cover` on repositories (lies about the code that most needs tests); mocking the database in offline tests (tests the mock, not the SQL).
- **Cost:** the offline tests run twice in CI, once in each job; the integration job took 6 min 33 s of its 10-minute limit on its first run, up from 2 min 46 s. A drop in coverage is now only caught by the job that needs Docker, so locally it takes `make test-integration` to see the gated number.
- **Guard on the gate:** in the gated run a skipped test is a failure (root `conftest.py`). The suite sits 11 points above the floor, so without that a whole block of database tests could start skipping and the gate would still pass.
- **Record:** `Makefile` (`test`, `test-integration`); `conftest.py`; infra spec section 5; quiz 057. Numbers are from both targets run on 2026-12-04 (PR #69's description has the pytest summaries).

### 15ai. The advance-notice gate: a decision rule set before the data (M1; ADR-033)

- **Decision:** announced-cancellation alerts stay the primary feature. The rule was written before any data existed: if the median advance notice (scheduled first-stop departure minus the first fetch showing the cancellation) is under 10 minutes, alerts become secondary. It came out at 30.5 minutes over 712 cancellations on 15 service dates.
- **Why keep to the rule:** a threshold chosen in advance is the only kind that can tell you something you didn't want to hear. Changing the statistic after seeing the result, in either direction, turns a test into a justification.
- **Why the pass is narrow:** the distribution is two groups, not one hump. Trips canceled outright are announced a median of 113 minutes ahead; trips canceled after a bus was already running (254 of 712) are announced after the start. A median between two groups moves with the mix: on 8 of 15 days it was under 10 minutes, and two bad days hold half the cancellations.
- **The interval:** cancellations on one day share causes, so the 712 aren't independent. Resampling whole service dates (a cluster bootstrap) gives 3.0 to 56.0 minutes for the median. Resampling single cancellations instead gives 20 to 44: tighter, and wrong, because it treats one bad day's 247 cancellations as 247 independent facts.
- **The better measure:** riders don't all board at the first stop, and the detector matches on the rider's own stop. Over every stop of every canceled trip, the announcement came in time to send an alert for 83% and with 10 minutes to spare for 78%. It was computed after seeing the data, so it supports the decision and isn't the test.
- **What it changes:** product copy never promises warning time; the share of alerts suppressed as `too_late` is the live version of the gate; the measurement is repeated at 28 service dates.
- **Rejected:** demoting alerts on the per-day medians (counts a day with 4 cancellations the same as one with 247); dropping late announcements at the source (loses downstream riders, whom `too_late` already sorts per stop).
- **The re-measurement (2026-12-27, 41 service dates, 3,022 cancellations):** the gate's statistic, computed exactly as defined, is 17.0 minutes, so alerts stay primary. But 31.4% of bootstrap draws now land under 10 (5.8% in November): the pass is thin. A first draft judged the gate on "complete days" only, and review rejected it. Choosing which days count after seeing the result is the move the rule exists to prevent, and the day filter (no `unknown` outcomes) didn't even track the gaps it claimed to. What stayed is an argument about direction. A cancellation first fetched when an ingest gap ended (271 of them) can only look later than it was, so 17.0 is a floor as far as that goes, and the verdict holds whatever the gaps did. Leaving those 271 out (19.0) is a sensitivity check, not a bound. It can't say whether the drop from November is real. Within each outcome, notice barely moved; the mix did, mostly into `unknown` (2.5% to 17.5% of cancellations), likely the incident's doing.
- **Record:** ADR-033; `docs/research/advance-notice.md`; `scripts/research_advance_notice.py` (`--exclude-gap-stamped`); quizzes 058 and 071.
### 15aj. The Resend adapter: one attempt, and errors that say what to do next (M3; ADR-032)

- **Decision:** `ResendMailer.send` makes exactly one HTTP request and either returns the provider's message id or raises one of three errors: temporary (try later), quota (temporary, and tell the owner), permanent (never retry).
- **Why no retry inside the adapter:** its two callers need different things. A sign-in request has a rider waiting, so it fails fast with a 503 and the rider asks again. An alert has an outbox row with a retry schedule and an idempotency key. A retry loop inside the adapter would hold a request thread for the first and fight the schedule of the second.
- **Why the errors are classes, not status codes:** the caller's question is "retry or give up?", and the answer isn't the status alone. A 409 means "still in flight, retry" for one error code and "same key, different body, a bug" for another; a 429 can be a rate limit or a used-up quota. The adapter is the one place that knows Resend's codes; everything else sees three classes.
- **What an error may carry:** the HTTP status and the provider's error code, reduced to letters, digits and underscores. Never the provider's message (it can quote the rider's address), never the request (it holds a working sign-in link), never the key. A property test feeds arbitrary text as the code and message and checks the error stays short and plain.
- **A success without an id is still a success.** My first version raised a temporary error, on the reasoning that there was nothing to record. The review pointed out the consequence: the sign-in link would be withdrawn while the email was on its way, and an alert's retry would replay the same id-less answer until the row went dead. A 2xx means accepted, so it returns a placeholder id.
- **Found in review, and the one that mattered:** `httpx` was only a development dependency of the API (it came in for FastAPI's test client). Every offline test passed, and the production image would have failed on import. The image's smoke test in CI exists for exactly this; the fix was one line in `pyproject.toml`.
- **Fail closed on configuration:** a key without a sender, or a key together with the development file mailer, stops the app at startup (a sender with no key is just no mailer, since compose passes empty values before the key exists). Guessing could send real riders' links to a file.
- **Rejected:** Resend's SDK (a dependency in the request path for one JSON call); retries in the adapter; passing the provider's message through to the log.
- **A fake that was too kind (the deploy wiring, #73):** the deploy script tells "the key doesn't exist yet" from a real SSM failure by reading the CLI's error text. I sent stderr to a temp file to read it. Every test passed against a fake `aws`; on the VM the first deploy failed, because the snap build of the AWS CLI writes nothing when its stderr is a regular file, so a missing key looked like an outage. It failed closed, as designed: nothing on the VM changed. The fix reads the error through a pipe, and the fake now drops its error when stderr is a file, so the old code fails 10 tests. The lesson I'd give in an interview: a test double encodes your beliefs about the real thing, and the first production run is the first time those beliefs are checked.
- **Record:** ADR-032; API spec section 5 ("As built, email adapter"); `services/api/src/ghostbus_api/mail.py`; `services/api/tests/test_mail.py`; quiz 059.

### 15ak. The sign-in pages: the browser holds the session, so the browser renders them (M3)

- **Decision:** `/account` and `/auth/verify` are client components that call the API from the rider's browser. Every public page stays server-rendered.
- **Why not on the server like the rest:** the session cookie is host-only on `api.labusreliability.com` (ADR-009), so the site's server at `www` never receives it. Only the browser can make a request that carries it. Sharing the cookie with the parent domain would let the server render the page, and would also expose the session to every sibling subdomain.
- **The token never reaches a server log:** the emailed link carries it in the URL fragment, which browsers don't send. The page reads it and removes it from the address bar with `history.replaceState` before the request is even sent, so it isn't left in the history either.
- **Three outcomes for a link, not two:** signed in; used or expired (the token is cleared and a new link is offered); and "no verdict" when the API can't be reached, where the token is kept in memory so "Try again" re-sends it. Forgetting it in the third case would turn an outage into a lost sign-in. My first version kept it in the URL and reloaded the page; the review pointed out that ADR-010 says to clear the fragment once read, and holding it in a ref gives the retry without the exposure.
- **A bug class designed out:** React runs effects twice in development. The token works once, so a second POST would fail and show "link already used" over a sign-in that succeeded. A ref makes the POST happen once, and a test renders the page in `StrictMode` to prove it.
- **The same answer for every address:** the form says "if that address can receive email", matching the API, which never reveals whether an account exists.
- **Rejected for now:** TanStack Query, React Hook Form and Zod for one email field and three requests (the web spec lists them; they arrive with the commute builder, where a multi-step form earns them). A `NEXT_PUBLIC_` variable for the API's address (the server component already knows it and passes it as a prop).
- **Record:** web spec section 3 ("Sign-in pages as built"); `web/components/account/`; `web/lib/api/browser.ts`; quiz 060.

### 15al. The commute table: rules the database enforces, and one it can't (M3)

- **Decision:** `app.commute` stores one saved trip per row (line, direction, boarding stop, weekdays, a time window), and the table itself refuses a row that breaks the product's rules. The API validates the same rules first, to give a readable error; the constraints are the backstop for every other path to the table (a bug, a script, a future service).
- **Local times as `time`, on purpose:** "07:15" means 07:15 at the rider's stop on every matching day. A `timestamptz` would pin it to one UTC offset and drift by an hour at each daylight-saving change (hard rule 5).
- **A rule with no obvious SQL:** the days must be distinct. A CHECK can't contain a subquery, so "no duplicates" can't be written as a count of distinct values. Requiring the array to be strictly ascending gives the same guarantee with six comparisons; reading past the end of a shorter array gives NULL, and `IS NOT FALSE` lets those comparisons pass. A property test generates arbitrary day lists and checks the database accepts exactly the valid ones.
- **The rule the table can't hold:** at most 10 commutes per rider is a fact about many rows, and a CHECK sees one. It goes in the repository, under a lock, or two requests at once could each count 9 and both insert.
- **What "the same commute" means:** the unique key is rider, line, direction, stop and window. Days and label aren't in it, so a rider changes the days of a commute instead of saving an exact copy that would send two alerts for one cancellation. It doesn't stop overlapping windows at one stop (07:00 to 08:00 and 07:30 to 08:30), which would also alert twice; that is logged as an open question for the matching work.
- **Least privilege:** the API role can read and write rows and can't alter the table; the pipeline role can't read it at all. A commute is where a person is at what time.
- **Found by probing and in review:** PostgreSQL arrays can start at any index, and `'[0:1]={3,3}'` slipped past the ascending check, because the comparisons read positions 1 to 7. The table now requires the array to start at 1. It also refuses a window ending at `24:00`, which PostgreSQL stores and Python's `time` can't read. Neither is reachable through the API, which is the point of having the rules in the table.
- **Rejected:** storing days as a 7-bit number (compact and duplicate-free by construction, but the alerts spec matches with `= any(days_of_week)`, and a bitmask is unreadable in a query result); validating only in the API (every later writer would have to remember the rules).
- **Record:** API spec section 6 ("As built, migration 0004"); `services/api/src/ghostbus_api/alembic/versions/0004_app_commute.py`; `services/api/tests/test_app_commutes.py`; quiz 061.

### 15am. A connection that is open but silent (incident, 2026-12-25)

- **What happened:** for about two weeks in December, Metro's server intermittently kept our WebSocket connections open, answering keepalive pings, while sending no data. Ingest waited on `recv()` with no time limit, so it never replaced them. About 7 of 14 days of history were never captured, and that history can't be recovered.
- **Why the obvious checks didn't help:** the container was healthy in Docker's sense (the process answered), the TCP connection was alive (pings answered), and every cut was attempted on time. Only "did any data arrive?" was false. The heartbeat is built on exactly that question (it pings only while every feed has a successful cut), so it should have fired; whether its emails were seen is the open part of the review.
- **The fix:** a silence limit. An open connection with no frame for 30 s is closed and replaced. 30 s because normal gaps are a few seconds (every entity reappears within 6.74 s; a new connection's first frame took up to 14 s), and it is the shorter of the two feeds' intervals. My first version used 60 s and claimed it cost one partial snapshot; the review worked out that for the 30 s vehicle-positions feed it could cost two whole cuts. A spell now costs up to about 45 s of data.
- **A second-order bug avoided:** the backoff used to reset on every successful connect. With a silence limit, a server that accepts and then says nothing would be reconnected every 30 s forever. The backoff now resets only after a connection that delivered frames. Two tests pin both sides: attempts grow against a server that never sends, and stay at zero for a stream that worked and then went silent (the real failure, where reconnecting at once is the point).
- **The lesson I'd tell:** "connected" is not "working". Liveness checks at one layer (process, socket) say nothing about the layer you care about (data). Measure the outcome itself, and alert on it from outside the thing being measured.
- **Rejected:** a cron restart of the container (masks the cause and drops the in-memory buffer every time); trusting keepalive pings (they passed the whole time).
- **Record:** `docs/incidents/2026-12-25-silent-websocket.md`; pipeline spec section 2.3; `services/ingest/src/ghostbus_ingest/stream.py`; quiz 062.

### 15an. The commute endpoints: scoped to the rider, a limit that can't be raced (M3)

- **Decision:** `GET`/`POST /v1/commutes` and `PATCH`/`DELETE /v1/commutes/{id}`, all behind a session and the origin check. Every query has `user_id = :u` in it, and the rider comes from the session, never from the request.
- **Why another rider's commute is a 404, not a 403:** a 403 would confirm the id exists. Answering exactly as for a missing id means ids can't be probed. This is the guard against IDOR (insecure direct object reference: changing an id in a URL to reach someone else's data), and a test has one rider try to read, edit and delete another's.
- **The 10-commute limit and a race:** "count, then insert" is two steps. Two requests at 9 can both count 9 and both insert. Each request first takes a transaction-scoped advisory lock keyed on the rider (two-number key: class 3 and a hash of the rider's id, a key space apart from the sign-in limits' locks), so the second waits until the first commits and then counts 10. The test holds the first save's transaction open, checks in `pg_locks` that the second is waiting, then commits and asserts the second was refused. My first version just ran two threads at once, which usually passes even without the lock; the review caught that, and the new test fails when the lock is removed.
- **Validation in two places, on purpose:** the API checks the window, days and lengths first, for a readable 422; the table's checks (migration 0004) are the backstop. Hypothesis tests check the API's rules against the same rules the table's checks encode (the migration's tests check the table against those rules too), so a change to one side fails a test.
- **Days are normalized, not refused:** `[4, 0, 0]` becomes `[0, 4]`. Refusing it would make the client do bookkeeping the server can do safely.
- **Only today's schedule:** the line lookup the line pages use deliberately resolves a discontinued line to its last schedule version, so its history stays reachable. A commute needs more: the line must be in the version in force on the rider's date, and run by Metro, or it would never match a trip. A test adds a line that exists only in an older version and one Metro doesn't run, and both are refused.
- **What the line column holds:** the request carries the slug (ADR-028), but the table stores Metro's name, because the detector compares it with the line on a cancellation event. Responses carry both.
- **What a PATCH can't change:** line, direction and stop. They are what the commute *is*; changing them is a different commute, with different matching, so the rider deletes and saves another.
- **Rejected:** a `SELECT ... FOR UPDATE` on the user row as the lock (it would tangle with account deletion's locks); `ON CONFLICT DO UPDATE` for duplicates (it would silently overwrite a commute the rider forgot they had).
- **Record:** API spec section 4.3 ("As built"); `services/api/src/ghostbus_api/routers/commutes.py`; `services/api/tests/test_commutes.py`; quiz 063.

### 15ao. Text the database can't hold is refused where it enters (issue #83)

- **The bug:** a NUL character (`%00` in a URL) in six `line` inputs, or inside a pagination cursor, reached PostgreSQL, which refuses it. The API answered 500 for what is just a bad request.
- **Decision:** one function, `storable_text`, says whether PostgreSQL text can hold a value (no NUL, no unpaired surrogate). It is called where the values enter: in `find_line`, which every `line` input goes through (404, the existing answer for an unknown line), and in `cursor.decode` (400, the existing answer for a bad cursor).
- **Why two calls:** the cursor is base64, so its NUL doesn't exist until it is decoded. Nothing that looks at the URL could see it.
- **Why not `isprintable()`, which commutes use:** it also refuses characters such as a non-breaking space. Trip ids are Metro's; if one held such a character, the API would refuse a cursor it had just issued. Commute labels end up in emails, so the stricter rule stays there.
- **Rejected:** turning every database `DataError` into a 4xx. It is a single place, but it would blame the client for our own bugs and hide them.
- **A wrong guess the tests caught:** a cursor with a UTC offset of 16 hours or more looked like another 500, because `psql` refuses such a value. The test passed on the unfixed code: the driver sends timestamps in binary, already in UTC. That fix was dropped.
- **Record:** API spec sections 1 and 4.1; `services/api/src/ghostbus_api/db.py`; `services/api/tests/test_unstorable_input.py`; quiz 064.

### 15ap. The commute list: state from the newest answer, and a callback that must not change (M3)

- **Decision:** the signed-in account page lists the rider's commutes with pause, resume and delete, in plain React state like the sign-in pages. TanStack Query (the web spec's choice for account pages) is still deferred: the JS budget is 180 KB and the framework alone is about 177 KB.
- **A bug avoided:** the list fetches in an effect that depends on the parent's "session lost" callback. A callback defined inline is a new function on every render of the parent, so the list would fetch again whenever the account page re-rendered (opening its own delete confirmation, for example), and each refetch would reset the list mid-action. The parent wraps it in `useCallback`, and a test checks the list received the same function on every render. (My first note said this would loop forever; it wouldn't, because the list's own updates don't re-render the parent.)
- **A bug found in review:** two actions on two commutes can be in flight at once. Each click handler had closed over the list as it was when clicked, so the second answer rebuilt the list from that old copy and undid the first on screen (pause A, pause B: A showed active again; or a deleted commute came back). Every update now reads the newest state (`setState(s => ...)`), and two tests with answers held back and released in order prove it; both fail on the old code.
- **404 means gone, not failed:** if a commute was deleted elsewhere (another tab), pausing it answers 404. The list drops it instead of showing an error the rider can't fix.
- **Wall-clock times, never converted:** "07:15" is shown as 7:15 AM whatever the viewer's time zone, because it is the time at the stop in Los Angeles. Converting it would be wrong for a rider planning from another zone.
- **Rejected:** optimistic updates (show "paused" before the server agrees): a failed pause would mean alerts the rider thinks are off still arrive; the list changes only after the API answers.
- **Record:** web spec section 3 ("Commute list as built"); `web/components/account/CommuteList.tsx`; quiz 065.

### 15aq. The commute builder: choices that depend on earlier choices (M3)

- **Decision:** `/alerts/new` asks for a line, then a direction, then a stop, each loaded from the API once the previous one is chosen, then days and a time window. The line list comes from the server, so the page shows the first choice without waiting on a browser request.
- **Answers can arrive out of order:** a rider who picks line 720 and quickly switches to 2 starts two requests. If 720's answer came back last, the page would show 720's directions under a line of 2. Every choice takes a number, and an answer for an older number is dropped.
- **The rules are checked twice, and that's fine:** the builder explains a bad window before sending ("at least 10 minutes", "for one that crosses midnight, save two commutes"); the API and the table enforce the same rules. The client check is for the rider, the server check is for correctness.
- **Found in review:** every 422 was shown as "that stop isn't on this line", but the API sends two kinds: that one, and a validation error (a name with a tab or an emoji containing a zero-width joiner, which the API refuses as unprintable; a cleared time field, which the client had counted as midnight). Now each is matched by title, the client checks the time format and the name's characters the API's way, and errors are tied to the field they're about with focus moved there. A test with the guard against late answers removed fails, so that guard is proven too.
- **Two refusals share a status:** "already saved" and "too many commutes" are both 409. The browser helper now passes the problem document's title along, so the page can say which. Rejected: new status codes for each, which would bend HTTP's meanings to fit the UI.
- **What's honest to leave out:** the spec asks to show the scheduled trips in the window. That needs an API for trips at a stop, which doesn't exist; faking it from the line's stops would be wrong. It is recorded as not built.
- **Record:** web spec section 5 ("Builder as built"); `web/components/commute/CommuteBuilder.tsx`; quiz 066.

### 15ar. Keeping an unfinished commute through sign-in (M3)

- **Decision:** a signed-out rider can fill the builder, ask for a sign-in link, and find the commute saved after clicking it. The values wait in `sessionStorage`; the verify page saves them once the rider is signed in.
- **Why `sessionStorage`:** it belongs to this browser tab and disappears when the tab closes, which is the life of a draft. The emailed link opens in the same browser, so the draft is there. On another device it isn't, and the rider fills the form again; the spec accepts that rather than a server-side draft, which would mean storing a commute for someone who isn't signed in yet.
- **Treat stored data as untrusted:** storage can be disabled or full (every access is in try/catch), and what's in it is whatever was left there (it is checked field by field and ignored if it isn't a draft). The server validates it again anyway.
- **What each outcome does:** saved → account with a confirmation; already saved, or at the 10-commute limit → account (the draft is cleared: it can't be saved); anything else → back to the builder, filled in from the draft. The builder restores the days, window and name first, so a failed load of the stops keeps them, and it keeps the stop only if the line still serves it.
- **When the draft is cleared:** after any save that settles it (201 or a 409), and when the rider signs out or deletes the account. The review found my first version never cleared it after the builder's own save, so it refilled the form on every later visit and left a rider's stop and times in the tab.
- **A bug found while building it:** the first builder rendered the sign-in form inside its own `<form>`. HTML forms can't nest; the inner form's submit bubbled to the outer one, so asking for a link also tried to save the commute. The sign-in block now sits outside, and a test asserts asking for a link sends no save.
- **Record:** web spec section 5; `web/lib/commuteDraft.ts`; `web/components/account/VerifyLink.tsx`; quiz 067.

### 15as. Which stop times the serving database gets (M3)

- **Decision:** `serving.trip_stop_time` holds every stop of every trip, but only for the schedule versions commute matching can still need: those in force on the newest service date built or the day before, and any version that starts later. About 2.1M rows per version.
- **Why not every version:** the detector matches a cancellation announced now, so only today's version (and tomorrow's, at a service change) can apply. Every past version would add another 2.1M rows to a database limited to 768 MB of memory, for lookups that never happen.
- **Why keep yesterday's and a later version:** a service date runs past midnight (to about 27:00), so on a new schedule's first day the old schedule's late trips are still running; and the day before a change, the new ZIP is already published. The SQL review caught my first version, which dropped yesterday's: those late-night cancellations would have matched nothing.
- **Loop trips:** 986 trip-stop pairs visit the same stop twice; the earliest visit matching the commute is the one alerted, still one alert per (commute, event).
- **Alternative rejected:** have the detector read stop times from the ZIP itself. That would put GTFS parsing on the hot path and give two places that know the schedule. The warehouse already builds and tests it.
- **Seconds, not times:** `departure_s` stays GTFS seconds from noon minus 12 h, because times pass 24:00 (hard rule 5); the detector applies the service-date rule once, in Python, where it is property-tested.
- **Record:** `pipeline/dbt/models/gold/dim_trip_stop_time.sql` (a unit test and a grain test); since 15aw the version rule and its unit tests are in `int_matching_versions`; `services/publish/src/ghostbus_publish/tables.py`; quiz 068.

### 15at. The event and outbox tables, and a detector that can do only its job (M3)

- **Decision:** migration 0005 adds `app.cancellation_event` (one run of one canceled trip), `app.alert_outbox` (one alert per commute per event) and a `detector` database role.
- **The database guards the invariants, not only the code:** `dedupe_key` must be exactly `commute:event:type`, so a bug that built it differently fails the insert instead of letting a second alert in. Status and its fields must agree (a suppressed row has a reason, a sent row a time, a sending row a claim time). Each of these turns a class of bug into an error at the first write.
- **Column-level grants:** the detector inserts alerts with only the columns matching writes, so every new row is `pending`; it may update an event's sightings, withdrawal and closing, and an alert's status and reason, nothing else. It can reopen a withdrawn alert (ADR-031) but can't rewrite its payload or mark it sent, because that needs `sent_at`, which it can neither insert nor update. It can't delete anything or read emails. The API gets the same narrow insert, for the reverse match when a commute is saved. If either is ever buggy, the blast radius is small.
- **An alert belongs to its commute's owner:** a composite foreign key `(commute_id, user_id)` → `commute (id, user_id)`. The review caught that two separate keys would have let a row name one rider and another's commute, and history reads by user.
- **Columns beyond the spec's DDL:** `scheduled_end` and `closed_at` (the spec closes events by time), and `claimed_at` (the sweeper needs to know how long a row has been `sending`). The spec's own rules needed them; the DDL had missed them.
- **Expand-only, NOLOGIN:** nothing existing changes, and the role can't log in until the detector's deploy gives it a password, so this migration can go out with the next API deploy without anything else changing.
- **Alternative rejected:** one role for the detector and the worker, or reusing `api`. Separate roles make each service's rights readable in one grant list, and a bug in one can't do the other's job.
- **Record:** `services/api/src/ghostbus_api/alembic/versions/0005_app_alerts.py`; `services/api/tests/test_app_alerts.py` (50 cases); API spec section 6; quiz 069.

### 15au. Overlapping commutes: one email per rider per canceled trip; a window excludes its end (M3, owner, 2026-12-27)

- **The problem:** a rider can save 07:00–08:00 and 07:30–08:30 at the same stop. A cancellation at 07:45 matches both, and `dedupe_key` is per commute, so two emails would go out. And with `between`, a trip at exactly 08:00 matched both 07:00–08:00 and 08:00–09:00.
- **Decision:** keep one outbox row per (commute, event), as before, and suppress a row at claim time as `duplicate` when the same rider has another row for the same event and alert type that is sent, being sent, failed (a timeout can follow a send the provider accepted), or pending and earlier in the claim order. The rule is per rider and event, not per stop. A window is half-open: `window_start <= departure < window_end`.
- **Why at claim time, not at matching:** if the first commute is paused or deleted before its row is claimed, the second one's row still goes out. Dropping the second row at matching would lose that alert. Keeping every matched row also keeps the invariant the tests check: every matched (commute, event) pair has exactly one row.
- **Alternative rejected:** refuse an overlapping commute when it's saved. Simpler to explain, but it adds a refusal to the form for a case riders don't think of as an error ("my morning window and my late-morning window").
- **Half-open, like most intervals in code:** windows that touch (07:00–08:00, 08:00–09:00) then never overlap, and each trip falls in exactly one of them.
- **Accepted gap:** a `duplicate` row is final. If the row that was sent later goes `dead`, the duplicate isn't revived; `dead` pages the owner anyway.
- **What it costs:** a migration adds `duplicate` to the allowed suppression reasons, and the worker judges rows in claim order inside one transaction (so two rows in one batch can't both pass) and takes `pg_try_advisory_xact_lock` on (rider, event), skipping instead of waiting so no lock order can deadlock (alerts spec section 5.3). The claim orders by `(stop_departure_at, id)` so the winner is the same on every replay. Both come with the worker PR.
- **Record:** alerts spec sections 4 and 5.3; `docs/ideas.md`.

### 15av. The detector's core: a pure state machine with the snapshot as its clock (M3; ADR-006, ADR-031)

- **Decision:** the detector's decisions live in two pure modules with no database or I/O. `reports.choose` picks one report per (trip, service date) in a snapshot, in `stg_trip_reports`' order. `events.observe` takes an event (or none), the trip's state in a snapshot and the snapshot's `fetched_at`, and returns the new event and what changed: created, sighted, withdrawn, reopened, closed. The database layer (next PR) only turns those changes into writes.
- **Why pure:** every rule that decides whether a rider gets an email can be tested exhaustively and fast, including generated sequences of hundreds of snapshots, without Postgres. The SQL layer is then thin enough to test with a handful of integration cases.
- **The snapshot's fetch time is the only clock:** catching up after an outage gives the same events as reading live, and redoing a snapshot after a crash changes nothing (a property test applies every snapshot twice).
- **Agreement with the site, tested:** a Hypothesis test generates sequences of CANCELED, SCHEDULED, absent and other states and checks the detector's final withdrawn flag against `not rt_canceled`, written out from the SQL. That needs one non-obvious rule: a CANCELED after an event closed still clears a withdrawal, because in the pipeline any CANCELED after the last SCHEDULED makes the trip canceled.
- **A test that lied, found by planting bugs:** the first generator drew random minutes, and a `<` changed to `<=` at the scheduled start passed every test, because a fetch exactly at the start was too rare. The generator now draws the edges (the start, the end, a minute either side) on purpose; four planted bugs each fail it.
- **Alternative rejected:** write the rules directly as SQL upserts in the snapshot transaction. Fewer layers, but the withdrawal and reopening rules would be testable only against a real database, one case at a time.
- **A rewound cursor is harmless:** a snapshot older than anything the event records (last sighting, withdrawal, closing) changes nothing. Without it, reprocessing a day by hand could reopen a later withdrawal, or write a withdrawal before the first sighting, which the table refuses. A property runs a sequence again from a random earlier point and checks the event ends the same.
- **The hot path and the outbox (ADR-006, ADR-008), moved here from "Planned":** two paths from the same raw bytes, the detector depending on nothing from the batch path; and alerts written as rows with the event, sent by a worker outside any transaction, effectively-once by `dedupe_key` plus the provider's idempotency key.
- **Record:** `services/detector/src/ghostbus_detector/reports.py`, `events.py`; `services/detector/tests/` (35 tests); ADR-006, ADR-008; quiz 072.
### 15aw. A canceled trip's line and times come from the schedule, not the feed (M3)

- **The problem:** to match a cancellation to commutes the detector needs the trip's line and direction (a commute is saved by line, direction and stop) and its scheduled start and end (withdrawal is judged against the start, closing against the end). `serving.trip_stop_time` has only stops and departures, and the outcome tables have line and times only for service dates already built, never today's.
- **Decision:** a small serving table, `serving.trip`: one row per trip in the versions matching can still need, with `line`, `direction_id`, `start_s`, `end_s`. The detector looks a canceled trip up by (version in force, trip ID).
- **Alternative rejected:** take the route and direction from the feed's trip descriptor. Both fields are optional in GTFS-realtime, and a missing or wrong one fails silently: the event matches no commute and nobody is alerted. The trip ID already matches the schedule exactly (9,532 of 9,532 on Nov 15), so the schedule can answer, and its `line` is the exact text a commute stores.
- **Alternative rejected:** derive start and end from `serving.trip_stop_time` (first and last row). It would work today, but the end there is the last stop's departure, while the outcome tables use its arrival; two definitions of "the trip's end" would drift.
- **One rule for which versions:** the "versions matching can still need" rule moved into its own model, `int_matching_versions`, read by both tables. A dbt test fails the build if the two ever hold different trips in the warehouse. In Postgres each table swaps in its own transaction, so they can still disagree for a moment during a publish; the detector treats a trip found in only one as unmatched.
- **What the reviews caught:** `direction_id` is optional in the schedule too, and the upstream check let a NULL through, the same silent miss I was avoiding in the feed; now a NULL stops the build (Metro has none). And the event table requires an end after the start, which a one-stop trip wouldn't have: dbt refuses an end before the start, and the detector stores an equal one a second later.
- **What it costs:** one more table to publish (tens of thousands of rows a version), and the detector depends on a publish having run since the newest schedule ZIP, which it already did for stop times.
- **Record:** `pipeline/dbt/models/gold/dim_trip_schedule.sql`, `pipeline/dbt/models/intermediate/int_matching_versions.sql`, `pipeline/dbt/tests/trip_schedules_and_stop_times_hold_the_same_trips.sql`; alerts spec section 4; quiz 073.

### 15ax. Matching: the database finds candidates, Python decides the day and window (M3)

- **The problem:** a canceled trip must become one outbox row per commute it affects: the trip leaves the commute's stop on one of its days, inside its window, read on the clock at the stop. Schedule times are GTFS seconds that pass 24:00 and shift on the two clock-change days.
- **Decision:** two steps. SQL returns the candidates: active commutes on the trip's line and direction, joined to the trip's passes of each commute's stop. A pure Python function, `match_departure`, converts each pass with `to_utc` and decides the day and window. Then one insert per match, `ON CONFLICT (dedupe_key) DO NOTHING`.
- **Alternative rejected:** do it all in one SQL statement, as the spec's first sketch did. That needs the service-date rule a second time, in Postgres (`AT TIME ZONE`, noon minus 12 hours), next to the Python one and the dbt macro. Three copies of the rule that is easiest to get wrong on two days a year. In Python it is one function, tested with Hypothesis against an independent oracle and with hand-checked cases for both clock changes.
- **What it costs:** a round trip per event instead of one statement, and the rows cross into Python. A cancellation's candidates are the commutes on one line and direction, a handful to a few hundred rows.
- **Where the predicate lives:** `ghostbus_core`, because the API must apply the same rule when a rider saves a commute against cancellations already open. Two callers, one function.
- **A rider deletes the commute mid-match:** the insert selects from `app.commute`, so an already deleted or paused commute gets no row. That isn't enough on its own, which both reviews caught: a delete still in flight is invisible to the select, and the foreign key fails when it commits. Each insert therefore runs in a savepoint (a rollback point inside the transaction), and that one error means "no row". Otherwise one rider's click would undo a whole snapshot.
- **A commute saved at the same moment as the event:** each transaction would miss the other's uncommitted row, both would commit, and the alert would vanish with no error. A unique key can't help, because nothing conflicts. One advisory lock orders them: the detector takes it exclusively, a commute save takes it shared, so saves don't block each other. Alternative rejected: serializable isolation, which would catch it too, but by making transactions fail and retry on both sides.
- **Unmatched, never guessed:** a trip that isn't in the version in force, or whose stop times weren't published with it, gets an event and no alerts. The caller counts it; a rising count means a schedule hasn't been published.
- **A surprise worth knowing:** on the spring-forward day, GTFS 01:30 happens at 00:30 on the clock (times count from noon minus 12 hours, which is 23:00 the evening before). Matching uses the real clock time at the stop, so that trip belongs to a 00:00 to 01:00 window.
- **Record:** `packages/ghostbus_core/src/ghostbus_core/commute_match.py`, `services/detector/src/ghostbus_detector/schedule.py`, `matching.py`; alerts spec section 4; quiz 074.

### 15ay. Reading the spool: one parser for both paths, and what makes a snapshot unreadable (M3; ADR-006)

- **Decision:** the frame parser moves from `ghostbus_decode` to `ghostbus_core.frames`, and the detector reads spool files with it (`ghostbus_detector/spool.py`, `snapshot.py`). The cursor is the last committed file's name; a snapshot's clock is the cut time in its name.
- **Why move the parser:** the detector must not depend on the batch package (DuckDB, dbt, boto3; ADR-006 decision 2), and copying the parser would give two readings of Metro's fields that could drift. The parser only needs the standard library and the service-date rule, which already live in core.
- **Unreadable is about the file, not a frame:** a file that can't be read, isn't complete gzip, or doesn't match the hash in its name stops the detector on that file (fail closed). One bad frame is skipped and counted. The asymmetry is deliberate: failing the snapshot would stop all alerts for one malformed message. Skipping is not free: usually it only delays an alert (absence never withdraws, ADR-031), but when Metro sent the trip twice and the newer copy is the bad one, the stale copy becomes the state and can withdraw an event. The batch decode skips the same frame, so the site agrees; an alert on the quarantine count, owed before the deploy, is what makes it visible. The review caught my first, stronger claim ("can only delay").
- **One line reader too:** the loop that turns snapshot lines into frames (split, unwrap, quarantine empty lines) is `ghostbus_core.frames.iter_frames`, used by decode and the detector, so even that step can't drift.
- **The hash check:** the name carries the sha256 of the uncompressed lines (ADR-004), so the detector can prove it's reading what ingest wrote: a truncated or tampered file is caught before any of it is believed.
- **Found on the way:** ingest's janitor deletes uploaded files after 48 hours without looking at the detector's cursor. Harmless until the detector runs; recorded in alerts spec section 3.1 as a must-fix before its deploy.
- **Alternative rejected:** the detector reads decoded Parquet from the batch path. That would tie alert latency to the decode cadence (ADR-006).
- **Record:** `packages/ghostbus_core/src/ghostbus_core/frames.py`; `services/detector/src/ghostbus_detector/spool.py`, `snapshot.py`; their tests (the snapshot tests use the real recorded frames); alerts spec sections 3.1 and 3.4; quiz 075.

### 16. Ingest every line; scope the headline numbers

- **Decision:** archive all lines, and compute headline metrics on Metro-operated lines only.
- **Why:** filtering later is cheap and reversible; not archiving is neither. Metro's own report excludes contracted lines, so including them would compare unlike things.
- **Record:** ADR-001 decision 7.

### 17. Tools only on evidence (no Kafka, no Redis, no Kubernetes)

- **Decision:** any tool outside the stack list needs an ADR naming the measured problem it solves.
- **Why:** every tool adds operations, cost and something to explain. "Why didn't you use Kafka?" is a likely question. The answer: one producer and a few consumers on one VM, at this volume, don't need a broker. A Postgres outbox gives the delivery guarantees.
- **Record:** ADR-003 decision 4.

### 18. SLOs with an error budget

- **Decision:** capture SLO of 99.5% of minutes per feed per month (216 minutes of budget). If the budget is spent, feature work stops.
- **Why:** "it runs" is a claim; a met SLO is evidence. 99.9% would allow 43 minutes a month, which one bad in-place deploy on one VM could use up.
- **Record:** ADR-003 decision 2.

## Planned (decided, not built yet)

One line each for now; each gets a full entry when its PR lands. Source: `docs/SPEC.md` section 5.

| Decision | Short why | Rejected |
| --- | --- | --- |
| Postgres serves precomputed aggregates; atomic table swap | Fast reads; the API never sees a half-loaded table | API queries Parquet directly |
| DuckDB and dbt on Parquet, no warehouse | Free and fast at this size; same SQL moves to a warehouse later | Snowflake or BigQuery: cost |
| cron first, Airflow in M4 | Feel the need (retries, backfills) before adopting the tool | Airflow from day one |
| Passwordless email links, server-side sessions | No passwords to leak; sessions can be revoked | Passwords; OAuth only; JWTs (can't revoke) |
| Verification by POST from a page | Email scanners follow GET links and burn one-time tokens | Plain GET link |
| Postgres on the VM with nightly dumps | RDS roughly doubles the bill | RDS |
| In-process cache plus HTTP caching, no Redis | Data changes at most every 10 minutes; one API instance | Redis |
| No staging environment | Cost; one engineer | Full staging stack |
| Micro-batch missed-trip detector first, streaming only on evidence | A tool must beat a measured baseline | Redpanda from the start |
