# How announced cancellations end: service dates 2026-11-15 to 2026-11-29

**Query:** `uv run python scripts/research_withdrawals.py` over the local dbt build (service dates Nov 15–29 synced), run 2026-12-04. Read-only.

**Population:** cancellations first announced before the trip's scheduled start, linked to their scheduled trip through the crosswalk, on service dates that have an outcome: 578 cancellations, one per scheduled trip.

## Results

| How the cancellation ended | Trips | ran | partial | missed | unknown |
| --- | --- | --- | --- | --- | --- |
| Scheduled again before the scheduled start | 134 | 134 | 0 | 0 | 0 |
| Scheduled again after the scheduled start | 7 | 7 | 0 | 0 | 0 |
| Left the stream before the start, never scheduled again | 0 | n/a | n/a | n/a | n/a |
| Still canceled at the start, left the stream before the scheduled end | 6 | 0 | 0 | 2 | 4 |
| Canceled through the scheduled end | 431 | 0 | 11 | 408 | 12 |

"Left the stream" means the last fetch that restated the cancellation was more than 5 minutes before the time in question (trip updates are cut every 60 s).

| Measure | Value |
| --- | --- |
| Minutes from the reschedule to the scheduled start, for the 134 rescheduled before it: p10 / p50 / p90 | 37 / 44 / 235 |

## What it shows

- **A return to `SCHEDULED` is a reliable withdrawal.** All 141 trips the feed scheduled again ran.
- **Absence before the start didn't happen.** In 15 service dates no cancellation stopped being restated before its trip's start without being scheduled again. Metro restates a cancellation at every fetch (`docs/research/duplicate-trip-reports.md`), so a trip missing from one snapshot is more likely a gap on our side than a decision on Metro's.
- **A cancellation that holds to the start is almost never followed by a full trip:** none of the 437 ran in full; 11 were partial (canceled mid-trip or seen briefly).

## Limits

- Internal numbers from 15 days, before validation against Metro's report (M5). Not for the site or the resume.
- "Left the stream" is inferred from `last_seen_at` in `stg_cancellations`, the last fetch whose chosen report was `CANCELED`. A trip-level presence flag per fetch would be more direct; the detector will have one.
- Half of the reschedules come 37 to 44 minutes before the start. That looks like a regular process on Metro's side and is worth a look when the advance-notice ADR is written.
