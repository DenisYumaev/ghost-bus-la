"""Migration 0005: app.cancellation_event, app.alert_outbox and the detector role (API spec
section 6; alerts spec sections 3 and 5; ADR-007 decision 5; ADR-031)."""

import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from dbt_world import build_world, run_dbt
from ghostbus_api.migrations import _config, downgrade_to_base, upgrade_to_head
from ghostbus_api.roles import set_passwords
from ghostbus_publish.engine import publish
from ghostbus_publish.tables import TABLES
from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, ProgrammingError

pytestmark = pytest.mark.integration

PERMISSION_DENIED = "42501"
CHECK_VIOLATION, FOREIGN_KEY_VIOLATION, UNIQUE_VIOLATION = "23514", "23503", "23505"
PASSWORDS = {
    "pipeline": secrets.token_urlsafe(24),
    "api": secrets.token_urlsafe(24),
    "detector": secrets.token_urlsafe(24),
}
SEEN = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)

INSERT_EVENT = text(
    "INSERT INTO app.cancellation_event (source, source_key, service_date, line, direction_id,"
    " trip_id, scheduled_start, scheduled_end, first_seen_at, last_seen_at, withdrawn_at,"
    " closed_at, raw)"
    " VALUES (:source, :source_key, :service_date, :line, :direction_id, :trip_id,"
    " :scheduled_start, :scheduled_end, :first_seen_at, :last_seen_at, :withdrawn_at,"
    " :closed_at, CAST(:raw AS jsonb)) RETURNING id"
)
INSERT_OUTBOX = text(
    "INSERT INTO app.alert_outbox (user_id, commute_id, cancellation_event_id, alert_type,"
    " dedupe_key, status, suppress_reason, attempts, stop_departure_at, payload, claimed_at,"
    " sent_at)"
    " VALUES (:user_id, :commute_id, :event_id, :alert_type, :dedupe_key, :status,"
    " :suppress_reason, :attempts, :stop_departure_at, CAST(:payload AS jsonb), :claimed_at,"
    " :sent_at) RETURNING id"
)


def as_role(database_url: str, role: str) -> str:
    return (
        make_url(database_url)
        .set(username=role, password=PASSWORDS[role])
        .render_as_string(hide_password=False)
    )


@pytest.fixture
def migrated(empty_db: Engine, database_url: str) -> Iterator[str]:
    # set_passwords turns login on, as the detector's deploy will.
    upgrade_to_head(database_url)
    set_passwords(database_url, PASSWORDS)
    yield database_url
    downgrade_to_base(database_url)


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("alerts")
    return run_dbt(build_world(tmp), tmp)


def event(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source": "trip_update", "source_key": "10720000123", "service_date": "2026-12-15",
        "line": "720", "direction_id": 0, "trip_id": "10720000123",
        "scheduled_start": SEEN + timedelta(minutes=20),
        "scheduled_end": SEEN + timedelta(minutes=95),
        "first_seen_at": SEEN, "last_seen_at": SEEN, "withdrawn_at": None, "closed_at": None,
        "raw": '{"tripId": "10720000123"}',
    }  # fmt: skip
    row.update(overrides)
    return row


def add_user_and_commute(con: Connection, email: str = "rider@example.com") -> tuple[str, str]:
    user_id = str(
        con.execute(
            text("INSERT INTO app.users (email) VALUES (:e) RETURNING id"), {"e": email}
        ).scalar_one()
    )
    commute_id = str(
        con.execute(
            text(
                "INSERT INTO app.commute (user_id, line, direction_id, stop_id, days_of_week,"
                " window_start, window_end) VALUES (:u, '720', 0, '5397', '{0,1,2,3,4}',"
                " :s, :e) RETURNING id"
            ),
            {"u": user_id, "s": time(7, 0), "e": time(8, 0)},
        ).scalar_one()
    )
    return user_id, commute_id


def outbox(user_id: str, commute_id: str, event_id: int, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "user_id": user_id, "commute_id": commute_id, "event_id": event_id,
        "alert_type": "announced_cancellation",
        "dedupe_key": f"{commute_id}:{event_id}:announced_cancellation",
        "status": "pending", "suppress_reason": None, "attempts": 0,
        "stop_departure_at": SEEN + timedelta(minutes=30), "payload": "{}",
        "claimed_at": None, "sent_at": None,
    }  # fmt: skip
    row.update(overrides)
    return row


def refused_outbox(engine: Engine, sqlstate: str, constraint: str, **overrides: Any) -> None:
    with engine.begin() as con:
        user_id, commute_id = add_user_and_commute(con)
        event_id = con.execute(INSERT_EVENT, event()).scalar_one()
    row = outbox(user_id, commute_id, event_id) | overrides
    with pytest.raises(IntegrityError) as error, engine.begin() as con:
        con.execute(INSERT_OUTBOX, row)
    assert error.value.orig.sqlstate == sqlstate  # type: ignore[union-attr]
    assert error.value.orig.diag.constraint_name == constraint  # type: ignore[union-attr]


def refused_event(engine: Engine, constraint: str, **overrides: Any) -> None:
    with pytest.raises(IntegrityError) as error, engine.begin() as con:
        con.execute(INSERT_EVENT, event(**overrides))
    assert error.value.orig.sqlstate == CHECK_VIOLATION  # type: ignore[union-attr]
    assert error.value.orig.diag.constraint_name == constraint  # type: ignore[union-attr]


def test_upgrade_adds_both_tables_and_one_step_down_removes_only_them(
    empty_db: Engine, database_url: str
) -> None:
    upgrade_to_head(database_url)
    upgrade_to_head(database_url)  # twice is a no-op
    tables = set(inspect(empty_db).get_table_names(schema="app"))
    assert {"cancellation_event", "alert_outbox"} <= tables
    with empty_db.connect() as con:
        indexes: dict[str, str] = dict(
            con.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'app'")
            ).all()
        )
    # The worker's claim: only rows it may still pick up, by due time.
    assert indexes["alert_outbox_due_idx"].endswith(
        "(next_attempt_at) WHERE (status = ANY (ARRAY['pending'::text, 'failed'::text]))"
    )
    # The detector's sweep of open events (withdraw, close), by scheduled end.
    assert indexes["cancellation_event_open_idx"].endswith(
        "(scheduled_end) WHERE (closed_at IS NULL)"
    )

    # Expand-only, and its own undo: commutes survive a step back to 0004.
    with empty_db.begin() as con:
        add_user_and_commute(con)
    command.downgrade(_config(database_url), "0004")
    assert set(inspect(empty_db).get_table_names(schema="app")) == {
        "users", "magic_link", "session", "commute",
    }  # fmt: skip
    with empty_db.connect() as con:
        assert con.execute(text("SELECT count(*) FROM app.commute")).scalar_one() == 1
        role = con.execute(text("SELECT count(*) FROM pg_roles WHERE rolname = 'detector'"))
        assert role.scalar_one() == 0
    upgrade_to_head(database_url)
    downgrade_to_base(database_url)


def test_an_event_and_its_alert_as_the_specs_write_them_are_stored(migrated: str) -> None:
    engine = create_engine(migrated)
    with engine.begin() as con:
        user_id, commute_id = add_user_and_commute(con)
        event_id = con.execute(INSERT_EVENT, event()).scalar_one()
        con.execute(INSERT_OUTBOX, outbox(user_id, commute_id, event_id))
        row = con.execute(text("SELECT * FROM app.alert_outbox")).mappings().one()
    assert (row["status"], row["attempts"]) == ("pending", 0)
    assert row["next_attempt_at"] is not None


def test_one_event_per_trip_run(migrated: str) -> None:
    engine = create_engine(migrated)
    with engine.begin() as con:
        con.execute(INSERT_EVENT, event())
    with pytest.raises(IntegrityError) as error, engine.begin() as con:
        con.execute(INSERT_EVENT, event(line="720"))
    assert error.value.orig.sqlstate == UNIQUE_VIOLATION  # type: ignore[union-attr]
    # The same trip on another service date is another run.
    with engine.begin() as con:
        con.execute(INSERT_EVENT, event(service_date="2026-12-16"))


@pytest.mark.parametrize(
    ("constraint", "overrides"),
    [
        ("cancellation_event_source", {"source": "swiftly"}),
        ("cancellation_event_key_present", {"source_key": ""}),
        ("cancellation_event_key_present", {"source_key": "x" * 129}),
        ("cancellation_event_line_present", {"line": ""}),
        ("cancellation_event_direction", {"direction_id": 2}),
        ("cancellation_event_seen_in_order", {"last_seen_at": SEEN - timedelta(seconds=1)}),
        ("cancellation_event_withdrawn_after_seen",
         {"withdrawn_at": SEEN - timedelta(seconds=1)}),
        ("cancellation_event_closed_after_seen", {"closed_at": SEEN - timedelta(seconds=1)}),
        ("cancellation_event_ends_after_start", {"scheduled_end": SEEN}),
    ],
)  # fmt: skip
def test_an_impossible_event_is_refused(
    migrated: str, constraint: str, overrides: dict[str, Any]
) -> None:
    refused_event(create_engine(migrated), constraint, **overrides)


@pytest.mark.parametrize(
    ("constraint", "overrides"),
    [
        # The key must be the one the spec defines, so a typo can't let a second alert in.
        ("alert_outbox_dedupe_key_form", {"dedupe_key": "anything"}),
        ("alert_outbox_dedupe_key_form", {"alert_type": "reinstated"}),
        ("alert_outbox_alert_type", {"alert_type": "spam"}),
        ("alert_outbox_status", {"status": "lost"}),
        ("alert_outbox_suppressed_has_reason", {"status": "suppressed"}),
        ("alert_outbox_suppressed_has_reason", {"suppress_reason": "too_late"}),
        ("alert_outbox_suppress_reason", {"status": "suppressed", "suppress_reason": "meh"}),
        ("alert_outbox_sent_has_time", {"status": "sent"}),
        ("alert_outbox_sent_has_time", {"sent_at": SEEN}),
        ("alert_outbox_sending_has_claim", {"status": "sending"}),
        ("alert_outbox_attempts", {"attempts": -1}),
        ("alert_outbox_attempts", {"attempts": 7}),
    ],
)  # fmt: skip
def test_an_impossible_alert_is_refused(
    migrated: str, constraint: str, overrides: dict[str, Any]
) -> None:
    refused_outbox(create_engine(migrated), CHECK_VIOLATION, constraint, **overrides)


@pytest.mark.parametrize("reason", ["too_late", "commute_inactive", "withdrawn", "user_rate_limit"])
def test_every_suppress_reason_in_the_spec_is_accepted(migrated: str, reason: str) -> None:
    with create_engine(migrated).begin() as con:
        user_id, commute_id = add_user_and_commute(con)
        event_id = con.execute(INSERT_EVENT, event()).scalar_one()
        con.execute(
            INSERT_OUTBOX,
            outbox(user_id, commute_id, event_id, status="suppressed", suppress_reason=reason),
        )


def test_one_alert_per_commute_per_event(migrated: str) -> None:
    engine = create_engine(migrated)
    with engine.begin() as con:
        user_id, commute_id = add_user_and_commute(con)
        event_id = con.execute(INSERT_EVENT, event()).scalar_one()
        con.execute(INSERT_OUTBOX, outbox(user_id, commute_id, event_id))
    with pytest.raises(IntegrityError) as error, engine.begin() as con:
        con.execute(INSERT_OUTBOX, outbox(user_id, commute_id, event_id))
    assert error.value.orig.diag.constraint_name == "alert_outbox_dedupe_key_key"  # type: ignore[union-attr]


def test_an_event_with_alerts_cant_be_deleted_but_a_rider_can(migrated: str) -> None:
    engine = create_engine(migrated)
    with engine.begin() as con:
        user_id, commute_id = add_user_and_commute(con)
        event_id = con.execute(INSERT_EVENT, event()).scalar_one()
        con.execute(INSERT_OUTBOX, outbox(user_id, commute_id, event_id))
    with pytest.raises(IntegrityError) as error, engine.begin() as con:
        con.execute(text("DELETE FROM app.cancellation_event"))
    assert error.value.orig.sqlstate == FOREIGN_KEY_VIOLATION  # type: ignore[union-attr]
    # Account deletion (as the API does it) takes the rider's alerts with it, events stay.
    api = create_engine(as_role(migrated, "api"))
    try:
        with api.begin() as con:
            con.execute(text("DELETE FROM app.users WHERE id = :u"), {"u": user_id})
    finally:
        api.dispose()
    with engine.connect() as con:
        assert con.execute(text("SELECT count(*) FROM app.alert_outbox")).scalar_one() == 0
        assert con.execute(text("SELECT count(*) FROM app.cancellation_event")).scalar_one() == 1


def test_the_detector_can_do_its_job(migrated: str, warehouse: Path) -> None:
    publish(warehouse, as_role(migrated, "pipeline"), TABLES, source="test world")
    with create_engine(migrated).begin() as con:
        user_id, commute_id = add_user_and_commute(con)
    detector = create_engine(as_role(migrated, "detector"))
    try:
        with detector.begin() as con:
            # Read what matching needs: commutes and the schedule.
            assert con.execute(text("SELECT count(*) FROM app.commute")).scalar_one() == 1
            con.execute(text("SELECT count(*) FROM serving.trip_stop_time"))
            con.execute(text("SELECT count(*) FROM serving.schedule_version"))
            # Upsert an event, write its alert, return a withdrawn-suppressed row to pending.
            event_id = con.execute(INSERT_EVENT, event()).scalar_one()
            con.execute(
                text(
                    "INSERT INTO app.cancellation_event (source, source_key, service_date, line,"
                    " first_seen_at, last_seen_at, raw) VALUES ('trip_update', :k, :d, '720',"
                    " :t, :t, '{}') ON CONFLICT (source, source_key, service_date)"
                    " DO UPDATE SET last_seen_at = excluded.last_seen_at"
                ),
                {"k": "10720000123", "d": "2026-12-15", "t": SEEN + timedelta(minutes=1)},
            )
            con.execute(
                INSERT_OUTBOX,
                outbox(
                    user_id, commute_id, event_id, status="suppressed", suppress_reason="withdrawn"
                ),
            )
            con.execute(
                text(
                    "UPDATE app.alert_outbox SET status = 'pending', suppress_reason = NULL"
                    " WHERE cancellation_event_id = :e AND suppress_reason = 'withdrawn'"
                ),
                {"e": event_id},
            )
            # Advance its cursor and record the feed it read.
            for position in ("a.json.gz", "b.json.gz"):
                con.execute(
                    text(
                        "INSERT INTO ops.consumer_cursor (consumer, position) VALUES"
                        " ('detector', :p) ON CONFLICT (consumer) DO UPDATE SET"
                        " position = excluded.position, updated_at = now()"
                    ),
                    {"p": position},
                )
            con.execute(
                text(
                    "INSERT INTO ops.feed_status (feed, last_success_at, updated_by)"
                    " VALUES ('trip_updates', now(), 'detector') ON CONFLICT (feed)"
                    " DO UPDATE SET last_success_at = excluded.last_success_at"
                )
            )
    finally:
        detector.dispose()
    # A publish swaps every serving table: the detector must still read the new objects.
    publish(warehouse, as_role(migrated, "pipeline"), TABLES, source="test world", force=True)
    detector = create_engine(as_role(migrated, "detector"))
    try:
        with detector.connect() as con:
            con.execute(text("SELECT count(*) FROM serving.trip_stop_time"))
    finally:
        detector.dispose()


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT email FROM app.users",  # it matches by user id; the worker reads addresses
        "SELECT * FROM app.session",
        "SELECT * FROM app.magic_link",
        "UPDATE app.commute SET active = false",
        "DELETE FROM app.alert_outbox",
        # Column by column: it can reopen an alert, not rewrite or send one.
        "UPDATE app.alert_outbox SET payload = '{}'",
        "UPDATE app.alert_outbox SET sent_at = now()",
        "UPDATE app.alert_outbox SET stop_departure_at = now()",
        "UPDATE app.cancellation_event SET first_seen_at = now()",
        "DELETE FROM app.cancellation_event",
        "TRUNCATE app.alert_outbox",
        "DELETE FROM ops.consumer_cursor",
        "INSERT INTO ops.publish_run (run_id, table_name, status, row_count, source, started_at)"
        " VALUES (gen_random_uuid(), 'x', 'succeeded', 1, 'x', now())",
        "DELETE FROM serving.trip_stop_time",
        "CREATE TABLE app.sneaky (id int)",
        "ALTER TABLE app.alert_outbox DROP CONSTRAINT alert_outbox_dedupe_key_key",
    ],
)
def test_the_detector_can_do_nothing_else(migrated: str, warehouse: Path, statement: str) -> None:
    publish(warehouse, as_role(migrated, "pipeline"), TABLES, source="test world")
    detector = create_engine(as_role(migrated, "detector"))
    try:
        with pytest.raises(ProgrammingError) as denied, detector.begin() as con:
            con.execute(text(statement))
        assert denied.value.orig.sqlstate == PERMISSION_DENIED  # type: ignore[union-attr]
    finally:
        detector.dispose()


def test_the_api_reads_alerts_and_cant_write_them(migrated: str) -> None:
    with create_engine(migrated).begin() as con:
        user_id, commute_id = add_user_and_commute(con)
        event_id = con.execute(INSERT_EVENT, event()).scalar_one()
    api = create_engine(as_role(migrated, "api"))
    try:
        with api.connect() as con:  # alert history (GET /v1/alerts)
            con.execute(text("SELECT count(*) FROM app.alert_outbox"))
            con.execute(text("SELECT count(*) FROM app.cancellation_event"))
        for statement, params in [
            (INSERT_OUTBOX, outbox(user_id, commute_id, event_id)),
            (INSERT_EVENT, event(source_key="other")),
            (text("UPDATE app.alert_outbox SET status = 'sent'"), {}),
        ]:
            with pytest.raises(ProgrammingError) as denied, api.begin() as con:
                con.execute(statement, params)
            assert denied.value.orig.sqlstate == PERMISSION_DENIED  # type: ignore[union-attr]
    finally:
        api.dispose()


def test_the_pipeline_gets_nothing_in_the_new_tables(migrated: str) -> None:
    pipeline = create_engine(as_role(migrated, "pipeline"))
    try:
        for table in ("cancellation_event", "alert_outbox"):
            with pytest.raises(ProgrammingError) as denied, pipeline.connect() as con:
                con.execute(text(f"SELECT 1 FROM app.{table}"))
            assert denied.value.orig.sqlstate == PERMISSION_DENIED  # type: ignore[union-attr]
    finally:
        pipeline.dispose()


def test_the_detector_role_starts_without_login_or_powers(
    empty_db: Engine, database_url: str
) -> None:
    with empty_db.begin() as con:
        con.execute(text("DROP ROLE IF EXISTS detector"))
        con.execute(text("CREATE ROLE detector LOGIN CREATEDB CREATEROLE"))
    upgrade_to_head(database_url)
    try:
        with empty_db.connect() as con:
            row = con.execute(
                text(
                    "SELECT rolcanlogin, rolcreatedb, rolcreaterole, rolsuper FROM pg_roles"
                    " WHERE rolname = 'detector'"
                )
            ).one()
        # An adopted role loses its extra powers; login stays off until the detector deploy.
        assert tuple(row) == (False, False, False, False)
    finally:
        downgrade_to_base(database_url)
