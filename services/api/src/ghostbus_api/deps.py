"""What the session-protected and state-changing routes share (API spec sections 5.2, 5.3):
the origin check, the current user, and the retry for a deadlock victim."""

from collections.abc import Callable

from fastapi import Request
from psycopg.errors import DeadlockDetected
from sqlalchemy.exc import OperationalError

from ghostbus_api.problems import Problem
from ghostbus_api.repos import accounts
from ghostbus_api.security.tokens import MalformedToken, hash_token


def session_cookie_name(request: Request) -> str:
    """`__Host-session` for a host-only cookie. A browser accepts a `__Host-` cookie only over
    https, with Path=/ and no Domain, so a page on a sibling subdomain can't plant a session
    cookie that this API would read. With a configured parent domain the prefix isn't allowed,
    and the name is plain `session`."""
    return "session" if request.app.state.settings.cookie_domain else "__Host-session"


def trusted_origin(request: Request) -> None:
    """Every state-changing request must be JSON sent by a page on an allowed origin, or it is
    a 403 (API spec 5.3). This is the CSRF defence. A form on another site can make a browser
    send our cookie, but it can't set `Content-Type: application/json` without a CORS
    preflight, which we refuse, and it can't forge `Origin` at all. Both are required: a
    missing Origin is refused, not waved through."""
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    origin = request.headers.get("origin")
    if media_type != "application/json" or origin not in request.app.state.settings.origins:
        raise Problem(
            403, "Request not allowed from here",
            "State-changing requests must be JSON sent by the LA Bus Reliability site.",
        )  # fmt: skip


def session_hash(request: Request) -> bytes | None:
    """The hash of the session cookie's secret, or None if there is no well-formed cookie.
    Nothing reaches the database for a cookie that can't be one of ours."""
    try:
        return hash_token(request.cookies.get(session_cookie_name(request)) or "")
    except MalformedToken:
        return None


def current_user(request: Request) -> accounts.User:
    """The signed-in user, or a 401. Runs in a committing transaction: `session_user` slides
    the session's expiry about once an hour, and on a connection that never commits that write
    would be rolled back."""
    id_hash = session_hash(request)
    user = None
    if id_hash is not None:
        with request.app.state.engine.begin() as con:
            user = accounts.session_user(con, id_hash)
    if user is None:
        raise Problem(401, "Not signed in", "Sign in again to continue.")
    return user


def client_address(request: Request) -> str | None:
    """The rider's address, for the per-address sign-in limit. In production uvicorn runs with
    --proxy-headers behind Caddy, which overwrites X-Forwarded-For with the address it
    accepted the connection from, so this is the client and not the proxy, and a client can't
    choose it by sending the header itself."""
    return request.client.host if request.client else None


def once_more_on_deadlock[T](work: Callable[[], T]) -> T:
    """Run `work` (one whole transaction), and once more if PostgreSQL aborted it as a deadlock
    victim. Verifying a link and deleting the same account lock the link row and the user row
    in opposite orders; when they collide, one is aborted with nothing written, so running it
    again is safe. A second deadlock is left to the 503 handler."""
    try:
        return work()
    except OperationalError as error:
        if not isinstance(error.orig, DeadlockDetected):
            raise
    return work()
