"""The sign-in flow (API spec section 5.1; ADR-009 and ADR-010 in the decision register).

Both functions run inside the caller's transaction and send nothing themselves:
`request_link` returns the message to send, and the caller sends it after the transaction
commits. An email is never sent from inside a database transaction (hard rule 4): a slow
provider would hold the transaction open, and a rollback couldn't unsend the email.
"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import Connection

from ghostbus_api.mail import Message
from ghostbus_api.repos import accounts
from ghostbus_api.security.tokens import MalformedToken, hash_token, issue

MAX_LINKS_PER_EMAIL = 3  # per hour (API spec 5.3)
MAX_LINKS_PER_ADDRESS = 10


@dataclass(frozen=True, slots=True)
class SignedIn:
    user_id: uuid.UUID
    session_secret: str = field(repr=False)  # goes into the cookie; never logged


def request_link(
    con: Connection, email: str, request_ip: str | None, *, site_url: str
) -> Message | None:
    """Store a new single-use link for `email` and return the email to send, or None when a
    limit is reached. The caller answers the client identically either way (always 202), and
    this does the same work whether or not the email has an account: it never reads app.users.
    """
    accounts.lock_requester(con, email, request_ip)
    for_email, for_address = accounts.recent_links(con, email, request_ip)
    if for_email >= MAX_LINKS_PER_EMAIL or for_address >= MAX_LINKS_PER_ADDRESS:
        return None
    token = issue()
    accounts.insert_link(con, token.hash, email, request_ip)
    # The token is in the URL fragment: browsers don't send a fragment to any server, so it
    # stays out of access logs and Referer headers. The page reads it and POSTs it (ADR-010).
    link = f"{site_url}/auth/verify#token={token.secret}"
    return Message(
        to=email,
        subject="Your sign-in link for LA Bus Reliability",
        text=(
            "Open this link to sign in to LA Bus Reliability:\n\n"
            f"{link}\n\n"
            f"It works once and expires in {accounts.LINK_MINUTES} minutes. "
            "If you didn't ask for it, ignore this email; nothing happens without the link.\n\n"
            "LA Bus Reliability is not affiliated with LA Metro.\n"
        ),
    )


def verify(con: Connection, token: str) -> SignedIn | None:
    """Trade a link's token for a session. None for a malformed, unknown, used or expired
    token alike: the caller can't tell which, so neither can a client."""
    try:
        token_hash = hash_token(token)
    except MalformedToken:
        return None
    email = accounts.consume_link(con, token_hash)
    if email is None:
        return None
    user_id = accounts.verified_user(con, email)
    session = issue()
    accounts.insert_session(con, session.hash, user_id)
    return SignedIn(user_id=user_id, session_secret=session.secret)
