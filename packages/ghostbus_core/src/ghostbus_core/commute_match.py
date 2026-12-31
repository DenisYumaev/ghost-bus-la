"""Whether a canceled trip's departure at a rider's stop falls inside their commute (alerts
spec section 4).

A commute is a set of days (0 is Monday, 6 is Sunday) and a window of local time. The trip
matches when it is scheduled to leave the stop on one of those days at a time inside the
window, both read on the clock at the stop: a trip at 25:10 on Friday's service date leaves at
01:10 on Saturday and belongs to a Saturday commute.

The window includes its start and excludes its end (owner, 2026-12-27), so windows that touch
(07:00 to 08:00 and 08:00 to 09:00) never both match one departure.

This lives in ghostbus_core because two callers must agree: the detector, when a cancellation
is announced, and the API, when a commute is saved against cancellations already open. Pure:
no clock, no database.
"""

from collections.abc import Collection, Iterable
from datetime import date, datetime, time

from ghostbus_core.service_date import AGENCY_TZ, to_utc

# The Postgres advisory lock (class, key) that orders event writes against commute saves, so
# neither side misses the other: the detector takes it exclusively before writing events, the
# API shared before writing a commute (alerts spec section 4). Class 3 is the API's per-rider
# lock (repos/commutes.py).
MATCHING_LOCK = (4, 0)


def match_departure(
    service_date: date,
    visits: Iterable[tuple[int, int]],
    days_of_week: Collection[int],
    window_start: time,
    window_end: time,
) -> datetime | None:
    """The UTC instant of the trip's earliest departure from the stop that falls on one of the
    commute's days inside its window, or None.

    `visits` are the trip's `(stop_sequence, departure_s)` at the rider's stop, `departure_s`
    in GTFS seconds on `service_date`. Usually there is one; a loop route passes the same stop
    more than once, and the earliest matching pass is the one alerted, in whatever order the
    visits arrive.
    """
    matching = []
    for _stop_sequence, departure_s in visits:
        departs = to_utc(service_date, departure_s)
        local = departs.astimezone(AGENCY_TZ)
        if local.weekday() in days_of_week and window_start <= local.time() < window_end:
            matching.append(departs)
    return min(matching, default=None)
