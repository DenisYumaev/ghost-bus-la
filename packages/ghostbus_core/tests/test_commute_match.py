"""Does a trip's departure at a stop fall in a commute's days and window? (alerts spec
section 4)."""

from datetime import UTC, date, datetime, time, timedelta

from ghostbus_core.commute_match import match_departure
from hypothesis import given
from hypothesis import strategies as st

TUE = date(2026, 12, 15)  # a Tuesday: weekday 1
FRI = date(2026, 12, 18)
WEEKDAYS = (0, 1, 2, 3, 4)
EVERY_DAY = (0, 1, 2, 3, 4, 5, 6)


def at(hours: int, minutes: int = 0, seconds: int = 0) -> int:
    return hours * 3600 + minutes * 60 + seconds


def pst(day: date, hours: int, minutes: int = 0) -> datetime:
    """A Los Angeles winter wall time as a UTC instant (PST is UTC-8)."""
    return datetime(day.year, day.month, day.day, hours, minutes, tzinfo=UTC) + timedelta(hours=8)


def test_a_departure_inside_the_window_on_a_chosen_day_matches() -> None:
    got = match_departure(TUE, [(4, at(7, 40))], WEEKDAYS, time(7), time(8))
    assert got == pst(TUE, 7, 40)


def test_the_window_includes_its_start_and_excludes_its_end() -> None:
    assert match_departure(TUE, [(1, at(7))], WEEKDAYS, time(7), time(8)) == pst(TUE, 7)
    assert match_departure(TUE, [(1, at(7, 59, 59))], WEEKDAYS, time(7), time(8)) is not None
    assert match_departure(TUE, [(1, at(8))], WEEKDAYS, time(7), time(8)) is None
    assert match_departure(TUE, [(1, at(6, 59, 59))], WEEKDAYS, time(7), time(8)) is None


def test_touching_windows_each_take_only_their_own_trips() -> None:
    eight = [(1, at(8))]
    assert match_departure(TUE, eight, WEEKDAYS, time(7), time(8)) is None
    assert match_departure(TUE, eight, WEEKDAYS, time(8), time(9)) == pst(TUE, 8)


def test_a_day_the_commute_does_not_cover_does_not_match() -> None:
    assert match_departure(TUE, [(1, at(7, 40))], (0, 2, 3, 4), time(7), time(8)) is None
    assert match_departure(TUE, [(1, at(7, 40))], (1,), time(7), time(8)) is not None


def test_a_trip_past_midnight_matches_the_next_calendar_day() -> None:
    # 25:10 on Friday's service date leaves at 01:10 on Saturday (alerts spec section 4).
    visit = [(9, at(25, 10))]
    saturday = match_departure(FRI, visit, (5,), time(1), time(2))
    assert saturday == pst(date(2026, 12, 19), 1, 10)
    assert match_departure(FRI, visit, (4,), time(1), time(2)) is None


def test_a_loop_trip_takes_the_earliest_visit_that_matches() -> None:
    visits = [(1, at(6, 55)), (30, at(7, 30)), (60, at(7, 55))]
    # The 06:55 visit is outside the window; of the two inside, the earlier one is alerted.
    assert match_departure(TUE, visits, WEEKDAYS, time(7), time(8)) == pst(TUE, 7, 30)
    assert match_departure(TUE, visits, WEEKDAYS, time(6, 30), time(8)) == pst(TUE, 6, 55)
    assert match_departure(TUE, reversed(visits), WEEKDAYS, time(7), time(8)) == pst(TUE, 7, 30)


def test_no_visits_match_nothing() -> None:
    assert match_departure(TUE, [], EVERY_DAY, time(0), time(4)) is None


def test_spring_forward_uses_the_real_wall_time() -> None:
    # 2026-03-08: GTFS times count from noon minus 12 hours, which is 23:00 the evening
    # before. GTFS 03:30 is 03:30 on the clock (after the switch, readings agree), but GTFS
    # 01:30 happens at 00:30 on the clock, and that is when the rider is at the stop.
    day = date(2026, 3, 8)  # a Sunday: weekday 6
    after = match_departure(day, [(1, at(3, 30))], (6,), time(3), time(4))
    assert after == datetime(2026, 3, 8, 10, 30, tzinfo=UTC)  # 03:30 PDT
    before = [(1, at(1, 30))]
    assert match_departure(day, before, (6,), time(1), time(2)) is None
    assert match_departure(day, before, (6,), time(0), time(1)) == datetime(
        2026, 3, 8, 8, 30, tzinfo=UTC
    )  # 00:30 PST


def test_fall_back_matches_both_passes_through_the_repeated_hour() -> None:
    # 2026-11-01: the reference is 01:00 PDT. GTFS 00:30 is 01:30 PDT and GTFS 01:30 is
    # 01:30 PST, an hour later: both read 01:30 on the clock and both match.
    day = date(2026, 11, 1)  # a Sunday
    first = match_departure(day, [(1, at(0, 30))], (6,), time(1), time(2))
    second = match_departure(day, [(1, at(1, 30))], (6,), time(1), time(2))
    assert first == datetime(2026, 11, 1, 8, 30, tzinfo=UTC)
    assert second == datetime(2026, 11, 1, 9, 30, tzinfo=UTC)


# Dates with no clock change nearby, where a GTFS time is simply a clock reading that may run
# into the next day: an oracle that doesn't use the code under test.
plain_dates = st.dates(date(2026, 11, 3), date(2027, 3, 1))
seconds = st.integers(0, 30 * 3600 - 1)
windows = st.tuples(st.integers(0, 24 * 60 - 11), st.integers(10, 240)).filter(
    lambda w: w[0] + w[1] < 24 * 60
)
day_sets = st.sets(st.integers(0, 6), min_size=1).map(lambda d: tuple(sorted(d)))


def minute(m: int) -> time:
    return time(m // 60, m % 60)


@given(
    plain_dates, st.lists(st.tuples(st.integers(1, 200), seconds), max_size=6), day_sets, windows
)
def test_the_match_is_the_earliest_visit_in_the_days_and_window(
    day: date, visits: list[tuple[int, int]], days: tuple[int, ...], window: tuple[int, int]
) -> None:
    start, end = minute(window[0]), minute(window[0] + window[1])
    expected = []
    for _, s in visits:
        # The clock reading, held in a UTC-labelled datetime; the instant is 8 hours later.
        local = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(seconds=s)
        if local.weekday() in days and start <= local.time() < end:
            expected.append(local + timedelta(hours=8))
    got = match_departure(day, visits, days, start, end)
    assert got == (min(expected) if expected else None)


@given(plain_dates, seconds, st.integers(10, 23 * 60))
def test_a_departure_never_matches_two_touching_windows(day: date, s: int, split: int) -> None:
    visit = [(1, s)]
    earlier = match_departure(day, visit, EVERY_DAY, minute(split - 10), minute(split))
    later = match_departure(day, visit, EVERY_DAY, minute(split), minute(split + 10))
    assert earlier is None or later is None
