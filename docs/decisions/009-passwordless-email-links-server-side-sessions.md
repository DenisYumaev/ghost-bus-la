# ADR-009: Sign-in is an emailed single-use link; sessions live in Postgres

- **Status:** Accepted
- **Date:** 2026-12-03
- **Supersedes:** nothing. Writes out the decision listed in `docs/SPEC.md` section 5 and built in PRs #61, #63 and the sign-in endpoints PR.
- **Evidence:**
  - The product's only reason for an account is to send email alerts (SPEC section 2), so every rider with an account has a working inbox by definition.
  - The single-use and rate-limit rules are tested under real concurrency on Postgres 16 (`services/api/tests/test_signin.py`), and the whole flow through HTTP (`test_auth_endpoints.py`).

## Context

A rider saves a commute and gets an email when a trip in it is canceled. That needs an identity (an email address), proof the rider controls it, and a way to stay signed in on a phone for weeks. One owner runs this; anything stored is something to protect and to explain.

## Decision

1. **No passwords.** The rider types an email; the API emails a link that works once and expires in 15 minutes. Following it (ADR-010) proves control of the inbox and signs the rider in. The first sign-in creates the account.
2. **Secrets are 32 random bytes; only their SHA-256 is stored.** That holds for link tokens and for session IDs. A presented secret is hashed and looked up by the hash, so the database never holds anything that can be replayed.
3. **Sessions are rows in `app.session`,** found by the hash of an opaque cookie value. They last 30 days from last use; `last_seen_at` is written at most once an hour. Logout deletes the row. Deleting the account deletes every session.
4. **The cookie** is `session`, with `HttpOnly; Secure; SameSite=Lax; Path=/`, and `Domain` set to the parent domain when `GHOSTBUS_COOKIE_DOMAIN` is configured (host-only otherwise). Its `Max-Age` is 400 days, the most browsers keep. The cookie is only a holder: the server row decides when the session ends, so a sliding session never needs the cookie re-sent.
5. **Every state-changing request must carry `Content-Type: application/json` and an `Origin` from the allowlist,** or it gets a 403. A missing `Origin` is refused. With `SameSite=Lax` this is the CSRF defence. CORS allows only the same allowlist, with credentials, never a wildcard; the app refuses to start with a wildcard or malformed origin.
6. **The API never says whether an email has an account.** Asking for a link always answers 202 with the same body: for an unknown email, a known one, or a request over the limit (3 an hour per email, 10 per client address). A bad link is one 400 whether it was used, expired, malformed or never issued.
7. **Sign-in is off, not broken, when no mailer is configured.** The request answers 503 for every email alike, and the public data endpoints start regardless.

## Why

A password table is the most valuable thing an attacker could take from this system and the product gains nothing from it: the rider must have email anyway, because that is where alerts go. A link in that inbox proves exactly the thing the product needs to be true.

Server-side sessions cost one indexed lookup per request and buy revocation: logout and account deletion take effect on the next request, on every device. This API already has Postgres on the same host, so the lookup is cheap.

## Alternatives considered

- **Passwords:** hashing, reset flows and breach liability, for no feature a rider would notice.
- **OAuth only (Google, Apple):** excludes riders without those accounts, and adds two providers to depend on. It can be added later as a second method.
- **JWT sessions:** no server-side state, so no way to end one session, or all of a deleted account's, before it expires. A deny-list brings the lookup back with more parts.
- **A CSRF token:** needed when forms post cross-site or `SameSite` can't be relied on. Here every write is JSON from one origin, which the Origin and content-type check covers with nothing to store.
- **Re-sending the cookie on each slide:** would keep the cookie's expiry in step with the server's, at the cost of a `Set-Cookie` on ordinary responses. A long-lived holder is simpler and the server stays the only authority.

## Consequences

- Sign-in depends on email delivery. A slow or failed email is a failed sign-in; a send failure answers 503 rather than promising a link.
- Anyone who can read the rider's inbox within 15 minutes can sign in. That is the same trust every password reset already places in email.
- A link stored but not sent (send failed after commit) still counts toward the hourly limit.
- The cookie is first-party only when the site and the API share a parent domain (ADR-017 in the register).

## Would change if

- Riders ask for sign-in without opening email each time on a new device: add OAuth or passkeys as a second method.
- The API runs on more than one host with separate databases: sessions would need a shared store.
