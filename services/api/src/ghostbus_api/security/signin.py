"""The sign-in flow (API spec section 5.1; ADR-009 and ADR-010 in the decision register).

Both functions run inside the caller's transaction and send nothing themselves:
`request_link` returns the message to send, and the caller sends it after the transaction
commits. An email is never sent from inside a database transaction (hard rule 4): a slow
provider would hold the transaction open, and a rollback couldn't unsend the email.
"""

import ipaddress
import uuid
from dataclasses import dataclass, field

from sqlalchemy import Connection

from ghostbus_api.mail import Message
from ghostbus_api.repos import accounts
from ghostbus_api.security.tokens import MalformedToken, hash_token, issue

MAX_LINKS_PER_EMAIL = 3  # per hour (API spec 5.3)
MAX_LINKS_PER_ADDRESS = 10


@dataclass(frozen=True, slots=True)
class LinkIssued:
    message: Message  # for the caller to send after the transaction commits
    token_hash: bytes  # identifies the stored link, to withdraw it if the send fails


@dataclass(frozen=True, slots=True)
class SignedIn:
    user_id: uuid.UUID
    session_secret: str = field(repr=False)  # goes into the cookie; never logged


def limit_address(client_ip: str | None) -> str | None:
    """The address the per-address limit counts for a client, or None if there isn't a usable
    one (the per-email limit still applies).

    An IPv4 address is itself. An IPv6 client is its /64 network: a home or phone connection
    is handed a whole /64, so counting single IPv6 addresses would give one client 2^64 tries.
    An IPv4 address written in IPv6 form (::ffff:a.b.c.d) counts as that IPv4 address.
    """
    if client_ip is None:
        return None
    try:
        address = ipaddress.ip_address(client_ip.strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((address, 64), strict=False).network_address)
    return str(address)


def request_link(
    con: Connection, email: str, request_ip: str | None, *, site_url: str
) -> LinkIssued | None:
    """Store a new single-use link for `email` and return the email to send, or None when a
    limit is reached. The caller answers the client identically either way (always 202), and
    this does the same work whether or not the email has an account: it never reads app.users.
    """
    address = limit_address(request_ip)
    accounts.lock_requester(con, email, address)
    for_email, for_address = accounts.recent_links(con, email, address)
    if for_email >= MAX_LINKS_PER_EMAIL or for_address >= MAX_LINKS_PER_ADDRESS:
        return None
    token = issue()
    # What is stored is the limit's key (an IPv4 address or an IPv6 /64), not more.
    accounts.insert_link(con, token.hash, email, address)
    # The token is in the URL fragment: browsers don't send a fragment to any server, so it
    # stays out of access logs and Referer headers. The page reads it and POSTs it (ADR-010).
    link = f"{site_url}/auth/verify#token={token.secret}"
    message = Message(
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
    return LinkIssued(message=message, token_hash=token.hash)


def withdraw_link(con: Connection, token_hash: bytes) -> None:
    """Remove a link whose email could not be sent. Nobody holds its token, and left in place
    it would count toward the hourly limit: three failed sends would turn the rider's next
    try into a 202 that sends nothing."""
    accounts.delete_link(con, token_hash)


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
