# Quiz 055 · The sign-in endpoints

**How to take it (optional, ADR-022):** write your answer under each question, then open the model answer to compare. If you want a grade, tell Claude, who logs it in `docs/learning/quiz-log.md`.

---

## 1. What does this do?

```python
def trusted_origin(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    origin = request.headers.get("origin")
    if media_type != "application/json" or origin not in request.app.state.settings.origins:
        raise Problem(403, "Request not allowed from here", ...)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It runs before every request that changes something (asking for a link, verifying, logging out, deleting the account) and refuses it with a 403 unless it is JSON and the browser says it came from a page on our own site. This is the defence against CSRF, where another site makes the rider's browser send a request that carries their cookie. A cross-site form can only send three content types, and JSON isn't one of them; to send JSON a script needs a CORS preflight, which we refuse for other origins. And a page can't forge the `Origin` header: the browser sets it. A missing `Origin` is refused too, not let through.

</details>

## 2. What does this do?

```python
try:
    with state.engine.begin() as con:
        message = signin.request_link(con, body.email, client_address(request), site_url=...)
except OperationalError as error:
    if not isinstance(error.orig, QueryCanceled):
        raise
    message = None
if message is not None:
    state.mailer.send(message)
return JSONResponse(ACCEPTED.model_dump(), status_code=202, headers=NO_STORE)
```

**Your answer:**

>

<details>
<summary>Model answer</summary>

It stores a sign-in link inside a transaction, and only after the `with` block has committed does it send the email. `request_link` returns the message, or nothing when the hourly limit is reached. Either way the answer is the same 202, so a client can't learn whether the email has an account or whether anything was sent. The `except` covers one case: the request waited the whole statement timeout for the per-email lock, which means many requests for the same email are queued. That is treated like a request over the limit rather than a 503.

</details>

## 3. What breaks if…

…`current_user` looked the session up with `engine.connect()` instead of `engine.begin()`?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Signing in and reading `/v1/me` would still work, so nothing would look wrong. But `session_user` also writes: about once an hour it moves `last_seen_at` and pushes the expiry 30 days out. `connect()` never commits, so that update would be rolled back when the connection went back to the pool, and every session would end 30 days after sign-in however often the rider used it. `test_an_active_session_slides_and_the_slide_is_committed` ages a session by 29 days, calls `/v1/me`, then reads the expiry from a different connection, which can only see committed data.

</details>

## 4. What breaks if…

…the emailed link pointed at `GET /v1/auth/verify?token=…` and that GET signed the rider in?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Mail providers and security scanners fetch the links in an email before the person reads it. The scanner's fetch would use up the single-use link, and the rider's own click would get "link not valid". The token would also be in a query string, which web servers and proxies write to their logs. So the link opens a page on the site with the token in the URL fragment (the part after `#`, which a browser never sends to a server), and the page's JavaScript sends it in a POST. A scanner fetches URLs but doesn't run the page and submit the result. The test sends GET and HEAD to the verify URL and checks for a 405, no session, and that the link still works afterwards.

</details>

## 5. How would you change it to…

…keep sign-in working during a deploy where the new API version has a mail provider configured but the old one doesn't?

**Your answer:**

>

<details>
<summary>Model answer</summary>

Nothing in the code needs to change, and that is the point of how it's built. The mailer is chosen at startup from settings, not from the database, so old and new containers can run side by side against the same tables. An old container answers the magic-link request with 503 ("sign-in is not available yet"); a new one stores the link and sends it. A link issued by the new container can be verified by either, because verification only reads `app.magic_link` and needs no mailer. Sessions are rows, so a rider signed in through one container is signed in on the other. The one thing to check is the order of the rollout: set the provider's key in SSM before deploying the version that reads it, or the new container starts without a mailer and sign-in stays off until the next deploy.

</details>
