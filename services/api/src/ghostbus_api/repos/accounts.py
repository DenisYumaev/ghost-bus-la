"""Queries on app.users, app.magic_link and app.session (API spec sections 5 and 6).

Three rules hold in every statement here (they come from the reviews of migration 0003):
- **One clock.** Every time is the database's `now()`. A Python clock read before the
  transaction started can be microseconds behind `created_at`, and the table checks would
  refuse the row.
- **Untyped binds for email.** `text()` sends parameters untyped, so `citext` compares without
  case. A bind typed as a string would arrive as `varchar` and compare case-sensitively.
- **Hashes only.** Callers pass the SHA-256 of a secret, never the secret.

Callers run these inside `engine.begin()`: several write, including `session_user`.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import Connection, text

LINK_MINUTES = 15
SESSION_DAYS = 30
LIMIT_WINDOW_MINUTES = 60
SLIDE_AFTER_MINUTES = 60  # last_seen_at is written at most once an hour per session


@dataclass(frozen=True, slots=True)
class User:
    id: uuid.UUID
    email: str


def recent_links(con: Connection, email: str, request_ip: str | None) -> tuple[int, int]:
    """How many links the last hour holds for this email, and for this address (0 if the
    address is unknown: a NULL never equals anything)."""
    row = con.execute(
        text(
            "SELECT count(*) FILTER (WHERE email = :email),"
            "       count(*) FILTER (WHERE request_ip = CAST(:ip AS inet)) "
            "FROM app.magic_link "
            "WHERE created_at > now() - make_interval(mins => :window)"
            "  AND (email = :email OR request_ip = CAST(:ip AS inet))"
        ),
        {"email": email, "ip": request_ip, "window": LIMIT_WINDOW_MINUTES},
    ).one()
    return int(row[0]), int(row[1])


def lock_requester(con: Connection, email: str, request_ip: str | None) -> None:
    """Serialize concurrent requests for one email or from one address until this transaction
    ends. Without it, parallel requests would each count the same rows, each see room under the
    limit, and each insert. The lock is on a hash of the value, so it needs no row to exist.

    This relies on READ COMMITTED (PostgreSQL's default, and this engine's): each statement
    takes a fresh snapshot, so the count that follows the wait sees what the lock holder
    inserted. Under REPEATABLE READ the snapshot would predate the wait and miss it.
    Email first, then address, always in that order, so two requests can't deadlock."""
    con.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(lower(:email), 1))"), {"email": email}
    )
    if request_ip is not None:
        con.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(host(CAST(:ip AS inet)), 2))"),
            {"ip": request_ip},
        )


def insert_link(con: Connection, token_hash: bytes, email: str, request_ip: str | None) -> None:
    con.execute(
        text(
            "INSERT INTO app.magic_link (token_hash, email, request_ip, created_at, expires_at) "
            "VALUES (:h, :email, CAST(:ip AS inet), now(), now() + make_interval(mins => :ttl))"
        ),
        {"h": token_hash, "email": email, "ip": request_ip, "ttl": LINK_MINUTES},
    )


def delete_link(con: Connection, token_hash: bytes) -> None:
    con.execute(text("DELETE FROM app.magic_link WHERE token_hash = :h"), {"h": token_hash})


def consume_link(con: Connection, token_hash: bytes) -> str | None:
    """Mark the link used and return its email, or None if it is unknown, used or expired.
    One statement: of several simultaneous attempts, the row lock lets exactly one see
    `consumed_at IS NULL`."""
    email: str | None = con.execute(
        text(
            # greatest(): if the server clock stepped back since the link was made, the
            # consumed-after-created check must not turn a good link into an error.
            "UPDATE app.magic_link SET consumed_at = greatest(now(), created_at) "
            "WHERE token_hash = :h AND consumed_at IS NULL AND expires_at > now() "
            "RETURNING email::text"
        ),
        {"h": token_hash},
    ).scalar_one_or_none()
    return email


def verified_user(con: Connection, email: str) -> uuid.UUID:
    """The account for this email, created now if it's the first sign-in. The email keeps the
    spelling of the first sign-in; a link arriving is what verifies it."""
    user_id: uuid.UUID = con.execute(
        text(
            "INSERT INTO app.users (email, email_verified_at) VALUES (:email, now()) "
            "ON CONFLICT (email) DO UPDATE "
            "SET email_verified_at = coalesce(app.users.email_verified_at, now()) "
            "RETURNING id"
        ),
        {"email": email},
    ).scalar_one()
    return user_id


def insert_session(con: Connection, id_hash: bytes, user_id: uuid.UUID) -> None:
    con.execute(
        text(
            "INSERT INTO app.session (id_hash, user_id, created_at, last_seen_at, expires_at) "
            "VALUES (:h, :u, now(), now(), now() + make_interval(days => :days))"
        ),
        {"h": id_hash, "u": user_id, "days": SESSION_DAYS},
    )


def session_user(con: Connection, id_hash: bytes) -> User | None:
    """The user of a live session, sliding its expiry if it was last seen over an hour ago.
    Most requests only read; the write happens at most once an hour per session. Because it
    can write, call it inside `engine.begin()`: on a connection that never commits, the slide
    is rolled back and the session ends 30 days after it was created, however active."""
    row = con.execute(
        text(
            "SELECT u.id, u.email::text,"
            "       s.last_seen_at < now() - make_interval(mins => :slide) AS stale "
            "FROM app.session s JOIN app.users u ON u.id = s.user_id "
            "WHERE s.id_hash = :h AND s.expires_at > now()"
        ),
        {"h": id_hash, "slide": SLIDE_AFTER_MINUTES},
    ).one_or_none()
    if row is None:
        return None
    if row[2]:
        con.execute(
            text(
                "UPDATE app.session SET last_seen_at = now(),"
                " expires_at = now() + make_interval(days => :days) "
                "WHERE id_hash = :h AND expires_at > now()"
                # Re-checked here: of several requests arriving together after an idle
                # hour, the first slides the session and the rest match nothing.
                "  AND last_seen_at < now() - make_interval(mins => :slide)"
            ),
            {"h": id_hash, "days": SESSION_DAYS, "slide": SLIDE_AFTER_MINUTES},
        )
    return User(id=row[0], email=row[1])


def delete_session(con: Connection, id_hash: bytes) -> None:
    con.execute(text("DELETE FROM app.session WHERE id_hash = :h"), {"h": id_hash})


def delete_user(con: Connection, user_id: uuid.UUID) -> None:
    """Hard delete. Sessions go by cascade; sign-in links are keyed by email, so the cascade
    doesn't reach them and they are removed here, in the same transaction.

    It takes the email's request lock first, so a sign-in request for the same email can't
    slip a new link in between this statement's snapshot and its commit. Deleting the links
    also clears that email's hourly count; the per-address limit still bounds a
    request-verify-delete loop.

    Known and accepted: a verification of a fresh link for the same email, running at the same
    moment, locks the link row then the user row while this locks them the other way round.
    PostgreSQL detects the deadlock and aborts one of the two; nothing is lost, and the HTTP
    layer retries the aborted one once."""
    con.execute(
        text(
            "SELECT pg_advisory_xact_lock(hashtextextended(lower(email::text), 1)) "
            "FROM app.users WHERE id = :u"
        ),
        {"u": user_id},
    )
    con.execute(
        text(
            "WITH gone AS (DELETE FROM app.users WHERE id = :u RETURNING email) "
            "DELETE FROM app.magic_link WHERE email IN (SELECT email FROM gone)"
        ),
        {"u": user_id},
    )


def purge(con: Connection) -> tuple[int, int]:
    """Delete links that are used or expired AND older than the limit window (younger ones
    still count toward the hourly limits), and expired sessions. Returns (links, sessions)."""
    links = con.execute(
        text(
            "DELETE FROM app.magic_link "
            "WHERE (consumed_at IS NOT NULL OR expires_at < now())"
            "  AND created_at < now() - make_interval(mins => :window)"
        ),
        {"window": LIMIT_WINDOW_MINUTES},
    ).rowcount
    sessions = con.execute(text("DELETE FROM app.session WHERE expires_at < now()")).rowcount
    return links, sessions
