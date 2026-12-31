"""Reading one trip-update snapshot from the spool into trip reports (alerts spec sections 3.1,
3.3 and 3.4).

The real frames come from the recorded fixture (services/ingest/tests/fixtures/), Metro messages
from 2026-11-12, packed the way ingest packs a snapshot: one frame per line, sorted by entity,
gzip-compressed, named by the sha256 of the uncompressed lines.
"""

import base64
import gzip
import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from ghostbus_core.frames import fingerprint
from ghostbus_detector.reports import choose
from ghostbus_detector.snapshot import UnreadableSnapshot, parse_snapshot, read_snapshot
from ghostbus_detector.spool import FEED, SpoolFile
from hypothesis import given
from hypothesis import strategies as st

FIXTURE = Path(__file__).parents[2] / "ingest" / "tests" / "fixtures" / "trip_updates_45s.jsonl.gz"
AT = datetime(2026, 11, 12, 23, 52, 30, tzinfo=UTC)


def recorded_frames() -> list[bytes]:
    """The latest frame per entity in the recording, as a snapshot would hold them."""
    latest: dict[str, bytes] = {}
    for line in gzip.decompress(FIXTURE.read_bytes()).splitlines():
        raw = json.loads(line)["raw"].encode()
        latest[json.loads(raw)["id"]] = raw
    return [latest[k] for k in sorted(latest)]


def pack(frames: list[bytes]) -> tuple[bytes, str]:
    """(gzip bytes, sha16) as ingest writes a snapshot."""
    data = b"".join(f + b"\n" for f in frames)
    return gzip.compress(data, mtime=0), hashlib.sha256(data).hexdigest()[:16]


def frame(
    trip_id: str = "T1",
    *,
    entity_id: str | None = "e1",
    relationship: str | None = "CANCELED",
    start_date: str | None = "20261203",
    **trip_update: Any,
) -> bytes:
    trip: dict[str, Any] = {"tripId": trip_id, "routeId": "720-13201", "directionId": 0}
    if relationship is not None:
        trip["scheduleRelationship"] = relationship
    if start_date is not None:
        trip["startDate"] = start_date
    body: dict[str, Any] = {"tripUpdate": {"trip": trip, "timestamp": "1796312400", **trip_update}}
    if entity_id is not None:
        body["id"] = entity_id
    return json.dumps(body).encode()


def parse(frames: list[bytes]) -> Any:
    gz, sha16 = pack(frames)
    return parse_snapshot(gz, fetched_at=AT, sha16=sha16)


# --- the real recording --------------------------------------------------------------------


def test_the_recorded_snapshot_reads_into_one_report_per_frame() -> None:
    frames = recorded_frames()
    snap = parse(frames)
    assert snap.fetched_at == AT
    assert snap.n_frames == len(frames)
    assert snap.n_quarantined == 0
    assert len(snap.reports) == len(frames)
    assert snap.fingerprint == fingerprint(frames)


def test_a_recorded_cancellation_reads_as_metro_sent_it() -> None:
    frames = recorded_frames()
    snap = parse(frames)
    (r,) = [r for r in snap.reports if r.trip_id == "10002011531649-JUNE26"]
    (sent,) = [json.loads(f) for f in frames if json.loads(f)["id"] == r.entity_key]
    assert r.state == "CANCELED"
    assert r.service_date == date(2026, 11, 12)
    assert r.entity_key == "10002011531649-JUNE26"
    assert r.entity_ts == datetime.fromtimestamp(int(sent["tripUpdate"]["timestamp"]), UTC)
    assert r.vehicle_id is None
    assert (r.route_id, r.direction_id) == ("2-13201", 0)


def test_the_recording_holds_both_states() -> None:
    states = {r.state for r in parse(recorded_frames()).reports}
    assert {"CANCELED", "SCHEDULED"} <= states


# --- one frame at a time -------------------------------------------------------------------


def test_stop_time_updates_collapse_to_one_report() -> None:
    stops = [{"stopSequence": n, "stopId": f"S{n}"} for n in (1, 2, 3)]
    snap = parse([frame(relationship="SCHEDULED", stopTimeUpdate=stops, vehicle={"id": "V9"})])
    (r,) = snap.reports
    assert (r.state, r.vehicle_id) == ("SCHEDULED", "V9")


def test_a_missing_relationship_is_scheduled() -> None:
    # The GTFS-rt default; stg_trip_reports coalesces the same way.
    (r,) = parse([frame(relationship=None)]).reports
    assert r.state == "SCHEDULED"


def test_a_frame_without_an_id_gets_the_noid_key() -> None:
    (r,) = parse([frame(entity_id=None)]).reports
    assert r.entity_key == "_noid"


def test_a_frame_without_a_service_date_is_counted_not_guessed() -> None:
    # Without startDate there is no (trip, service date) to key an event on (section 3.2).
    snap = parse([frame("T1", start_date=None), frame("T2", entity_id="e2")])
    assert [r.trip_id for r in snap.reports] == ["T2"]
    assert snap.n_no_service_date == 1


def bad_direction(trip_id: str) -> bytes:
    """A frame whose trip says directionId 7: GTFS allows only 0 and 1, so it quarantines."""
    body = json.loads(frame(trip_id))
    body["tripUpdate"]["trip"]["directionId"] = 7
    return json.dumps(body).encode()


def test_a_malformed_frame_is_skipped_and_counted() -> None:
    # Skipping a frame can only delay an alert: absence never withdraws (ADR-031 decision 3).
    snap = parse([bad_direction("T1"), frame("T2", entity_id="e2"), b"not json"])
    assert [r.trip_id for r in snap.reports] == ["T2"]
    assert snap.n_quarantined == 2
    assert snap.n_frames == 3


def test_an_empty_line_is_a_quarantined_frame() -> None:
    snap = parse([b"", frame()])
    assert len(snap.reports) == 1
    assert snap.n_quarantined == 1


def test_a_wrapped_frame_is_unwrapped() -> None:
    # Ingest stores a frame containing a newline base64-wrapped (ingest snapshot.py).
    raw = frame().replace(b'"T1"', b'"T1"\n', 1)
    wrapped = json.dumps({"_unframed_b64": base64.b64encode(raw).decode()}).encode()
    (r,) = parse([wrapped]).reports
    assert r.trip_id == "T1"


def test_an_empty_snapshot_has_no_reports() -> None:
    snap = parse([])
    assert (snap.reports, snap.n_frames) == ((), 0)


# --- failing closed ------------------------------------------------------------------------


def test_a_hash_that_does_not_match_the_name_is_unreadable() -> None:
    gz, _ = pack([frame()])
    with pytest.raises(UnreadableSnapshot, match="hash"):
        parse_snapshot(gz, fetched_at=AT, sha16="0" * 16)


def test_bytes_that_are_not_gzip_are_unreadable() -> None:
    with pytest.raises(UnreadableSnapshot, match="gzip"):
        parse_snapshot(b"plain text", fetched_at=AT, sha16="0" * 16)


def test_a_truncated_file_is_unreadable() -> None:
    gz, sha16 = pack(recorded_frames())
    with pytest.raises(UnreadableSnapshot, match="gzip"):
        parse_snapshot(gz[: len(gz) // 2], fetched_at=AT, sha16=sha16)


def test_reading_from_the_spool(tmp_path: Path) -> None:
    gz, sha16 = pack([frame()])
    path = tmp_path / FEED / f"20261203T154000Z_{sha16}.ndjson.gz"
    path.parent.mkdir()
    path.write_bytes(gz)
    f = SpoolFile(path=path, fetched_at=AT, sha16=sha16)
    (r,) = read_snapshot(f).reports
    assert r.trip_id == "T1"


def test_a_file_gone_before_it_is_read_is_unreadable(tmp_path: Path) -> None:
    # The janitor or an operator removed it between listing and reading: retry, don't crash.
    f = SpoolFile(path=tmp_path / "gone.ndjson.gz", fetched_at=AT, sha16="0" * 16)
    with pytest.raises(UnreadableSnapshot, match="read"):
        read_snapshot(f)


def test_a_broken_wrapper_is_a_quarantined_frame() -> None:
    broken = b'{"_unframed_b64": "not base64!"}'
    snap = parse([broken, frame()])
    assert len(snap.reports) == 1
    assert snap.n_quarantined == 1


def test_a_last_line_without_a_newline_is_still_read() -> None:
    # Ingest always ends the last line with a newline; a file without one is still verified by
    # its hash, and its last frame isn't lost.
    data = frame("T1") + b"\n" + frame("T2", entity_id="e2")
    sha16 = hashlib.sha256(data).hexdigest()[:16]
    snap = parse_snapshot(gzip.compress(data, mtime=0), fetched_at=AT, sha16=sha16)
    assert [r.trip_id for r in snap.reports] == ["T1", "T2"]


def test_a_quarantined_newer_copy_leaves_the_stale_one_as_the_state() -> None:
    # Metro sometimes sends a trip twice: a stale SCHEDULED copy and a newer CANCELED one
    # (docs/research/duplicate-trip-reports.md). If the newer frame is malformed it is skipped,
    # and the stale copy becomes the trip's state: the detector can then withdraw an open event.
    # This is deliberate: the batch decode quarantines the same frame, so the site's
    # rt_canceled reaches the same answer (ADR-006 decision 3). What catches it is the count:
    # n_quarantined above zero on trip updates (alerts spec section 3.4).
    stale = frame("T1", entity_id="old", relationship="SCHEDULED")
    newer = json.loads(frame("T1", entity_id="new", relationship="CANCELED"))
    newer["tripUpdate"]["timestamp"] = "1796312460"
    newer["tripUpdate"]["trip"]["directionId"] = 7  # malformed: quarantined
    snap = parse([stale, json.dumps(newer).encode()])
    chosen = choose(snap.reports)
    assert chosen[("T1", date(2026, 12, 3))].state == "SCHEDULED"
    assert snap.n_quarantined == 1


_lines = st.one_of(
    st.binary(max_size=40).filter(lambda b: b"\n" not in b),
    st.builds(frame, st.sampled_from(["T1", "T2"]), entity_id=st.sampled_from(["a", "b", None]),
              relationship=st.sampled_from(["CANCELED", "SCHEDULED", None]),
              start_date=st.sampled_from(["20261203", None, "2026-12-03"])),
)  # fmt: skip


@given(st.lists(_lines, max_size=12))
def test_every_frame_is_counted_exactly_once(frames: list[bytes]) -> None:
    # Whatever the lines hold, a verified snapshot accounts for each frame as a report, a
    # quarantined frame, or a frame without a service date; none is lost silently.
    snap = parse(frames)
    assert snap.n_frames == len(frames)
    assert len(snap.reports) + snap.n_quarantined + snap.n_no_service_date == snap.n_frames


@given(st.binary(max_size=200))
def test_arbitrary_bytes_are_either_unreadable_or_a_snapshot(payload: bytes) -> None:
    try:
        snap = parse_snapshot(payload, fetched_at=AT, sha16="0" * 16)
    except UnreadableSnapshot:
        return
    assert len(snap.reports) + snap.n_quarantined + snap.n_no_service_date == snap.n_frames
