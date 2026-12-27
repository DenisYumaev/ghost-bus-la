"""Create app.cancellation_event, app.alert_outbox and the detector role (API spec section 6;
alerts spec sections 3 and 5; ADR-007 decision 5; ADR-031).

Expand-only: two new tables and a role, nothing existing changes, so the previous release keeps
running on this schema.

`cancellation_event` is one run of one canceled trip, keyed by (source, source_key,
service_date) as the alerts spec section 3.2 defines it. `alert_outbox` is one alert for one
commute about one event, written in the same transaction as the event (hard rule 4) and sent
later by the worker, outside any transaction.

Beyond the spec's DDL:
- `cancellation_event.scheduled_end` and `closed_at`: section 3.3 step 5 closes an event once
  the trip's scheduled end has passed, which needs the end and a record of the closing. Open
  events are `closed_at IS NULL`, and `cancellation_event_open_idx` is the detector's sweep of
  them. The spec's `(last_seen_at) WHERE withdrawn_at IS NULL` index is not built: nothing
  looks events up by last sighting.
- `alert_outbox.claimed_at`: the sweeper returns rows stuck in `sending` for more than 2
  minutes (section 5.2), which needs the time of the claim.
- Named checks that make a wrong row impossible rather than untested:
  - `dedupe_key` must be exactly `<commute_id>:<cancellation_event_id>:<alert_type>`: the
    unique key on it is what guarantees one alert per commute per event, so a key built any
    other way could let a second alert in;
  - a suppressed row, and only a suppressed row, has one of the four reasons of section 5.3;
    a sent row, and only a sent row, has `sent_at`; a row being sent has `claimed_at`;
  - attempts run from 0 to 6 (five retries after the first, then `dead`, section 5.1);
  - an event's sightings, withdrawal and closing come after its first sighting, closing after
    withdrawal; it ends after it starts, and its start and end are known together (an
    unmatched trip has neither and closes by service date, alerts spec section 3.3);
  - an alert belongs to its commute's owner: (commute_id, user_id) references the commute,
    so a row can't name one rider and another's commute (`commute_id_user` on app.commute
    makes the pair referenceable).
- An event can't be deleted while it has alerts (the foreign key has no cascade): an event is
  the record of what Metro announced, and alerts refer to it. A rider's deletion cascades to
  their commutes and so to their alerts, as the spec's account deletion requires.
- `alert_outbox (cancellation_event_id)` serves the reopening of a withdrawn event (ADR-031
  decision 4) and the foreign key; `(commute_id)` serves the cascade when a commute goes;
  `(claimed_at) WHERE status = 'sending'` serves the sweeper.

Privileges (ADR-007 decision 5). `detector` reads active commutes and the serving tables it
matches against, upserts events, inserts alerts and returns withdrawn ones to pending, and
moves its cursor and the trip-updates feed status. Its INSERT and UPDATE rights on alerts are
column by column: a row it inserts is pending, and it can't rewrite an alert's payload or
departure, or mark one sent (that needs `sent_at`).
It can delete nothing and can't read accounts, sessions or emails (the worker reads the
address when it sends). `api` reads both tables (alert history) and inserts pending alerts with the
same columns, for the reverse match when a commute is saved; it updates nothing there. Deleting
a rider still removes their alerts, because a cascade runs with the table owner's rights.
`pipeline` gets nothing here.

The detector role is created NOLOGIN, like the others in 0002: `ghostbus_api.roles` turns
login on and sets its password once the detector's deploy adds it to SSM. Until then nothing
can log in as it, and the API's deploy is unchanged.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-27
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

UPGRADE = """
-- The foreign keys briefly lock app.users and app.commute against writes. If a long
-- transaction holds one, fail the deploy after 5 seconds instead of queueing riders behind it.
SET LOCAL lock_timeout = '5s';

CREATE TABLE app.cancellation_event (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source          text NOT NULL,
    source_key      text NOT NULL,
    service_date    date NOT NULL,
    line            text NOT NULL,
    direction_id    smallint,
    trip_id         text,
    scheduled_start timestamptz,
    scheduled_end   timestamptz,
    first_seen_at   timestamptz NOT NULL,
    last_seen_at    timestamptz NOT NULL,
    withdrawn_at    timestamptz,
    closed_at       timestamptz,
    raw             jsonb NOT NULL,
    CONSTRAINT cancellation_event_source CHECK (source IN ('trip_update')),
    CONSTRAINT cancellation_event_key_present CHECK (length(source_key) BETWEEN 1 AND 128),
    CONSTRAINT cancellation_event_line_present CHECK (length(line) BETWEEN 1 AND 64),
    CONSTRAINT cancellation_event_direction CHECK (direction_id IN (0, 1)),
    CONSTRAINT cancellation_event_seen_in_order CHECK (last_seen_at >= first_seen_at),
    CONSTRAINT cancellation_event_withdrawn_after_seen CHECK (withdrawn_at >= first_seen_at),
    CONSTRAINT cancellation_event_closed_after_seen CHECK (closed_at >= first_seen_at),
    CONSTRAINT cancellation_event_ends_after_start CHECK (scheduled_end > scheduled_start),
    -- Both known (the trip is in the schedule in force) or neither (an unmatched trip).
    CONSTRAINT cancellation_event_times_together
        CHECK ((scheduled_start IS NULL) = (scheduled_end IS NULL)),
    -- Withdrawal happens before the start, closing after the end.
    CONSTRAINT cancellation_event_closed_after_withdrawn CHECK (closed_at >= withdrawn_at),
    CONSTRAINT cancellation_event_one_per_run UNIQUE (source, source_key, service_date)
);
-- Current cancellations by line and date (M3 moves that endpoint onto events, ADR-029).
CREATE INDEX cancellation_event_line_idx ON app.cancellation_event (line, service_date);
-- The detector's sweep of open events: withdraw or close them, oldest end first.
CREATE INDEX cancellation_event_open_idx ON app.cancellation_event (scheduled_end)
    WHERE closed_at IS NULL;

-- The composite foreign key below needs (id, user_id) unique on commute. The table is small;
-- building the index takes a SHARE lock (writes wait), bounded by lock_timeout above.
ALTER TABLE app.commute ADD CONSTRAINT commute_id_user UNIQUE (id, user_id);

CREATE TABLE app.alert_outbox (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id               uuid NOT NULL REFERENCES app.users ON DELETE CASCADE,
    commute_id            uuid NOT NULL,
    cancellation_event_id bigint NOT NULL REFERENCES app.cancellation_event,
    alert_type            text NOT NULL,
    dedupe_key            text NOT NULL UNIQUE,
    status                text NOT NULL DEFAULT 'pending',
    suppress_reason       text,
    attempts              int NOT NULL DEFAULT 0,
    next_attempt_at       timestamptz NOT NULL DEFAULT now(),
    stop_departure_at     timestamptz NOT NULL,
    payload               jsonb NOT NULL,
    provider_message_id   text,
    last_error            text,
    claimed_at            timestamptz,
    created_at            timestamptz NOT NULL DEFAULT now(),
    sent_at               timestamptz,
    -- The alert belongs to the commute's owner: a row naming another rider would show in
    -- their history (GET /v1/alerts reads by user_id).
    CONSTRAINT alert_outbox_commute_owner FOREIGN KEY (commute_id, user_id)
        REFERENCES app.commute (id, user_id) ON DELETE CASCADE,
    CONSTRAINT alert_outbox_alert_type
        CHECK (alert_type IN ('announced_cancellation', 'likely_missing', 'reinstated')),
    CONSTRAINT alert_outbox_dedupe_key_form CHECK (
        dedupe_key = commute_id::text || ':' || cancellation_event_id::text || ':' || alert_type
    ),
    CONSTRAINT alert_outbox_status CHECK (
        status IN ('pending', 'sending', 'sent', 'failed', 'dead', 'suppressed')
    ),
    CONSTRAINT alert_outbox_suppress_reason CHECK (
        suppress_reason IN ('too_late', 'commute_inactive', 'withdrawn', 'user_rate_limit')
    ),
    CONSTRAINT alert_outbox_suppressed_has_reason
        CHECK ((status = 'suppressed') = (suppress_reason IS NOT NULL)),
    CONSTRAINT alert_outbox_sent_has_time CHECK ((status = 'sent') = (sent_at IS NOT NULL)),
    CONSTRAINT alert_outbox_sending_has_claim CHECK (status <> 'sending' OR claimed_at IS NOT NULL),
    CONSTRAINT alert_outbox_attempts CHECK (attempts BETWEEN 0 AND 6),
    CONSTRAINT alert_outbox_error_length CHECK (length(last_error) <= 500)
);
-- The worker's claim (alerts spec section 5.2): only rows it may still pick up.
CREATE INDEX alert_outbox_due_idx ON app.alert_outbox (next_attempt_at)
    WHERE status IN ('pending', 'failed');
-- Alert history, newest first (GET /v1/alerts).
-- id breaks ties: one snapshot's alerts share created_at (the transaction's now()), and the
-- history cursor must not skip or repeat them.
CREATE INDEX alert_outbox_user_idx ON app.alert_outbox (user_id, created_at DESC, id DESC);
-- The sweeper: rows stuck in sending (alerts spec section 5.2). Empty in steady state.
CREATE INDEX alert_outbox_sending_idx ON app.alert_outbox (claimed_at) WHERE status = 'sending';
CREATE INDEX alert_outbox_event_idx ON app.alert_outbox (cancellation_event_id);
CREATE INDEX alert_outbox_commute_idx ON app.alert_outbox (commute_id);

-- Both writers insert only what matching writes; a new row is always pending (the default),
-- so neither can insert one that looks sent or suppressed.
GRANT SELECT ON app.cancellation_event, app.alert_outbox TO api;
-- The API matches a new or edited commute against open events in the same transaction
-- (alerts spec section 4, the reverse direction).
GRANT INSERT (user_id, commute_id, cancellation_event_id, alert_type, dedupe_key,
              stop_departure_at, payload) ON app.alert_outbox TO api;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'detector') THEN
        CREATE ROLE detector NOLOGIN;
    END IF;
END
$$;
-- An adopted role loses any power it had, login included, until its deploy sets a password.
ALTER ROLE detector
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;

GRANT USAGE ON SCHEMA app, ops, serving TO detector;
GRANT SELECT ON app.commute TO detector;
GRANT SELECT, INSERT ON app.cancellation_event TO detector;
GRANT SELECT ON app.alert_outbox TO detector;
GRANT INSERT (user_id, commute_id, cancellation_event_id, alert_type, dedupe_key,
              stop_departure_at, payload) ON app.alert_outbox TO detector;
GRANT UPDATE (last_seen_at, withdrawn_at, closed_at) ON app.cancellation_event TO detector;
GRANT UPDATE (status, suppress_reason) ON app.alert_outbox TO detector;
GRANT SELECT, INSERT, UPDATE ON ops.consumer_cursor, ops.feed_status TO detector;
GRANT SELECT ON ALL TABLES IN SCHEMA serving TO detector;
-- Serving tables are new objects on every publish; grant on each one pipeline creates.
ALTER DEFAULT PRIVILEGES FOR ROLE pipeline IN SCHEMA serving GRANT SELECT ON TABLES TO detector;
"""

# Deletes every event and alert: a downgrade is for tests, never for production data.
DOWNGRADE = """
DROP TABLE app.alert_outbox;
DROP TABLE app.cancellation_event;
ALTER TABLE app.commute DROP CONSTRAINT commute_id_user;
ALTER DEFAULT PRIVILEGES FOR ROLE pipeline IN SCHEMA serving REVOKE SELECT ON TABLES FROM detector;
DROP OWNED BY detector;
DROP ROLE IF EXISTS detector;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
