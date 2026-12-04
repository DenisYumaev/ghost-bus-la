# ADR-010: A sign-in link opens a page that POSTs the token; a GET never signs anyone in

- **Status:** Accepted
- **Date:** 2026-12-03
- **Supersedes:** nothing. Writes out the decision listed in `docs/SPEC.md` section 5.
- **Evidence:** `test_fetching_the_link_like_a_mail_scanner_logs_nobody_in` (`services/api/tests/test_auth_endpoints.py`): a GET or HEAD of the verify URL, with or without the token in the query string, answers 405, creates no session, and leaves the link usable.

## Context

A sign-in link works once (ADR-009). Mail providers and corporate security scanners fetch the links in incoming email before the reader sees them, and mail clients prefetch them for previews. If fetching the link signed the rider in, the scanner would use the link up and the rider's click would fail.

## Decision

1. **The emailed link is `https://<site>/auth/verify#token=<token>`.** It points at the web app, not the API, and the token is in the URL fragment.
2. **The page reads the fragment in the browser and sends `POST /v1/auth/verify` with `{"token": …}`.** Only that POST consumes the link and sets the cookie. It answers 204 with no body.
3. **The API has no GET route for verification.** A GET or HEAD is a 405.
4. **The POST passes the same Origin and content-type check as every other write.**

## Why

A scanner fetches URLs; it doesn't run the page's JavaScript and submit the result. Requiring a POST made by the page separates "something fetched this URL" from "a person opened it in a browser".

The fragment is the part of a URL a browser never sends to a server. So the token doesn't appear in the web host's access logs, in the API's logs, or in a `Referer` header if the page loads anything from elsewhere.

## Alternatives considered

- **A plain GET link to the API:** one step fewer, and broken for any rider whose mail is scanned.
- **GET shows a "Sign in" button that POSTs:** works without JavaScript, but puts the token in a query string, which servers and proxies log.
- **A typed 6-digit code instead of a link:** immune to scanners, but a short code needs attempt limits per code and is more to type on a phone. Possible later as a fallback.

## Consequences

- The verify page needs JavaScript. A rider with it disabled can't sign in.
- The link must be opened in a browser that can reach the API. An in-app mail browser has its own cookie jar, so the session may land there instead of the rider's main browser. That is a limitation of links generally.
- The verify page should clear the fragment from the address bar once it has read it, so the token doesn't sit in browser history. That belongs to the web page's PR.

## Would change if

- Riders report links that fail in in-app browsers often enough to matter: add the typed code as a second path.
