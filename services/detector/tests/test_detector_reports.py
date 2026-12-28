"""Choosing one report per trip in a snapshot (alerts spec section 3.3; ADR-031 decision 1).

The order must match `stg_trip_reports`: newest entity timestamp first (a report without one
ranks last), then the one with a vehicle, then entity key.
"""

from datetime import UTC, date, datetime, timedelta

from ghostbus_detector.reports import TripReport, choose
from hypothesis import given
from hypothesis import strategies as st

DAY = date(2026, 12, 3)
T0 = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)


def report(
    entity_key: str = "e1",
    *,
    trip_id: str = "T1",
    service_date: date = DAY,
    entity_ts: datetime | None = T0,
    vehicle_id: str | None = None,
    state: str = "CANCELED",
) -> TripReport:
    return TripReport(
        trip_id=trip_id,
        service_date=service_date,
        entity_key=entity_key,
        entity_ts=entity_ts,
        vehicle_id=vehicle_id,
        state=state,
        route_id="720",
        direction_id=0,
    )


def test_one_report_is_the_state() -> None:
    only = report()
    assert choose([only]) == {("T1", DAY): only}


def test_newest_timestamp_wins_over_a_stale_scheduled_copy_with_a_vehicle() -> None:
    # The case from docs/research/duplicate-trip-reports.md: Metro keeps a stale SCHEDULED copy
    # (with its vehicle) next to a newer cancellation. The cancellation is the state.
    stale = report("e1", entity_ts=T0, vehicle_id="V9", state="SCHEDULED")
    newer = report("e2", entity_ts=T0 + timedelta(seconds=30), state="CANCELED")
    assert choose([stale, newer])[("T1", DAY)] is newer
    assert choose([newer, stale])[("T1", DAY)] is newer


def test_a_report_without_a_timestamp_ranks_last() -> None:
    untimed = report("e1", entity_ts=None, vehicle_id="V9", state="SCHEDULED")
    timed = report("e2", entity_ts=T0, state="CANCELED")
    assert choose([untimed, timed])[("T1", DAY)] is timed


def test_equal_timestamps_prefer_the_report_with_a_vehicle() -> None:
    without = report("e1", state="CANCELED")
    with_vehicle = report("e2", vehicle_id="V9", state="SCHEDULED")
    assert choose([without, with_vehicle])[("T1", DAY)] is with_vehicle


def test_then_the_smaller_entity_key() -> None:
    b = report("b", state="SCHEDULED")
    a = report("a", state="CANCELED")
    assert choose([b, a])[("T1", DAY)] is a


def test_trips_and_service_dates_are_chosen_separately() -> None:
    today = report("e1", trip_id="T1")
    other_trip = report("e2", trip_id="T2", state="SCHEDULED")
    tomorrow = report("e3", service_date=DAY + timedelta(days=1), state="SCHEDULED")
    chosen = choose([today, other_trip, tomorrow])
    assert chosen == {
        ("T1", DAY): today,
        ("T2", DAY): other_trip,
        ("T1", DAY + timedelta(days=1)): tomorrow,
    }


def test_no_reports_no_states() -> None:
    assert choose([]) == {}


_reports = st.builds(
    report,
    st.sampled_from(["a", "b", "c", "_noid"]),
    trip_id=st.sampled_from(["T1", "T2"]),
    entity_ts=st.none() | st.integers(0, 3).map(lambda s: T0 + timedelta(seconds=s)),
    vehicle_id=st.none() | st.sampled_from(["V1", "V2"]),
    state=st.sampled_from(["CANCELED", "SCHEDULED"]),
)


@given(st.lists(_reports, max_size=8), st.randoms())
def test_the_choice_does_not_depend_on_frame_order(reports: list[TripReport], rnd: object) -> None:
    # Two frames for one trip can arrive in either order within a snapshot; the state must not
    # depend on it, or a replay of the same snapshot could decide differently.
    shuffled = list(reports)
    rnd.shuffle(shuffled)  # type: ignore[attr-defined]
    assert choose(shuffled) == choose(reports)


@given(st.lists(_reports, min_size=1, max_size=8))
def test_the_chosen_report_is_first_in_the_pipeline_order(reports: list[TripReport]) -> None:
    # The same rule written out as stg_trip_reports' ORDER BY, independently of choose():
    # entity_ts desc nulls last, vehicle_id is null (false first), entity_key.
    for key, chosen in choose(reports).items():
        group = [r for r in reports if (r.trip_id, r.service_date) == key]
        newest = max((r.entity_ts for r in group if r.entity_ts), default=None)
        top = [r for r in group if r.entity_ts == newest]
        if any(r.vehicle_id for r in top):
            top = [r for r in top if r.vehicle_id]
        smallest = min(r.entity_key for r in top)
        assert chosen.entity_ts == newest
        assert (chosen.vehicle_id is not None) == any(r.vehicle_id for r in top)
        assert chosen.entity_key == smallest
