"""Migration 0003: the app schema's account tables (API spec section 6) and who may touch them."""

import hashlib
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from ghostbus_api.migrations import downgrade_to_base, upgrade_to_head
from ghostbus_api.roles import set_passwords
from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, ProgrammingError

pytestmark = pytest.mark.integration

PERMISSION_DENIED = "42501"
PASSWORDS = {"pipeline": secrets.token_urlsafe(24), "api": secrets.token_urlsafe(24)}
NOW = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)


def digest(label: str) -> bytes:
    return hashlib.sha256(label.encode()).digest()


@pytest.fixture
def migrated(empty_db: Engine, database_url: str) -> Iterator[Engine]:
    upgrade_to_head(database_url)
    set_passwords(database_url, PASSWORDS)
    yield empty_db
    downgrade_to_base(database_url)


def as_role(database_url: str, role: str) -> Engine:
    url = make_url(database_url).set(username=role, password=PASSWORDS[role])
    return create_engine(url)


def add_user(con: Connection, email: str) -> str:
    return str(
        con.execute(
            text("INSERT INTO app.users (email) VALUES (:e) RETURNING id"), {"e": email}
        ).scalar_one()
    )


def add_session(con: Connection, user_id: str, label: str = "s", /, **overrides: object) -> None:
    row: dict[str, object] = {
        "h": digest(label), "u": user_id, "c": NOW, "s": NOW, "x": NOW + timedelta(days=30),
    }  # fmt: skip
    row.update(overrides)
    con.execute(
        text(
            "INSERT INTO app.session (id_hash, user_id, created_at, last_seen_at, expires_at)"
            " VALUES (:h, :u, :c, :s, :x)"
        ),
        row,
    )


def add_link(con: Connection, label: str = "t", /, **overrides: object) -> None:
    row: dict[str, object] = {
        "h": digest(label), "e": "rider@example.com", "c": NOW,
        "x": NOW + timedelta(minutes=15), "u": None,
    }  # fmt: skip
    row.update(overrides)
    con.execute(
        text(
            "INSERT INTO app.magic_link (token_hash, email, created_at, expires_at, consumed_at)"
            " VALUES (:h, :e, :c, :x, :u)"
        ),
        row,
    )


def test_upgrade_creates_the_account_tables_and_downgrade_removes_them(
    empty_db: Engine, database_url: str
) -> None:
    upgrade_to_head(database_url)
    assert set(inspect(empty_db).get_table_names(schema="app")) == {
        "users", "magic_link", "session",
    }  # fmt: skip
    upgrade_to_head(database_url)  # twice is a no-op
    downgrade_to_base(database_url)
    assert "app" not in inspect(empty_db).get_schema_names()
    upgrade_to_head(database_url)
    assert "app" in inspect(empty_db).get_schema_names()


def test_one_account_per_email_whatever_the_letter_case(migrated: Engine) -> None:
    with migrated.begin() as con:
        add_user(con, "Rider@Example.com")
    with pytest.raises(IntegrityError), migrated.begin() as con:
        add_user(con, "rider@example.COM")
    with migrated.connect() as con:
        found = con.execute(
            text("SELECT email FROM app.users WHERE email = 'RIDER@example.com'")
        ).scalar_one()
    assert found == "Rider@Example.com"  # stored as typed, matched without case


@pytest.mark.parametrize("bad", ["", "   ", "no-at-sign", "two@@example.com", "a@b", "sp ace@x.co"])
def test_users_reject_what_is_not_an_address(migrated: Engine, bad: str) -> None:
    with pytest.raises(IntegrityError), migrated.begin() as con:
        add_user(con, bad)


def test_deleting_a_user_deletes_their_sessions(migrated: Engine) -> None:
    with migrated.begin() as con:
        keep = add_user(con, "keep@example.com")
        gone = add_user(con, "gone@example.com")
        add_session(con, keep, "keep")
        add_session(con, gone, "gone-1")
        add_session(con, gone, "gone-2")
        con.execute(text("DELETE FROM app.users WHERE id = :u"), {"u": gone})
    with migrated.connect() as con:
        left = con.execute(text("SELECT user_id::text FROM app.session")).scalars().all()
    assert left == [keep]


def test_a_session_needs_a_user(migrated: Engine) -> None:
    with pytest.raises(IntegrityError), migrated.begin() as con:
        add_session(con, "00000000-0000-0000-0000-000000000000")


@pytest.mark.parametrize(
    "bad",
    [
        {"h": b"too short"},  # only SHA-256 digests: never a raw token of another size
        {"h": b"x" * 33},
        {"x": NOW},  # must expire after it was created
        {"x": NOW - timedelta(seconds=1)},
        {"s": NOW - timedelta(seconds=1)},  # seen before it existed
    ],
)
def test_sessions_reject_inconsistent_rows(migrated: Engine, bad: dict[str, object]) -> None:
    with migrated.begin() as con:
        user = add_user(con, "rider@example.com")
    with pytest.raises(IntegrityError), migrated.begin() as con:
        add_session(con, user, **bad)


@pytest.mark.parametrize(
    "bad",
    [
        {"h": b"too short"},
        {"x": NOW},
        {"u": NOW - timedelta(seconds=1)},  # consumed before it was created
        {"e": "not-an-address"},
    ],
)
def test_magic_links_reject_inconsistent_rows(migrated: Engine, bad: dict[str, object]) -> None:
    with pytest.raises(IntegrityError), migrated.begin() as con:
        add_link(con, **bad)


def test_a_token_hash_is_stored_once(migrated: Engine) -> None:
    with migrated.begin() as con:
        add_link(con, "same")
    with pytest.raises(IntegrityError), migrated.begin() as con:
        add_link(con, "same")


def test_a_link_can_exist_before_the_account_does(migrated: Engine) -> None:
    """The user row is created at verification (API spec 5.1 step 4), so a link refers to an
    email, not a user. It also means requesting a link never reveals whether an account exists."""
    with migrated.begin() as con:
        add_link(con, e="Newcomer@example.com", u=NOW + timedelta(minutes=1))
        n = con.execute(text("SELECT count(*) FROM app.users")).scalar_one()
    assert n == 0


def test_the_api_role_can_run_the_whole_account_lifecycle(
    migrated: Engine, database_url: str
) -> None:
    api = as_role(database_url, "api")
    try:
        with api.begin() as con:
            add_link(con)
            con.execute(text("UPDATE app.magic_link SET consumed_at = :t"), {"t": NOW})
            user = add_user(con, "rider@example.com")
            add_session(con, user)
            con.execute(text("UPDATE app.session SET last_seen_at = :t"), {"t": NOW})
            con.execute(text("UPDATE app.users SET email_verified_at = :t"), {"t": NOW})
            con.execute(text("DELETE FROM app.magic_link"))
            con.execute(text("DELETE FROM app.users"))  # account deletion
            assert con.execute(text("SELECT count(*) FROM app.session")).scalar_one() == 0
    finally:
        api.dispose()


@pytest.mark.parametrize(
    ("role", "statement"),
    [
        ("api", "TRUNCATE app.users CASCADE"),
        ("api", "DROP TABLE app.session"),
        ("api", "ALTER TABLE app.users ADD COLUMN sneaky int"),
        ("api", "CREATE TABLE app.sneaky (id int)"),
        # The pipeline publishes aggregates; it has no business reading riders' emails.
        ("pipeline", "SELECT * FROM app.users"),
        ("pipeline", "SELECT * FROM app.session"),
        ("pipeline", "SELECT * FROM app.magic_link"),
        ("pipeline", "CREATE TABLE app.sneaky (id int)"),
    ],
)
def test_roles_are_held_to_least_privilege_on_app(
    migrated: Engine, database_url: str, role: str, statement: str
) -> None:
    engine = as_role(database_url, role)
    try:
        with pytest.raises(ProgrammingError) as denied, engine.begin() as con:
            con.execute(text(statement))
        assert denied.value.orig.sqlstate == PERMISSION_DENIED  # type: ignore[union-attr]
    finally:
        engine.dispose()
