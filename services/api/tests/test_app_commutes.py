"""Migration 0004: app.commute (API spec sections 4.3 and 6) and who may touch it."""

import secrets
from collections.abc import Iterator
from datetime import time
from typing import Any

import pytest
from ghostbus_api.migrations import downgrade_to, downgrade_to_base, upgrade_to_head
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


def refused(engine: Engine, sqlstate: str, **overrides: Any) -> None:
    """The insert must fail for the named reason: another constraint doesn't count."""
    with pytest.raises(IntegrityError) as error, engine.begin() as con:
        con.execute(INSERT, commute(add_user(con)) | overrides)
    assert error.value.orig.sqlstate == sqlstate  # type: ignore[union-attr]


def test_upgrade_adds_the_table_and_one_step_down_removes_only_it(
    empty_db: Engine, database_url: str
) -> None:
    upgrade_to_head(database_url)
    upgrade_to_head(database_url)  # twice is a no-op
    assert "commute" in inspect(empty_db).get_table_names(schema="app")
    indexes = {i["name"] for i in inspect(empty_db).get_indexes("commute", schema="app")}
    assert "commute_match_idx" in indexes

    # Expand-only, and its own undo: accounts survive a step back to 0003.
    with empty_db.begin() as con:
        add_user(con)
    downgrade_to(database_url, "0003")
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
    "bad",
    [
        {"direction_id": 2},
        {"direction_id": -1},
        {"line": ""},
        {"line": "7" * 65},
        {"stop_id": ""},
        {"stop_id": "5" * 65},
        {"label": "x" * 61},
        # Days: Monday is 0 and Sunday is 6; at least one; each once, in order.
        {"days_of_week": []},
        {"days_of_week": [7]},
        {"days_of_week": [-1, 0]},
        {"days_of_week": [0, 0]},
        {"days_of_week": [1, 0]},
        {"days_of_week": [0, 1, 2, 3, 4, 5, 6, 6]},
        {"days_of_week": [0, None]},
        # The window: at least 10 minutes, at most 4 hours, and it doesn't cross midnight.
        {"window_start": time(8, 0), "window_end": time(8, 0)},
        {"window_start": time(8, 0), "window_end": time(7, 0)},
        {"window_start": time(23, 30), "window_end": time(0, 30)},
        {"window_start": time(8, 0), "window_end": time(8, 9, 59)},
        {"window_start": time(8, 0), "window_end": time(12, 0, 1)},
    ],
)
def test_a_wrong_commute_cannot_be_stored(migrated: Engine, bad: dict[str, Any]) -> None:
    refused(migrated, CHECK_VIOLATION, **bad)


@pytest.mark.parametrize(
    "good",
    [
        {"label": ""},
        {"label": "x" * 60},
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
    ["user_id", "line", "direction_id", "stop_id", "days_of_week", "window_start", "window_end"],
)
def test_a_commute_has_no_optional_fields_but_its_label(migrated: Engine, missing: str) -> None:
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


def test_a_commute_needs_a_user(migrated: Engine) -> None:
    with pytest.raises(IntegrityError) as error, migrated.begin() as con:
        con.execute(INSERT, commute("00000000-0000-0000-0000-000000000000"))
    assert error.value.orig.sqlstate == FOREIGN_KEY_VIOLATION  # type: ignore[union-attr]


def test_the_same_stop_and_window_twice_is_refused_for_one_rider_only(migrated: Engine) -> None:
    with migrated.begin() as con:
        first, second = add_user(con, "a@example.com"), add_user(con, "b@example.com")
        con.execute(INSERT, commute(first))
        con.execute(INSERT, commute(second))  # another rider may have the same commute
        con.execute(INSERT, commute(first, window_end=time(8, 30)))  # a different window is fine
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
