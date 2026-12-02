"""The sign-in flow against a real Postgres (API spec sections 5.1 to 5.3 and 9): a link works
once, for 15 minutes; limits hold; sessions slide and end; deleting an account removes
everything; and nothing the database stores can be presented as a login."""

import base64
import hashlib
import json
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from ghostbus_api.mail import FileMailer, Message
from ghostbus_api.migrations import downgrade_to_base, upgrade_to_head
from ghostbus_api.repos import accounts
from ghostbus_api.security import signin
from ghostbus_api.security.tokens import hash_token
from sqlalchemy import Engine, text

pytestmark = pytest.mark.integration

SITE = "https://labusreliability.example"
EMAIL = "Rider@Example.com"
IP = "203.0.113.7"


@pytest.fixture
def db(empty_db: Engine, database_url: str) -> Iterator[Engine]:
    upgrade_to_head(database_url)
    yield empty_db
    downgrade_to_base(database_url)


def request(db: Engine, email: str = EMAIL, ip: str | None = IP) -> Message | None:
    with db.begin() as con:
        return signin.request_link(con, email, ip, site_url=SITE)


def token_in(message: Message) -> str:
    return message.text.split("#token=")[1].split()[0]


def verify(db: Engine, token: str) -> signin.SignedIn | None:
    with db.begin() as con:
        return signin.verify(con, token)


TIMES = {
    "magic_link": ("created_at", "expires_at"),
    "session": ("created_at", "last_seen_at", "expires_at"),
}


def age(db: Engine, table: str, by: timedelta) -> None:
    """Make every row of the table `by` older, instead of waiting. The code under test always
    reads the database's clock, so moving the stored times is the honest way to simulate
    elapsed time; all of a row's times move together, as they would have."""
    moved = ", ".join(f"{c} = {c} - :by" for c in TIMES[table])
    with db.begin() as con:
        con.execute(text(f"UPDATE app.{table} SET {moved}"), {"by": by})


def count(db: Engine, table: str) -> int:
    with db.connect() as con:
        return int(con.execute(text(f"SELECT count(*) FROM app.{table}")).scalar_one())


def test_a_link_signs_in_once_and_creates_the_account_then(db: Engine) -> None:
    message = request(db)
    assert message is not None
    assert message.to == EMAIL
    assert count(db, "users") == 0  # requesting creates no account
    assert f"{SITE}/auth/verify#token=" in message.text  # a fragment: never sent to a server
    assert "not affiliated with LA Metro" in message.text

    signed_in = verify(db, token_in(message))
    assert signed_in is not None
    assert count(db, "users") == 1
    assert verify(db, token_in(message)) is None  # single use
    assert count(db, "session") == 1

    with db.connect() as con:
        user = accounts.session_user(con, hash_token(signed_in.session_secret))
    assert user is not None
    assert user.id == signed_in.user_id
    assert user.email == EMAIL


def test_the_database_holds_only_hashes(db: Engine) -> None:
    message = request(db)
    assert message is not None
    token = token_in(message)
    signed_in = verify(db, token)
    assert signed_in is not None
    with db.connect() as con:
        link = con.execute(text("SELECT token_hash FROM app.magic_link")).scalar_one()
        session = con.execute(text("SELECT id_hash FROM app.session")).scalar_one()
    raw_token = base64.urlsafe_b64decode(token + "=")
    assert bytes(link) == hashlib.sha256(raw_token).digest() != raw_token
    assert bytes(session) == hash_token(signed_in.session_secret)
    # The stored hash itself is not a credential.
    with db.connect() as con:
        assert accounts.session_user(con, hashlib.sha256(bytes(session)).digest()) is None


def test_signing_in_again_reuses_the_account_whatever_the_letter_case(db: Engine) -> None:
    first = request(db, "Rider@Example.com")
    second = request(db, "rider@example.COM")
    assert first is not None
    assert second is not None
    a, b = verify(db, token_in(first)), verify(db, token_in(second))
    assert a is not None
    assert b is not None
    assert a.user_id == b.user_id
    assert count(db, "users") == 1
    assert count(db, "session") == 2  # two devices


def test_an_expired_link_does_not_sign_in(db: Engine) -> None:
    message = request(db)
    assert message is not None
    age(db, "magic_link", timedelta(minutes=15, seconds=1))
    assert verify(db, token_in(message)) is None
    assert count(db, "users") == 0


@pytest.mark.parametrize("junk", ["", "not-a-token", "A" * 43, "A" * 42 + "B", "x" * 500])
def test_unknown_and_malformed_tokens_are_refused_the_same_way(db: Engine, junk: str) -> None:
    request(db)
    assert verify(db, junk) is None
    assert count(db, "users") == 0


def test_two_simultaneous_verifications_yield_one_session(db: Engine) -> None:
    """A double click, or a scanner racing the rider: the link is consumed by exactly one."""
    message = request(db)
    assert message is not None
    token = token_in(message)
    barrier = threading.Barrier(8)
    results: list[signin.SignedIn | None] = []

    def attempt() -> None:
        barrier.wait()
        results.append(verify(db, token))

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len([r for r in results if r is not None]) == 1
    assert count(db, "session") == 1


def test_the_fourth_request_for_an_email_in_an_hour_sends_nothing(db: Engine) -> None:
    for n in range(3):
        assert request(db, ip=f"203.0.113.{n}") is not None
    assert request(db, "RIDER@example.com", ip="203.0.113.99") is None  # same email, any case
    assert count(db, "magic_link") == 3  # the refused request stores nothing either
    age(db, "magic_link", timedelta(hours=1, seconds=1))
    assert request(db) is not None  # an hour later it works again


def test_the_eleventh_request_from_an_address_in_an_hour_sends_nothing(db: Engine) -> None:
    for n in range(10):
        assert request(db, f"rider{n}@example.com") is not None
    assert request(db, "another@example.com") is None
    assert request(db, "another@example.com", ip="198.51.100.1") is not None  # other address


def test_a_request_without_a_known_address_is_limited_by_email_only(db: Engine) -> None:
    for n in range(12):
        assert request(db, f"rider{n}@example.com", ip=None) is not None


def test_a_session_slides_at_most_once_an_hour_and_ends_after_30_idle_days(db: Engine) -> None:
    message = request(db)
    assert message is not None
    signed_in = verify(db, token_in(message))
    assert signed_in is not None
    id_hash = hash_token(signed_in.session_secret)

    def seen() -> tuple[datetime, datetime]:
        with db.connect() as con:
            row = con.execute(text("SELECT last_seen_at, expires_at FROM app.session")).one()
        return row[0], row[1]

    start = seen()
    with db.begin() as con:
        assert accounts.session_user(con, id_hash) is not None
    assert seen() == start  # used again within the hour: no write

    age(db, "session", timedelta(hours=2))
    before = seen()
    with db.begin() as con:
        assert accounts.session_user(con, id_hash) is not None
    after = seen()
    assert after[0] > before[0]
    assert after[1] > before[1]
    with db.connect() as con:
        left = con.execute(text("SELECT expires_at - now() FROM app.session")).scalar_one()
    assert timedelta(days=29, hours=23) < left <= timedelta(days=30)

    age(db, "session", timedelta(days=30, seconds=1))
    with db.begin() as con:
        assert accounts.session_user(con, id_hash) is None  # expired, and not revived


def test_logout_ends_only_that_session(db: Engine) -> None:
    sessions = []
    for _ in range(2):
        message = request(db)
        assert message is not None
        sessions.append(verify(db, token_in(message)))
    one, two = sessions
    assert one is not None
    assert two is not None
    with db.begin() as con:
        accounts.delete_session(con, hash_token(one.session_secret))
        accounts.delete_session(con, hash_token(one.session_secret))  # twice is harmless
    with db.connect() as con:
        assert accounts.session_user(con, hash_token(one.session_secret)) is None
        assert accounts.session_user(con, hash_token(two.session_secret)) is not None


def test_deleting_an_account_removes_every_trace_of_the_email(db: Engine) -> None:
    for email in (EMAIL, "other@example.com"):
        message = request(db, email)
        assert message is not None
        assert verify(db, token_in(message)) is not None
    assert request(db, EMAIL.upper()) is not None  # an unused link in another letter case
    with db.connect() as con:
        user_id = con.execute(
            text("SELECT id FROM app.users WHERE email = :e"), {"e": EMAIL}
        ).scalar_one()
    with db.begin() as con:
        accounts.delete_user(con, user_id)
        accounts.delete_user(con, user_id)  # twice is harmless
    with db.connect() as con:
        emails = set(con.execute(text("SELECT email::text FROM app.users")).scalars())
        links = set(con.execute(text("SELECT lower(email::text) FROM app.magic_link")).scalars())
    assert emails == {"other@example.com"}
    assert links == {"other@example.com"}
    assert count(db, "session") == 1


def test_the_purge_keeps_what_the_limits_and_riders_still_need(db: Engine) -> None:
    used, fresh = request(db, "used@example.com"), request(db, "fresh@example.com")
    old = request(db, "old@example.com")
    assert used is not None
    assert fresh is not None
    assert old is not None
    signed_in = verify(db, token_in(used))
    assert signed_in is not None
    with db.begin() as con:
        con.execute(
            text(
                "UPDATE app.magic_link SET created_at = created_at - interval '2 hours',"
                " expires_at = expires_at - interval '2 hours' WHERE email = 'old@example.com'"
            )
        )
        removed = accounts.purge(con)
    assert removed == (1, 0)  # only the link that is both expired and older than the hour
    # The consumed link is under an hour old: it still counts toward its email's limit.
    assert count(db, "magic_link") == 2
    age(db, "session", timedelta(days=31))
    with db.begin() as con:
        assert accounts.purge(con) == (0, 1)
        assert accounts.purge(con) == (0, 0)  # twice is harmless


def test_the_file_mailer_writes_one_json_line_per_message(tmp_path: Path) -> None:
    mailer = FileMailer(tmp_path / "outbox")
    mailer.send(Message(to="a@example.com", subject="One", text="first\nline"))
    mailer.send(Message(to="b@example.com", subject="Two", text="second"))
    lines = (tmp_path / "outbox" / "messages.jsonl").read_text().splitlines()
    assert [json.loads(line)["to"] for line in lines] == ["a@example.com", "b@example.com"]
    assert json.loads(lines[0])["text"] == "first\nline"
