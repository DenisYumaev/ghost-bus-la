"""A trip's state in one snapshot: its chosen report (alerts spec section 3.3; ADR-031
decision 1).

Metro sometimes publishes one trip twice in a snapshot under different entity IDs, and the
stale copy can still say SCHEDULED (with its vehicle) next to a newer cancellation
(`docs/research/duplicate-trip-reports.md`). Exactly one report per (trip, service date) is the
state, chosen in the same order as `stg_trip_reports`, so the alerts and the site's counts read
the feed the same way:

1. newest entity timestamp first; a report without one ranks last;
2. then the report with a vehicle;
3. then the smallest entity key (the entity ID, or `_noid` when Metro sent none).

The choice is total: two reports equal on all three are ordered by their remaining fields, so
the result never depends on frame order. Ingest keeps one frame per entity ID, so in practice
that means several frames without an ID for one trip. SQL collapses those into one `_noid`
report with `any_value` per column, which can mix fields from different frames; here they stay
separate. How often Metro sends unkeyed trip updates isn't measured yet (the fetch log's
`n_unkeyed`).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

# Matches `coalesce(entity_id, '_noid')` in stg_trip_reports.
NO_ENTITY_ID = "_noid"

TripKey = tuple[str, date]  # (trip_id, service_date): one run of one trip (section 3.2)


@dataclass(frozen=True)
class TripReport:
    """One GTFS-rt trip-update entity in one snapshot. `state` is the trip's
    `scheduleRelationship`, `SCHEDULED` when Metro leaves it out (the GTFS-rt default)."""

    trip_id: str
    service_date: date
    entity_key: str
    entity_ts: datetime | None
    vehicle_id: str | None
    state: str
    route_id: str | None
    direction_id: int | None

    @property
    def key(self) -> TripKey:
        return (self.trip_id, self.service_date)


def _rank(r: TripReport) -> tuple[object, ...]:
    """Sort key: the first report in this order is the trip's state."""
    newest_first = -r.entity_ts.timestamp() if r.entity_ts is not None else 0.0
    return (
        r.entity_ts is None,  # untimed last
        newest_first,
        r.vehicle_id is None,  # with a vehicle first
        r.entity_key,
        # Tie-breakers for the same entity twice; never reached in Metro's feed so far.
        r.state,
        r.vehicle_id or "",
        r.route_id or "",
        -1 if r.direction_id is None else r.direction_id,
    )


def choose(reports: Iterable[TripReport]) -> dict[TripKey, TripReport]:
    """The chosen report for each (trip, service date) in one snapshot."""
    chosen: dict[TripKey, TripReport] = {}
    for r in reports:
        current = chosen.get(r.key)
        if current is None or _rank(r) < _rank(current):
            chosen[r.key] = r
    return chosen
