"""A canceled trip in the schedule: its version, line, direction and times (alerts spec
section 4). Repositories own SQL; every query is parameterized.

The feed names a trip and a service date. Everything else about the trip comes from the
schedule version in force on that date, read from `serving.trip`: the feed's own route and
direction are optional, and a missing or wrong one would match no commute and raise nothing.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ghostbus_core.service_date import MAX_GTFS_SECONDS, to_utc
from sqlalchemy import Connection, Row, text

from ghostbus_detector.events import ScheduledTimes

# The version is chosen first and the trip looked up in it alone: choosing after the trip filter
# could answer from an older version that happens to have the trip. (Versions ever in force
# don't overlap, a dbt test, so the ORDER BY only makes the choice total.)
#
# n_stops and n_bad_stops describe the trip's stop times in the same version. None at all is
# possible for a moment, or until the next publish if one table failed: publish swaps
# serving.trip and serving.trip_stop_time in separate transactions. Matching such a trip would
# find no commute and look like "nobody rides this trip".
TRIP = text(
    """
    WITH in_force AS (
        SELECT version_id
        FROM serving.schedule_version
        WHERE ever_in_force
          AND valid_from <= :service_date
          AND (valid_to IS NULL OR valid_to >= :service_date)
        ORDER BY valid_from DESC
        LIMIT 1
    )
    SELECT t.schedule_version, t.line, t.direction_id, t.start_s, t.end_s,
           s.n_stops, s.n_bad_stops
    FROM in_force AS v
    JOIN serving.trip AS t ON t.schedule_version = v.version_id AND t.trip_id = :trip_id
    CROSS JOIN LATERAL (
        SELECT count(*) AS n_stops,
               count(*) FILTER (
                   WHERE (st.departure_s BETWEEN 0 AND :max_seconds) IS NOT TRUE
               ) AS n_bad_stops
        FROM serving.trip_stop_time AS st
        WHERE st.schedule_version = t.schedule_version AND st.trip_id = t.trip_id
    ) AS s
    """
)


@dataclass(frozen=True)
class ScheduledTrip:
    """One run of a trip as the schedule has it."""

    schedule_version: str
    trip_id: str
    service_date: date
    line: str
    direction_id: int
    times: ScheduledTimes


def _usable(row: Row[Any]) -> bool:
    """Whether every value matching needs is there and in range. dbt refuses each of these
    faults, but Postgres doesn't (serving columns are nullable), and one bad row must leave
    its trip unmatched and counted, not fail the same snapshot every minute."""
    return (
        row.line is not None
        and row.direction_id is not None
        and row.start_s is not None
        and row.end_s is not None
        and 0 <= row.start_s <= row.end_s <= MAX_GTFS_SECONDS
        and row.n_stops > 0
        and row.n_bad_stops == 0
    )


def trip_in_schedule(con: Connection, service_date: date, trip_id: str) -> ScheduledTrip | None:
    """The trip in the schedule version in force on its service date, or None.

    None means unmatched: the caller records the event with no times, alerts nobody and
    counts it (`cancellation_events_unmatched`). It never guesses from another version.
    """
    row = con.execute(
        TRIP,
        {"service_date": service_date, "trip_id": trip_id, "max_seconds": MAX_GTFS_SECONDS},
    ).first()
    if row is None or not _usable(row):
        return None
    start = to_utc(service_date, row.start_s)
    end = to_utc(service_date, row.end_s)
    if end == start:
        # A one-stop trip has no length, and app.cancellation_event requires an end after
        # the start. One second keeps the row valid and changes no decision (section 4).
        end = start + timedelta(seconds=1)
    return ScheduledTrip(
        schedule_version=row.schedule_version,
        trip_id=trip_id,
        service_date=service_date,
        line=row.line,
        direction_id=row.direction_id,
        times=ScheduledTimes(start=start, end=end),
    )
