"""Sign-in tokens and session IDs (API spec sections 5.1, 5.2 and 9): random, single-purpose,
stored only as a hash, refused when malformed, and never printed."""

import base64
import hashlib

import pytest
from ghostbus_api.security.tokens import HASH_BYTES, Issued, MalformedToken, hash_token, issue
from hypothesis import given
from hypothesis import strategies as st


def test_an_issued_secret_is_32_random_bytes_and_its_hash_is_what_lookup_computes() -> None:
    issued = issue()
    raw = base64.urlsafe_b64decode(issued.secret + "=")
    assert len(raw) == 32
    assert issued.hash == hashlib.sha256(raw).digest()
    assert len(issued.hash) == HASH_BYTES == 32
    # The round trip the whole flow depends on: email the secret, store the hash, look it up.
    assert hash_token(issued.secret) == issued.hash


def test_issued_secrets_do_not_repeat() -> None:
    assert len({issue().secret for _ in range(1000)}) == 1000


def test_the_secret_stays_out_of_repr_and_str() -> None:
    issued = issue()
    assert issued.secret not in repr(issued)
    assert issued.secret not in str(issued)
    assert issued.secret not in f"{issued!r} {issued}"


URL_SAFE = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
# Arbitrary text almost never has a token's shape, so half the examples are given it: those
# reach the decoder and the canonical-form check (about a quarter of them are accepted).
candidates = st.one_of(
    st.text(max_size=200),
    st.text(alphabet=URL_SAFE, min_size=43, max_size=43),
    st.text(alphabet=URL_SAFE + "=+/ \n", min_size=40, max_size=46),
)


@given(candidates)
def test_any_text_either_hashes_to_32_bytes_or_is_refused(candidate: str) -> None:
    """Whatever a client sends as a token: a 32-byte hash to look up, or MalformedToken.
    Never another exception (a 500), and never a hash of something that isn't 32 bytes."""
    try:
        digest = hash_token(candidate)
    except MalformedToken:
        return
    assert len(digest) == 32
    assert len(base64.urlsafe_b64decode(candidate + "=")) == 32


@given(st.binary(min_size=32, max_size=32))
def test_every_32_byte_secret_in_canonical_form_is_accepted(raw: bytes) -> None:
    secret = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    assert hash_token(secret) == hashlib.sha256(raw).digest()


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "short",
        "A" * 42,  # one character too few
        "A" * 44,  # one too many
        "A" * 43 + "=",  # padding isn't part of the token
        " " + "A" * 42,
        "A" * 42 + "\n",
        "+" * 43,  # standard base64 alphabet, not URL-safe
        "/" * 43,
        "é" * 43,
        "A" * 42 + "B",  # 43 valid characters whose last one carries stray bits
    ],
)
def test_malformed_tokens_are_refused(bad: str) -> None:
    with pytest.raises(MalformedToken):
        hash_token(bad)


def test_one_secret_has_one_spelling() -> None:
    """Two strings must never hash to the same row: the last base64 character of a 32-byte
    value has 2 unused bits, and a lenient decoder would accept 4 spellings of each token."""
    issued = issue()
    accepted = []
    for last in URL_SAFE:
        try:
            if hash_token(issued.secret[:-1] + last) == issued.hash:
                accepted.append(last)
        except MalformedToken:
            pass
    assert accepted == [issued.secret[-1]]


def test_issued_is_immutable() -> None:
    issued = issue()
    with pytest.raises(AttributeError):
        issued.hash = b"x" * 32  # type: ignore[misc]
    assert isinstance(issued, Issued)
