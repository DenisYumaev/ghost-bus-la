"""One trip-update snapshot from the spool, read into trip reports (alerts spec sections 3.1,
3.3 and 3.4).

A snapshot is gzip-compressed lines, one frame each, named by the sha256 of the uncompressed
lines (ADR-004 decision 1). Reading it:

1. **The file as a whole must be sound,** or the snapshot is unreadable and the detector fails
   closed: it keeps its cursor and retries the same file (section 3.4). That covers a file that
   can't be read, isn't gzip, is truncated, or whose content doesn't match the hash in its name.
2. **Each frame is parsed by `ghostbus_core.frames`,** the same parser the batch decode uses, so
   both paths read Metro's fields the same way (ADR-006 decision 3).
3. **A frame that fails validation is skipped and counted, not fatal.** When the trip has no other
   report in the snapshot, skipping only delays an alert by a snapshot, because a missing trip is
   never withdrawn (ADR-031 decision 3). When Metro sent the trip twice, skipping the newer copy
   makes the stale one the trip's state, which can withdraw or reopen an event. The batch decode
   skips the same frame, so the site reaches the same answer (ADR-006 decision 3); what catches
   it is the count, `n_quarantined` above zero (alerts spec section 3.4). Failing the whole
   snapshot for one bad frame would instead stop every alert until a person intervened. A change
   in the feed's shape is answered by the schema fingerprint (computed here, checked against an
   approved set in a later PR).
4. **A frame without `startDate` is skipped and counted:** there is no (trip, service date) to key
   an event on (section 3.2), and guessing the service date is what hard rule 5 exists to avoid.

Lines become frames in `ghostbus_core.frames.iter_frames`, shared with the batch decode. Each
frame becomes one `TripReport`. Decode gives one row per stop-time update; the trip fields
are the same on every row of a frame, so the first row is the report. Several frames without an
entity ID stay separate reports here, where SQL collapses them into one (`reports.py`).
"""

import gzip
import hashlib
import zlib
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from ghostbus_core.frames import Quarantined, decode_trip_update, fingerprint, iter_frames

from ghostbus_detector.reports import NO_ENTITY_ID, TripReport
from ghostbus_detector.spool import SpoolFile

DEFAULT_STATE = "SCHEDULED"  # GTFS-rt's default when scheduleRelationship is absent


class UnreadableSnapshot(Exception):
    """The snapshot can't be trusted as a whole: fail closed and retry it."""


@dataclass(frozen=True)
class Snapshot:
    fetched_at: datetime
    sha16: str
    reports: tuple[TripReport, ...]
    n_frames: int
    n_quarantined: int
    n_no_service_date: int
    fingerprint: str  # field paths and JSON types across the frames (ghostbus_core.frames)


def read_snapshot(file: SpoolFile) -> Snapshot:
    try:
        payload = file.path.read_bytes()
    except OSError as exc:
        raise UnreadableSnapshot(f"can't read {file.path}: {exc}") from exc
    return parse_snapshot(payload, fetched_at=file.fetched_at, sha16=file.sha16)


def parse_snapshot(payload: bytes, *, fetched_at: datetime, sha16: str) -> Snapshot:
    try:
        data = gzip.decompress(payload)
    except (OSError, EOFError, zlib.error) as exc:  # BadGzipFile is an OSError
        raise UnreadableSnapshot(f"not a complete gzip file: {exc}") from exc
    actual = hashlib.sha256(data).hexdigest()[:16]
    if actual != sha16:
        raise UnreadableSnapshot(f"content hash {actual} doesn't match the name's {sha16}")

    frames: list[bytes] = []
    reports: list[TripReport] = []
    quarantined = no_service_date = 0
    for raw, rows in iter_frames(data, decode_trip_update):
        frames.append(raw)
        if isinstance(rows, Quarantined):
            quarantined += 1
            continue
        report = _report(rows[0])
        if report is None:
            no_service_date += 1
        else:
            reports.append(report)
    return Snapshot(
        fetched_at=fetched_at,
        sha16=sha16,
        reports=tuple(reports),
        n_frames=len(frames),
        n_quarantined=quarantined,
        n_no_service_date=no_service_date,
        fingerprint=fingerprint(frames),
    )


def _report(row: dict[str, Any]) -> TripReport | None:
    if row["start_date"] is None:
        return None
    return TripReport(
        trip_id=row["trip_id"],
        service_date=date.fromisoformat(row["start_date"]),
        entity_key=row["entity_id"] if row["entity_id"] is not None else NO_ENTITY_ID,
        entity_ts=row["entity_ts"],
        vehicle_id=row["vehicle_id"],
        state=row["trip_schedule_relationship"] or DEFAULT_STATE,
        route_id=row["route_id"],
        direction_id=row["direction_id"],
    )
