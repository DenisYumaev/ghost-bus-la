"""The trip-update snapshots waiting in the spool, in order (alerts spec section 3.1).

Ingest writes each snapshot atomically as `<spool>/trip_updates/<YYYYMMDDTHHMMSSZ>_<sha16>
.ndjson.gz` (`ghostbus_ingest.spool`). The time in the name is the cut time, which the fetch log
records as the snapshot's `fetched_at`, truncated to the second, so the detector and the
pipeline use the same clock (exactly, for cuts on the 60-second grid). Names are fixed-width, so
name order is time order, and the cursor is simply the name of the last file committed. One
exception: ingest's final cut on shutdown is off the grid, and if it lands in the same second as
a grid cut the two names sort by hash; the shutdown file can then be skipped (`docs/ideas.md`).

This module only reads the directory. It never deletes or renames a spool file: that is the
ingest janitor's job (pipeline spec section 2.4), and the detector never imports ingest
(hard rule 3 keeps ingest free of app code; the reverse keeps the detector free of boto3).
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

FEED = "trip_updates"
# Final names only: `.tmp` (in progress), `.uploaded` and `.corrupt` siblings never match.
_NAME = re.compile(r"^(\d{8}T\d{6}Z)_([0-9a-f]{16})\.ndjson\.gz$")


@dataclass(frozen=True)
class SpoolFile:
    path: Path
    fetched_at: datetime
    sha16: str

    @property
    def name(self) -> str:
        return self.path.name


def _parse(name: str) -> tuple[datetime, str] | None:
    match = _NAME.match(name)
    if match is None:
        return None
    cut, sha16 = match.groups()
    return datetime.strptime(cut, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), sha16


def pending(root: Path, *, after: str | None) -> list[SpoolFile]:
    """Trip-update snapshots in `root` whose names sort after the cursor `after` (all of them if
    None), oldest first. The cursor's own file may already be gone."""
    if after is not None and _parse(after) is None:
        raise ValueError(f"cursor {after!r} is not a spool file name")
    directory = root / FEED
    if not directory.is_dir():
        return []
    files = []
    for path in directory.iterdir():
        parsed = _parse(path.name)
        if parsed is None or (after is not None and path.name <= after):
            continue
        files.append(SpoolFile(path=path, fetched_at=parsed[0], sha16=parsed[1]))
    return sorted(files, key=lambda f: f.name)
