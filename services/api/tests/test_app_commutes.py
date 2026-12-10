"""Migration 0004: app.commute (API spec sections 4.3 and 6) and who may touch it."""

import secrets
from collections.abc import Iterator
from datetime import time
from typing import Any

import pytest
from alembic import command
from ghostbus_api.migrations import _config, downgrade_to_base, upgrade_to_head
from ghostbus_api.roles import set_passwords
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, ProgrammingError

pytestmark = pytest.mark.integration

PERMISSION_DENIED = "42501"
CHECK_VIOLATION, NOT_NULL_VIOLATION = "23514", "23502"
FOREIGN_KEY_VIOLATION, UNIQUE_VIOLATION = "23503", "23505"
PASSWORDS = {"pipeline": secrets.token_urlsafe(24), "api": secrets.token_urlsafe(24)}

INSERT = text(
    "INSERT INTO app.commute"
    " (user_id, label, line, direction_id, stop_id, days_of_week, window_start, window_end)"
    " VALUES (:user_id, :label, :line, :direction_id, :stop_id,"
    "         CAST(:days_of_week AS smallint[]), :window_start, :window_end)"
    " RETURNING id"
)


@pytest.fixture
def migrated(empty_db: Engine, database_url: str) -> Iterator[Engine]:
    upgrade_to_head(database_url)
    set_passwords(database_url, PASSWORDS)
    yield empty_db
    downgrade_to_base(database_url)


def add_user(con: Connection, email: str = "rider@example.com") -> str:
    return str(
        con.execute(
            text("INSERT INTO app.users (email) VALUES (:e) RETURNING id"), {"e": email}
        ).scalar_one()
    )


def commute(user_id: str | None, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "user_id": user_id, "label": "Morning to work", "line": "720", "direction_id": 0,
        "stop_id": "5397", "days_of_week": [0, 1, 2, 3, 4],
        "window_start": time(7, 15), "window_end": time(8, 0),
    }  # fmt: skip
    row.update(overrides)
    return row


def refused(engine: Engine, sqlstate: str, constraint: str | None = None, **overrides: Any) -> None:
    """The insert must fail for the named reason, and by the named constraint when one is
    given: a row refused by a different rule doesn't count."""
    with pytest.raises(IntegrityError) as error, engine.begin() as con:
        con.execute(INSERT, commute(add_user(con)) | overrides)
    assert error.value.orig.sqlstate == sqlstate  # type: ignore[union-attr]
    if constraint is not None:
        assert error.value.orig.diag.constraint_name == constraint  # type: ignore[union-attr]


def test_upgrade_adds_the_table_and_one_step_down_removes_only_it(
    empty_db: Engine, database_url: str
) -> None:
    upgrade_to_head(database_url)
    upgrade_to_head(database_url)  # twice is a no-op
    assert "commute" in inspect(empty_db).get_table_names(schema="app")
    with empty_db.connect() as con:
        index = con.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'commute_match_idx'")
        ).scalar_one()
    # On line and direction, and only for active commutes: the detector's lookup.
    assert index.endswith("USING btree (line, direction_id) WHERE active")
    checks = {c["name"] for c in inspect(empty_db).get_check_constraints("commute", schema="app")}
    assert checks == {
        "commute_label_length", "commute_line_present", "commute_stop_present",
        "commute_direction", "commute_days_valid", "commute_days_ascending",
        "commute_window_length", "commute_updated_after_created",
    }  # fmt: skip

    # Expand-only, and its own undo: accounts survive a step back to 0003.
    with empty_db.begin() as con:
        add_user(con)
    command.downgrade(_config(database_url), "0003")
    assert set(inspect(empty_db).get_table_names(schema="app")) == {
        "users", "magic_link", "session",
    }  # fmt: skip
    with empty_db.connect() as con:
        assert con.execute(text("SELECT count(*) FROM app.users")).scalar_one() == 1
    upgrade_to_head(database_url)
    assert "commute" in inspect(empty_db).get_table_names(schema="app")
    downgrade_to_base(database_url)


def test_a_commute_as_the_api_spec_writes_it_is_stored(migrated: Engine) -> None:
    with migrated.begin() as con:
        commute_id = con.execute(INSERT, commute(add_user(con))).scalar_one()
        row = con.execute(
            text("SELECT * FROM app.commute WHERE id = :id"), {"id": commute_id}
        ).mappings().one()  # fmt: skip
    assert row["active"] is True
    assert row["days_of_week"] == [0, 1, 2, 3, 4]
    assert (row["window_start"], row["window_end"]) == (time(7, 15), time(8, 0))
    assert row["created_at"] == row["updated_at"]


@pytest.mark.parametrize(
    ("constraint", "bad"),
    [
        ("commute_direction", {"direction_id": 2}),
        ("commute_direction", {"direction_id": -1}),
        ("commute_line_present", {"line": ""}),
        ("commute_line_present", {"line": "7" * 65}),
        ("commute_stop_present", {"stop_id": ""}),
        ("commute_stop_present", {"stop_id": "5" * 65}),
        ("commute_label_length", {"label": "x" * 61}),
        # Days: Monday is 0 and Sunday is 6; at least one, at most seven, no gaps of NULL.
        ("commute_days_valid", {"days_of_week": []}),
        ("commute_days_valid", {"days_of_week": [7]}),
        ("commute_days_valid", {"days_of_week": [-1, 0]}),
        ("commute_days_valid", {"days_of_week": [0, 1, 2, 3, 4, 5, 6, 6]}),
        ("commute_days_valid", {"days_of_week": [0, None]}),
        # Each day once, in order. One case per comparison in the constraint, so removing
        # any one of the six lets a test fail.
        ("commute_days_ascending", {"days_of_week": [0, 0]}),
        ("commute_days_ascending", {"days_of_week": [1, 0]}),
        ("commute_days_ascending", {"days_of_week": [0, 1, 1]}),
        ("commute_days_ascending", {"days_of_week": [0, 1, 2, 2]}),
        ("commute_days_ascending", {"days_of_week": [0, 1, 2, 3, 3]}),
        ("commute_days_ascending", {"days_of_week": [0, 1, 2, 3, 4, 4]}),
        ("commute_days_ascending", {"days_of_week": [0, 1, 2, 3, 4, 5, 5]}),
        ("commute_days_ascending", {"days_of_week": [0, 1, 2, 3, 4, 6, 5]}),
        # The window: at least 10 minutes, at most 4 hours, and it doesn't cross midnight.
        ("commute_window_length", {"window_start": time(8, 0), "window_end": time(8, 0)}),
        ("commute_window_length", {"window_start": time(8, 0), "window_end": time(7, 0)}),
        ("commute_window_length", {"window_start": time(23, 30), "window_end": time(0, 30)}),
        ("commute_window_length", {"window_start": time(8, 0), "window_end": time(8, 9, 59)}),
        ("commute_window_length", {"window_start": time(8, 0), "window_end": time(12, 0, 1)}),
    ],
)
def test_a_wrong_commute_cannot_be_stored(
    migrated: Engine, constraint: str, bad: dict[str, Any]
) -> None:
    refused(migrated, CHECK_VIOLATION, constraint, **bad)


@pytest.mark.parametrize(
    "good",
    [
        {"label": ""},
        {"label": "x" * 60},
        {"label": "é" * 60},  # the limit counts characters, not bytes
        {"direction_id": 1},
        {"days_of_week": [6]},
        {"days_of_week": [0, 1, 2, 3, 4, 5, 6]},
        {"window_start": time(8, 0), "window_end": time(8, 10)},
        {"window_start": time(8, 0), "window_end": time(12, 0)},
        {"window_start": time(0, 0), "window_end": time(4, 0)},
        {"window_start": time(23, 0), "window_end": time(23, 59, 59)},
        {"line": "10/48"},
    ],
)
def test_boundary_commutes_are_accepted(migrated: Engine, good: dict[str, Any]) -> None:
    with migrated.begin() as con:
        con.execute(INSERT, commute(add_user(con), **good))


@pytest.mark.parametrize(
    "missing",
    [
        "user_id", "label", "line", "direction_id", "stop_id", "days_of_week",
        "window_start", "window_end",
    ],
)  # fmt: skip
def test_no_column_of_a_commute_accepts_null(migrated: Engine, missing: str) -> None:
    refused(migrated, NOT_NULL_VIOLATION, **{missing: None})


def test_a_two_dimensional_days_array_is_refused(migrated: Engine) -> None:
    with pytest.raises(IntegrityError) as error, migrated.begin() as con:
        con.execute(
            text(
                "INSERT INTO app.commute (user_id, line, direction_id, stop_id, days_of_week,"
                " window_start, window_end) VALUES (:u, '720', 0, '5397',"
                " '{{0,1},{2,3}}'::smallint[], '07:15', '08:00')"
            ),
            {"u": add_user(con)},
        )
    assert error.value.orig.sqlstate == CHECK_VIOLATION  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "days",
    [
        # PostgreSQL arrays can start at any index. The ascending check reads elements 1 to 7,
        # so without the lower-bound rule these would be compared as if they were empty.
        "[0:1]={3,3}",
        "[0:2]={5,1,2}",
        "[5:6]={2,1}",
        "[7:8]={3,3}",
        "[2:8]={0,1,2,3,4,5,5}",
        "[-5:-4]={6,0}",
        "[2:3]={0,1}",
    ],
)
def test_a_days_array_that_does_not_start_at_index_one_is_refused(
    migrated: Engine, days: str
) -> None:
    with pytest.raises(IntegrityError) as error, migrated.begin() as con:
        con.execute(
            text(
                "INSERT INTO app.commute (user_id, line, direction_id, stop_id, days_of_week,"
                " window_start, window_end) VALUES (:u, '720', 0, '5397',"
                " CAST(:d AS smallint[]), '07:15', '08:00')"
            ),
            {"u": add_user(con), "d": days},
        )
    assert error.value.orig.sqlstate == CHECK_VIOLATION  # type: ignore[union-attr]


def test_a_window_cannot_end_at_twenty_four_hundred(migrated: Engine) -> None:
    # PostgreSQL accepts time '24:00'; Python's datetime.time can't represent it, so a stored
    # one would fail every read.
    with pytest.raises(IntegrityError) as error, migrated.begin() as con:
        con.execute(
            text(
                "INSERT INTO app.commute (user_id, line, direction_id, stop_id, days_of_week,"
                " window_start, window_end) VALUES (:u, '720', 0, '5397',"
                " '{0}'::smallint[], '20:00', '24:00')"
            ),
            {"u": add_user(con)},
        )
    assert error.value.orig.sqlstate == CHECK_VIOLATION  # type: ignore[union-attr]


def test_a_commute_needs_a_user(migrated: Engine) -> None:
    with pytest.raises(IntegrityError) as error, migrated.begin() as con:
        con.execute(INSERT, commute("00000000-0000-0000-0000-000000000000"))
    assert error.value.orig.sqlstate == FOREIGN_KEY_VIOLATION  # type: ignore[union-attr]


def test_the_same_stop_and_window_twice_is_refused_for_one_rider_only(migrated: Engine) -> None:
    with migrated.begin() as con:
        first, second = add_user(con, "a@example.com"), add_user(con, "b@example.com")
        con.execute(INSERT, commute(first))
        con.execute(INSERT, commute(second))  # another rider may have the same commute
        # Changing any one part of the key makes it a different commute.
        con.execute(INSERT, commute(first, window_end=time(8, 30)))
        con.execute(INSERT, commute(first, window_start=time(7, 0)))
        con.execute(INSERT, commute(first, line="754"))
        con.execute(INSERT, commute(first, direction_id=1))
        con.execute(INSERT, commute(first, stop_id="1234"))
    # Different days and label, same line, direction, stop and window: still the same commute
    # (API spec section 6). The rider edits the days of the existing one.
    again = commute(first, days_of_week=[5, 6], label="Weekend")
    with pytest.raises(IntegrityError) as error, migrated.begin() as con:
        con.execute(INSERT, again)
    assert error.value.orig.sqlstate == UNIQUE_VIOLATION  # type: ignore[union-attr]


def test_deleting_the_account_deletes_its_commutes(migrated: Engine) -> None:
    with migrated.begin() as con:
        user, other = add_user(con, "a@example.com"), add_user(con, "b@example.com")
        con.execute(INSERT, commute(user))
        con.execute(INSERT, commute(other))
        con.execute(text("DELETE FROM app.users WHERE id = :u"), {"u": user})
        assert con.execute(text("SELECT count(*) FROM app.commute")).scalar_one() == 1


def test_updated_at_cannot_precede_created_at(migrated: Engine) -> None:
    with migrated.begin() as con:
        con.execute(INSERT, commute(add_user(con)))
    with pytest.raises(IntegrityError) as error, migrated.begin() as con:
        con.execute(text("UPDATE app.commute SET updated_at = created_at - interval '1 second'"))
    assert error.value.orig.sqlstate == CHECK_VIOLATION  # type: ignore[union-attr]


@settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(days=st.lists(st.integers(min_value=-2, max_value=8), max_size=9))
def test_only_ascending_distinct_days_from_monday_to_sunday_are_stored(
    migrated: Engine, days: list[int]
) -> None:
    valid = len(days) >= 1 and days == sorted(set(days)) and all(0 <= d <= 6 for d in days)
    sqlstate = None
    try:
        with migrated.begin() as con:
            con.execute(INSERT, commute(add_user(con), days_of_week=days))
            con.execute(text("DELETE FROM app.users"))
    except IntegrityError as error:
        sqlstate = error.orig.sqlstate  # type: ignore[union-attr]
    assert sqlstate == (None if valid else CHECK_VIOLATION)


def as_role(database_url: str, role: str) -> Engine:
    return create_engine(make_url(database_url).set(username=role, password=PASSWORDS[role]))


def test_the_api_role_can_run_a_commutes_whole_life(migrated: Engine, database_url: str) -> None:
    api = as_role(database_url, "api")
    try:
        with api.begin() as con:
            commute_id = con.execute(INSERT, commute(add_user(con))).scalar_one()
            con.execute(
                text("UPDATE app.commute SET active = false, updated_at = now() WHERE id = :id"),
                {"id": commute_id},
            )
            assert con.execute(text("SELECT count(*) FROM app.commute")).scalar_one() == 1
            con.execute(text("DELETE FROM app.commute WHERE id = :id"), {"id": commute_id})
    finally:
        api.dispose()


@pytest.mark.parametrize(
    ("role", "statement"),
    [
        ("api", "TRUNCATE app.commute"),
        ("api", "DROP TABLE app.commute"),
        ("api", "ALTER TABLE app.commute ADD COLUMN sneaky int"),
        # A commute is where a rider is at what time: the pipeline has no reason to read it.
        ("pipeline", "SELECT * FROM app.commute"),
        ("pipeline", "DELETE FROM app.commute"),
    ],
)
def test_roles_are_held_to_least_privilege_on_commutes(
    migrated: Engine, database_url: str, role: str, statement: str
) -> None:
    engine = as_role(database_url, role)
    try:
        with pytest.raises(ProgrammingError) as denied, engine.begin() as con:
            con.execute(text(statement))
        assert denied.value.orig.sqlstate == PERMISSION_DENIED  # type: ignore[union-attr]
    finally:
        engine.dispose()
