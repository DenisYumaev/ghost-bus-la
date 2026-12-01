"""Create the app schema and its account tables: users, magic_link, session (API spec
sections 5 and 6; ADR-009 and ADR-010 in the decision register).

Expand-only: nothing existing changes, so the previous release keeps running on this schema.
The commute, event and outbox tables arrive with the code that uses them.

Beyond the spec's DDL, each table carries the checks that make a wrong row impossible rather
than merely untested:
- token_hash and id_hash are exactly 32 bytes (the size of a SHA-256 digest). That refuses the
  token's 43-character text and any truncated value. It can't tell a digest from the 32 raw
  secret bytes; the token tests cover that.
- an expiry is after its creation; a link isn't consumed, nor a session seen, before it existed.
  Code that writes these must take both timestamps of a row from one clock (the database's
  now()); a Python clock read just before the transaction can be microseconds earlier.
- an email has one "@", a dot after it, no whitespace, and at most 254 characters. This is a
  typo guard, not validation: the only proof an address works is the link arriving.

`citext` makes email uniqueness case-insensitive in the database itself, and comparison too for
literals and untyped binds (what `text()` sends). One trap for the repositories: a bind typed
as String is sent as `::varchar`, PostgreSQL then compares as plain text, and the match is
case-sensitive again. Repositories use `text()` binds or declare the column CITEXT; a test
looks a user up through a bind in another letter case.

The spec also listed `pgcrypto`, for gen_random_uuid(); that function has been built into
PostgreSQL since version 13, so the extension isn't installed.

Privileges (ADR-007 decision 5, least privilege): `api` reads and writes rows in these three
tables and can't change their structure. `pipeline` gets nothing in `app`: it publishes
aggregates and has no reason to read a rider's email. Grants are per table, not default
privileges, because later tables in `app` belong to other roles (the detector).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-30
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# \s, not [:space:]: SQLAlchemy's text() reads ":name" as a bind parameter in some versions.
EMAIL_CHECK = r"email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' AND length(email) <= 254"

UPGRADE = rf"""
CREATE EXTENSION IF NOT EXISTS citext;
CREATE SCHEMA app;

CREATE TABLE app.users (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email             citext NOT NULL UNIQUE CHECK ({EMAIL_CHECK}),
    email_verified_at timestamptz,
    locale            text NOT NULL DEFAULT 'en',
    created_at        timestamptz NOT NULL DEFAULT now()
);

-- One row per emailed sign-in link. Keyed by email, not user: the account is created when the
-- link is verified, so requesting a link reads and writes nothing that depends on whether the
-- email already has an account.
CREATE TABLE app.magic_link (
    token_hash  bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
    email       citext NOT NULL CHECK ({EMAIL_CHECK}),
    request_ip  inet,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    consumed_at timestamptz,
    CONSTRAINT magic_link_expires_after_created CHECK (expires_at > created_at),
    CONSTRAINT magic_link_consumed_after_created CHECK (consumed_at >= created_at)
);
-- The request limits count recent rows: 3 an hour for one email, 10 an hour for one address.
-- The second index matters most under abuse, when the table is large and every request counts.
CREATE INDEX magic_link_email_created_idx ON app.magic_link (email, created_at);
CREATE INDEX magic_link_ip_created_idx ON app.magic_link (request_ip, created_at);

CREATE TABLE app.session (
    id_hash      bytea PRIMARY KEY CHECK (octet_length(id_hash) = 32),
    user_id      uuid NOT NULL REFERENCES app.users ON DELETE CASCADE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    CONSTRAINT session_expires_after_created CHECK (expires_at > created_at),
    CONSTRAINT session_seen_after_created CHECK (last_seen_at >= created_at)
);
-- Account deletion and "log out everywhere" find a user's sessions; the cascade needs it too.
CREATE INDEX session_user_id_idx ON app.session (user_id);

GRANT USAGE ON SCHEMA app TO api;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.users, app.magic_link, app.session TO api;
"""

# Dropping the schema drops its tables and, with them, the grants on them. It also deletes
# every account: a downgrade is for tests, never for production data. The citext extension is
# left installed: the upgrade may have found it already there, so it isn't ours to remove.
DOWNGRADE = """
DROP SCHEMA app CASCADE;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    op.execute(DOWNGRADE)
