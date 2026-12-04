"""Sign-in tokens and session IDs (API spec sections 5.1 and 5.2; ADR-009 in the register).

Both are the same thing: 32 random bytes handed to the rider once (in an emailed link, or in a
cookie) and stored only as a SHA-256 hash. A stolen database then holds nothing a thief can
present: turning a hash back into its secret means guessing 256 random bits.

Why plain SHA-256 and not a password hash such as argon2: slow hashes exist to make guessing
*human-chosen* secrets expensive. These secrets are random, so there is nothing to guess, and
the hash runs on every authenticated request.

Lookup is by the hash as a primary key, which is also what makes it safe against timing
attacks: the database compares hashes, and learning how many leading bytes of a *hash* matched
tells an attacker nothing about which secret produces it.
"""

import base64
import hashlib
import re
import secrets
from dataclasses import dataclass, field

SECRET_BYTES = 32
HASH_BYTES = 32
# 32 bytes in URL-safe base64 without padding: always 43 characters.
_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")


class MalformedToken(ValueError):
    """The text can't be a token we issued. Callers answer exactly as for an unknown token."""


@dataclass(frozen=True, slots=True)
class Issued:
    """A new secret and the hash to store. The secret is left out of the repr so it can't
    reach a log line or a traceback by accident."""

    secret: str = field(repr=False)
    hash: bytes


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def issue() -> Issued:
    raw = secrets.token_bytes(SECRET_BYTES)
    return Issued(secret=_encode(raw), hash=hashlib.sha256(raw).digest())


def hash_token(candidate: str) -> bytes:
    """The hash to look up for a secret a client presented, or MalformedToken.

    Only the one canonical spelling is accepted. 43 characters carry 258 bits and the secret
    is 256, so the last character has 2 unused bits. Python's decoder ignores them, so without
    the re-encoding check 4 different strings would all open the same session.
    """
    if not _SHAPE.fullmatch(candidate):  # fullmatch: a trailing newline doesn't slip through
        raise MalformedToken("not a token")
    raw = base64.urlsafe_b64decode(candidate + "=")
    if _encode(raw) != candidate:
        raise MalformedToken("not a token")
    return hashlib.sha256(raw).digest()


def well_formed(candidate: str) -> bool:
    """Whether the text could be a token we issued. Says nothing about whether it exists."""
    try:
        hash_token(candidate)
    except MalformedToken:
        return False
    return True
