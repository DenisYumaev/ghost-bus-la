# How far ahead cancellations are announced: service dates 2026-11-15 to 2026-12-25

**Original measurement.** **Query:** `uv run python scripts/research_advance_notice.py` over the local dbt build (service dates Nov 15–29 synced), run 2026-12-09. Read-only. This is the measurement for the M1 product gate in `docs/SPEC.md` section 2.6; the decision is ADR-033.

**Population:** 712 announced cancellations among 177,520 scheduled trips on 15 service dates. "Announced" is `fct_trip_outcomes.announced`: marked `CANCELED` and not scheduled again before the scheduled start (ADR-024 decision 7, ADR-031). The 134 cancellations withdrawn before the start are not in it.

**Advance notice** is the scheduled start (departure from the first stop) minus the first fetch of the final cancellation episode, in minutes. It is negative when the cancellation was announced after the trip should have left. Trip updates are cut every 60 s, so each value is good to about a minute.

## Rerun at 41 service dates (2026-12-27, ADR-033 decision 5)

**Query:** `uv run python scripts/research_advance_notice.py`, and the same with `--exclude-gap-stamped` for the sensitivity check, over the dbt build of service dates Nov 15 to Dec 25: 497,957 scheduled trips, 3,022 announced cancellations. Run 2026-12-27. Schedule `cb1a2283` is in force through Dec 12 and `e4d3e2ac` from Dec 13, so the Dec 13 schedule change is in the sample. The sections after this one are the original Nov 15–29 measurement, kept as it was.

**The gate's statistic, as ADR-033 defines it: 17.0 minutes over all 3,022 announced cancellations. Above 10, so alerts stay primary, but with much less room than in November.**

| Measure | **All cancellations (the gate)** | Sensitivity: gap-stamped left out | Nov 15–29 (original) |
| --- | --- | --- | --- |
| Announced cancellations | 3,022 | 2,751 | 712 |
| **Median notice at the first stop** | **17.0 min** | 19.0 min | 30.5 min |
| p10 / p25 / p75 / p90, minutes | −68 / −32 / 150 / 314 | −64 / −30 / 151 / 311 | −55 / −22 / 145 / 278 |
| Announced at or after the start | 43.8% | 43.0% | 39.2% |
| At least 10 min ahead | 52.0% | 52.6% | 57.3% |
| Cluster bootstrap, median, 2.5% / 97.5% | 0.0 / 48.0 | 1.0 / 52.0 | 3.0 / 56.0 |
| Share of bootstrap draws with a median under 10 min | **31.4%** | 26.0% | 5.8% |
| Days whose own median is under 10 min | 21 of 39 | 21 of 39 | 8 of 15 |
| At the rider's stop: an alert could still be sent | 79.7% of 200,084 pairs | 81.0% of 182,657 pairs | 83.4% |
| ... with at least 10 min to spare | 74.2% | 75.4% | 78.3% |

39 of the 41 dates have announced cancellations. Dec 20 and 21 have none, because ingest captured no trip updates those days (`docs/incidents/2026-12-25-silent-websocket.md`).

**The gaps.** From about Dec 11 to Dec 25, ingest sat for hours on connections Metro's server had stopped sending on (`docs/incidents/2026-12-25-silent-websocket.md`, fixed in #81). Gaps distort notice in both directions:
- **Shorter.** A cancellation posted during a gap is first fetched when the gap ends ("gap-stamped"), so its notice is understated by up to the gap's length. 271 announced cancellations were gap-stamped, after gaps of more than 150 s: 269 on Dec 12–24 (the most on Dec 16, with 69) and 2 on Nov 16.
- **Longer.** A return to `SCHEDULED` that falls inside a gap merges two cancellation episodes, so the first fetch is too early.
- **Missing altogether.** Gaps hide some cancellations entirely, most likely the short-lived, late ones.

**The sensitivity check** (`--exclude-gap-stamped`) leaves out the 271 and gives 19.0 minutes. It was chosen after seeing the data, so it is not the gate. It is not a bound either: each gap-stamped value is only a lower limit, and if all 271 were really announced well ahead, the median could be back near November's. So this check can't say whether the drop from November is real or an artifact of the gaps. Gap stamping can only lower notice, though, so 17.0 is a floor as far as stamping goes: the gate's verdict holds whatever the gaps did.

**What it shows.**

- **ADR-033's revisit condition is not met:** the pooled median is 17.0 minutes, not under 10. The decision stands, and no new ADR is needed.
- **The margin is much thinner than in November.** Almost one bootstrap draw in three lands under 10 minutes (5.8% in November), and more than half of the individual days have a median under 10. The distribution is still two groups, announced well ahead or after the start, with the median in the thin part between them. It moves with the mix.
- **Within each outcome, notice hardly moved.** Whole trips canceled are still announced well ahead: a median of 110 minutes for trips that never ran (113 in November), 90.1% of them at least 10 minutes ahead. Trips canceled after they started are still announced late: a median of −36 minutes (−33 in November), 97.1% at or after the start. So the pooled median moved because the mix moved.
- **The mix, as shares of all announced cancellations, Nov 15–Dec 25 against Nov 15–29:**
  - missed: 1,214, 40.2% (419, 58.8%);
  - partial: 1,135, 37.6% (254, 35.7%);
  - unknown: 529, 17.5% (18, 2.5%).

  The big shift is into `unknown`, which ADR-024 assigns when a trip wasn't seen running and the feed was unhealthy around it. That is most likely the incident turning would-be `missed` trips into `unknown`: 184 of the 271 gap-stamped trips are `unknown`. This isn't proven here.
- **The schedule change didn't help.** Dec 14, the first weekday on the new schedule, had 297 announced cancellations and a median of −15 minutes.
- **Where riders wait, the picture changed less.** At 79.7% of stops on canceled trips the announcement came in time to send an alert, against 83.4% in November.
- **What to watch:** the live version of the gate is the share of matched alerts suppressed as `too_late` in production (ADR-033, "Would change if"). With this margin it matters more than another rerun.

**Still internal (hard rule 11):** 41 days, before M5's validation. Not for the site, the README or the resume.

## Notice at the first stop

| Measure | Value |
| --- | --- |
| p10 / p25 / **p50** / p75 / p90, minutes | −55.0 / −22.3 / **30.5** / 145.0 / 277.9 |
| Announced at or after the scheduled start | 279 of 712 (39.2%) |
| Announced 0 to 10 minutes before | 25 (3.5%) |
| Announced at least 10 minutes before | 408 (57.3%) |
| Announced at least 30 minutes before | 360 (50.6%) |
| Announced at least 60 minutes before | 303 (42.6%) |
| Announced no later than 2 minutes after the start (an alert could still be sent at the first stop) | 62.4% |

The distribution has two groups, not one hump: a late group announced after departure, and an early group spread evenly from 10 minutes to several hours ahead (9 to 26 trips in every 10-minute band up to two hours). The median falls in the thin part between them, so it moves a lot when the mix changes.

## By outcome

| Outcome | Trips | Median notice | At or after the start | At least 10 min |
| --- | --- | --- | --- | --- |
| missed | 419 | 113.0 | 2.1% | 92.1% |
| partial | 254 | −33.0 | 100% | 0% |
| ran | 21 | −18.0 | 66.7% | 28.6% |
| unknown | 18 | 270.0 | 11.1% | 88.9% |

The two groups are two kinds of event. A trip canceled outright (it never ran: `missed`) is nearly always announced ahead, with a median of almost two hours. Every one of the 254 `partial` trips was announced after its start: a bus was seen running, then the trip was marked canceled.

## By day

| Day type | Service dates | Trips | Median notice | At or after the start | At least 10 min |
| --- | --- | --- | --- | --- | --- |
| weekday | 9 | 363 | 24.0 | 41.6% | 55.1% |
| saturday | 2 | 20 | 73.0 | 15.0% | 85.0% |
| sunday | 4 | 329 | 38.0 | 38.0% | 58.1% |

Day types come from the schedule (ADR-025), so Thanksgiving (Nov 26) counts as a Sunday.

Days differ far more than day types do. Two dates hold half the cancellations: Nov 15 (247) and Nov 27 (112). Per-day medians, sorted: −21, −17, −15, −13, −12, −1, 3.5, 5.5, 32, 32, 70, 73, 92, 95.5, 104.5. **Eight of the 15 days had a median under 10 minutes**, and the median of the per-day medians is 5.5. On most quiet days the cancellations are mainly the late kind (Nov 21 and Nov 28 are exceptions); on a bad day Metro cancels many trips ahead of time, and those days dominate the pooled figure.

## How sure the median is

Cancellations on one day share causes, so the 712 aren't independent. A cluster bootstrap (resampling whole service dates with replacement, 5,000 draws, seed 20261209) gives:

| Measure | Point | 95% interval |
| --- | --- | --- |
| Pooled median notice, minutes | 30.5 | 3.0 to 56.0 |
| Share announced at least 10 minutes ahead | 57.3% | 47.4% to 64.4% |

5.8% of the draws had a median under 10 minutes. Fifteen days is few clusters, so the interval is itself rough. Resampling single cancellations instead of whole days gives 20.0 to 44.0 for the median: tighter, and wrong, because it treats one bad day's cancellations as independent.

## At the rider's stop

Alerts match on the departure time at the rider's stop, not the first stop (alerts spec section 4), and an alert is dropped as `too_late` once the time is more than 2 minutes past that departure (section 5.3). So this repeats the measurement for every stop of every announced trip except its last, where nobody boards: 48,741 trip-stop pairs.

| Stops | Pairs | Median notice at the stop | An alert could still be sent | At least 10 min | At least 30 min |
| --- | --- | --- | --- | --- | --- |
| All | 48,741 | 81.0 | 83.4% | 78.3% | 69.7% |
| Weekdays only | 24,753 | 76.0 | 83.6% | 78.3% | 69.4% |
| First quarter of the trip | 11,945 | 41.0 | 68.6% | 62.4% | 54.4% |
| Second quarter | 11,913 | 63.0 | 80.1% | 74.6% | 63.5% |
| Third quarter | 12,393 | 88.0 | 88.9% | 83.9% | 75.8% |
| Last quarter | 12,490 | 111.0 | 95.3% | 91.7% | 84.0% |

Quarters are of the trip's scheduled running time. By service date the "could still be sent" share ranges from 65.2% (Nov 23) to 95.1% (Nov 21); the same cluster bootstrap gives 78.6% to 88.5% for the pooled 83.4%. Pairs are also clustered within a trip (about 68 stops each), which the day-level resampling covers.

"Could still be sent" means the announcement came no later than 2 minutes after the stop's departure.

## What it shows

- **The gate's statistic passes.** The pooled median is 30.5 minutes, above the 10-minute threshold.
- **It passes without much room.** The interval reaches down to 3 minutes, and on most individual days the median was under 10.
- **About four in ten cancellations are announced after the bus should have left its first stop.** For a rider at the start of a line, those alerts can't help.
- **Measured where riders wait, the picture is better.** At 83% of stops on canceled trips the announcement came in time to send an alert, and at 78% with at least 10 minutes to spare. Notice grows along the route.
- **Weekdays look like the whole.** The stop-level shares for weekdays are within a point of the overall ones.
- The 37-to-44-minute cluster seen in reschedules (`cancellation-withdrawals.md`) doesn't appear in first announcements: 24 trips fall in the 30-minute band and 12 in the 40-minute band, in line with their neighbors.

## Sensitivity

- **Which announcement counts.** Notice runs from the start of the final cancellation episode, which is the conservative choice: the detector alerts on the first cancellation it sees. For 11 of the 712 trips the first-ever cancellation was before the start but the final episode began at or after it (canceled, shown `SCHEDULED`, canceled again). Measured from the first-ever cancellation instead, the median is 35.5 minutes and 58.8% have at least 10. Either way the gate passes. Whether a brief return to `SCHEDULED` after the start should restart the clock is a question for the model, noted in `docs/ideas.md`.
- **Gaps in the archive.** A cancellation first posted while ingest was down is stamped at the first fetch afterwards. The sample has 26 gaps of more than 150 s between trip-update fetches, the longest 60.4 minutes (drill 1, Nov 17). Two announced trips were first seen at the fetch that ended a gap, both after that drill, with notice of −75 and −60 minutes: late with or without the gap.

## Limits

- Internal numbers from 15 days, before validation against Metro's report (M5). Not for the site or the resume.
- Stops are counted equally. Ridership per stop isn't known, so "83% of stops" isn't "83% of riders".
- For a trip canceled after it started, the feed doesn't say where the bus stopped serving. The stop-level table counts every later stop as affected, and counts earlier stops as too late even though the bus may have served them.
- Notice is measured to the first fetch that showed the cancellation. A rider gets the email later by the detection-to-send time (target: p95 under 120 s).
- One schedule version and no service change in the sample. (The rerun above includes the Dec 13 change.)
