"""The life of one cancellation event, one snapshot at a time (alerts spec section 3.3;
ADR-031).

An event is one run of one canceled trip: (trip, service date), from the trip's first CANCELED
state. Per snapshot the trip's chosen state (reports.choose) is CANCELED, SCHEDULED, something
else, or absent, and this module decides what happens to the event. It is pure: the snapshot's
`fetched_at` is the only clock, so catching up on old snapshots gives the same events as
reading them live (ADR-031 decision 2), and a crash that redoes a snapshot changes nothing.

The rules:

- **CANCELED:** create the event (the caller then matches it to commutes, in the same
  transaction), or record the sighting. If the event was withdrawn, reopen it: the trip was
  canceled a second time (ADR-031 decision 4). This applies at any time, even after the event
  closed, so the detector keeps agreeing with the pipeline's `rt_canceled`.
- **SCHEDULED, strictly before the scheduled start:** withdraw (decision 2). At or after the
  start it changes nothing (decision 5). An event with no scheduled times (its trip isn't in
  the schedule in force) is never withdrawn.
- **Absent, or any other relationship:** nothing. Absence is not a withdrawal (decision 3);
  only SCHEDULED ends an episode in `stg_cancellations`.
- **Closing, every snapshot:** an open event closes in the first snapshot fetched after its
  deadline: its scheduled end, or 30:00 on its service date when it has no scheduled times.
  Canceled entries linger in the stream for hours, so events close by time, never by absence.
"""

from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum

from ghostbus_core.service_date import to_utc

CANCELED = "CANCELED"
SCHEDULED = "SCHEDULED"

# An unmatched event closes once 30:00 on its service date has passed (alerts spec section 3.3
# step 5): later than any Metro trip (the latest ends near 29:45).
UNMATCHED_CLOSE_SECONDS = 30 * 3600


@dataclass(frozen=True)
class ScheduledTimes:
    """The trip's scheduled departure from its first stop and arrival at its last, as UTC
    instants, from the schedule version in force on its service date."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        # app.cancellation_event checks end > start; a schedule row breaking it must be caught
        # here (the caller records the event as unmatched) rather than abort the snapshot.
        if not self.end > self.start:
            raise ValueError(f"scheduled end {self.end} is not after start {self.start}")


@dataclass(frozen=True)
class Event:
    """The parts of an `app.cancellation_event` row this module decides."""

    service_date: date
    first_seen_at: datetime
    last_seen_at: datetime
    times: ScheduledTimes | None
    withdrawn_at: datetime | None = None
    closed_at: datetime | None = None


class Change(StrEnum):
    """What a snapshot did to an event; the caller turns each into its writes."""

    CREATED = "created"  # insert the event and match it to commutes
    SIGHTED = "sighted"  # update last_seen_at
    REOPENED = "reopened"  # clear withdrawn_at; alerts suppressed as `withdrawn` back to pending
    WITHDRAWN = "withdrawn"  # set withdrawn_at
    CLOSED = "closed"  # set closed_at


@dataclass(frozen=True)
class Step:
    event: Event | None
    changes: tuple[Change, ...]


def close_deadline(service_date: date, times: ScheduledTimes | None) -> datetime:
    """The instant after which an open event closes."""
    if times is not None:
        return times.end
    return to_utc(service_date, UNMATCHED_CLOSE_SECONDS)


def observe(
    event: Event | None,
    state: str | None,
    fetched_at: datetime,
    *,
    service_date: date,
    times: ScheduledTimes | None,
) -> Step:
    """Apply one snapshot to one trip's event.

    `state` is the trip's chosen state in the snapshot, or None when the trip is absent from
    it. `service_date` and `times` are used only when the snapshot creates the event; after
    that the event carries its own.

    A snapshot fetched before the newest instant the event already records (its last sighting,
    withdrawal or closing) changes nothing. Normal processing never meets one; a rewound cursor
    (a day reprocessed by hand, hard rule 2) does, and without this an old CANCELED would reopen
    a later withdrawal, or an old SCHEDULED would set `withdrawn_at` before `first_seen_at`,
    which the table refuses.
    """
    if event is not None and fetched_at < _watermark(event):
        return Step(event, ())
    changes: list[Change] = []
    if state == CANCELED:
        if event is None:
            event = Event(
                service_date=service_date,
                first_seen_at=fetched_at,
                last_seen_at=fetched_at,
                times=times,
            )
            changes.append(Change.CREATED)
        else:
            event = replace(event, last_seen_at=max(event.last_seen_at, fetched_at))
            changes.append(Change.SIGHTED)
            if event.withdrawn_at is not None:
                event = replace(event, withdrawn_at=None)
                changes.append(Change.REOPENED)
    elif (
        state == SCHEDULED
        and event is not None
        and event.withdrawn_at is None
        and event.times is not None
        and fetched_at < event.times.start
    ):
        event = replace(event, withdrawn_at=fetched_at)
        changes.append(Change.WITHDRAWN)

    if (
        event is not None
        and event.closed_at is None
        and fetched_at > close_deadline(event.service_date, event.times)
    ):
        event = replace(event, closed_at=fetched_at)
        changes.append(Change.CLOSED)
    return Step(event, tuple(changes))


def _watermark(event: Event) -> datetime:
    """The newest fetch time the event records."""
    return max(t for t in (event.last_seen_at, event.withdrawn_at, event.closed_at) if t)
