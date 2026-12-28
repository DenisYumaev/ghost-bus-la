"""A canceled trip in the schedule: its version, line, direction and times (alerts spec
section 4). Repositories own SQL; every query is parameterized.

The feed names a trip and a service date. Everything else about the trip comes from the
schedule version in force on that date, read from `serving.trip`: the feed's own route and
direction are optional, and a missing or wrong one would match no commute and raise nothing.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from ghostbus_core.service_date import to_utc
from sqlalchemy import Connection, text

from ghostbus_detector.events import ScheduledTimes

# The version in force on the service date, as dim_schedule_version defines it (ranges of
# versions ever in force don't overlap; dbt tests it), and the trip in that version.
# The trip must also have stop times there: publish swaps serving.trip and
# serving.trip_stop_time in separate transactions, so for a moment, or until the next publish
# if one table failed, a trip can be in one and not the other. Matching it then would find no
# commute and look like "nobody rides this trip".
TRIP = text(
    """
    SELECT t.schedule_version, t.line, t.direction_id, t.start_s, t.end_s
    FROM serving.schedule_version AS v
    JOIN serving.trip AS t ON t.schedule_version = v.version_id
    WHERE v.ever_in_force
      AND v.valid_from <= :service_date
      AND (v.valid_to IS NULL OR v.valid_to >= :service_date)
      AND t.trip_id = :trip_id
      AND EXISTS (
          SELECT 1 FROM serving.trip_stop_time AS st
          WHERE st.schedule_version = t.schedule_version AND st.trip_id = t.trip_id
      )
    ORDER BY v.valid_from DESC
    LIMIT 1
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


def trip_in_schedule(con: Connection, service_date: date, trip_id: str) -> ScheduledTrip | None:
    """The trip in the schedule version in force on its service date, or None.

    None means unmatched: the caller records the event with no times, alerts nobody and
    counts it (`cancellation_events_unmatched`). It never guesses from another version.
    """
    row = con.execute(TRIP, {"service_date": service_date, "trip_id": trip_id}).first()
    if row is None or row.direction_id is None or row.end_s < row.start_s:
        # dbt refuses a NULL direction and an end before the start; if one is published
        # anyway, the trip is unmatched rather than a failed snapshot.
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
