# Ideas

New ideas that aren't in the plan (CLAUDE.md hard rule 14). Each one needs a measured problem and a slot in a milestone before it's built.

| Idea | Why | Source | Status |
| --- | --- | --- | --- |
| Alert on sustained S3 upload errors (for example, every upload round failing for 15 minutes) | Without it, an S3 outage stays silent until the spool disk fills and snapshots start being lost | Drill 2, `docs/drills/002-block-s3.md` | Candidate; consider with M5's observability work |
| Give the detector the same duplicate-report rule as `stg_trip_reports` (newest report per trip by report time) | Otherwise alerts and site counts can disagree on whether a trip is canceled | Review of PR #33 | Required when the detector is built (M3) |
| Write an empty, typed `calendar.parquet` / `calendar_dates.parquet` when a version lacks the file | GTFS allows either to be absent; if no synced version had one, dbt's glob would fail (loudly). Metro ships both | SQL review of PR #34 | Candidate |
| Make `dim_stop_times` and `dim_trips` incremental (insert only new `schedule_version`s) | Weekly `calendar_dates` versions repeat ~2.1M stop times each; a full rebuild grows to ~110M rows a year | SQL review of PR #32 | Candidate; when dbt runs nightly (M4) |
- **A return to `SCHEDULED` after the scheduled start restarts advance notice** (2026-12-09, from the review of ADR-033). `stg_cancellations` starts the final episode after any `SCHEDULED` fetch, including one after the start, though ADR-031 says a return after the start isn't a withdrawal. 11 of 712 announced trips on Nov 15–29 are affected; measured from the first-ever cancellation the median notice is 35.5 minutes instead of 30.5. Decide whether only a pre-start return should close an episode (a model change and an ADR-031 clarification).
- **No gap when the API container is swapped** (2026-12-10, drill 4). Each deploy stops the old container before the new one accepts connections, and Caddy answers 502 for a few seconds (under 5 s and under 7 s in the drill's two swaps). Closing it means two API containers behind Caddy with a health-checked upstream. Wait for a measured reason: a deploy during real traffic, or an uptime target the gaps would break.
