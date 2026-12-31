"""Listing trip-update snapshots in the spool, in order, after a cursor (alerts spec section 3.1).

The spool is written by ingest (`ghostbus_ingest.spool`): `<root>/trip_updates/<cut>_<sha16>
.ndjson.gz`, renamed into place atomically, with `.tmp`, `.uploaded` and `.corrupt` siblings that
are never snapshots.
"""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ghostbus_detector.spool import FEED, SpoolFile, pending
from ghostbus_ingest.spool import spool_name

A = "20261203T154000Z_00000000000000aa.ndjson.gz"
B = "20261203T154100Z_00000000000000bb.ndjson.gz"
C = "20261203T154200Z_00000000000000cc.ndjson.gz"


def touch(root: Path, *names: str) -> None:
    feed = root / FEED
    feed.mkdir(parents=True, exist_ok=True)
    for name in names:
        (feed / name).write_bytes(b"")


def names(files: list[SpoolFile]) -> list[str]:
    return [f.name for f in files]


def test_files_come_in_cut_time_order(tmp_path: Path) -> None:
    touch(tmp_path, C, A, B)
    assert names(pending(tmp_path, after=None)) == [A, B, C]


def test_only_files_after_the_cursor(tmp_path: Path) -> None:
    touch(tmp_path, A, B, C)
    assert names(pending(tmp_path, after=A)) == [B, C]
    assert names(pending(tmp_path, after=C)) == []


def test_a_cursor_whose_file_is_gone_still_orders_correctly(tmp_path: Path) -> None:
    # The janitor may delete the cursor's own file once it's uploaded and processed.
    touch(tmp_path, B, C)
    assert names(pending(tmp_path, after=A)) == [B, C]


def test_the_fetch_time_and_hash_come_from_the_name(tmp_path: Path) -> None:
    touch(tmp_path, B)
    (f,) = pending(tmp_path, after=None)
    assert f.fetched_at == datetime(2026, 12, 3, 15, 41, tzinfo=UTC)
    assert f.sha16 == "00000000000000bb"
    assert f.path == tmp_path / FEED / B


def test_in_progress_markers_and_other_files_are_not_snapshots(tmp_path: Path) -> None:
    touch(
        tmp_path,
        A,
        B + ".tmp",  # still being written
        A + ".uploaded",  # the uploader's marker
        C + ".corrupt",  # set aside by ingest
        "notes.txt",
        "20261203T154300Z_NOTHEX0000000000.ndjson.gz",
    )
    assert names(pending(tmp_path, after=None)) == [A]


def test_no_feed_directory_yet_means_nothing_pending(tmp_path: Path) -> None:
    assert pending(tmp_path, after=None) == []


def test_a_malformed_cursor_is_refused(tmp_path: Path) -> None:
    # A cursor that isn't a spool name would compare against every file by accident.
    with pytest.raises(ValueError, match="cursor"):
        pending(tmp_path, after="yesterday")


def test_names_match_what_ingest_writes(tmp_path: Path) -> None:
    # The contract with ingest: a name ingest gives a snapshot is one the detector lists, with
    # the same fetch time (the fetch log's fetched_at is the cut time, as the pipeline reads it).
    snap = cast(Any, SimpleNamespace(cut_at=1796312460.0, sha16="0123456789abcdef"))
    touch(tmp_path, spool_name(snap))
    (f,) = pending(tmp_path, after=None)
    assert f.fetched_at == datetime.fromtimestamp(1796312460, UTC)
    assert f.sha16 == "0123456789abcdef"
