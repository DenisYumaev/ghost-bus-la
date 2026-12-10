"""Sign-in endpoints (API spec sections 4.2 and 5; ADR-009, ADR-010, ADR-018).

No SQL and no rules here: `security/signin.py` decides, `repos/accounts.py` queries. What this
layer owns is what only HTTP can do: the cookie, the status codes, and the order of
"commit, then send the email".
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from psycopg.errors import QueryCanceled
from sqlalchemy.exc import OperationalError

from ghostbus_api.deps import (
    client_address,
    current_user,
    once_more_on_deadlock,
    session_cookie_name,
    session_hash,
    trusted_origin,
)
from ghostbus_api.mail import MailError, MailPermanentError, MailQuotaError
from ghostbus_api.problems import Problem, ProblemDocument
from ghostbus_api.repos import accounts
from ghostbus_api.schemas.auth import LinkRequest, LinkRequested, Me, VerifyRequest
from ghostbus_api.security import signin
from ghostbus_api.security.tokens import well_formed

log = logging.getLogger("ghostbus_api")
router = APIRouter(prefix="/v1", tags=["account"])

# The browser may keep the cookie this long (400 days is the most browsers honor). It is only
# a holder: the server ends a session 30 days after its last use, whatever the cookie says, so
# a sliding session never needs the cookie re-sent.
COOKIE_MAX_AGE_S = 400 * 24 * 3600
NO_STORE = {"Cache-Control": "no-store"}  # API spec section 3: nothing here is cacheable
ACCEPTED = LinkRequested(detail="If that address can receive email, a sign-in link is on its way.")
ERRORS = {
    400: "The link was used, has expired, or was never issued. The answer doesn't say which.",
    401: "No valid session cookie.",
    403: "Not JSON, or not sent by a page on the site (the Origin header is checked).",
    422: "The body is missing a field or the email can't be an address; `errors` lists each one.",
    500: "Unexpected error. Quote `request_id` when reporting it.",
    503: "The database is unreachable, or the sign-in email could not be sent.",
}


def errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {s: {"model": ProblemDocument, "description": ERRORS[s]} for s in (*statuses, 500, 503)}


def _cookie(request: Request) -> dict[str, Any]:
    """The attributes that identify the cookie. Clearing it must repeat them exactly."""
    return {
        "key": session_cookie_name(request), "path": "/",
        "domain": request.app.state.settings.cookie_domain,
        "secure": True, "httponly": True, "samesite": "lax",
    }  # fmt: skip


def _signed_out(request: Request) -> Response:
    response = Response(status_code=204, headers=NO_STORE)
    response.delete_cookie(**_cookie(request))
    return response


@router.post(
    "/auth/magic-link",
    status_code=202,
    response_model=LinkRequested,
    responses=errors(403, 422),
    dependencies=[Depends(trusted_origin)],
    summary="Email a sign-in link",
    description=(
        "Always answers 202 with the same body, whether or not the email has an account and "
        "whether or not a link was sent: at most 3 links an hour go to one email and 10 to one "
        "client address, and requests over a limit are answered the same way and send nothing. "
        "The link works once and expires after 15 minutes."
    ),
)
def request_link(request: Request, body: LinkRequest) -> Response:
    state = request.app.state
    if state.mailer is None:
        # No email provider is configured. Said plainly, for every email alike, rather than a
        # 202 promising a message that can't arrive.
        raise Problem(503, "Sign-in is not available yet", "Email sending isn't set up.")
    try:
        with state.engine.begin() as con:
            issued = signin.request_link(
                con, body.email, client_address(request), site_url=state.settings.site_url
            )
    except OperationalError as error:
        if not isinstance(error.orig, QueryCanceled):
            raise
        # It waited the whole statement timeout behind other requests for the same email or
        # address. That is a flood, so it is refused exactly like a request over the limit.
        issued = None
    # The transaction has committed. Only now is the email sent (hard rule 4).
    if issued is not None:
        try:
            state.mailer.send(issued.message)
        except Exception as error:
            # The class only: the message holds a working link and the rider's address. A
            # MailError adds the provider's status and error code, which carry neither.
            reason = str(error) if isinstance(error, MailError) else type(error).__name__
            # A used-up quota, or a key or sender the provider rejects (401, 403), fails every
            # sign-in until someone acts: an error, not a warning (ADR-032 decision 6).
            every_rider = isinstance(error, MailQuotaError) or (
                isinstance(error, MailPermanentError) and error.status in (401, 403)
            )
            level = logging.ERROR if every_rider else logging.WARNING
            log.log(
                level, "sign-in email not sent, request %s: %s",
                request.state.request_id, reason,
            )  # fmt: skip
            # The unsent link is removed, so failed sends don't use up the rider's hourly limit.
            with state.engine.begin() as con:
                signin.withdraw_link(con, issued.token_hash)
            raise Problem(
                503, "The sign-in email could not be sent", "Try again in a few minutes."
            ) from None
    return JSONResponse(ACCEPTED.model_dump(), status_code=202, headers=NO_STORE)


@router.post(
    "/auth/verify",
    status_code=204,
    responses=errors(400, 403, 422),
    dependencies=[Depends(trusted_origin)],
    summary="Trade a link's token for a session",
    description=(
        "The page the emailed link opens reads the token from the URL fragment and posts it "
        "here. On success the session cookie is set (HttpOnly, Secure, SameSite=Lax) and the "
        "account is created if this is the first sign-in. Only a POST signs anyone in: a mail "
        "scanner that fetches the link uses nothing up."
    ),
)
def verify(request: Request, body: VerifyRequest) -> Response:
    engine = request.app.state.engine

    def attempt() -> signin.SignedIn | None:
        with engine.begin() as con:
            return signin.verify(con, body.token)

    # A token that can't be one of ours is refused before a connection is even taken from the
    # pool; `signin.verify` checks again and answers the same.
    signed_in = once_more_on_deadlock(attempt) if well_formed(body.token) else None
    if signed_in is None:
        raise Problem(
            400, "Sign-in link not valid",
            "It may have been used already or have expired. Ask for a new one.",
        )  # fmt: skip
    response = Response(status_code=204, headers=NO_STORE)
    response.set_cookie(
        value=signed_in.session_secret, max_age=COOKIE_MAX_AGE_S, **_cookie(request)
    )
    return response


@router.post(
    "/auth/logout",
    status_code=204,
    responses=errors(403),
    dependencies=[Depends(trusted_origin)],
    summary="End this session",
    description=(
        "Deletes the session on the server and clears the cookie. Answers 204 with or without "
        "a session, so it is safe to repeat."
    ),
)
def logout(request: Request) -> Response:
    id_hash = session_hash(request)
    if id_hash is not None:
        with request.app.state.engine.begin() as con:
            accounts.delete_session(con, id_hash)
    return _signed_out(request)


@router.get(
    "/me",
    response_model=Me,
    responses=errors(401),
    summary="The signed-in rider",
    description="The account behind the session cookie. Never cached.",
)
def me(user: Annotated[accounts.User, Depends(current_user)]) -> Response:
    return JSONResponse(Me(email=user.email).model_dump(), headers=NO_STORE)


@router.delete(
    "/me",
    status_code=204,
    responses=errors(401, 403),
    dependencies=[Depends(trusted_origin)],
    summary="Delete the account",
    description=(
        "Deletes the account and everything stored for it, at once and for good: every "
        "session on every device, and any unused sign-in links for its email."
    ),
)
def delete_me(request: Request, user: Annotated[accounts.User, Depends(current_user)]) -> Response:
    engine = request.app.state.engine

    def attempt() -> None:
        with engine.begin() as con:
            accounts.delete_user(con, user.id)

    once_more_on_deadlock(attempt)
    return _signed_out(request)
