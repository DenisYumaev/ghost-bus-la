# Decision records

Every architectural and system decision in Ghost Bus LA, one file each. An ADR (architecture decision record) says what was decided, why, what was rejected, and what would change the decision.

**Rules**

- ADRs are a history, not a current-state document. A changed decision gets a new ADR that supersedes the old one; accepted ADRs are never edited (CLAUDE.md hard rule 13).
- When documents disagree, accepted ADRs win over the specs (CLAUDE.md, "Precedence").
- Claude writes every section, including "Why"; an ADR is accepted on its evidence (ADR-022).
- Smaller decisions live in the component specs (`docs/spec/`) and in each PR's "Trade-offs" section.

## Index

Update this table in the same PR that adds or changes an ADR.

| # | Decision | Status | Supersedes or superseded by |
| --- | --- | --- | --- |
| [001](001-ingestion-decisions.md) | Ingestion: raw bytes, crosswalk, UTC and service dates, ingest every line | Accepted; decisions 1 and 3 superseded by 021, decision 6's key format by 004 | → 021, 004 |
| [002](002-product-direction.md) | Build a rider-facing product (web, API, alerts) on the pipeline | Accepted | Supersedes the v1 spec |
| [003](003-operating-standards.md) | Operating standards: explain-back merge gate (predictions optional), SLOs and error budget, incident log, tools on evidence | Accepted; decision 1 superseded | → 022 |
| [004](004-bronze-storage-guardrails.md) | Bronze storage: content-addressed keys, conditional writes, deny-delete and no-overwrite policy, instance role, remote state | Accepted | Supersedes 001 decision 6's key format |
| [006](006-hot-path-separate-from-batch.md) | The alert hot path (the detector, from the spool to Postgres) is separate from the batch pipeline; the two agree by shared rules and a property test | Accepted | Writes out SPEC section 5 |
| [007](007-postgres-serving-atomic-swap.md) | Postgres serves precomputed aggregates; publish swaps tables atomically and owns the serving DDL; Alembic owns `ops` and `app` | Accepted | Settles who defines the serving tables and the role model (specs silent) |
| [008](008-transactional-outbox.md) | Alerts go through a transactional outbox: written with the event, sent by a worker outside any transaction, effectively-once by `dedupe_key` and the provider's idempotency key | Accepted | Writes out SPEC section 5 |
| [009](009-passwordless-email-links-server-side-sessions.md) | Sign-in is an emailed single-use link; sessions live in Postgres; origin check on every write | Accepted | Writes out SPEC section 5 |
| [010](010-verification-is-a-post-from-a-page.md) | A sign-in link opens a page that POSTs the token; a GET never signs anyone in | Accepted | Writes out SPEC section 5 |
| [013](013-sync-fastapi-with-a-pool.md) | Sync FastAPI endpoints with a connection pool, server-side timeouts, served by uvicorn | Accepted | Adds uvicorn to the stack |
| [018](018-email-through-a-provider-behind-an-adapter.md) | Email goes through a transactional provider behind one small interface; no mailer means sign-in is off | Accepted; the provider is chosen in 032 | Writes out SPEC section 5 |
| [021](021-realtime-source-websocket.md) | Realtime source: WebSocket snapshots; cancellations from trip updates | Accepted | Supersedes 001 decisions 1 and 3 |
| [022](022-claude-writes-all-review-replaces-gates.md) | Claude writes all code and ADRs; quizzes logged, not gated; tests and independent review replace the owner gates | Accepted | Supersedes 003 decision 1, learning spec section 3, and the owner Why-rewrite rule |
| [023](023-dbt-reads-a-local-marker-filtered-copy.md) | dbt reads a local, marker-filtered copy of derived data | Accepted | Supersedes pipeline spec section 6's "read Parquet from S3" for M1 |
| [024](024-outcome-classification-v1.md) | Outcome classification v1: `partial` in M1, updates-only trips are partial, feed health definition | Accepted | Supersedes SPEC M1's three-outcome list |
| [025](025-reliability-cells.md) | Reliability cells: schedule day types, service-day hours, data-anchored windows, weekend day minimum 4 | Accepted | Supersedes pipeline spec section 9's single 10-day minimum |
| [026](026-aggregate-suppression.md) | Suppression and intervals for line and system summaries and the weekly trend; trend takes a direction | Accepted | Supplements ADR-025 |
| [027](027-bootstrap-in-dbt.md) | The cluster bootstrap runs as DuckDB SQL inside dbt (hash-seeded draws, spill-friendly percentiles) | Accepted | Supersedes pipeline spec section 9's Python job |
| [028](028-line-slugs-in-urls.md) | Lines are identified in URLs by a slug (`10-48`, `dodger-stadium-express`) | Accepted | Supersedes API spec section 1's line-in-path rule |
| [029](029-current-cancellations-in-m2.md) | Current cancellations from the 10-minute build in M2 (as of the newest fetch), from the detector in M3 | Accepted | Settles the API spec's open source for `/v1/cancellations/current` |
| [030](030-deploy-on-merge-oidc-ssm.md) | A merge to main deploys the app through GitHub OIDC and SSM Run Command | Accepted | Fills in infra spec section 6: trust rule, permissions, one deploy at a time |
| [031](031-withdrawn-means-scheduled-again.md) | An announced cancellation is withdrawn only when the feed shows the trip `SCHEDULED` again before its start; absence is not a withdrawal | Accepted | Settles SPEC section 10; changes alerts spec section 3.3 step 4 |
| [032](032-resend-email-provider.md) | Resend is the email provider, called over HTTPS with `httpx` | Accepted | Fills in the provider ADR-018 left open; adds Resend to the stack |
| [033](033-alerts-stay-primary-after-the-advance-notice-gate.md) | Announced-cancellation alerts stay the primary feature: the advance-notice gate passes (median 30.5 minutes), narrowly; no lead time promised in copy | Accepted | Closes the gate in SPEC section 2.6 and M1's last acceptance item |

## Planned

Already decided in `docs/SPEC.md` section 5, which holds the one-line why and the rejected alternative for each. Each one is written as an ADR when its work starts. The milestones are expected, not fixed.

| # | Decision | Expected |
| --- | --- | --- |
| 011 | One VM with Docker Compose | M0 |
| 015 | DuckDB and dbt on Parquet; no warehouse | M1 |
| 016 | cron first, Airflow in M4 | M1 |
| 012 | Postgres on the VM with nightly dumps to S3 | M2 |
| 017 | Web on Vercel, API on the VM, same parent domain | M2 |
| 019 | No staging environment | M2 |
| 014 | In-process TTL cache plus HTTP caching; no Redis | M5 |
| 005 | Likely-missing detector: micro-batch baseline first, streaming only on evidence | M5–M6 |
| 020 | Dataset on Hugging Face and GitHub Releases, not a public bucket | M6 |

New decisions that come up during the build take the next free number after 033.

## Template

```markdown
# ADR-NNN: <decision, as a short sentence>

- **Status:** Proposed | Accepted | Superseded by ADR-NNN
- **Date:** YYYY-MM-DD
- **Supersedes:** (if any)
- **Evidence:** (probe, measurement, or incident that informs it)

## Context
## Decision
## Why
## Alternatives considered
## Consequences
## Would change if
```
