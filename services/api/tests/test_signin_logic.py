"""The sign-in decisions that need no database (API spec sections 5.1 and 5.3): where the
limits fall, what the email says, and that a malformed token never reaches a query. The
repository is replaced by a recorder; `test_signin.py` runs the same flow on a real Postgres."""

import ipaddress
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from ghostbus_api.mail import FileMailer, Message
from ghostbus_api.security import signin
from ghostbus_api.security.tokens import hash_token
from hypothesis import assume, given
from hypothesis import strategies as st

SITE = "https://labusreliability.example"


class FakeAccounts:
    """Stands in for repos.accounts: fixed counts in, calls recorded."""

    LINK_MINUTES = 15

    def __init__(self, for_email: int = 0, for_address: int = 0, link_email: str | None = None):
        self.counts = (for_email, for_address)
        self.link_email = link_email
        self.calls: list[tuple[Any, ...]] = []
        self.user_id = uuid.uuid4()

    def lock_requester(self, con: object, email: str, ip: str | None) -> None:
        self.calls.append(("lock", email, ip))

    def recent_links(self, con: object, email: str, ip: str | None) -> tuple[int, int]:
        self.calls.append(("count", email, ip))
        return self.counts

    def insert_link(self, con: object, token_hash: bytes, email: str, ip: str | None) -> None:
        self.calls.append(("insert_link", token_hash, email, ip))

    def consume_link(self, con: object, token_hash: bytes) -> str | None:
        self.calls.append(("consume", token_hash))
        return self.link_email

    def verified_user(self, con: object, email: str) -> uuid.UUID:
        self.calls.append(("user", email))
        return self.user_id

    def insert_session(self, con: object, id_hash: bytes, user_id: uuid.UUID) -> None:
        self.calls.append(("insert_session", id_hash, user_id))


def request_link(con: Any, email: str, ip: str | None, *, site_url: str) -> Message | None:
    issued = signin.request_link(con, email, ip, site_url=site_url)
    if issued is None:
        return None
    assert hash_token(issued.message.text.split("#token=")[1].split()[0]) == issued.token_hash
    return issued.message


def use(monkeypatch: pytest.MonkeyPatch, fake: FakeAccounts) -> FakeAccounts:
    monkeypatch.setattr(signin, "accounts", fake)
    return fake


@pytest.mark.parametrize(
    ("for_email", "for_address", "sent"),
    [(0, 0, True), (2, 9, True), (3, 0, False), (0, 10, False), (7, 50, False)],
)
def test_the_limits_fall_at_three_per_email_and_ten_per_address(
    monkeypatch: pytest.MonkeyPatch, for_email: int, for_address: int, sent: bool
) -> None:
    fake = use(monkeypatch, FakeAccounts(for_email, for_address))
    message = request_link(None, "rider@example.com", "203.0.113.7", site_url=SITE)
    assert (message is not None) is sent
    stored = [c for c in fake.calls if c[0] == "insert_link"]
    assert len(stored) == (1 if sent else 0)  # a refused request stores nothing
    # The lock comes before the count: otherwise parallel requests count the same rows.
    assert [c[0] for c in fake.calls[:2]] == ["lock", "count"]


def test_the_email_carries_the_token_whose_hash_was_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = use(monkeypatch, FakeAccounts())
    message = request_link(None, "rider@example.com", None, site_url=SITE)
    assert message is not None
    assert message.to == "rider@example.com"
    prefix = f"{SITE}/auth/verify#token="
    token = message.text.split(prefix)[1].split()[0]
    stored_hash = next(c[1] for c in fake.calls if c[0] == "insert_link")
    assert hash_token(token) == stored_hash
    assert token not in message.subject
    assert "?token=" not in message.text  # a fragment, never a query string (ADR-010)
    assert "expires in 15 minutes" in message.text
    assert "not affiliated with LA Metro" in message.text


@pytest.mark.parametrize("junk", ["", "nope", "A" * 42 + "B", "x" * 5000])
def test_a_malformed_token_never_reaches_the_database(
    monkeypatch: pytest.MonkeyPatch, junk: str
) -> None:
    fake = use(monkeypatch, FakeAccounts(link_email="rider@example.com"))
    assert signin.verify(None, junk) is None  # type: ignore[arg-type]
    assert fake.calls == []


def test_an_unusable_link_creates_neither_user_nor_session(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = use(monkeypatch, FakeAccounts(link_email=None))
    assert signin.verify(None, "A" * 43) is None  # type: ignore[arg-type]
    assert [c[0] for c in fake.calls] == ["consume"]


def test_a_good_link_yields_a_session_whose_secret_is_never_printed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = use(monkeypatch, FakeAccounts(link_email="Rider@Example.com"))
    signed_in = signin.verify(None, "A" * 43)  # type: ignore[arg-type]
    assert signed_in is not None
    assert signed_in.user_id == fake.user_id
    assert [c[0] for c in fake.calls] == ["consume", "user", "insert_session"]
    stored = next(c[1] for c in fake.calls if c[0] == "insert_session")
    assert stored == hash_token(signed_in.session_secret)  # the hash is stored, not the secret
    assert signed_in.session_secret not in repr(signed_in)


def test_the_file_mailer_writes_one_json_line_per_message(tmp_path: Path) -> None:
    mailer = FileMailer(tmp_path / "outbox")
    mailer.send(Message(to="a@example.com", subject="One", text="first\nline"))
    mailer.send(Message(to="b@example.com", subject="Two", text="second"))
    lines = (tmp_path / "outbox" / "messages.jsonl").read_text().splitlines()
    assert [json.loads(line)["to"] for line in lines] == ["a@example.com", "b@example.com"]
    assert json.loads(lines[0])["text"] == "first\nline"


def test_a_message_keeps_its_text_out_of_the_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, FakeAccounts())
    message = request_link(None, "rider@example.com", None, site_url=SITE)
    assert message is not None
    token = message.text.split("#token=")[1].split()[0]
    assert token not in repr(message)
    assert token not in str(message)


@pytest.mark.parametrize(
    ("client", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        (" 203.0.113.7 ", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),  # IPv4 in IPv6 clothing is that IPv4 address
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::"),  # an IPv6 client is its /64
        ("2001:db8:1:2::1", "2001:db8:1:2::"),
        ("2001:db8:1:3::1", "2001:db8:1:3::"),
        (None, None),
        ("", None),
        ("not-an-address", None),
        ("203.0.113.7, 198.51.100.1", None),  # a raw forwarded-for list is not an address
        ("203.0.113.7/24", None),
    ],
)
def test_the_address_a_limit_counts(client: str | None, key: str | None) -> None:
    assert signin.limit_address(client) == key


@given(st.ip_addresses(v=6), st.integers(min_value=0, max_value=2**64 - 1))
def test_every_address_in_one_ipv6_64_shares_a_limit(address: Any, host_bits: int) -> None:
    sibling = type(address)((int(address) >> 64 << 64) | host_bits)
    # IPv4 written as IPv6 is counted as that IPv4 address, not as a /64.
    assume(address.ipv4_mapped is None and sibling.ipv4_mapped is None)
    assert signin.limit_address(str(address)) == signin.limit_address(str(sibling))


@given(st.one_of(st.none(), st.text(max_size=60), st.ip_addresses().map(str)))
def test_any_input_gives_a_plain_address_or_none(client: str | None) -> None:
    """Whatever a header carries, the repository gets a value `inet` accepts, or None."""
    key = signin.limit_address(client)
    if key is not None:
        ipaddress.ip_address(key)  # parses, with no mask and no zone


def test_the_limit_is_keyed_and_stored_by_the_normalized_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = use(monkeypatch, FakeAccounts())
    client = "2001:db8:1:2:aaaa:bbbb:cccc:dddd"
    request_link(None, "rider@example.com", client, site_url=SITE)
    assert {c[-1] for c in fake.calls} == {"2001:db8:1:2::"}  # lock, count and insert agree
