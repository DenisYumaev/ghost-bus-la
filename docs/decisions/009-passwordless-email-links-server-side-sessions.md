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
4. **The cookie** has `HttpOnly; Secure; SameSite=Lax; Path=/`. By default it is host-only and named `__Host-session`: a browser accepts a `__Host-` cookie only over https, with `Path=/` and no `Domain`, so a page on a sibling subdomain can't plant a session cookie the API would read. If `GHOSTBUS_COOKIE_DOMAIN` is set, the cookie carries that `Domain` and the plain name `session`, because the prefix forbids a domain. Its `Max-Age` is 400 days, the most browsers keep. The cookie is only a holder: the server row decides when the session ends, so a sliding session never needs the cookie re-sent.
5. **Every state-changing request must carry `Content-Type: application/json` and an `Origin` from the allowlist,** or it gets a 403. A missing `Origin` is refused. With `SameSite=Lax` this is the CSRF defence. CORS allows only the same allowlist, with credentials, never a wildcard; the app refuses to start with a wildcard or malformed origin.
6. **The API never says whether an email has an account.** Asking for a link always answers 202 with the same body: for an unknown email, a known one, or a request over the limit (3 an hour per email, 10 per client address). A bad link is one 400 whether it was used, expired, malformed or never issued.
7. **Sign-in is off, not broken, when no mailer is configured.** The request answers 503 for every email alike, and the public data endpoints start regardless.

8. **The client address for the per-address limit is the one Caddy saw.** uvicorn trusts `X-Forwarded-For`, and Caddy, with no `trusted_proxies` configured, overwrites it. Checked on 2026-12-03 by running the repo's Caddyfile in Caddy 2.10.2: a request sent with `X-Forwarded-For: 9.9.9.9` reached the backend with only the connecting address in that header. A test fails if `trusted_proxies` is ever added to the Caddyfile. On the VM the same day, 1,875 of Caddy's last 1,878 logged requests had a public IPv4 `remote_ip` (the other 3 were the deploy's own check from inside the VM), so Docker's port publishing isn't hiding client addresses behind a bridge address.
9. **Request bodies are capped at 64 KB in Caddy** (a larger one is a 413), since the API reads a whole body before checking anything.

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
- The cookie is first-party only when the site and the API share a parent domain (ADR-017 in the register). Host-only, it reaches the API from the browser but never the site's own server, so signed-in pages are rendered in the browser. Rendering them on the server would mean setting the cookie domain and giving up the `__Host-` prefix.
- **Accepted risk: a link signs in whoever opens it.** An attacker can request a link for their own email and send it to someone else; if that person opens it, their browser is signed in to the attacker's account, and a commute they then save would send its alerts to the attacker. Binding a link to the browser that asked for it would close this, and would also break the ordinary case of asking on a laptop and opening the email on a phone. What is exposed is a bus line and a time of day. The site must show which email is signed in.
- The email check is a typo guard plus a ban on address-syntax characters (`<>()[],;:"\`) and invisible ones. Plus-addressing (`a+1@…`) still gives one mailbox many spellings; the per-address limit bounds that.
- A link whose email failed to send is deleted, so provider failures don't use up a rider's hourly limit.

## Would change if

- Riders ask for sign-in without opening email each time on a new device: add OAuth or passkeys as a second method.
- The API runs on more than one host with separate databases: sessions would need a shared store.
