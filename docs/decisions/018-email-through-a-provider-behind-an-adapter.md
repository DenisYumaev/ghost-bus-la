# ADR-018: Email goes through a transactional provider, behind one small interface

- **Status:** Accepted (the interface and its rules). The provider itself is still an open question for the owner (`docs/SPEC.md` section 10).
- **Date:** 2026-12-03
- **Supersedes:** nothing. Writes out the decision listed in `docs/SPEC.md` section 5.
- **Evidence:** `services/api/src/ghostbus_api/mail.py` (`Message`, `Mailer`, `FileMailer`); the startup and failure rules are tested in `services/api/tests/test_auth_http.py` and `test_auth_endpoints.py`.

## Context

Two things send email: sign-in links (M3) and cancellation alerts (M3). Both are worthless if they land in spam or arrive late. The provider isn't chosen yet, and no test or local run may ever send real email (hard rule 10).

## Decision

1. **Code builds a `Message(to, subject, text)` and hands it to a `Mailer`,** an interface with one method, `send`. Which mailer runs is a deployment setting.
2. **Production email goes through a transactional email provider's API,** written as one adapter class when the provider is chosen. The project does not run a mail server.
3. **`FileMailer` is the development and test mailer.** It appends messages to a file. Those messages hold working sign-in links, so the app refuses to start with it when the site is public (https).
4. **No mailer configured means sign-in is off:** `POST /v1/auth/magic-link` answers 503 for every email alike. Everything else starts and serves.
5. **Email is sent only after the database transaction commits** (hard rule 4). A failed send is a 503 for sign-in, and the unsent link is deleted so it doesn't count toward the rider's hourly limit; alerts retry from the outbox (ADR-008 in the register).
6. **A message's text is kept out of its `repr`,** and a send failure logs the error's class only: the text holds a working link and the address is personal data.

## Why

Deliverability is the product: an alert in the spam folder is an alert that didn't happen. Getting mail accepted by Gmail and others needs sender reputation, SPF, DKIM and DMARC alignment, bounce and complaint handling. A provider sells that; one person on one VM can't build it, and a new IP address has no reputation.

The interface keeps that choice out of the code that decides what to send, makes "tests never send email" a property of configuration rather than of discipline, and let the sign-in flow be built and tested before the provider question was answered.

## Alternatives considered

- **Run Postfix on the VM:** no cost per message, and mail from an unknown EC2 address goes to spam or is refused. Outbound port 25 is also restricted on EC2 by default.
- **Call the provider's SDK directly where email is sent:** one less class, and every test of that code then needs the SDK mocked. It would also be a new dependency in the request path of the API.
- **Send from a background queue for sign-in too:** hides provider latency from the request, but the rider would be told "on its way" when the send might fail. Sign-in sends inline after commit; alerts use the outbox because they must survive a crash.

## Consequences

- The provider adapter, its API key in SSM, and the sender-domain DNS records are still to do, and sign-in stays off in production until then.
- A provider outage makes sign-in fail visibly (503). Riders already signed in are unaffected.
- The adapter must add an idempotency key for alerts if the provider supports one (SPEC section 10 lists this as an open check).

## Would change if

- The chosen provider proves unreliable: add a second adapter as failover, behind the same interface.
