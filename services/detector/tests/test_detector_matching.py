"""A canceled trip in the schedule, the commutes it affects, and their outbox rows (alerts spec
section 4), against a real Postgres and as the detector's own role."""

import time as clock
import uuid
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from ghostbus_core.commute_match import MATCHING_LOCK
from ghostbus_detector.matching import (
    ALERT_TYPE,
    Match,
    hold_matching_lock,
    insert_alerts,
    match_event,
)
from ghostbus_detector.schedule import ScheduledTrip, trip_in_schedule
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.integration

TUE = date(2026, 12, 15)  # VB in force; weekday 1
FRI = date(2026, 12, 18)
WEEKDAYS = [0, 1, 2, 3, 4]
SEEN = datetime(2026, 12, 15, 14, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Db:
    admin: Engine  # the migration owner: sets up riders and commutes, reads results
    detector: Engine  # the detector's own role: what the code under test runs as


@pytest.fixture
def db(schedule_db: tuple[Engine, Engine]) -> Db:
    """The schedule database (conftest.py) with no riders, commutes, events or alerts."""
    admin, detector = schedule_db
    with admin.begin() as con:
        con.execute(text("TRUNCATE app.alert_outbox, app.cancellation_event, app.users CASCADE"))
    return Db(admin=admin, detector=detector)


def pst(day: date, hours: int, minutes: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hours, minutes, tzinfo=UTC) + timedelta(hours=8)


def add_rider(con: Connection, email: str = "rider@example.com") -> uuid.UUID:
    rider: uuid.UUID = con.execute(
        text("INSERT INTO app.users (email) VALUES (:e) RETURNING id"), {"e": email}
    ).scalar_one()
    return rider


def add_commute(con: Connection, rider: uuid.UUID, **overrides: Any) -> uuid.UUID:
    row: dict[str, Any] = {
        "u": rider, "line": "720", "dir": 0, "stop": "S2", "days": WEEKDAYS,
        "start": time(7, 30), "end": time(8, 30), "active": True,
    }  # fmt: skip
    row.update(overrides)
    commute: uuid.UUID = con.execute(
        text(
            "INSERT INTO app.commute (user_id, line, direction_id, stop_id, days_of_week,"
            " window_start, window_end, active) VALUES (:u, :line, :dir, :stop, :days, :start,"
            " :end, :active) RETURNING id"
        ),
        row,
    ).scalar_one()
    return commute


def add_event(con: Connection, trip: ScheduledTrip) -> int:
    """As the detector will write it, with the detector's own privileges."""
    event_id: int = con.execute(
        text(
            "INSERT INTO app.cancellation_event (source, source_key, service_date, line,"
            " direction_id, trip_id, scheduled_start, scheduled_end, first_seen_at,"
            " last_seen_at, raw) VALUES ('trip_update', :k, :d, :line, :dir, :k, :s, :e, :t,"
            " :t, '{}') RETURNING id"
        ),
        {"k": trip.trip_id, "d": trip.service_date, "line": trip.line, "dir": trip.direction_id,
         "s": trip.times.start, "e": trip.times.end, "t": SEEN},
    ).scalar_one()  # fmt: skip
    return event_id


def scheduled(db: Db, day: date, trip_id: str) -> ScheduledTrip:
    with db.detector.connect() as con:
        trip = trip_in_schedule(con, day, trip_id)
    assert trip is not None
    return trip


def matches(db: Db, day: date, trip_id: str) -> list[Match]:
    trip = scheduled(db, day, trip_id)
    with db.detector.connect() as con:
        return match_event(con, trip)


def payload(match: Match) -> dict[str, Any]:
    return {"subject": "Line 720 trip canceled", "commute": str(match.commute_id)}


# --- the trip in the schedule ---


def test_a_trip_gets_its_line_direction_and_times_from_the_version_in_force(db: Db) -> None:
    trip = scheduled(db, TUE, "t720")
    assert (trip.schedule_version, trip.line, trip.direction_id) == ("VB", "720", 0)
    assert (trip.times.start, trip.times.end) == (pst(TUE, 7, 40), pst(TUE, 8, 0))


def test_the_version_follows_the_service_date_across_a_service_change(db: Db) -> None:
    # Dec 12 is VA's last day and Dec 13 VB's first; the trip ID exists in both.
    last_day, first_day = date(2026, 12, 12), date(2026, 12, 13)
    assert scheduled(db, last_day, "t720").times.start == pst(last_day, 7, 0)
    assert scheduled(db, first_day, "t720").times.start == pst(first_day, 7, 40)
    # Yesterday's late trip (26:30, so 02:30 on Dec 13) still belongs to yesterday's version.
    late = scheduled(db, last_day, "late")
    assert (late.schedule_version, late.times.start) == ("VA", pst(first_day, 2, 30))
    # A version that never came into force is never read, whatever its dates say.
    assert scheduled(db, date(2026, 12, 20), "t720").schedule_version == "VB"


@pytest.mark.parametrize(
    ("day", "trip_id"),
    [
        (TUE, "no-such-trip"),
        (TUE, "late"),  # only in VA, which ended on Dec 12
        (date(2026, 10, 31), "t720"),  # before any version
        (TUE, "nostops"),  # in serving.trip, but its stop times weren't published
        (TUE, "no-direction"),
        (TUE, "no-line"),
        (TUE, "no-start"),
        (TUE, "no-end"),
        (TUE, "backwards"),
        (TUE, "too-late"),  # past the 48-hour ceiling to_utc accepts
        (TUE, "bad-stop"),  # one stop has no departure time
    ],
)
def test_a_trip_the_schedule_in_force_cannot_place_is_unmatched(
    db: Db, day: date, trip_id: str
) -> None:
    with db.detector.connect() as con:
        assert trip_in_schedule(con, day, trip_id) is None


def test_a_one_stop_trip_ends_a_second_after_it_starts(db: Db) -> None:
    trip = scheduled(db, TUE, "one")
    assert trip.times.end - trip.times.start == timedelta(seconds=1)
    with db.detector.begin() as con:
        add_event(con, trip)  # the table's end-after-start check accepts it


# --- the commutes it affects ---


def test_a_commute_at_a_stop_of_the_trip_inside_its_window_matches(db: Db) -> None:
    with db.admin.begin() as con:
        rider = add_rider(con)
        commute = add_commute(con, rider)
    assert matches(db, TUE, "t720") == [Match(commute, rider, pst(TUE, 7, 50))]


def test_the_window_excludes_its_end(db: Db) -> None:
    # The trip is at S3 at exactly 08:00.
    with db.admin.begin() as con:
        rider = add_rider(con)
        add_commute(con, rider, stop="S3", start=time(7), end=time(8))
        later = add_commute(con, rider, stop="S3", start=time(8), end=time(9))
    assert matches(db, TUE, "t720") == [Match(later, rider, pst(TUE, 8, 0))]


@pytest.mark.parametrize(
    "overrides",
    [
        {"active": False},
        {"dir": 1},
        {"line": "754"},
        {"stop": "S9"},  # the trip doesn't serve it
        {"days": [0, 2, 3, 4]},  # not Tuesdays
        {"start": time(9), "end": time(10)},
    ],
)
def test_a_commute_the_trip_does_not_touch_gets_nothing(db: Db, overrides: dict[str, Any]) -> None:
    with db.admin.begin() as con:
        add_commute(con, add_rider(con), **overrides)
    assert matches(db, TUE, "t720") == []


def test_a_loop_trip_alerts_the_earliest_pass_inside_the_window(db: Db) -> None:
    with db.admin.begin() as con:
        rider = add_rider(con)
        narrow = add_commute(con, rider, line="601", stop="L1", start=time(7), end=time(8))
        wide = add_commute(con, rider, line="601", stop="L1", start=time(6, 30), end=time(8))
    got = {m.commute_id: m.stop_departure_at for m in matches(db, TUE, "loop")}
    assert got == {narrow: pst(TUE, 7, 30), wide: pst(TUE, 6, 55)}


def test_a_trip_past_midnight_matches_the_next_days_commute(db: Db) -> None:
    # 25:10 on Friday's service date is 01:10 on Saturday at the stop.
    with db.admin.begin() as con:
        rider = add_rider(con)
        friday_rider = add_rider(con, "friday@example.com")
        add_commute(con, friday_rider, dir=1, stop="S1", days=[4], start=time(1), end=time(2))
        saturday = add_commute(con, rider, dir=1, stop="S1", days=[5], start=time(1), end=time(2))
    assert matches(db, FRI, "night") == [Match(saturday, rider, pst(date(2026, 12, 19), 1, 10))]


# --- the outbox rows ---


def outbox(db: Db) -> list[Any]:
    with db.admin.connect() as con:
        return list(
            con.execute(
                text(
                    "SELECT user_id, commute_id, cancellation_event_id, alert_type, dedupe_key,"
                    " status, attempts, stop_departure_at, payload FROM app.alert_outbox"
                    " ORDER BY stop_departure_at, dedupe_key"
                )
            )
        )


def test_each_match_becomes_one_pending_row_however_often_it_is_replayed(db: Db) -> None:
    with db.admin.begin() as con:
        rider = add_rider(con)
        commute = add_commute(con, rider)
    trip = scheduled(db, TUE, "t720")
    with db.detector.begin() as con:
        event_id = add_event(con, trip)
        found = match_event(con, trip)
        assert insert_alerts(con, event_id, found, payload) == 1
    for _ in range(10):  # the snapshot replayed (alerts spec section 7)
        with db.detector.begin() as con:
            assert insert_alerts(con, event_id, match_event(con, trip), payload) == 0
    (row,) = outbox(db)
    assert (row.user_id, row.commute_id, row.cancellation_event_id) == (rider, commute, event_id)
    assert (row.alert_type, row.status, row.attempts) == (ALERT_TYPE, "pending", 0)
    assert row.dedupe_key == f"{commute}:{event_id}:announced_cancellation"
    assert row.stop_departure_at == pst(TUE, 7, 50)
    assert row.payload == {"subject": "Line 720 trip canceled", "commute": str(commute)}


def test_overlapping_commutes_and_other_riders_each_get_their_own_row(db: Db) -> None:
    # The worker later suppresses a rider's second row as a duplicate (section 5.3); matching
    # keeps one row per (commute, event).
    with db.admin.begin() as con:
        rider, other = add_rider(con), add_rider(con, "other@example.com")
        add_commute(con, rider, start=time(7), end=time(8))
        add_commute(con, rider, start=time(7, 30), end=time(8, 30))
        add_commute(con, other, stop="S1")
    trip = scheduled(db, TUE, "t720")
    with db.detector.begin() as con:
        event_id = add_event(con, trip)
        assert insert_alerts(con, event_id, match_event(con, trip), payload) == 3
    rows = outbox(db)
    assert [r.user_id for r in rows] == [other, rider, rider]
    assert [r.stop_departure_at for r in rows] == [
        pst(TUE, 7, 40), pst(TUE, 7, 50), pst(TUE, 7, 50),
    ]  # fmt: skip
    assert len({r.dedupe_key for r in rows}) == 3


@pytest.mark.parametrize(
    "change", ["UPDATE app.commute SET active = false", "DELETE FROM app.commute"]
)
def test_a_commute_paused_or_deleted_since_matching_gets_no_row_and_no_error(
    db: Db, change: str
) -> None:
    with db.admin.begin() as con:
        add_commute(con, add_rider(con))
    trip = scheduled(db, TUE, "t720")
    with db.detector.begin() as con:
        event_id = add_event(con, trip)
        found = match_event(con, trip)
    assert len(found) == 1
    with db.admin.begin() as con:
        con.execute(text(change))
    with db.detector.begin() as con:
        assert insert_alerts(con, event_id, found, payload) == 0
    assert outbox(db) == []


def test_nothing_is_written_until_the_caller_commits(db: Db) -> None:
    with db.admin.begin() as con:
        add_commute(con, add_rider(con))
    trip = scheduled(db, TUE, "t720")
    with db.detector.connect() as con:
        event_id = add_event(con, trip)
        assert insert_alerts(con, event_id, match_event(con, trip), payload) == 1
        con.rollback()  # the snapshot's transaction failed after matching
    assert outbox(db) == []
    with db.admin.connect() as con:
        assert con.execute(text("SELECT count(*) FROM app.cancellation_event")).scalar_one() == 0


# --- two transactions at once ---


@contextmanager
def worker() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=1) as pool:
        yield pool


def wait_until_blocked(db: Db, future: "Future[Any]") -> None:
    """Until the detector's session is waiting for a lock: the race is then really on."""
    deadline = clock.monotonic() + 20
    while clock.monotonic() < deadline:
        assert not future.done(), "the detector should be waiting for the other transaction"
        with db.admin.connect() as con:
            waiting = con.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE usename = 'detector' AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
        if waiting:
            return
        clock.sleep(0.02)
    raise AssertionError("the detector never waited")


@pytest.mark.parametrize("gone", ["app.commute", "app.users"])
def test_a_delete_in_flight_costs_only_that_riders_row(db: Db, gone: str) -> None:
    with db.admin.begin() as con:
        leaving, staying = add_rider(con), add_rider(con, "staying@example.com")
        commute = add_commute(con, leaving)
        add_commute(con, staying)
    trip = scheduled(db, TUE, "t720")

    def snapshot() -> int:
        with db.detector.begin() as con:
            event_id = add_event(con, trip)
            return insert_alerts(con, event_id, match_event(con, trip), payload)

    with worker() as pool, db.admin.connect() as deleting:
        target = commute if gone == "app.commute" else leaving
        deleting.execute(text(f"DELETE FROM {gone} WHERE id = :id"), {"id": target})
        result = pool.submit(snapshot)
        try:
            wait_until_blocked(db, result)
        finally:
            deleting.commit()
        assert result.result(timeout=20) == 1
    # The snapshot survived: its event and the other rider's alert are committed.
    assert [r.user_id for r in outbox(db)] == [staying]


def test_an_alert_for_an_event_that_does_not_exist_is_an_error(db: Db) -> None:
    # The same SQLSTATE as a deleted commute, but a bug in the caller: never swallowed.
    with db.admin.begin() as con:
        add_commute(con, add_rider(con))
    trip = scheduled(db, TUE, "t720")
    with db.detector.connect() as con, pytest.raises(IntegrityError):
        insert_alerts(con, 999_999, match_event(con, trip), payload)


@pytest.mark.parametrize(("other_commits", "inserted"), [(True, 0), (False, 1)])
def test_the_same_alert_written_by_another_transaction_is_written_once(
    db: Db, other_commits: bool, inserted: int
) -> None:
    with db.admin.begin() as con:
        add_commute(con, add_rider(con))
    trip = scheduled(db, TUE, "t720")
    with db.detector.begin() as con:
        event_id = add_event(con, trip)
        found = match_event(con, trip)

    def ours() -> int:
        with db.detector.begin() as con:
            return insert_alerts(con, event_id, found, payload)

    with worker() as pool, db.admin.connect() as other:
        assert insert_alerts(other, event_id, found, payload) == 1
        result = pool.submit(ours)
        try:
            wait_until_blocked(db, result)
        finally:
            other.commit() if other_commits else other.rollback()
        assert result.result(timeout=20) == inserted
    assert len(outbox(db)) == 1


def test_a_commute_being_saved_when_the_event_arrives_is_matched(db: Db) -> None:
    """The save holds the lock shared, as the API's reverse match will. The detector waits for
    it, so its candidates include the commute instead of missing it for good."""
    with db.admin.begin() as con:
        rider = add_rider(con)
    trip = scheduled(db, TUE, "t720")

    def snapshot() -> int:
        with db.detector.begin() as con:
            hold_matching_lock(con)
            event_id = add_event(con, trip)
            return insert_alerts(con, event_id, match_event(con, trip), payload)

    with worker() as pool, db.admin.connect() as saving:
        saving.execute(
            text("SELECT pg_advisory_xact_lock_shared(:c, :k)"),
            {"c": MATCHING_LOCK[0], "k": MATCHING_LOCK[1]},
        )
        add_commute(saving, rider)
        result = pool.submit(snapshot)
        try:
            wait_until_blocked(db, result)
        finally:
            saving.commit()
        assert result.result(timeout=20) == 1


def test_a_save_waits_for_an_open_snapshot_and_no_longer(db: Db) -> None:
    """The other order: the detector is first. A save can't take the lock until the snapshot
    ends, and can as soon as it does, even though the connection goes back to the pool (a
    session-level lock would stay held there and block every save)."""

    def save_may_start() -> bool:
        with db.admin.connect() as con:
            free: bool = con.execute(
                text("SELECT pg_try_advisory_xact_lock_shared(:c, :k)"),
                {"c": MATCHING_LOCK[0], "k": MATCHING_LOCK[1]},
            ).scalar_one()
        return free

    for end in ("commit", "rollback"):
        with db.detector.connect() as con:
            hold_matching_lock(con)
            assert not save_may_start()
            getattr(con, end)()
        assert save_may_start()
