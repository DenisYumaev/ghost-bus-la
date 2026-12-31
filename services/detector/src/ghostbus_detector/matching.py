"""From one new cancellation event to its outbox rows: one per commute the trip affects
(alerts spec section 4; ADR-008). Repositories own SQL; every query is parameterized.

A commute matches when the canceled trip is scheduled to leave the commute's stop on one of
its days inside its window. The database finds the candidates (active commutes on the trip's
line and direction, with the trip's departures at each commute's stop); the day and window are
decided in Python by `ghostbus_core.commute_match`, so the service-date rule has one
implementation and the API's reverse match uses the same predicate.

Nothing here opens or commits a transaction: the caller writes the event, these rows and the
cursor in one (ADR-008 decision 1), and calls `hold_matching_lock` before the first event.

The caller's order matters (alerts spec section 4): parse the snapshot before taking the lock,
since commute saves wait while it is held; and insert every alert before returning any
withdrawn one to pending, since the other order can deadlock with a commute being deleted.
"""

import json
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from typing import Any

from ghostbus_core.commute_match import MATCHING_LOCK, match_departure
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from ghostbus_detector.schedule import ScheduledTrip

ALERT_TYPE = "announced_cancellation"
FOREIGN_KEY_VIOLATION = "23503"
# The outbox's foreign keys to the commute and to its rider (migration 0005).
COMMUTE_GONE = frozenset({"alert_outbox_commute_owner", "alert_outbox_user_id_fkey"})

# commute_match_idx (line, direction_id) WHERE active finds the commutes; the serving index on
# (schedule_version, trip_id, stop_id) finds the trip's passes of each commute's stop.
# A commute whose stop the trip doesn't serve has no row. A loop trip has several per commute.
CANDIDATES = text(
    """
    SELECT c.id, c.user_id, c.days_of_week, c.window_start, c.window_end,
           st.stop_sequence, st.departure_s
    FROM app.commute AS c
    JOIN serving.trip_stop_time AS st
      ON st.schedule_version = :schedule_version
     AND st.trip_id = :trip_id
     AND st.stop_id = c.stop_id
    WHERE c.active
      AND c.line = :line
      AND c.direction_id = :direction_id
    ORDER BY c.id, st.stop_sequence
    """
)

# The seven columns the detector may insert (migration 0005), so the row starts pending.
# Selected from the commute rather than inserted as values: a commute already paused or deleted
# gets no row. A delete still in flight is handled in insert_alerts. ON CONFLICT makes a
# replayed snapshot, and the API's reverse match of the same pair, add nothing (the unique
# dedupe_key; ADR-008 decision 3).
INSERT_ALERT = text(
    """
    INSERT INTO app.alert_outbox
        (user_id, commute_id, cancellation_event_id, alert_type, dedupe_key,
         stop_departure_at, payload)
    SELECT c.user_id, c.id, :event_id, :alert_type,
           c.id::text || ':' || CAST(:event_id AS text) || ':' || :alert_type,
           :stop_departure_at, CAST(:payload AS jsonb)
    FROM app.commute AS c
    WHERE c.id = :commute_id AND c.user_id = :user_id AND c.active
    ON CONFLICT (dedupe_key) DO NOTHING
    RETURNING id
    """
)


@dataclass(frozen=True)
class Match:
    """One commute the canceled trip affects, and when the trip was due at its stop."""

    commute_id: uuid.UUID
    user_id: uuid.UUID
    stop_departure_at: datetime


def hold_matching_lock(con: Connection) -> None:
    """Keep commute saves out until this transaction ends. Call it before writing any event.

    Without it a pair can vanish: the detector writes an event and doesn't see a commute being
    saved, the API saves the commute and doesn't see the event, both commit, and nothing
    matches them again. The API's save takes the same lock shared, before it writes (alerts
    spec section 4), so whichever runs second sees what the first committed.
    """
    con.execute(
        text("SELECT pg_advisory_xact_lock(:c, :k)"), {"c": MATCHING_LOCK[0], "k": MATCHING_LOCK[1]}
    )


def match_event(con: Connection, trip: ScheduledTrip) -> list[Match]:
    """The commutes this run of the trip affects, in commute-id order."""
    rows = con.execute(
        CANDIDATES,
        {
            "schedule_version": trip.schedule_version,
            "trip_id": trip.trip_id,
            "line": trip.line,
            "direction_id": trip.direction_id,
        },
    ).all()
    matches = []
    for _, group in groupby(rows, key=lambda r: r.id):
        visits = list(group)
        commute = visits[0]
        departs = match_departure(
            trip.service_date,
            [(v.stop_sequence, v.departure_s) for v in visits],
            commute.days_of_week,
            commute.window_start,
            commute.window_end,
        )
        if departs is not None:
            matches.append(Match(commute.id, commute.user_id, departs))
    return matches


def insert_alerts(
    con: Connection,
    event_id: int,
    matches: Iterable[Match],
    payload_for: Callable[[Match], Mapping[str, Any]],
) -> int:
    """Write one pending outbox row per match; returns how many were new.

    `payload_for` renders the email for a match. It is stored with the row because every
    send attempt must carry the same bytes (alerts spec section 5.4), and the detector may
    not change a payload afterwards.
    """
    return sum(_insert_alert(con, event_id, match, payload_for(match)) for match in matches)


def _insert_alert(con: Connection, event_id: int, match: Match, payload: Mapping[str, Any]) -> int:
    """1 if the row is new, 0 if it was there or its commute is gone.

    The savepoint is for a delete in flight: the commute (or its rider) is still visible when
    the statement starts, the foreign-key check waits for the deleting transaction, and fails
    when that commits. That rider wants no alert, and the error must not undo the snapshot.
    Any other error is a real fault and propagates.
    """
    try:
        with con.begin_nested():
            result = con.execute(
                INSERT_ALERT,
                {
                    "event_id": event_id,
                    "alert_type": ALERT_TYPE,
                    "commute_id": match.commute_id,
                    "user_id": match.user_id,
                    "stop_departure_at": match.stop_departure_at,
                    "payload": json.dumps(payload, sort_keys=True),
                },
            )
            return len(result.all())
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != FOREIGN_KEY_VIOLATION:
            raise
        # The event's own foreign key raises the same code; that one is the caller's bug.
        diag = getattr(error.orig, "diag", None)
        if getattr(diag, "constraint_name", None) not in COMMUTE_GONE:
            raise
        return 0
