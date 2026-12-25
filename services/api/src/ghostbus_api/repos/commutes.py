"""Queries for a rider's commutes (API spec sections 4.3 and 6; repositories own SQL, every
query parameterized). Every statement is scoped by user_id: one rider's commute is invisible
to another, so a guessed id finds nothing rather than someone else's row."""

import uuid
from datetime import date, time
from typing import Any, Literal

from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from ghostbus_api.schemas.commutes import MAX_COMMUTES

FOREIGN_KEY_VIOLATION = "23503"

# A commute's line is Metro's name for it (what an alert's event carries); the slug, for links,
# comes from the newest published schedule version that has the line. Which version doesn't
# matter: the slug is a function of the name (dim_line), and dbt tests it is one-to-one with
# the line across versions.
COLUMNS = """
    c.id, c.label, c.line, c.direction_id, c.stop_id, c.days_of_week, c.window_start,
    c.window_end, c.active, c.created_at, s.line_slug
"""
FROM = """
    FROM app.commute AS c
    LEFT JOIN LATERAL (
        SELECT l.line_slug FROM serving.line AS l
        JOIN serving.schedule_version AS v ON v.version_id = l.schedule_version
        WHERE l.line = c.line ORDER BY v.valid_from DESC LIMIT 1
    ) AS s ON true
"""


def version_in_force(con: Connection, today: date) -> str | None:
    """The schedule version in force on the rider's local date, as the line list chooses it
    (repos/lines.py, LIST_LINES): a commute is checked against this one only, so a line or
    stop that exists only in an older version can't be saved."""
    version: str | None = con.execute(
        text(
            "SELECT v.version_id FROM serving.schedule_version AS v"
            " WHERE v.ever_in_force AND v.valid_from <= :today"
            " AND EXISTS (SELECT 1 FROM serving.line AS l WHERE l.schedule_version = v.version_id)"
            " ORDER BY v.valid_from DESC LIMIT 1"
        ),
        {"today": today},
    ).scalar_one_or_none()
    return version


def stop_serves(con: Connection, version: str, line: str, direction_id: int, stop_id: str) -> bool:
    """Whether the line serves this stop in this direction in the given schedule version."""
    return bool(
        con.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM serving.line_stop WHERE schedule_version = :v "
                "AND line = :l AND direction_id = :d AND stop_id = :s)"
            ),
            {"v": version, "l": line, "d": direction_id, "s": stop_id},
        ).scalar_one()
    )


def list_for(con: Connection, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = con.execute(
        text(f"SELECT {COLUMNS} {FROM} WHERE c.user_id = :u ORDER BY c.created_at, c.id"),
        {"u": user_id},
    ).mappings()
    return [dict(r) for r in rows]


def get(con: Connection, user_id: uuid.UUID, commute_id: uuid.UUID) -> dict[str, Any] | None:
    row = con.execute(
        text(f"SELECT {COLUMNS} {FROM} WHERE c.user_id = :u AND c.id = :id"),
        {"u": user_id, "id": commute_id},
    ).mappings().first()  # fmt: skip
    return dict(row) if row else None


def _lock_rider(con: Connection, user_id: uuid.UUID) -> None:
    """Serialize one rider's writes until the transaction ends, so counting the commutes and
    adding one can't interleave with another request doing the same (two requests at 9 would
    each see 9). Every insert or update of app.commute must take it.

    The two-key form puts these locks in their own key space (class 3): the sign-in limits in
    repos/accounts.py use single 64-bit keys, which never equal a two-key lock."""
    con.execute(text("SELECT pg_advisory_xact_lock(3, hashtext(CAST(:u AS text)))"), {"u": user_id})


def create(
    con: Connection, user_id: uuid.UUID, *, line: str, direction_id: int, stop_id: str,
    label: str, days: list[int], window: tuple[time, time],
) -> Literal["limit", "duplicate", "no_account"] | uuid.UUID:  # fmt: skip
    """Insert under the rider's lock. Returns the new id, or why it wasn't added."""
    _lock_rider(con, user_id)
    count = con.execute(
        text("SELECT count(*) FROM app.commute WHERE user_id = :u"), {"u": user_id}
    ).scalar_one()
    if count >= MAX_COMMUTES:
        return "limit"
    try:
        new_id = _insert(con, user_id, line, direction_id, stop_id, label, days, window)
    except IntegrityError as error:
        # The account was deleted between the session check and this insert.
        if getattr(error.orig, "sqlstate", None) == FOREIGN_KEY_VIOLATION:
            return "no_account"
        raise
    return "duplicate" if new_id is None else new_id


def _insert(
    con: Connection, user_id: uuid.UUID, line: str, direction_id: int, stop_id: str,
    label: str, days: list[int], window: tuple[time, time],
) -> uuid.UUID | None:  # fmt: skip
    new_id: uuid.UUID | None = con.execute(
        text(
            "INSERT INTO app.commute (user_id, label, line, direction_id, stop_id, days_of_week,"
            " window_start, window_end) VALUES (:u, :label, :line, :d, :s,"
            " CAST(:days AS smallint[]), :ws, :we)"
            " ON CONFLICT ON CONSTRAINT commute_one_per_window DO NOTHING RETURNING id"
        ),
        {"u": user_id, "label": label, "line": line, "d": direction_id, "s": stop_id,
         "days": days, "ws": window[0], "we": window[1]},
    ).scalar_one_or_none()  # fmt: skip
    return new_id


def lock_for_update(con: Connection, user_id: uuid.UUID, commute_id: uuid.UUID) -> bool:
    """Take the rider's lock and the row's, so an edit is checked against what it replaces."""
    _lock_rider(con, user_id)
    return (
        con.execute(
            text("SELECT 1 FROM app.commute WHERE user_id = :u AND id = :id FOR UPDATE"),
            {"u": user_id, "id": commute_id},
        ).first()
        is not None
    )


def update(
    con: Connection, user_id: uuid.UUID, commute_id: uuid.UUID, *, label: str,
    days: list[int], window: tuple[time, time], active: bool,
) -> bool:  # fmt: skip
    """Write every editable field (the caller merged the request with the current row).
    False if the new window is taken by another of the rider's commutes."""
    clash = con.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM app.commute AS o JOIN app.commute AS c"
            " ON c.id = :id AND c.user_id = :u AND o.user_id = c.user_id AND o.id <> c.id"
            " AND o.line = c.line AND o.direction_id = c.direction_id AND o.stop_id = c.stop_id"
            " WHERE o.window_start = :ws AND o.window_end = :we)"
        ),
        {"id": commute_id, "u": user_id, "ws": window[0], "we": window[1]},
    ).scalar_one()
    if clash:
        return False
    con.execute(
        text(
            "UPDATE app.commute SET label = :label, days_of_week = CAST(:days AS smallint[]),"
            " window_start = :ws, window_end = :we, active = :active,"
            # One clock for both timestamps of a row; a clock stepping back mustn't fail the
            # table's updated_at >= created_at check (as consume_link does in accounts.py).
            " updated_at = greatest(now(), created_at)"
            " WHERE user_id = :u AND id = :id"
        ),
        {"u": user_id, "id": commute_id, "label": label, "days": days,
         "ws": window[0], "we": window[1], "active": active},
    )  # fmt: skip
    return True


def delete(con: Connection, user_id: uuid.UUID, commute_id: uuid.UUID) -> bool:
    deleted = con.execute(
        text("DELETE FROM app.commute WHERE user_id = :u AND id = :id"),
        {"u": user_id, "id": commute_id},
    ).rowcount
    return bool(deleted)
