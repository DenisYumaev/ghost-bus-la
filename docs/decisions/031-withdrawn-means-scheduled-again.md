# ADR-031: A cancellation is withdrawn only when the feed schedules the trip again

- **Status:** Accepted (owner decision, 2026-12-04)
- **Date:** 2026-12-04
- **Supersedes:** nothing. Settles the open question in `docs/SPEC.md` section 10 and changes alerts spec section 3.3 step 4, which also counted a trip leaving the stream.
- **Evidence:** `docs/research/cancellation-withdrawals.md` (`scripts/research_withdrawals.py`, service dates Nov 15–29): of 578 cancellations announced before departure, 134 were scheduled again before the start and all ran; none left the stream before the start without being scheduled again.

## Context

Two documents defined "withdrawn" differently. The pipeline (spec section 8, ADR-024, ADR-029) ends a cancellation only when the feed shows the trip `SCHEDULED` again, and counts that only if it happens before the scheduled start. The alerts spec also treated a trip that had left the stream before its start as withdrawn. With both rules in force, a rider could get no alert for a trip the site counts as an announced cancellation.

A withdrawal matters in three places: an unsent alert for a withdrawn event is suppressed (alerts spec section 5.3), the current-cancellations list drops the trip, and P1 sends a "may be running again" follow-up.

## Decision

1. **An announced cancellation is withdrawn when, and only when, a complete snapshot shows the trip `SCHEDULED` again while its scheduled start is still ahead.**
2. **Absence is never a withdrawal.** A canceled trip missing from a snapshot stays an open event. It closes by time, at its scheduled end (alerts spec section 3.3 step 5).
3. **A return to `SCHEDULED` after the scheduled start changes nothing for alerts.** The pipeline already treats it this way: the trip stays `announced` and its outcome is whatever was observed.
4. **The detector and the pipeline share this rule.** A test in the detector PR feeds both the same sequence of states and compares the result.

## Why

Withdrawing an event suppresses an alert, so a false withdrawal is a real alert that vanishes (hard rule 4). The two signals carry very different risk. A return to `SCHEDULED` is Metro saying something, and in the data it was right 141 times out of 141. Absence is Metro saying nothing, and in 15 days it never once meant a withdrawal before departure. Metro restates a cancellation at every fetch, so the realistic causes of absence are on our side: a dropped connection, a partial snapshot, a parse problem. The alerts spec already had to carve out partial snapshots for this reason; dropping the absence rule removes the whole class.

It also costs nothing. The pipeline, the published outcomes and the current-cancellations list already use this rule, so no number changes.

## Alternatives considered

- **Withdraw on a return to `SCHEDULED` or on absence** (the alerts spec's first wording). It would react if Metro ever silently dropped a cancellation before departure. That never happened in the data, and the price is that every feed gap can suppress alerts.
- **Withdraw on absence only after N consecutive complete snapshots.** Safer than the above, but it is a threshold to tune for an event with zero observations.
- **Never withdraw.** Simplest, but 134 trips in 15 days were canceled and then scheduled again before departure, and all of them ran. An alert left standing for those is wrong advice.

## Consequences

- A cancellation the feed stops restating without rescheduling stays listed as current until the trip's scheduled end (ADR-029 already says so).
- If Metro does silently drop a cancellation, the rider keeps an alert for a bus that may run. The detector logs open events absent from complete snapshots, so this shows up as a count.
- Alerts spec section 3.3 step 4 is reworded in this PR.

## Would change if

- The detector's log shows cancellations that leave the stream before their start and then run. Then absence over several complete snapshots becomes a second withdrawal signal, in a new ADR with that count as evidence.
- A second cancellation source is added (Swiftly) and it reports withdrawals differently.
