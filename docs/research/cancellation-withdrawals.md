# How announced cancellations end: service dates 2026-11-15 to 2026-11-29

**Query:** `uv run python scripts/research_withdrawals.py` over the local dbt build (service dates Nov 15–29 synced), run 2026-12-04. Read-only.

**Population:** 846 cancellations on those service dates, all linked to a scheduled trip through the crosswalk. 578 of them were first announced before the trip's scheduled start (departure from its first stop); the other 268 were first announced at or after it and are left out. One cancellation per scheduled trip (578 distinct). "First announced" uses any `CANCELED` report; every other field uses the one report chosen per fetch (`stg_trip_reports.is_chosen`).

## How each cancellation ended

| Final state | Trips | ran | partial | missed | unknown |
| --- | --- | --- | --- | --- | --- |
| Scheduled again before the scheduled start | 134 | 134 | 0 | 0 | 0 |
| Scheduled again after the scheduled start | 7 | 7 | 0 | 0 | 0 |
| Left the stream before the start, never scheduled again | 0 | n/a | n/a | n/a | n/a |
| Still canceled at the start, left the stream before the scheduled end | 6 | 0 | 0 | 2 | 4 |
| Canceled through the scheduled end | 431 | 0 | 11 | 408 | 12 |

"Scheduled again" here is `reinstated_at`: the first `SCHEDULED` fetch after the *last* `CANCELED` one. "Left the stream" means the last fetch that restated the cancellation was more than 5 minutes before the time in question (trip updates are cut every 60 s).

## Every return to `SCHEDULED`, not only the last

The table above only sees returns that stuck. A detector acts on each return as it happens, so this counts every change from `CANCELED` to `SCHEDULED` before the scheduled start.

| Measure | Value |
| --- | --- |
| Returns to `SCHEDULED` before the start / trips they belong to | 145 / 144 |
| …never canceled again | 134 (all 134 ran) |
| …canceled again later | 11 (0 ran, 7 partial, 4 missed) |
| Minutes those 11 stayed scheduled before the next `CANCELED` fetch | 1, 5, 5, 6, 8, 59, 78, 84, 89, 91, 106 |
| Minutes from the final reschedule to the scheduled start, for the 134: p10 / p50 / p90 | 37 / 44 / 235 |

## What it shows

- **A return to `SCHEDULED` that sticks is a reliable withdrawal.** All 141 trips whose final state was `SCHEDULED` ran.
- **A return doesn't always stick.** 11 of 145 returns before the start (8%) were followed by a second cancellation, and none of those trips ran in full. Six of the 11 stayed scheduled for about an hour or more, so waiting a few fetches before believing a return wouldn't catch them. A withdrawal has to be reversible.
- **Permanent silence before the start didn't happen.** No cancellation stopped being restated before its trip's start without being scheduled again. Shorter gaps, where a canceled trip is missing from some snapshots and comes back, were not counted here.
- **A cancellation that holds to the start is almost never followed by a full trip:** none of the 437 ran in full; 11 were partial.

## Limits

- Internal numbers from 15 days, before validation against Metro's report (M5). Not for the site or the resume.
- "Left the stream" is inferred from `last_seen_at` in `stg_cancellations`, the last fetch whose chosen report was `CANCELED`. The cause of an absence isn't measured.
- The scheduled start is the first stop's departure. Riders further along the route leave later; the 7 trips rescheduled after the start all ran.
- 40% of the final reschedules fall between 37 and 44 minutes before the start. That looks like a regular process on Metro's side and is worth a look when the advance-notice ADR is written.
