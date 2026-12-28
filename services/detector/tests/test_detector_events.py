"""The life of one cancellation event across snapshots (alerts spec section 3.3; ADR-031).

States: created on the first CANCELED, sighted again, withdrawn by SCHEDULED before the start,
reopened by CANCELED after a withdrawal, closed by time. Absence changes nothing.
"""

from datetime import UTC, date, datetime, timedelta

import pytest
from ghostbus_core.service_date import to_utc
from ghostbus_detector.events import Change, Event, ScheduledTimes, close_deadline, observe
from hypothesis import given
from hypothesis import strategies as st

DAY = date(2026, 12, 3)
START = datetime(2026, 12, 3, 15, 40, tzinfo=UTC)  # 7:40 AM in Los Angeles
END = START + timedelta(minutes=50)
TIMES = ScheduledTimes(start=START, end=END)
MIN = timedelta(minutes=1)


def run(
    states: list[tuple[datetime, str | None]], times: ScheduledTimes | None = TIMES
) -> tuple[Event | None, list[tuple[Change, ...]]]:
    """Feed one trip's state per snapshot through observe(), in the order given. Every
    intermediate event is checked against the table's constraints, since each is written."""
    event: Event | None = None
    history = []
    for fetched_at, state in states:
        step = observe(event, state, fetched_at, service_date=DAY, times=times)
        event = step.event
        history.append(step.changes)
        if event is not None:
            assert_storable(event)
    return event, history


def assert_storable(event: Event) -> None:
    """The checks on app.cancellation_event (migration 0005): the detector must never compute
    a state that would abort its snapshot transaction."""
    assert event.last_seen_at >= event.first_seen_at
    if event.withdrawn_at is not None:
        assert event.withdrawn_at >= event.first_seen_at
        assert event.times is not None
        assert event.withdrawn_at < event.times.start
    if event.closed_at is not None:
        assert event.closed_at >= event.first_seen_at
        assert event.closed_at > close_deadline(event.service_date, event.times)
        if event.withdrawn_at is not None:
            assert event.closed_at >= event.withdrawn_at


# --- one transition at a time ---------------------------------------------------------------


def test_first_canceled_creates_an_event() -> None:
    at = START - 30 * MIN
    event, history = run([(at, "CANCELED")])
    assert event == Event(service_date=DAY, first_seen_at=at, last_seen_at=at, times=TIMES)
    assert history == [(Change.CREATED,)]


def test_canceled_again_is_a_sighting_not_a_new_event() -> None:
    # Two snapshots of the same cancellation produce one event (alerts spec section 3.2).
    a, b = START - 30 * MIN, START - 29 * MIN
    event, history = run([(a, "CANCELED"), (b, "CANCELED")])
    assert event is not None
    assert (event.first_seen_at, event.last_seen_at) == (a, b)
    assert history == [(Change.CREATED,), (Change.SIGHTED,)]


def test_scheduled_before_the_start_withdraws() -> None:
    back = START - 10 * MIN
    event, history = run([(START - 30 * MIN, "CANCELED"), (back, "SCHEDULED")])
    assert event is not None
    assert event.withdrawn_at == back
    assert history[-1] == (Change.WITHDRAWN,)


def test_scheduled_at_or_after_the_start_changes_nothing() -> None:
    # ADR-031 decision 5: strictly before the start, by the snapshot's fetch time.
    for at in (START, START + MIN):
        event, history = run([(START - 30 * MIN, "CANCELED"), (at, "SCHEDULED")])
        assert event is not None
        assert event.withdrawn_at is None
        assert history[-1] == ()


def test_canceled_after_a_withdrawal_reopens() -> None:
    # ADR-031 decision 4: reversible, at any time, even after the start.
    for again in (START - 5 * MIN, START + 5 * MIN):
        event, history = run(
            [(START - 30 * MIN, "CANCELED"), (START - 10 * MIN, "SCHEDULED"), (again, "CANCELED")]
        )
        assert event is not None
        assert event.withdrawn_at is None
        assert event.last_seen_at == again
        assert history[-1] == (Change.SIGHTED, Change.REOPENED)


def test_a_second_scheduled_while_withdrawn_keeps_the_first_withdrawal_time() -> None:
    first = START - 10 * MIN
    event, history = run(
        [(START - 30 * MIN, "CANCELED"), (first, "SCHEDULED"), (START - 5 * MIN, "SCHEDULED")]
    )
    assert event is not None
    assert event.withdrawn_at == first
    assert history[-1] == ()


def test_absence_is_not_a_withdrawal() -> None:
    # ADR-031 decision 3: the trip missing from a snapshot leaves the event as it was.
    event, history = run([(START - 30 * MIN, "CANCELED"), (START - 10 * MIN, None)])
    assert event is not None
    assert event.withdrawn_at is None
    assert event.last_seen_at == START - 30 * MIN
    assert history[-1] == ()


def test_scheduled_or_absent_with_no_event_does_nothing() -> None:
    event, history = run([(START - 30 * MIN, "SCHEDULED"), (START - 29 * MIN, None)])
    assert event is None
    assert history == [(), ()]


def test_other_relationships_neither_create_nor_withdraw() -> None:
    # Only SCHEDULED ends an episode in stg_cancellations; ADDED and the like don't occur in
    # Metro's feed so far and are left to an ADR.
    event, _ = run([(START - 30 * MIN, "ADDED")])
    assert event is None
    event, history = run([(START - 30 * MIN, "CANCELED"), (START - 10 * MIN, "ADDED")])
    assert event is not None
    assert event.withdrawn_at is None
    assert history[-1] == ()


def test_an_unmatched_event_is_never_withdrawn() -> None:
    # No scheduled start (the trip isn't in the schedule in force): ADR-031 decision 2.
    event, history = run([(START - 30 * MIN, "CANCELED"), (START - 10 * MIN, "SCHEDULED")], None)
    assert event is not None
    assert event.times is None
    assert event.withdrawn_at is None
    assert history[-1] == ()


# --- closing by time ------------------------------------------------------------------------


def test_closes_in_the_first_snapshot_after_the_scheduled_end() -> None:
    event, history = run([(START - 30 * MIN, "CANCELED"), (END, None), (END + MIN, None)])
    assert event is not None
    assert history[1] == ()  # at the end itself it hasn't passed yet
    assert event.closed_at == END + MIN
    assert history[2] == (Change.CLOSED,)


def test_a_cancellation_still_repeated_after_the_end_closes_too() -> None:
    # Canceled entries linger in the stream for hours (SPEC section 10): close by time, never
    # by absence or presence.
    late = END + 10 * MIN
    event, history = run([(START - 30 * MIN, "CANCELED"), (late, "CANCELED")])
    assert event is not None
    assert event.closed_at == late
    assert history[-1] == (Change.SIGHTED, Change.CLOSED)


def test_first_seen_after_the_end_is_created_and_closed_at_once() -> None:
    # The detector's first run sees cancellations announced before it started.
    late = END + 5 * MIN
    event, history = run([(late, "CANCELED")])
    assert event is not None
    assert event.closed_at == late
    assert history == [(Change.CREATED, Change.CLOSED)]


def test_closed_stays_closed_and_is_closed_once() -> None:
    event, history = run([(START - 30 * MIN, "CANCELED"), (END + MIN, None), (END + 2 * MIN, None)])
    assert event is not None
    assert event.closed_at == END + MIN
    assert history[-1] == ()


def test_a_withdrawn_event_closes_too() -> None:
    event, _ = run(
        [(START - 30 * MIN, "CANCELED"), (START - 10 * MIN, "SCHEDULED"), (END + MIN, None)]
    )
    assert event is not None
    assert event.withdrawn_at == START - 10 * MIN
    assert event.closed_at == END + MIN


def test_canceled_after_closing_still_reopens_a_withdrawal() -> None:
    # Keeps the detector equal to the pipeline: a CANCELED after the last SCHEDULED makes
    # rt_canceled true, whenever it comes.
    event, history = run(
        [
            (START - 30 * MIN, "CANCELED"),
            (START - 10 * MIN, "SCHEDULED"),
            (END + MIN, None),
            (END + 2 * MIN, "CANCELED"),
        ]
    )
    assert event is not None
    assert event.withdrawn_at is None
    assert event.closed_at == END + MIN
    assert history[-1] == (Change.SIGHTED, Change.REOPENED)


def test_an_unmatched_event_closes_after_30_00_on_its_service_date() -> None:
    deadline = close_deadline(DAY, None)
    assert deadline == to_utc(DAY, 30 * 3600)
    event, history = run([(START, "CANCELED"), (deadline, None), (deadline + MIN, None)], None)
    assert event is not None
    assert history[1] == ()
    assert event.closed_at == deadline + MIN


def test_the_30_00_deadline_follows_the_service_date_rule_across_dst() -> None:
    # Fall back (Nov 1, 2026): noon minus 12 h is 01:00 PDT, so 30:00 is 06:00 PST next day.
    fall_back = date(2026, 11, 1)
    assert close_deadline(fall_back, None) == datetime(2026, 11, 2, 14, 0, tzinfo=UTC)
    # Spring forward (Mar 8, 2026): noon minus 12 h is 23:00 PST the evening before.
    spring = date(2026, 3, 8)
    assert close_deadline(spring, None) == datetime(2026, 3, 9, 13, 0, tzinfo=UTC)


def test_a_matched_event_closes_at_its_scheduled_end() -> None:
    assert close_deadline(DAY, TIMES) == END


def test_scheduled_times_must_end_after_they_start() -> None:
    # The table refuses end <= start; the caller records such a trip as unmatched instead.
    with pytest.raises(ValueError, match="not after start"):
        ScheduledTimes(start=START, end=START)


# --- a rewound cursor -----------------------------------------------------------------------


def test_an_old_canceled_replayed_after_a_withdrawal_does_not_reopen() -> None:
    canceled, back = START - 30 * MIN, START - 10 * MIN
    event, history = run([(canceled, "CANCELED"), (back, "SCHEDULED"), (canceled, "CANCELED")])
    assert event is not None
    assert event.withdrawn_at == back
    assert history[-1] == ()


def test_an_old_scheduled_replayed_before_the_first_sighting_does_nothing() -> None:
    # Without the guard this would set withdrawn_at before first_seen_at, which the table
    # refuses, and the detector would fail closed on that snapshot for ever.
    event, history = run([(START - 30 * MIN, "CANCELED"), (START - 40 * MIN, "SCHEDULED")])
    assert event is not None
    assert event.withdrawn_at is None
    assert history[-1] == ()


# --- properties -----------------------------------------------------------------------------

_STATES = st.sampled_from(["CANCELED", "SCHEDULED", None, "ADDED"])


@st.composite
def sequences(draw: st.DrawFn) -> tuple[list[tuple[datetime, str | None]], ScheduledTimes | None]:
    """Snapshots of one trip, strictly increasing fetch times from 3 h before the start to 3 h
    after the end, each with the trip's chosen state or None (absent)."""
    # Minutes from the start. The edges (a fetch exactly at the start or the end, and a minute
    # either side) are drawn often on purpose: random minutes alone rarely land on them, and a
    # `<` written as `<=` survived the first version of this test.
    edges = st.sampled_from([-1, 0, 1, 49, 50, 51])
    minute = st.one_of(edges, st.integers(-180, 230))
    offsets = draw(st.lists(minute, min_size=1, max_size=25, unique=True))
    states = [(START + m * MIN, draw(_STATES)) for m in sorted(offsets)]
    times = draw(st.sampled_from([TIMES, None]))
    return states, times


def pipeline_rt_canceled(states: list[tuple[datetime, str | None]], start: datetime) -> bool:
    """`rt_canceled` as the pipeline computes it, written out from the SQL, independently of
    events.py: stg_cancellations takes reinstated_at, the first SCHEDULED fetch after the last
    CANCELED one, and int_trip_observations calls the trip canceled unless that came strictly
    before the scheduled start."""
    last_canceled = max(at for at, s in states if s == "CANCELED")
    reinstated = [at for at, s in states if s == "SCHEDULED" and at > last_canceled]
    reinstated_at = min(reinstated) if reinstated else None
    return reinstated_at is None or reinstated_at >= start


@given(sequences())
def test_the_detector_agrees_with_the_pipeline(
    case: tuple[list[tuple[datetime, str | None]], ScheduledTimes | None],
) -> None:
    # ADR-031 decision 7: for any sequence of states, "withdrawn after the last snapshot"
    # equals `not rt_canceled`. An event exists exactly when the trip was ever canceled.
    states, times = case
    event, _ = run(states, times)
    ever_canceled = any(s == "CANCELED" for _, s in states)
    assert (event is not None) == ever_canceled
    if event is None:
        return
    if times is None:
        assert event.withdrawn_at is None  # the pipeline has no scheduled trip to compare
    else:
        assert (event.withdrawn_at is not None) == (not pipeline_rt_canceled(states, START))


@given(sequences())
def test_replaying_a_snapshot_changes_nothing(
    case: tuple[list[tuple[datetime, str | None]], ScheduledTimes | None],
) -> None:
    # A crash redoes the whole snapshot (alerts spec section 3.3): the second pass must leave
    # the event as the first did, and report no new event to match.
    states, times = case
    once, _ = run(states, times)
    twice, history = run([s for s in states for _ in (0, 1)], times)
    assert twice == once
    assert all(Change.CREATED not in changes for changes in history[1::2])


@given(sequences(), st.data())
def test_reprocessing_from_any_earlier_snapshot_changes_nothing(
    case: tuple[list[tuple[datetime, str | None]], ScheduledTimes | None], data: st.DataObject
) -> None:
    # A rewound cursor (hard rule 2: any job may run twice): after the whole sequence, run it
    # again from some earlier snapshot to the end. The event must end as it was. Every step
    # on the way is also checked against the table's constraints, inside run().
    states, times = case
    once, _ = run(states, times)
    k = data.draw(st.integers(0, len(states) - 1))
    again, _ = run(states + states[k:], times)
    assert again == once


@given(sequences())
def test_an_event_closes_exactly_when_a_snapshot_passes_its_deadline(
    case: tuple[list[tuple[datetime, str | None]], ScheduledTimes | None],
) -> None:
    states, times = case
    event, _ = run(states, times)
    if event is None:
        return
    deadline = close_deadline(DAY, times)
    after = [at for at, _ in states if at > deadline and at >= event.first_seen_at]
    assert event.closed_at == (min(after) if after else None)
