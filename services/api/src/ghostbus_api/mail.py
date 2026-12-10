"""Outgoing email behind one small interface (ADR-018, extended by ADR-032).

The API and the alert worker build a `Message` and hand it to a `Mailer`. Which mailer is a
deployment choice, so no test and no local run can send real email (hard rule 10).
`ResendMailer` is the production one; `FileMailer` is for development and tests, and the app
refuses to start with it when the site is public.

A mailer makes one attempt per `send`. Retrying is the caller's job, because the two callers
differ: a sign-in request fails with a 503, an alert follows the outbox's retry schedule. The
exceptions say which kind of failure it was.
"""

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

import httpx

RESEND_URL = "https://api.resend.com/emails"
# Resend answers 403 to a request without a User-Agent.
USER_AGENT = "la-bus-reliability-api"
# Bounded, because a sign-in request holds a worker thread while it waits (ADR-013). httpx
# applies a timeout to each phase, not to the whole request: 5 s to connect, then 10 s each to
# send and to wait for the answer, so about 25 s at the very worst.
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
# Resend's limit for an idempotency key.
MAX_KEY_LENGTH = 256
# Returned when the provider accepted a message but its answer named no id.
UNKNOWN_ID = "unknown"

# Refusals worth another attempt later: timeouts, conflicts with a request still running,
# rate and quota limits. Every 5xx is too.
_RETRY_STATUSES = frozenset({408, 409, 429})
_QUOTA_CODES = frozenset({"daily_quota_exceeded", "monthly_quota_exceeded"})
# The same idempotency key with a different body. Retrying can't succeed (ADR-032 decision 5).
_NEVER_RETRY_CODES = frozenset({"invalid_idempotent_request"})


@dataclass(frozen=True, slots=True)
class Message:
    to: str
    subject: str
    # A sign-in email's text holds a working link, so the body stays out of the repr: a log
    # line or a traceback that prints a Message must not hand out a login.
    text: str = field(repr=False)
    html: str | None = field(default=None, repr=False)
    # Alerts pass their outbox dedupe key, so a retry the provider already accepted isn't sent
    # twice. Sign-in links pass none: asking again should send a new email (ADR-032).
    idempotency_key: str | None = None


class MailError(Exception):
    """A send that didn't happen. Carries the HTTP status (0 when there was no answer) and the
    provider's error code, and nothing else: a provider's message can quote the recipient, and
    the request holds a sign-in link (ADR-018 decision 6)."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"email not sent: status {status}, {code}")
        self.status = status
        self.code = code


class MailTemporaryError(MailError):
    """Worth trying again later: no answer, a 5xx, a rate limit, a request still in flight."""


class MailQuotaError(MailTemporaryError):
    """The account's daily or monthly quota is used up. Retried like any temporary failure,
    and also an ops alert: the plan is too small (ADR-032 decision 6)."""


class MailPermanentError(MailError):
    """Trying again can't help: a refused address, a rejected key, a reused idempotency key
    with a different body."""


class Mailer(Protocol):
    def send(self, message: Message) -> str:
        """Send once. Returns the provider's id for the message; raises MailError."""
        ...


class FileMailer:
    """Appends each message as one JSON line to `<directory>/messages.jsonl`. For development
    and tests: it holds sign-in links in the clear, so it must never be the production mailer."""

    def __init__(self, directory: Path) -> None:
        self._path = directory / "messages.jsonl"
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o700)  # mkdir's mode is ignored for a directory that already exists

    def send(self, message: Message) -> str:
        with self._path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(asdict(message), ensure_ascii=False) + "\n")
        return f"file-{uuid.uuid4().hex}"


def _code(response: httpx.Response) -> str:
    """The provider's error name, reduced to a short identifier. It goes into logs, so nothing
    but letters, digits and underscores survives, whatever the body held."""
    try:
        name = response.json().get("name")
    except (ValueError, AttributeError):
        return "unreadable_response"
    if not isinstance(name, str):
        return "unnamed_error"
    return re.sub(r"[^a-z0-9_]", "", name.lower())[:60] or "unnamed_error"


class ResendMailer:
    """Sends through Resend's HTTP API (ADR-032): one JSON POST per message, no SDK."""

    def __init__(
        self, api_key: str, sender: str, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._sender = sender
        # The key lives only in the client's headers; this class has no attribute holding it
        # and no generated repr.
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT},
            timeout=TIMEOUT,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def send(self, message: Message) -> str:
        body = {
            "from": self._sender,
            "to": [message.to],
            "subject": message.subject,
            "text": message.text,
        }
        if message.html is not None:
            body["html"] = message.html
        headers = {}
        if message.idempotency_key is not None:
            key = message.idempotency_key
            if not key.isascii() or not 0 < len(key) <= MAX_KEY_LENGTH:
                raise MailPermanentError(0, "invalid_idempotency_key")
            headers["Idempotency-Key"] = key
        # Only the failure's class name leaves the except block, and the error is raised after
        # it: the original exception holds the request (the address, the link, the key), and
        # raising inside the block would keep it attached as the new error's context.
        failed: MailError | None = None
        try:
            response = self._client.post(RESEND_URL, json=body, headers=headers)
        except httpx.HTTPError as error:
            failed = MailTemporaryError(0, type(error).__name__)
        except Exception as error:
            failed = MailPermanentError(0, type(error).__name__)
        if failed is not None:
            raise failed
        if response.is_success:
            return self._message_id(response)
        raise self._refusal(response)

    @staticmethod
    def _message_id(response: httpx.Response) -> str:
        try:
            message_id = response.json()["id"]
        except (ValueError, KeyError, TypeError):
            message_id = None
        if not isinstance(message_id, str) or not message_id:
            # A 2xx is the provider accepting the message. Calling it a failure would withdraw
            # a sign-in link that is on its way, and an alert's retry would replay this same
            # answer until the row went dead. So it counts as sent, with a placeholder id.
            return UNKNOWN_ID
        return message_id

    @staticmethod
    def _refusal(response: httpx.Response) -> MailError:
        status, code = response.status_code, _code(response)
        if code in _QUOTA_CODES:
            return MailQuotaError(status, code)
        if code in _NEVER_RETRY_CODES:
            return MailPermanentError(status, code)
        if status in _RETRY_STATUSES or status >= 500:
            return MailTemporaryError(status, code)
        return MailPermanentError(status, code)
