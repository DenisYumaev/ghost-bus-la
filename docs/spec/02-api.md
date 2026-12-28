# 02 · API, auth, and database

FastAPI service used by the web app and open to the public. Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 with psycopg 3, Alembic, PostgreSQL 16.

## 1. Conventions

- Base URL `https://api.<domain>/v1`. Breaking changes get `/v2`; additive changes don't.
- JSON, `snake_case` keys. Timestamps are ISO 8601 in UTC with `Z`. Local times that are meaningful to riders are also returned as `HH:MM` strings in `America/Los_Angeles` and labeled `_local`.
- A **line** is identified by its slug (ADR-028) in every input: URL paths (`{line}` below), `?line=` query parameters and request bodies. Examples: `720`, `10-48`, `dodger-stadium-express`. The API lowercases it before lookup; text PostgreSQL can't hold (a NUL character) is an unknown line, never a 500. Responses carry `line` (Metro's public name, from `route_short_name`), `line_slug` and `display_name`. Stops use GTFS `stop_id`. Directions use `direction_id` (0 or 1) and always come with a `headsign`.
- Rates are fractions between 0 and 1, never percentages. Every rate comes with `n_trips`. Intervals (ADR-026, ADR-027): reliability cells return `ci_low` and `ci_high` for `missed_rate`; line and system summaries return `missed_rate_ci_low/high` and `unplanned_share_ci_low/high`; other rates carry none. An interval is null when the rate is suppressed, or at a rate of 0 or a share of 0 or 1. A suppressed cell returns `"suppressed": true` and null rates.
- Every response carries `X-Request-Id`. Logs include it.
- Every data response includes `data_as_of` (when the serving table was last published).
- The OpenAPI document is served at `/v1/openapi.json`, with docs at `/v1/docs`. Every endpoint has a summary, a description, and an example.

## 2. Errors

RFC 9457 problem details, `Content-Type: application/problem+json`:

```json
{
  "type": "https://<domain>/problems/not-found",
  "title": "Line not found",
  "status": 404,
  "detail": "No Metro-operated line '999'.",
  "request_id": "01JCA…"
}
```

| Status | When |
| --- | --- |
| 400 | Malformed request (not parameters: those are 422); a sign-in link that is used, expired or unknown |
| 401 | No valid session on a protected route |
| 403 | Origin check failed |
| 404 | Unknown line, stop, or resource, including one that belongs to another user: the answer is the same as for an id that doesn't exist, so ids can't be probed (owner, 2026-12-25) |
| 409 | Duplicate commute |
| 422 | Validation error, including malformed values (`direction_id=abc`); `errors` lists fields |
| 429 | Rate limited; `Retry-After` set |
| 503 | Database unavailable or serving data older than 60 minutes on `/readyz`; the sign-in email could not be sent, or no mailer is configured |

Never return a stack trace. Never reveal whether an email has an account.

## 3. Pagination, caching, rate limits, CORS

- **Pagination:** cursor-based on list endpoints that can grow (`/trips/outcomes`, `/alerts`). `?limit=` (default 50, max 200) and `?cursor=`. The response has `next_cursor` or null. Cursors are opaque, base64 of the last sort key. No offset pagination.
- **HTTP caching:** public data endpoints send `Cache-Control: public, max-age=300, stale-while-revalidate=600` and an `ETag` derived from `data_as_of` plus the query. Honor `If-None-Match` with 304. Authenticated endpoints send `Cache-Control: no-store`.
- **In-process cache:** TTL cache (5 minutes, keyed by route and parameters) in front of serving queries; cleared when `ops.publish_run` advances.
- **Rate limits:** anonymous 60 requests/minute per IP; authenticated 120/minute per user; auth endpoints stricter (section 5). In-memory limiter; fine for one instance (ADR-014).
- **CORS:** allow only the web origin(s), with credentials. No wildcard.

## 4. Endpoints

### 4.1 Public data

| Method and path | Purpose |
| --- | --- |
| `GET /v1/lines` | All Metro-operated lines with headline reliability (28-day window) |
| `GET /v1/lines/{line}` | Line detail: name, directions with headsigns, summary rates |
| `GET /v1/lines/{line}/stops?direction_id=` | Ordered stops for a direction |
| `GET /v1/lines/{line}/reliability?direction_id=&window=&day_type=` | Hour-by-day-type grid of rates |
| `GET /v1/lines/{line}/stops/{stop_id}/reliability?direction_id=&window=` (P1) | Same, at one stop |
| `GET /v1/lines/{line}/trend?direction_id=&weeks=` | Weekly missed, announced, and unplanned rates. `direction_id` is required; the last `weeks` are counted back from the newest week in the data across all lines, and weeks with no trips come back as empty points (ADR-026) |
| `GET /v1/cancellations/current?line=` | Currently announced cancellations |
| `GET /v1/flags/current?line=` (P1) | Trips flagged likely missing right now, with the detector version and its measured precision. Always labeled an estimate |
| `GET /v1/trips/outcomes?line=&service_date=&cursor=` | Trip-level outcomes for one line and date |
| `GET /v1/system/summary` | Headline numbers, counts, date range |
| `GET /v1/system/feed-health?hours=` | Feed status for the status page |
| `GET /v1/meta/method` | Thresholds and definitions currently in force |

Implemented so far (`services/api`): `/v1/lines`, `/v1/lines/{line}`, `/v1/lines/{line}/stops`, `/v1/lines/{line}/reliability`, `/v1/lines/{line}/trend` (`direction_id` required, `weeks` 1–52, default 12), `/v1/trips/outcomes` (`line` and `service_date` required; keyset cursor over scheduled start then trip ID, tied to its line and date; a bad or mismatched cursor, or one holding text PostgreSQL can't store, is 400; a date outside the 35 published days is an empty list), `/v1/system/summary`, `/v1/system/feed-health`, `/v1/meta/method` (thresholds from the build, definitions of each outcome and rate, and the product-copy notes), `/v1/cancellations/current` (optional `line` slug; `as_of` is the newest feed fetch). The line list holds the schedule in force today and keeps lines unless known not to be Metro-operated. Summaries pool both directions (ADR-026). Feed health counts back from the newest bucket.

`window` is `28d` (default), `90d`, or `all`. `day_type` is `weekday`, `saturday`, or `sunday`. Definitions (ADR-025): a holiday on Sunday service is a `sunday`; `hour_local` is the local hour of the scheduled start, and a trip after midnight belongs to its service day (Friday's 1:30 AM bus is in `weekday`, hour 1); windows end at the last service date with data (return it as `data_through`, since `data_as_of` is only the publish time).

Example, `GET /v1/lines/720/reliability?direction_id=0&window=28d`:

```json
{
  "line": "720",
  "direction_id": 0,
  "headsign": "Santa Monica",
  "window": "28d",
  "data_as_of": "2026-12-01T17:40:12Z",
  "cells": [
    {
      "day_type": "weekday",
      "hour_local": 17,
      "n_trips": 412,
      "missed_rate": 0.051,
      "announced_rate": 0.024,
      "unplanned_rate": 0.027,
      "ci_low": 0.038,
      "ci_high": 0.066,
      "suppressed": false
    }
  ],
  "method_url": "https://<domain>/method"
}
```

The numbers in this example are illustrative. The implemented response (`services/api`, PR #46) also carries `line_slug`, `display_name`, `window_start` and `data_through` (the last service date in the window; `data_as_of` is only the publish time). `direction_id` is required. An unknown line or a direction without data is a 404 problem.

### 4.2 Auth

| Method and path | Purpose |
| --- | --- |
| `POST /v1/auth/magic-link` | Body `{email}`. Always returns 202 |
| `POST /v1/auth/verify` | Body `{token}`. Sets the session cookie; 204. A bad link is a 400 that doesn't say why |
| `POST /v1/auth/logout` | Clears the session; 204 with or without one |
| `GET /v1/me` | Current user: `{email}` |
| `DELETE /v1/me` | Deletes the account and all commutes; cancels pending alerts; 204 |

### 4.3 Commutes and alerts (session required)

| Method and path | Purpose |
| --- | --- |
| `GET /v1/commutes` | List the user's commutes |
| `POST /v1/commutes` | Create |
| `PATCH /v1/commutes/{id}` | Update or pause |
| `DELETE /v1/commutes/{id}` | Delete |
| `GET /v1/commutes/{id}/reliability` (P1) | Reliability for this commute's window |
| `GET /v1/alerts?cursor=` | Alert history |
| `POST /v1/unsubscribe` | Body `{token}`; no session needed. Pauses one commute or all |
| `POST /v1/alerts/feedback` (P1) | Body `{token, useful}`; signed token from the alert email, no session needed. One answer per alert |

`POST /v1/commutes` body:

```json
{
  "label": "Morning to work",
  "line": "720",
  "direction_id": 0,
  "stop_id": "5397",
  "days_of_week": [0, 1, 2, 3, 4],
  "window_start_local": "07:15",
  "window_end_local": "08:00"
}
```

Validation: the line is Metro-operated; the stop belongs to that line and direction in the schedule version in force; `days_of_week` uses 0 for Monday through 6 for Sunday; the window is at least 10 minutes and at most 4 hours and doesn't cross midnight (a rider who needs that creates two commutes); at most 10 commutes per user.

**As built (2026-12-25):** `routers/commutes.py`, `repos/commutes.py`, `schemas/commutes.py`. `line` takes the slug (ADR-028) and is stored as Metro's name for the line, which is what a cancellation event carries; responses give both. Days are sorted and de-duplicated (`[4, 0, 0]` is stored as `[0, 4]`), not refused. The label is at most 60 characters, `line` and `stop_id` at most 64. The line must be in the schedule version in force on the rider's local date and run by Metro (a discontinued line, which the line pages still resolve, is refused). Text fields refuse control and invisible characters. A wrong line, direction or stop is a 422 (`Not a stop on this line`); the same stop and window twice, or an 11th commute, is a 409. The limit is counted under a per-rider advisory lock, so two saves at once can't both pass it. `PATCH` changes the label, days, window or `active`; the line, direction and stop are what the commute is, so changing them means deleting it and saving another. Another rider's commute answers 404, exactly like one that doesn't exist. Every response is `no-store`.

### 4.4 Operations

| Path | Purpose |
| --- | --- |
| `GET /healthz` | Process is up. No dependencies checked |
| `GET /readyz` | Database reachable and serving data under 60 minutes old |
| `GET /metrics` | Prometheus metrics; reachable only from inside the VM network |

## 5. Authentication

Passwordless email links with server-side sessions (ADR-009, ADR-010).

### 5.1 Flow

1. The rider submits an email. The API always answers 202 with the same body, whether or not the email exists.
2. The API generates a 32-byte random token, stores only its SHA-256 hash with a 15-minute expiry, and emails `https://<domain>/auth/verify#token=<token>`.
3. The link opens a web page. The page reads the token from the URL fragment and sends `POST /v1/auth/verify`. **A plain GET must not log anyone in:** email security scanners follow links, and a GET would consume the single-use token before the rider clicks. The fragment also keeps the token out of server logs and referrers.
4. The API checks hash, expiry, and unused status; marks the token consumed; creates the user if new; creates a session; sets the cookie.

### 5.2 Sessions

- Opaque 32-byte session ID; store only its hash. Cookie attributes: `HttpOnly; Secure; SameSite=Lax; Path=/; Domain=<parent domain>`.
- 30-day sliding expiry; `last_seen_at` updated at most once per hour.
- Logout deletes the row. Account deletion deletes all sessions.
- As built (ADR-009): the cookie is host-only and named `__Host-session`, which a sibling subdomain can't overwrite. Only if `GHOSTBUS_COOKIE_DOMAIN` is set does it carry `Domain` and the plain name `session`; the deploy doesn't set it, so signed-in pages render in the browser. `Max-Age` is 400 days: the cookie is a holder and the server row decides when the session ends, so sliding never re-sends it.

### 5.3 Abuse controls

- Magic-link requests: 3 per email per hour, 10 per IP per hour. Excess requests still return 202 but send nothing.
- State-changing requests must carry `Content-Type: application/json` and an `Origin` header matching the allowlist; otherwise 403. With `SameSite=Lax` this covers CSRF for this app. As built: a missing `Origin` is refused; the allowlist is the site itself unless `GHOSTBUS_ALLOWED_ORIGINS` lists more (the deploy lists the apex and `www`); a wildcard or malformed origin stops the app from starting; logout and account deletion need the header too, though they have no body.
- Tokens and session IDs are never logged, and never compared directly: the API hashes what the client presents and looks the row up by that hash (as built, migration 0003). No secret-dependent comparison exists, so the constant-time comparison this line first required has nothing to protect.

### 5.4 Unsubscribe

Every alert email carries a signed link (HMAC over commute ID, user ID, and scope, with a server secret) and the headers `List-Unsubscribe` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click`. One click pauses the commute without login.

## 6. Postgres: `app` schema

Managed by Alembic. Migrations must be backward compatible with the previous release (expand, deploy, contract), because deploys aren't atomic.

```sql
create extension if not exists citext;
create extension if not exists pgcrypto;
create schema app;

create table app.users (
  id                uuid primary key default gen_random_uuid(),
  email             citext not null unique,
  email_verified_at timestamptz,
  locale            text not null default 'en',
  created_at        timestamptz not null default now()
);

create table app.magic_link (
  token_hash  bytea primary key,
  email       citext not null,
  request_ip  inet,
  created_at  timestamptz not null default now(),
  expires_at  timestamptz not null,
  consumed_at timestamptz
);
create index on app.magic_link (email, created_at);

create table app.session (
  id_hash      bytea primary key,
  user_id      uuid not null references app.users on delete cascade,
  created_at   timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  expires_at   timestamptz not null
);
create index on app.session (user_id);

create table app.commute (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references app.users on delete cascade,
  label         text not null default '',
  line          text not null,
  direction_id  smallint not null check (direction_id in (0, 1)),
  stop_id       text not null,
  days_of_week  smallint[] not null check (days_of_week <@ array[0,1,2,3,4,5,6]::smallint[]
                                           and cardinality(days_of_week) between 1 and 7),
  window_start  time not null,
  window_end    time not null check (window_end > window_start),
  active        boolean not null default true,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  unique (user_id, line, direction_id, stop_id, window_start, window_end)
);
create index commute_match_idx on app.commute (line, direction_id) where active;

create table app.cancellation_event (
  id              bigint generated always as identity primary key,
  source          text not null check (source in ('trip_update')),
  source_key      text not null,
  service_date    date not null,
  line            text not null,
  direction_id    smallint,
  trip_id         text,
  scheduled_start timestamptz,
  first_seen_at   timestamptz not null,
  last_seen_at    timestamptz not null,
  withdrawn_at    timestamptz,
  raw             jsonb not null,
  unique (source, source_key, service_date)
);
create index on app.cancellation_event (line, service_date);
create index on app.cancellation_event (last_seen_at) where withdrawn_at is null;

create table app.alert_outbox (
  id                    bigint generated always as identity primary key,
  user_id               uuid not null references app.users on delete cascade,
  commute_id            uuid not null references app.commute on delete cascade,
  cancellation_event_id bigint not null references app.cancellation_event,
  alert_type            text not null check (alert_type in ('announced_cancellation', 'likely_missing', 'reinstated')),
  dedupe_key            text not null unique,
  status                text not null default 'pending'
                        check (status in ('pending', 'sending', 'sent', 'failed', 'dead', 'suppressed')),
  suppress_reason       text,
  attempts              int not null default 0,
  next_attempt_at       timestamptz not null default now(),
  stop_departure_at     timestamptz not null,
  payload               jsonb not null,
  provider_message_id   text,
  last_error            text,
  created_at            timestamptz not null default now(),
  sent_at               timestamptz
);
create index alert_outbox_due_idx on app.alert_outbox (next_attempt_at)
  where status in ('pending', 'failed');
create index on app.alert_outbox (user_id, created_at desc);

-- P1: likely-missing flags from the baseline detector (ADR-005; alerts spec, section 8)
create table app.ghost_flag (
  id               bigint generated always as identity primary key,
  trip_id          text not null,
  service_date     date not null,
  line             text not null,
  direction_id     smallint,
  scheduled_start  timestamptz not null,
  detector_version text not null,
  event_type       text not null check (event_type in ('flag', 'retract')),
  emitted_at       timestamptz not null default now(),
  unique (trip_id, service_date, detector_version, event_type)
);
create index on app.ghost_flag (service_date, line);
```

Notes for the build:

- **As built, migration 0003 (2026-11-30):** `users`, `magic_link` and `session`. Differences from the DDL above: `pgcrypto` isn't installed (`gen_random_uuid()` has been built into PostgreSQL since 13); `token_hash` and `id_hash` must be exactly 32 bytes; an expiry must be after its creation, and `consumed_at` and `last_seen_at` can't precede `created_at`; emails carry a typo-guard check (one `@`, a dot after it, no whitespace, at most 254 characters); the table-level checks are named; `magic_link` has a second index, `(request_ip, created_at)`, for the per-address limit. The `api` role gets row access to these three tables only; `pipeline` gets nothing in `app`. The remaining tables arrive with the code that uses them.
- Tokens and session IDs (`security/tokens.py`): 32 random bytes as 43 characters of unpadded URL-safe base64; only the SHA-256 of the bytes is stored; a presented token is accepted in its one canonical spelling and looked up by hash.
- **As built, sign-in core (2026-12-01):** `repos/accounts.py` and `security/signin.py`. Every time is the database's `now()`. A link is consumed by one `UPDATE … WHERE consumed_at IS NULL AND expires_at > now() RETURNING email`, so simultaneous attempts yield one session. The hourly limits are counted from `magic_link` rows under a transaction-scoped advisory lock per email and per address, so parallel requests can't each slip under the limit (this relies on READ COMMITTED, the engine's isolation level); a refused request stores nothing. The per-address limit counts an IPv4 address as itself and an IPv6 client as its /64, and that key is what `request_ip` stores. `request_link` never reads `app.users` and returns the message for the caller to send after commit. Email goes through `mail.Mailer`; only `FileMailer` exists until a provider is chosen. For the endpoints PR: validate the email before calling (the table check would otherwise raise), pass the real client address (not the proxy's), run `session_user` inside a committing transaction and test the slide through HTTP, treat a cancelled lock wait as a refused request, retry once on a deadlock between verification and account deletion, and refuse to start with `FileMailer` in production.
- **As built, sign-in endpoints (2026-12-03):** `routers/auth.py`, `deps.py`, `schemas/auth.py`. Each item on the list above is done and tested. The email is trimmed and validated by a rule at least as strict as the table check (a property test inserts every accepted email), and a validation error never echoes it. The client address is `request.client.host`: uvicorn trusts Caddy's `X-Forwarded-For`, which Caddy overwrites with the connecting address. A request that waits out the statement timeout on the per-email lock is answered 202 and sends nothing. Verification and account deletion are each run once more if aborted as a deadlock victim. With no mailer configured (`GHOSTBUS_MAIL_DIR` unset, and no provider yet) the magic-link request answers 503 and everything else works; with `FileMailer` and an https site the app refuses to start. A send failure after commit is a 503, and the unsent link is deleted so it doesn't count toward the hourly limit. The email may not contain `<>()[],;:"\` or invisible characters. Caddy caps request bodies at 64 KB. Database errors are logged by class only (PostgreSQL's message can quote a row). CORS allows the same origin allowlist with credentials. Not built here: the in-memory per-minute limiter of section 3 (ADR-014, M5).
- **As built, email adapter (2026-12-09):** `mail.py` holds `ResendMailer` (ADR-032): one JSON `POST` to `https://api.resend.com/emails` with `httpx`, timeouts per phase (5 s to connect, 10 s each to send and to read: about 25 s at worst), a `User-Agent` (Resend refuses requests without one) and, when the message has one, the `Idempotency-Key` header. `send` makes one attempt and returns the provider's id; retrying belongs to the caller. Failures are sorted into `MailTemporaryError` (no answer, 408, 409 while the first request is running, 429, 5xx), `MailQuotaError` (a temporary error for `daily_quota_exceeded` and `monthly_quota_exceeded`; logged at error level, as is a 401 or 403) and `MailPermanentError` (every other refusal, including a reused key with a different body). An error carries the HTTP status and the provider's error code only. A 2xx whose body names no id counts as sent (the id is recorded as `unknown`). When a send fails with no clear answer (a read timeout, a 5xx), the sign-in link is withdrawn although the email may still arrive; the rider asks again. Settings: `GHOSTBUS_RESEND_API_KEY` and `GHOSTBUS_MAIL_FROM`, both stripped of surrounding whitespace; a key together with `GHOSTBUS_MAIL_DIR`, or a key without a sender, stops the app, and a sender without a key is no mailer. Deploy wiring (2026-12-09): `make init-mail` stores the key and the From header in SSM under `/ghost-bus-la/mail/`; the app deploy reads them on the VM and passes them to the API container. Until the owner has created the key and the sender domain's DNS records, the parameters don't exist and production still answers 503 for a link request.
- **As built, migration 0004 (2026-12-09):** `app.commute`. Differences from the DDL above: every check is named; `days_of_week` must also be one-dimensional, start at index 1, be free of NULLs and strictly ascending (so no day twice; written as six comparisons because a CHECK can't hold a subquery); the window must be 10 minutes to 4 hours long, end after it starts and end before 24:00; `line` and `stop_id` are 1 to 64 characters and the label at most 60; `updated_at` can't precede `created_at`. `api` may read and write rows; `pipeline` gets nothing. The limit of 10 commutes per rider is the repository's job (a CHECK can't count rows). Its downgrade drops only this table. For the endpoints PR to settle and write into section 4.3: the label limit (60) and the length limits as API validation; that the API sorts and de-duplicates the days before storing, so `[4, 0, 0]` is accepted as `[0, 4]` instead of reaching the CHECK; and which form of the line the column holds (the detector compares it with the event's line, so the name as the serving tables carry it, whatever the request used; ADR-028).
- **As built, migration 0005 (2026-12-27):** `app.cancellation_event`, `app.alert_outbox` and the `detector` role. Differences from the DDL above: the event also has `scheduled_end` and `closed_at` (section 3.3 step 5 closes events by time; open means `closed_at IS NULL`, indexed by `scheduled_end`), and the spec's `(last_seen_at) WHERE withdrawn_at IS NULL` index is replaced by that one; the outbox also has `claimed_at` (the sweeper's 2-minute rule). Every check is named. `dedupe_key` must equal `<commute_id>:<cancellation_event_id>:<alert_type>`. Only a suppressed row has a reason, one of the four that were in alerts spec section 5.3 then (the worker PR's migration adds `duplicate`, decided 2026-12-27); only a sent row has `sent_at`; a sending row has `claimed_at`; attempts are 0 to 6; `last_error` is at most 500 characters. An event's sightings, withdrawal and closing can't precede its first sighting, closing can't precede withdrawal, its end comes after its start, and its start and end are known together (both NULL for a trip not in the schedule in force). An alert belongs to its commute's owner: `(commute_id, user_id)` references `app.commute (id, user_id)`, made unique for it (`commute_id_user`). An event with alerts can't be deleted; a rider's deletion cascades to their alerts. Extra indexes: the outbox by event (reopening a withdrawn event, ADR-031), by commute (the cascade), by `claimed_at` where `sending` (the sweeper); history is `(user_id, created_at DESC, id DESC)`, and its cursor carries both sort columns (one snapshot's alerts share `created_at`). `detector` (NOLOGIN until its deploy sets a password) reads `app.commute` and every serving table (default privileges follow publish swaps, and the plain grant covers tables published before it), inserts events, inserts alerts with only the columns matching writes (so a new row is always `pending`), may update only an event's `last_seen_at`, `withdrawn_at` and `closed_at` and an alert's `status` and `suppress_reason`, writes `ops.consumer_cursor` and `ops.feed_status`, deletes nothing and can't read `users`, `session` or `magic_link`. `api` reads both new tables and inserts pending alerts with the same columns, for the reverse match when a commute is saved (alerts spec section 4); it updates nothing there. `pipeline` gets nothing. For the worker PR: its role, and a row whose attempts reach 6 goes to `dead` (claim and sweeper alike), since `attempts` can't exceed 6 and a claim that increments past it would abort the whole batch.
- Account deletion is a hard delete; `on delete cascade` removes commutes, sessions, and outbox rows. Keep only anonymous aggregate counts.
- `dedupe_key` is `<commute_id>:<cancellation_event_id>:<alert_type>`. The unique constraint is what guarantees one alert per commute per event.
- Purge consumed or expired `magic_link` rows daily, but only rows older than one hour: links expire after 15 minutes, and the hourly request limits count these rows, so purging younger ones would reset a limit early. Purge expired sessions daily.
- Account deletion also deletes the email's `magic_link` rows in the same transaction (they're keyed by email, so the cascade doesn't reach them).
- Queries that compare `email` use untyped binds or a `CITEXT`-typed column: a bind typed as a plain string is sent as `varchar` and compares case-sensitively.

## 7. Postgres: `serving` and `ops` schemas

`serving` tables are written only by `publish` (atomic swap, pipeline spec section 13) and read only by the API and detector.

| Table | Grain | Used by |
| --- | --- | --- |
| `serving.line` | schedule version × line | Line list and detail; serve the version in force on the rider's local date |
| `serving.line_direction` | schedule version × line × direction | Headsigns |
| `serving.line_stop` | schedule version × line × direction × stop (a loop's repeated stop once; `stop_order` 1..n) | Stop pickers, validation against the version in force on the rider's date |
| `serving.trip_stop_time` | schedule version × trip × stop sequence, for the versions in force on the newest service date built and the day before, and any later one | Commute matching; index on (`schedule_version`, `trip_id`, `stop_id`). Columns: `stop_id`, `departure_s` (GTFS seconds; the arrival when a stop has no departure) |
| `serving.trip` | schedule version × trip, for the same versions as `serving.trip_stop_time` (dbt `int_matching_versions` feeds both) | The detector's lookup of a canceled trip by its key: `line`, `direction_id`, `start_s`, `end_s` (GTFS seconds, as `int_schedule_expanded` computes them: first stop's departure, last stop's arrival). From dbt `dim_trip_schedule`; `direction_id` is never NULL (dbt refuses one). In the warehouse a dbt test checks it holds exactly the trips `dim_trip_stop_time` has stops for; in Postgres the two tables swap separately, so the detector handles a trip found in only one (alerts spec section 4) |
| `serving.schedule_version` | version | Version in force |
| `serving.reliability` | line × direction × day type × hour × window | Reliability grid |
| `serving.stop_reliability` (P1) | adds stop | Stop view |
| `serving.line_summary` | line × direction × window, plus line × window with `direction_id` NULL (ADR-026) | Line list headline, line page summary |
| `serving.line_trend` | line × direction × week | Trend chart |
| `serving.trip_outcome_recent` | trip × service date, last 35 days (by the newest service date published) | Trip list; index on (`line`, `service_date`) |
| `serving.system_summary` | window | Home page |
| `serving.feed_health` | feed × 5 minutes, last 7 days (by the newest bucket) | Status page |

The table list, keys, indexes and row-count guard policy live in `services/publish/src/ghostbus_publish/tables.py`. Not yet built:
- `serving.stop_reliability` is P1. (`serving.trip_stop_time` is built since 2026-12-27, from dbt `dim_trip_stop_time`: about 2.1M rows per schedule version. Older versions are left out because a live cancellation can't match them.)
- `serving.method_param` (from dbt `dim_method_params`, plus `dim_method_params_nightly` for the bootstrap settings, rebuilt with the intervals) feeds `GET /v1/meta/method`, so the method page can't drift from the values that built the numbers. Sensitivity runs must be full builds; a test fails if a new threshold var is neither listed nor excluded with a reason.
- `serving.cancellation_current` (dbt `fct_current_cancellations`, every open-date build) feeds `GET /v1/cancellations/current` in M2: trips still canceled at the newest decoded trip-update fetch, returned with `as_of` (from `serving.cancellation_as_of`, present even when the list is empty) and `stale`, cached 60 s. Only the open-date build publishes these two tables (ADR-029). M3 switches the endpoint to the detector's events.

Ownership (ADR-007): `publish` creates each serving table, with its indexes, on every load; Alembic creates the `serving` and `ops` schemas and the `ops` tables (migration `0001`, `services/api/src/ghostbus_api/alembic/`); `ops.alert_feedback` arrives with its P1 feature.

`ops` tables: `ops.publish_run`, `ops.consumer_cursor` (detector position), `ops.feed_status` (latest success per feed, written by the detector and pipeline, never by `ingest`), `ops.deploy` (git SHA, time), `ops.alert_feedback` (outbox ID, useful yes or no, time; P1).

Index every serving table on exactly the columns its endpoint filters by, and confirm each endpoint's query plan with `EXPLAIN ANALYZE` in M5. Record the plans in `docs/perf/`.

## 8. Performance budgets

| Measure | Budget | How it is checked |
| --- | --- | --- |
| p95 latency, public data endpoints, at the origin | ≤ 200 ms at 50 requests/s | k6 script `tests/load/public_read.js`, report committed to `docs/perf/` |
| p99 latency | ≤ 500 ms | Same |
| Error rate under load | < 0.1% | Same |
| `POST /v1/commutes` p95 | ≤ 300 ms | k6 |
| Cold start to ready | ≤ 10 s | Deploy script |

Run the load test from a machine outside the VM against production during a quiet hour, with a clearly labeled user agent. Record instance type, dataset size, and git SHA with every report, so the numbers are honest.

## 9. Testing

- **Unit:** validators, cursor encoding, ETag logic, rate limiter, token and cookie handling.
- **Integration:** real Postgres in Docker (`compose.test.yml`); every endpoint's success and error paths; auth flow including a prefetch-style GET that must not log in; ownership checks (user A can't read or change user B's commute).
- **Contract:** the OpenAPI document is committed as `services/api/openapi.json` and regenerated with `make openapi`. An offline test (`test_openapi.py`, so every CI run) fails when the code's document differs, so an API change is always a reviewed diff. The same tests require a summary, description, validated example, 304 and 503 on every endpoint, 404 wherever a line is named, and `application/problem+json` for every error. Examples are illustrative, never measured. The web app's TypeScript client is generated from the committed file.
- **Migration:** apply all migrations to an empty database, and from the previous release's schema, in CI.
- **Property-based (Hypothesis):** cursor round-trips; commute window validation.

## 10. Code layout (`services/api/`)

```text
api/
├── main.py            # app factory, middleware, exception handlers
├── deps.py            # db session, current user, rate limiter
├── routers/           # lines.py, cancellations.py, trips.py, system.py, auth.py, commutes.py, alerts.py
├── schemas/           # Pydantic request/response models
├── repos/             # SQL access, one module per table group; no SQL in routers
├── security/          # tokens, sessions, origin check, unsubscribe signing
├── cache.py  etag.py  problems.py  settings.py
├── alembic/  migrations.py   # Alembic scripts (inside the package, so they ship in the image)
└── tests/
```

Routers hold no business logic and no SQL. Repositories return plain rows; schemas shape the response.
