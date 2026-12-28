# CLAUDE.md — Ghost Bus LA

Instructions for Claude Code in this repo. Keep this file short; details live in `docs/`.

## What this is

A rider-facing product for LA Metro bus riders: reliability lookup by line and stop, and email alerts when a trip in a saved commute is canceled. It is built on a pipeline that archives Metro's realtime feeds and classifies every scheduled trip. One owner, one VM, about $33 a month.

**Public name (since 2026-11-20): LA Bus Reliability, at labusreliability.com.** User-facing copy uses it; the repo, packages and internal docs keep the working name Ghost Bus LA.

It is also a portfolio project with two goals, in this order:

1. **Make the resume entry in `docs/SPEC.md` section 1 true and measurable.** Every feature traces to a line there.
2. **Teach the owner.** He must be able to defend the design in an interview. Since ADR-022 there is no quiz gate; `docs/learning/interview-decisions.md` is the record of trade-offs he must be able to explain. The owner wants to finish as fast as possible.

## Read before working

| When | Read |
| --- | --- |
| Start of every session | This file; `docs/SPEC.md` sections 6 (milestones) and 10 (open questions); every file in `docs/decisions/`; `docs/research/day1-probe.md` |
| Touching ingest or dbt | `docs/spec/01-data-pipeline.md` |
| Touching the API or database | `docs/spec/02-api.md` |
| Touching detector or alerts | `docs/spec/03-alerts.md` |
| Touching `web/` | `docs/spec/04-web.md` |
| Touching infra, CI, deploy, monitoring | `docs/spec/05-infra-ops.md` |

Precedence: accepted ADRs, then component specs, then `docs/SPEC.md`, then this file. If two documents disagree, stop and ask. If the spec is wrong or silent, propose an ADR; don't improvise quietly.

## How to work with the owner

Every PR, per ADR-022: **brief → plan → build (tests first) → independent review → written walkthrough in the PR description → record the quiz.** The owner wants it finished fast and at high quality: cut ceremony, never tests or review.

- Predictions, checkpoints, and drills are optional practice (ADR-022). Don't ask for them.
- Explain each non-trivial choice in one or two sentences, with the main alternative you rejected. Define a new term the first time it appears.
- **Claude writes everything**, including the seven core pieces in learning spec section 3 and every ADR's "Why". Those pieces need property-based tests (Hypothesis) for pure logic, hand-checked fixtures for SQL covering the edge cases the specs name, and dbt grain tests.
- **Before each merge, run an independent review:** the `reviewer` agent on every PR, plus `sql-reviewer` on SQL and dbt changes. Give it the diff and the spec, not your reasoning. Fix the findings or answer them in the PR description.
- Keep PRs small enough to explain in 15 minutes (about 400 changed lines, generated files aside).
- After the walkthrough, record five quiz questions in `docs/learning/quizzes/` and add the PR to `docs/learning/owed.md`. Don't ask the owner to take them; they gate nothing (ADR-022). If he does answer one, grade it strictly.
- In every PR that makes or changes a decision worth defending, add or update its entry in `docs/learning/interview-decisions.md`.
- The owner is new to SQL and to most of this stack, and strong in Python and statistics. Pitch explanations accordingly.

## Hard rules

1. **Bronze is sacred.** Never write code that modifies or deletes anything under `bronze/`. Raw messages are stored exactly as received (ADR-001 decision 2), and the bucket policy denies deletes on `bronze/*`.
2. **Everything is idempotent.** Any job, migration, snapshot, or alert may run twice. Bronze keys are content hashes written with `If-None-Match: *`; silver and gold overwrite whole service-date partitions. Prove idempotency with a test.
3. **The archive comes first.** `ingest` depends only on network, disk, and S3. It never imports app code or needs Postgres. No change may cost it more than one snapshot interval of downtime.
4. **Alerts never duplicate and never vanish.** Outbox rows are written in the same transaction as the event. Never send email inside a database transaction. Never bypass `dedupe_key`.
5. **Times:** store UTC. Service dates follow the GTFS rule in `America/Los_Angeles`; times can pass 24:00 (ADR-001 decision 5). Rider-facing matching uses local calendar day and time at the rider's stop.
6. **Never join sources on `trip_id` directly.** Use the crosswalk and the schedule version in force (ADR-001 decision 4).
7. **No SQL in routers.** Repositories own queries. All queries are parameterized.
8. **Terraform:** show `terraform plan` and wait for explicit approval before `apply` or `destroy`. No NAT gateways, one instance, nothing above `t4g.medium`. Never weaken the bucket's `prevent_destroy`, versioning, or deny-delete policy. `terraform init` uses `-backend-config=backend.hcl`.
9. **Credentials:** use the configured AWS profile. Never create IAM users or access keys, never run `aws configure`, never print or log credentials, never commit `*.tfstate`, `backend.hcl`, `.env`, or keys.
10. **Tests run offline** against fixtures in `tests/fixtures/`. No test calls Metro, AWS, or an email provider.
11. **Honest numbers.** No invented metrics anywhere: README, site copy, commit messages, resume lines. Every number traces to a query or a committed report.
12. **Product copy** follows `docs/SPEC.md` section 2.7: "announced cancellation" versus "unplanned missed trip"; never imply Metro hides data; always "not affiliated with LA Metro".
13. **Changing an accepted ADR means writing a new ADR** that supersedes it. Don't edit accepted ADRs.
14. **Don't add scope.** New ideas go to `docs/ideas.md`. P0 before P1 before P2.
15. **`VERIFY` items** in the specs must be checked before building on them. Record the answer.

## Stack

Python 3.12 · uv · ruff · mypy · pytest · Hypothesis · httpx · websockets · FastAPI · Pydantic v2 · SQLAlchemy 2 · psycopg 3 · Alembic · PostgreSQL 16 · DuckDB · dbt-duckdb · Airflow (from M4) · Next.js · TypeScript (strict) · Tailwind · Vitest · Playwright · Docker Compose · Caddy · Terraform · GitHub Actions · AWS (S3, EC2, SSM, IAM) · Resend (email API over httpx, no SDK; ADR-032).

Don't add a dependency, service, or tool outside this list without an ADR: new tools are adopted on evidence of a measured problem. Not in this plan: Redpanda or Kafka, code against Swiftly (a key is requested only as a fallback), Iceberg, Redis, Kubernetes, RDS, a staging stack, the Evidence or Streamlit dashboard.

## Layout

Target layout is in `docs/SPEC.md` section 4: `packages/ghostbus_core/`, `services/{ingest,detector,alerts,api,publish}/`, `pipeline/{compact,decode,dbt,dags}/`, `analysis/`, `web/`, `infra/` (with `bootstrap/`), `deploy/`, `tests/`, `scripts/`, `docs/`.

## Commands

```bash
make install   # locked dev dependencies
make up        # local stack
make test      # all offline tests; keep under 5 minutes (coverage printed, not gated)
make lint      # ruff, mypy, fixture size check (web/ has its own: make web-check)
make fmt
make plan      # terraform plan; there is deliberately no apply target
make gtfs-versions  # preview the schedule versions in bronze (read-only)
make gtfs-load      # extract each new version, then write dim_schedule_version from those that loaded
make compact DAY=2026-11-14  # one closed UTC day of snapshots into derived/compacted/
make decode DAY=2026-11-14   # that day's compacted snapshots into typed tables in derived/decoded/
make dbt-sync START=2026-11-14 END=2026-11-14  # marker-listed derived data into data/
make dbt      # build and test every dbt model over data/
make test-integration  # Postgres 16 in Docker (compose.test.yml); runs every test and enforces the 85% coverage floor
make migrate  # Alembic upgrade on $GHOSTBUS_DATABASE_URL (env only, never argv)
make openapi  # regenerate services/api/openapi.json and web/lib/api/schema.ts after any API change (both are diffed in CI)
make web-check  # the web app's CI checks: generated types, eslint, tsc, prettier, vitest
make web-dev  # Next.js dev server against $GHOSTBUS_API_URL
make init-secrets  # once: database passwords into SSM /ghost-bus-la/db/ (never printed)
make init-mail FROM='Name <a@b>'  # the Resend key (asked for, never shown) and the From header into SSM /ghost-bus-la/mail/; rerun to rotate
make deploy-app SHA=<sha>  # Postgres, API, Caddy on the VM over SSM; health-gated with rollback; never touches ingest (CI runs the same on merge, ADR-030)
make publish-vm  # publish data/ghostbus.duckdb into the VM's Postgres as `pipeline`, over an SSM tunnel (needs session-manager-plugin)
make publish  # serving tables from data/ghostbus.duckdb into $GHOSTBUS_DATABASE_URL (ARGS=--force)
```

Add `make backfill START= END=` and `make resume-metrics` as those pieces arrive.

## Definition of done for a PR

- [ ] Linked to a milestone item in `docs/SPEC.md` section 6
- [ ] Tests written first; they fail without the change and pass with it
- [ ] Lint, types, and all CI jobs green
- [ ] Idempotency and failure behavior covered by a test where relevant
- [ ] Docs updated: spec if behavior changed, runbook if an alert was added, ADR if a decision was made
- [ ] No new `VERIFY` left unrecorded
- [ ] Independent review run (`reviewer`, plus `sql-reviewer` for SQL); findings fixed or answered
- [ ] Written walkthrough in the PR description; quiz recorded and listed in `docs/learning/owed.md` (optional for the owner, ADR-022)
- [ ] `docs/learning/interview-decisions.md` updated if a decision was made or changed
- [ ] PR description: what, why, how tested, spec section, trade-offs

## Commit and branch conventions

Branches `<type>/<short-topic>` (`feat/…`, `fix/…`, `docs/…`, `infra/…`, `chore/…`). One logical change per commit. Never commit to `main` directly.

## Current state

Update this section at the end of every session.

- **As of Nov 17, 2026 (M0 acceptance met; M1 in progress). The archive is live:** ingest has run on the VM since 2026-11-13 05:54 UTC (image `7da9646` since 2026-11-15), with both feeds and hourly fetch logs in S3 every day since (checked 2026-11-15). Earlier notes saying it wasn't deployed were stale. Heartbeat on since 2026-11-15 (Healthchecks.io, URL in SSM `/ghost-bus-la/heartbeat-url`), and the SNS email subscription is re-created and confirmed.
- **Merged (PRs #1–#49):** ADR-003, ADR-004, ADR-021 and ADR-022 all accepted; repo scaffold with CI; conditional-write self-test (`make selftest-s3`); WebSocket fixtures; the whole ingest service: snapshot core, spool and fetch log, S3 write with backoff, uploader, stream runner, entry point, `/healthz` and heartbeat, Docker image built in CI and published to GHCR, laptop deploy tool with health-gated rollback, runbook entries, the GTFS schedule download (PR #21, deployed as `7da9646`; first ZIP stored 2026-11-15), the strict deploy SHA check (#22), the measured-day report (#23), the drill 2 record (#24), and M1's service-date math (#25) and schedule-version rule (#26).
- **Live in AWS (Terraform, owner-approved applies):** state bucket `ghost-bus-la-tfstate-<acct>` (bootstrap, local state in `infra/bootstrap/terraform.tfstate`); data bucket `la-ghost-bus-bronze-<acct>` and budget `la-ghost-bus-monthly`, imported from the scrapped repo, with the ADR-004 policy and 50/80/100% alerts; VM `i-047b5f055d9425e38` (t4g.medium since 2026-11-20 09:33 UTC, owner-approved apply in PR #56; Elastic IP 44.233.194.205; inbound only TCP 80 and 443; shell through SSM only. The resize cost ingest 68.5 s of vehicle positions (2 snapshots) and 98.5 s of trip updates (1 snapshot), measured from the fetch log), role `ghost-bus-la-app`, status-check alarms to SNS `ghost-bus-la-ops-alerts`. Main config state is in S3; `infra/backend.hcl` and `infra/terraform.tfvars` are local and gitignored.
- **Learning (ADR-022, 2026-11-15):** no quiz gate. Quizzes 001–051 are recorded and optional. Interview prep lives in `docs/learning/interview-decisions.md`. Claude writes all code, including the former owner-written pieces, and every ADR's Why. Independent review replaces the owner as second reader.
- **Measured:** every entity reappears within 6.74 s (`docs/research/ws-cycle-timing.md`). Nov 14: 100% of scheduled cuts attempted; 0.49 GB a day gzipped across both feeds (`docs/research/measured-day-2026-11-14.md`, `scripts/measure_day.py`). M0's first acceptance criterion is met.
- **Drills 1, 2 and 3 passed** (`docs/drills/`; drill 4 is under "Deploy on merge" below): drill 3 on 2026-11-17 (M1: re-derived service date Nov 15's input, UTC days 14–16, from bronze; all 31 warehouse tables identical); drill 2 on 2026-11-16 (S3 blocked, spool drained); drill 1 on 2026-11-17 (ingest stopped gracefully for an hour: DOWN email in about 4 min, gap in the fetch log, UP on restart; a hard kill wasn't exercised). **Both M0 acceptance criteria are met.** Still owed from the M0 list: the Swiftly key request and reading Metro's terms (owner).
- **M1 in progress, acceptance query working:** service-date math (#25), schedule versions (#26), GTFS loader (#28, #29), compaction (#30), decode (#31), dbt setup and sync (#32, ADR-023), realtime silver (#33), schedule expansion (#34), crosswalk and observations (#35), feed health and outcomes v1 (#36, ADR-024). `scripts/line_day_summary.py 754 2026-11-15`: 110 scheduled, 105 ran, 4 partial, 1 missed, reconciliation ok (internal, not quotable until M5). Outcomes start at service date Nov 15 (first schedule ZIP). Still open in M1: the advance-notice ADR (needs a week of decoded days, about Nov 22), rider conversations (owner). The withdrawal question is settled (ADR-031).
- **M2 started (2026-11-17):** ADR-007 accepted (publish owns the serving DDL; Alembic owns `ops` and `app`). `services/api` holds migration `0001` (schemas `serving`, `ops`; the four `ops` tables), tested against Postgres 16 in Docker (`make test-integration`, CI job `integration`). `fct_reliability` with schedule-based day types (#39, ADR-025: weekday cells need 10 service days, weekend cells 4; intervals NULL until the bootstrap). First rates can appear around Nov 29 (sunday), Nov 30 (weekday) and Dec 12 (saturday), busiest hours first. Line tables (#40), system summary, line summary and trend (#41, ADR-026), bootstrap intervals in dbt (#42, ADR-027; VM memory to measure at deploy). Publish engine (#43) and serving tables with `make publish` (#44; real warehouse publishes all 10 tables). Line slugs (#45, ADR-028; dbt runs one thread). API app with health checks and `GET /v1/lines/{line}/reliability` (#46, ADR-013). Line list, detail, stops, system summary, feed health (#47). Trend and trip outcomes (#48), method (#49), current cancellations (#50, ADR-029): every M2 endpoint exists. SQL drill kit (#51). OpenAPI contract (#52). Web scaffold (#53: Next.js 16, TypeScript 5.9, types generated from `openapi.json`). Line page (#54: summary, heatmap, cancellations; checked end to end against the real warehouse). The JS budget is 180 KB since 2026-12-04 (owner; the Next.js runtime alone is about 177 KB). Home, line list, method, status (#55; pages without route params render per request so builds never need the API). Every M2 page exists. Deployed since: see the next entries.
- **M2 live with data (2026-12-01):** `https://api.labusreliability.com` and `https://www.labusreliability.com` serve real numbers for service dates Nov 15–29 (15 days, 177,520 scheduled trips, 109 lines). The VM ran image `232f06b` then (`35c6335` since 2026-12-03; migration `0003` applied). Published by hand with `make publish-vm` at 2026-12-02 01:58 UTC; `/readyz` reads "stale" an hour after each publish until the pipeline runs on a schedule (SPEC section 10). Derived data in S3 covers UTC days Nov 14–30. **To refresh:** `make compact DAY=` and `make decode DAY=` for each new closed UTC day, `make dbt-sync START=2026-11-15 END=<last full service date>`, `GHOSTBUS_DBT_MEMORY=24GB make dbt` (16 GB was enough at 15 dates), `make publish-vm`. Measured on the laptop for 15 service dates: build 189 s, warehouse 8.7 GB, decoded input 5.5 GB; the trip-updates grain test needs more than the profile's default 4 GB (it passed at 16 GB, peak 11.5 GB resident).
- **Deploy on merge is live (ADR-030, Accepted 2026-12-10; #60, #71, #76, #77):** a merge to `main` that touches the API or the deploy files builds the image and deploys that SHA through SSM, health-gated with rollback. Both Terraform applies were owner-approved (5 added; then 1 changed: the role's trust policy now holds GitHub's immutable token subject, `repo:DenisYumaev@153458646/ghost-bus-la@1454848228:ref:refs/heads/main`). The secret `AWS_DEPLOY_ROLE_ARN` and the variable `GHOSTBUS_INSTANCE_ID` are set. The VM ran `6949f81` then (deployed by the merge of #79, with migration `0004`). **Drill 4 passed (2026-12-10):** a build failing its health check was rolled back in 104 s; riders' requests got one 502 per container swap (`docs/drills/004-failing-health-check.md`; not exercised: GitHub's red run, a rollback across a migration, a build that crashes at start). Two things learned on the way: the VM's AWS CLI (snap) writes no error text when stderr is a regular file, so scripts there must read errors through a pipe (#76); and a hand-started workflow run on a branch publishes that branch's image under its SHA, which `make deploy-app` will deploy if named (only builds from `main` move `:main`, #77). A broken drill image, `87a6a5e`, is still in the registry. **M2's acceptance still lacks one thing:** data refreshed within 15 minutes, which waits for the pipeline to run on a schedule (SPEC section 10).
- **M3 started (2026-11-30):** migration `0003` (`app.users`, `app.magic_link`, `app.session`) and `security/tokens.py` (#61); the sign-in flow's repository and logic (#63); the sign-in endpoints, `POST /v1/auth/magic-link`, `/verify`, `/logout`, `GET` and `DELETE /v1/me`, with ADR-009, ADR-010 and ADR-018 as files (#65, 2026-12-03). **Sign-in is off in production until the Resend adapter is deployed** (provider chosen 2026-12-04, ADR-032): with no mailer the magic-link request answers 503 and everything else works. **Deployed 2026-12-03:** the VM runs image `35c6335` (owner-approved `make deploy-app`), with the new Caddyfile (64 KB body limit) and both site hosts as allowed origins; checked live (403 from a foreign origin, 413 for a 200 KB body, CORS for `www`). Next: the Resend adapter (key in SSM, sender-domain DNS; ask the owner before each of those), the web sign-in pages (`/auth/verify` reads the fragment, POSTs it, then clears it; show which email is signed in), then commutes. Quizzes 001–057 recorded. The 85% coverage floor is enforced by `make test-integration` (every test, with Postgres: 96.34% on 2026-12-04); the offline run reports coverage without gating (#69). **Decided 2026-12-04:** withdrawn means scheduled again before the start, never absence, and a second cancellation reopens the event (ADR-031, `docs/research/cancellation-withdrawals.md`). The free Resend plan (100 emails a day) won't cover the launch-week target of 100 riders: plan for the paid plan before launch.
- **M3 on 2026-12-09:** the Resend adapter (#72: `ResendMailer` in `mail.py`, one attempt per send, temporary / quota / permanent errors; `httpx` is now a runtime dependency of the API), the deploy wiring for its settings (#73: SSM `/ghost-bus-la/mail/resend-api-key` and `/ghost-bus-la/mail/from`, both optional; `make init-mail FROM='Name <address>'`), and the web sign-in pages (#74: `/account`, `/auth/verify`, client-rendered). **Sign-in is still off in production.** To switch it on, the owner creates a Resend account, verifies a sender subdomain of `labusreliability.com` (SPF, DKIM, DMARC records), creates a sending-only API key and runs `make init-mail`; then an app deploy, then the live check (a link arrives and signs in). **Commutes started (2026-12-10):** migration `0004` creates `app.commute` and is applied in production (#79; 8 named checks: days are 0 to 6, start at index 1, ascending and distinct; the window is 10 minutes to 4 hours and ends before 24:00). (Those next steps are all merged since; see the Dec 27 entry.) The matching questions from `docs/ideas.md` (overlapping windows; `between` includes the window's end) were decided on 2026-12-27; see the Dec 27 entry. Quizzes 001–061 recorded. The coverage floor is enforced in the integration job since #69. Docker Desktop must be running for `make test-integration`.
- **As of Dec 27, 2026:**
  - **Live data:** the site serves service dates Nov 15–Dec 25 (41 dates, 497,957 scheduled trips), including the Dec 13 schedule (`e4d3e2ac`).
    - The build ran with `GHOSTBUS_DBT_MEMORY=24GB make dbt`: 479 s, peak 15.3 GB resident, a 22 GB warehouse.
    - Published 2026-12-27 20:17 UTC with `make publish-vm ARGS=--force`: 8 min 42 s for 12 tables. `--force` was needed because `trip_outcome_recent` grew from 15 to 35 days, the same rate per day. `serving.trip_stop_time` holds 2,103,161 rows, 442 MB.
    - The first attempt hung for an hour: the SSM tunnel dropped and the client never noticed. Each table swaps atomically, so nothing was half-written. A dead-connection timeout is due before M4's scheduled publish (`docs/ideas.md`).
  - **The VM runs** API `2d73bf2` and ingest `4e35cee` (the silent-connection fix, #81).
  - **Sign-in is live (2026-12-27).** The owner set up Resend: sender domain `mail.labusreliability.com` verified (DKIM; SPF and bounces through `send.mail`; DMARC `p=none` on the root domain, which covers the subdomain), a sending-only key and the From header (`LA Bus Reliability <alerts@mail.labusreliability.com>`) stored with `make init-mail`. The API was redeployed on the same build `2d73bf2` so it read the key (`make deploy-app` needs the full 40-character SHA). Live check passed: the owner requested a link, it arrived and signed him in. Free plan (100 emails a day): upgrade to Pro before inviting riders.
  - **Decided 2026-12-27 (owner):** overlapping commutes get one email per rider per canceled trip, the duplicate suppressed at claim time; a commute window excludes its end (alerts spec sections 4 and 5.3).
  - **Merged since Dec 10:**
    - #81: ingest replaces a silent connection.
    - #82: commute endpoints.
    - #85: text Postgres can't store answers 4xx.
    - #86, #87, #88: the commute list, the builder at `/alerts/new`, and a draft kept through sign-in.
    - #89: `trip_stop_time` in dbt and publish.
    - #90: migration `0005`, live: `app.cancellation_event`, `app.alert_outbox`, and a `detector` role that can't log in. It isn't in `ghostbus_api.roles.ROLES` yet: add it with its SSM password when the detector deploys.
    - #91: a flaky ingest test fixed.
    - #92: the advance-notice rerun. The gate's median is 17.0 minutes over 3,022 cancellations, still above 10 but thin: 31.4% of bootstrap draws fall under 10. Gap stamping can only understate notice; other gap effects go both ways.
  - **Incident (`docs/incidents/2026-12-25-silent-websocket.md`):** about Dec 11–25 lost hours of trip updates a day. On a fully dark day those trips come out `unknown`, not `missed` (line 754, Dec 21). Partly silent days aren't checked yet.
  - **To check before anyone quotes Dec 12–14:** missed trips were 187, 104 and 134 a day, against 24–61 before. Those days span the schedule change and the end of a gap; it could be real or a crosswalk problem at the changeover.
  - **Next:** detector logic (`services/detector`, alerts spec section 3; ADR-006 and ADR-008 are only in the register so far), then the detector deploy, the alert worker, unsubscribe, alert history, and M3 acceptance.
  - **Owed by the owner:** the Resend Pro plan before inviting riders, Healthchecks history for Dec 11–25, launch date versus scope (the plan says Jan 2–8), rider conversations.
  - Quizzes 001–071 recorded.
- **M1 is complete (2026-12-09):** the advance-notice gate passed, narrowly (#70, ADR-033): median notice at the first stop 30.5 minutes over 712 announced cancellations on Nov 15–29 (cluster-bootstrap interval 3.0 to 56.0); 39.2% are announced at or after the scheduled start; at the rider's stop an alert could still be sent for 83.4% of trip-stop pairs. Alerts stay primary; copy promises no lead time (SPEC 2.7); rerun at 41 service dates in #92 (see the Dec 27 entry). Internal numbers until M5. Rider conversations are still owed (owner). Logged in `docs/ideas.md`: a return to `SCHEDULED` after the start restarts the notice clock in `stg_cancellations` (11 of 712 trips).
- **Workflow notes:** merge with merge commits, not squash. Retarget stacked PRs to `main` before merging their parent with `--delete-branch` (deleting a base branch closes child PRs).
