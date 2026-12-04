# ADR-031: A cancellation is withdrawn only when the feed schedules the trip again

- **Status:** Accepted (owner decision, 2026-12-04)
- **Date:** 2026-12-04
- **Supersedes:** nothing. Settles the open question in `docs/SPEC.md` section 10 and changes alerts spec sections 3.3 and 3.4, which also counted a trip leaving the stream. From now on this ADR is the source of the rule for both the alerts spec and the pipeline spec.
- **Evidence:** `docs/research/cancellation-withdrawals.md` (`scripts/research_withdrawals.py`, service dates Nov 15–29). Of 578 cancellations announced before departure, none went permanently quiet before the start without being scheduled again. Of 145 returns to `SCHEDULED` before the start, 134 stuck and all those trips ran; 11 were canceled again and none of those ran in full.

## Context

Two documents defined "withdrawn" differently. The pipeline (spec section 6.2, ADR-024 decision 7) ends a cancellation only when the feed shows the trip `SCHEDULED` again, and counts that only if it happens before the scheduled start. The alerts spec also treated a trip that had left the stream before its start as withdrawn. With both rules in force, a rider could get no alert for a trip the site counts as an announced cancellation.

In the detector a withdrawal suppresses an unsent alert for the event (alerts spec section 5.3), and in P1 it sends a "may be running again" follow-up.

## Decision

1. **A trip's state in a snapshot is its chosen report:** the newest by Metro's timestamp, then the one with a vehicle, then entity key, exactly the order in `stg_trip_reports`. A stale `SCHEDULED` duplicate next to a newer `CANCELED` report is not a return to `SCHEDULED`.
2. **An open cancellation event is withdrawn when the trip's state is `SCHEDULED` in a snapshot whose `fetched_at` is before the trip's scheduled start** (departure from its first stop, strictly before). The clock is the snapshot's fetch time, never `now()`, so catching up on old snapshots gives the same answer as reading them live. An event with no scheduled start (a trip the crosswalk couldn't match) is never withdrawn.
3. **Absence is never a withdrawal.** A canceled trip missing from a snapshot stays an open event. It closes by time, at its scheduled end (alerts spec section 3.3 step 5).
4. **A withdrawal is reversible.** If the trip's state is `CANCELED` again in a later snapshot, at any time, `withdrawn_at` is cleared, and outbox rows for that event that were suppressed as `withdrawn` return to `pending`, in the same transaction. Rows already `sent` stay sent: the rider was told the trip is canceled, and it is.
5. **A return to `SCHEDULED` at or after the scheduled start changes nothing.** The event stays open and the pipeline keeps the trip `announced`.
6. **A partial snapshot counts like any other.** An explicit `SCHEDULED` report is a statement from Metro whether or not the connection dropped during the interval. With absence carrying no meaning, a partial snapshot can no longer be misread.
7. **The detector and the pipeline must agree.** For any sequence of states, "the event is withdrawn after the last snapshot" equals `not rt_canceled` in `int_trip_observations`. The detector PR tests this with generated sequences, including canceled, scheduled, canceled again.
8. **The detector counts open events absent from a snapshot** (`cancellation_events_absent`, alerts spec section 9), so the evidence for decision 3 keeps being collected.

## Why

Withdrawing an event suppresses an alert, so a false withdrawal is a real alert that vanishes (hard rule 4). The two signals carry different risk. A return to `SCHEDULED` is Metro saying something. Absence is Metro saying nothing: in 15 days it never preceded a withdrawal before departure, and Metro restates nearly every cancellation at each fetch (`docs/research/duplicate-trip-reports.md`), so a missing entry is more likely a gap on our side than a decision on Metro's.

Even the explicit signal isn't final. One return in 13 was followed by a second cancellation, sometimes more than an hour later, and none of those trips ran in full. A one-way `withdrawn_at` would have silenced those alerts for good. Making the withdrawal reversible costs one `UPDATE` and matches what the pipeline already does: it judges a trip by its final cancellation episode.

Nothing published changes. `rt_canceled`, the outcomes and the current-cancellations list keep their rules.

## Alternatives considered

- **Withdraw on a return to `SCHEDULED` or on absence** (the alerts spec's first wording). It would react if Metro silently dropped a cancellation before departure. That never happened in the data, and the price is that feed gaps can suppress alerts.
- **Withdraw on absence only after N consecutive snapshots.** Safer than the above, but it is a threshold to tune for an event with zero observations.
- **Believe a return to `SCHEDULED` only after it has held for N minutes.** It would filter the 5 short flips (1 to 8 minutes) but not the 6 that lasted 59 to 106 minutes, and it delays every true withdrawal.
- **Withdraw while the rider's own stop departure is still ahead,** not the trip's first-stop start. More helpful for riders far down the route: 7 trips were rescheduled after their start and all 7 ran. Rejected for now because the event is per trip, not per rider, and a per-rider rule would make alerts disagree with the published `announced` flag. It belongs with P1's follow-up email.
- **Never withdraw.** Simplest, but 134 trips in 15 days were canceled and then scheduled again before departure, and all of them ran. An alert left standing for those is wrong advice.

## Consequences

- If Metro silently drops a cancellation, the rider keeps an alert for a bus that may run. Decision 8's count shows whether that ever happens.
- A rider whose stop is far along the route keeps an alert for a trip rescheduled after its first-stop start (7 trips in 15 days).
- **The current-cancellations list is not decided here.** Today (ADR-029) it drops a trip on any return to `SCHEDULED`, including after the start. `withdrawn_at` alone can't reproduce that, so the ADR that moves the list onto detector events must either record the last return to `SCHEDULED` on the event or change the list's rule on purpose.
- When P1 adds the "may be running again" email, a second cancellation after it needs an alert of its own; the dedupe key for that is P1's to define.
- Alerts spec sections 3.3, 3.4, 7, 9 and 10 are updated in this PR, and the comment in `int_trip_observations.sql` no longer calls this an open question.

## Would change if

- `cancellation_events_absent` shows cancellations that go quiet before their start and then run. Then absence becomes a second withdrawal signal, in a new ADR with that count as evidence.
- Riders complain about alerts for trips rescheduled after the first stop left: revisit the per-rider cutoff.
- A second cancellation source is added (Swiftly) and it reports withdrawals differently.
