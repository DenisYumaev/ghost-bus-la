"""Create app.commute: a rider's saved trip, the thing alerts are matched against (API spec
sections 4.3 and 6; alerts spec section 4).

Expand-only: one new table, nothing existing changes, so the previous release keeps running on
this schema. The event and outbox tables arrive with the detector.

One row is "line 720, direction 0, boarding at stop 5397, on these weekdays, between 07:15 and
08:00". The times are local wall-clock times at the rider's stop (hard rule 5), which is why
they are `time`, not `timestamptz`: "07:15" means 07:15 in Los Angeles on every matching day,
whatever the UTC offset is that day.

Beyond the spec's DDL, the table carries the checks that make a wrong row impossible rather
than merely untested, as 0003 did:
- `days_of_week` is a one-dimensional array of 1 to 7 values from 0 (Monday) to 6 (Sunday),
  with no NULLs, strictly ascending. Ascending also means no day twice. A CHECK can't contain
  a subquery, so "ascending" is written out as six comparisons. Reading past the end of an
  array gives NULL, so for a shorter array the later comparisons are NULL; `IS NOT FALSE`
  turns that into "no objection". The comparisons address
  elements 1 to 7, so the array must also start at index 1: PostgreSQL allows other lower
  bounds ('[0:1]={3,3}'), and such an array would be compared as if it were empty.
- the window is 10 minutes to 4 hours long and ends after it starts, so it can't cross
  midnight (a rider who needs that saves two commutes; API spec section 4.3). The API will
  validate the same rule first, for a readable error; this is the backstop. It also ends
  before 24:00: PostgreSQL stores `time '24:00'`, but Python's `datetime.time` can't hold it,
  so one such row would break every read of the table.
- `line` and `stop_id` are non-empty and at most 64 characters, the label at most 60.
  Whether the stop is really on that line and direction is for the API to check against the
  schedule in force. A foreign key can't do it: the serving tables that list stops are
  replaced whole on every publish and are keyed by schedule version.
- `updated_at` can't precede `created_at`.

Not enforced here: at most 10 commutes per rider (API spec section 4.3). That is a count
across rows, which a CHECK can't see; the repository will enforce it under a lock.

The unique key is (user, line, direction, stop, window): the same stop and window twice is
the same commute, whatever its days or label. It also serves "list this rider's commutes"
(its first column is user_id), so there is no separate index on user_id.
`commute_match_idx` is for the detector, which looks up active commutes by line and
direction for each cancellation.

Privileges (ADR-007 decision 5): `api` reads and writes rows and can't change the structure.
`pipeline` gets nothing: a commute says where a rider is and when. The detector's role is
granted its read access by the migration that creates it.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UPGRADE = """
-- The foreign key briefly locks app.users against writes. If a long transaction holds that
-- table, fail the deploy after 5 seconds instead of queueing every sign-in behind this.
SET LOCAL lock_timeout = '5s';

CREATE TABLE app.commute (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       uuid NOT NULL REFERENCES app.users ON DELETE CASCADE,
    label         text NOT NULL DEFAULT '',
    line          text NOT NULL,
    direction_id  smallint NOT NULL,
    stop_id       text NOT NULL,
    days_of_week  smallint[] NOT NULL,
    window_start  time NOT NULL,
    window_end    time NOT NULL,
    active        boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT commute_label_length CHECK (length(label) <= 60),
    CONSTRAINT commute_line_present CHECK (length(line) BETWEEN 1 AND 64),
    CONSTRAINT commute_stop_present CHECK (length(stop_id) BETWEEN 1 AND 64),
    CONSTRAINT commute_direction CHECK (direction_id IN (0, 1)),
    CONSTRAINT commute_days_valid CHECK (
        array_ndims(days_of_week) = 1
        AND array_lower(days_of_week, 1) = 1
        AND cardinality(days_of_week) BETWEEN 1 AND 7
        AND array_position(days_of_week, NULL) IS NULL
        AND days_of_week <@ ARRAY[0, 1, 2, 3, 4, 5, 6]::smallint[]
    ),
    CONSTRAINT commute_days_ascending CHECK (
        (days_of_week[1] < days_of_week[2]) IS NOT FALSE
        AND (days_of_week[2] < days_of_week[3]) IS NOT FALSE
        AND (days_of_week[3] < days_of_week[4]) IS NOT FALSE
        AND (days_of_week[4] < days_of_week[5]) IS NOT FALSE
        AND (days_of_week[5] < days_of_week[6]) IS NOT FALSE
        AND (days_of_week[6] < days_of_week[7]) IS NOT FALSE
    ),
    CONSTRAINT commute_window_length CHECK (
        window_end > window_start
        AND window_end < time '24:00'
        AND window_end - window_start BETWEEN interval '10 minutes' AND interval '4 hours'
    ),
    CONSTRAINT commute_updated_after_created CHECK (updated_at >= created_at),
    CONSTRAINT commute_one_per_window
        UNIQUE (user_id, line, direction_id, stop_id, window_start, window_end)
);
-- The detector's lookup: active commutes on a canceled trip's line and direction.
CREATE INDEX commute_match_idx ON app.commute (line, direction_id) WHERE active;

GRANT SELECT, INSERT, UPDATE, DELETE ON app.commute TO api;
"""

# Deletes every saved commute: a downgrade is for tests, never for production data.
DOWNGRADE = """
DROP TABLE app.commute;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
