# ADR-033: Announced-cancellation alerts stay the primary feature; the advance-notice gate passes, narrowly

- **Status:** Accepted (on the gate's own rule, `docs/SPEC.md` section 2.6; ADR-022)
- **Date:** 2026-12-09
- **Supersedes:** nothing. Closes M1's last acceptance item and the first open question in `docs/SPEC.md` section 10.
- **Evidence:** `docs/research/advance-notice.md` (`scripts/research_advance_notice.py`, service dates Nov 15–29, 712 announced cancellations). Median notice at the first stop: 30.5 minutes, cluster-bootstrap 95% interval 3.0 to 56.0. 39.2% were announced at or after the scheduled start. At the stop level, an alert could still be sent for 83.4% of trip-stop pairs (last stops excluded).

## Context

The product's main promise is an email when a trip in a rider's commute is canceled. That is only worth building first if Metro announces cancellations early enough to act on. SPEC section 2.6 set the test before any data existed: measure advance notice (scheduled departure minus first seen) from the archive, and "if the median is under 10 minutes, the reliability lookup and the likely-missing list become the hero features, and announced-cancellation alerts become secondary."

**Advance notice** here is the scheduled departure from the trip's first stop minus the first fetch that showed the final cancellation. It is negative when the trip was marked canceled after it should have left.

The measurement needed a week or more of decoded days. Fifteen are in the warehouse.

## Decision

1. **The gate passes.** The pooled median is 30.5 minutes. Announced-cancellation alerts stay the primary feature and M3 continues as planned.
2. **No promise of warning time in product copy.** The site and the emails say that an alert is sent when Metro announces a cancellation. They don't say "before your bus leaves" or give a typical lead time. A measured figure may be shown on the method page once it is validated (M5), with the share announced late next to it.
3. **Alerts keep matching on the rider's stop, and `too_late` stays.** A cancellation announced after the first-stop departure still produces an alert for a rider whose stop departure is ahead (alerts spec sections 4 and 5.3, unchanged). This rule is what turns 57% of cancellations announced 10 minutes ahead at the first stop into 78% at the stops.
4. **The share suppressed as `too_late` is the live version of this gate.** It is already a product metric (alerts spec section 5.3). Report it from the first week of dogfooding, leaving out alerts made late by our own side (a provider outage, the detector catching up after downtime).
5. **Measure again before launch.** Rerun the script when the warehouse holds at least 28 service dates including the Dec 13 schedule change, and record the result in the research note. The likely-missing list stays P1 and isn't promoted.

## Why

**The rule was set in advance, and the result is on the passing side of it.** Changing the threshold or the statistic after seeing the data would make the gate meaningless in either direction. The median is 30.5, so alerts stay first.

**The pass is narrow, so the ADR says how.** A median of 30.5 hides two groups. Trips canceled outright are announced a median of 113 minutes ahead; the 254 trips classified `partial` (a bus was seen running, then the trip was marked canceled) were, in this sample, all announced at or after the start. The median sits between the two groups and moves with the mix: on 8 of 15 days it was under 10 minutes, and the pooled value is carried by two bad days that hold half the cancellations. The bootstrap interval, which resamples whole days because cancellations on one day share causes, runs from 3 to 56 minutes. Someone reading "median 30 minutes" would expect far more consistency than there is, which is why decision 2 keeps lead-time claims out of the copy.

**The first stop is the worst case, and riders aren't all there.** The gate says "scheduled departure", read here as the first stop, which is how `advance_notice_s` is defined (ADR-024). The detector already matches on the rider's own stop. Measured that way the announcement arrives in time at 83.4% of stops (cluster-bootstrap interval 78.6% to 88.5%; 65% on the worst day, 95% on the best), and the pooled share barely changes on weekdays (83.6%). This is closer to what a rider experiences than the first-stop median, and it is steadier from day to day.

**The late group isn't noise to filter out.** A rider downstream of a bus that was pulled mid-route is exactly who an alert helps, as long as their stop is still ahead. Dropping late announcements at the source would throw those away; `too_late` at the stop drops only the ones that can't help.

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Demote alerts because most days had a median under 10 minutes | That is a different statistic from the one the gate named. Days with few cancellations count the same as days with hundreds, and a rider meets cancellations in proportion to how many there are |
| Judge the gate on the stop-level figure instead | A fairer measure of usefulness, but chosen after seeing the data. It is reported as support, not as the test |
| Wait for more days before deciding | M3's planned week ended Dec 4, and the gate's statistic and the stop-level share both support building alerts. Decision 5 re-measures before launch |
| Promote the likely-missing list to P0 as insurance | It needs its own precision gate (alerts spec section 8) and can't warn riders near the start of a line either: it fires 10 minutes after the trip should have left |
| Skip alerts for cancellations announced after the start | Loses the downstream riders the alert can still help; `too_late` already handles the rest per rider |

## Consequences

- M1's acceptance is complete: the reconciliation identity, the line-day query, and this ADR.
- M3 continues: Resend adapter, sign-in pages, commutes, detector, worker.
- Product copy has one more rule (decision 2), added to the honesty rules in SPEC section 2.7 in the same change. The email content in alerts spec section 6 follows it when the emails are written.
- Riders who board at the start of a line get less from alerts than others: at the first quarter of a trip, an alert could be sent for 69% of stops. The method page should say so when it describes alerts.
- These are internal numbers from 15 days (hard rule 11): none of them goes on the site, the README or the resume before M5's validation.

## Would change if

- The re-measurement (decision 5) puts the pooled median under 10 minutes: alerts become secondary, as the gate says, by a new ADR.
- In production, more than half of matched alerts are suppressed as `too_late` over two weeks, not counting those delayed by our own outages: the stop-level estimate was wrong for real commutes, and the same reprioritization applies.
- Metro starts announcing mid-trip cancellations differently (for example as stop-level skips): the late group needs its own treatment.
