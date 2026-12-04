"""The sign-in flow against a real Postgres (API spec sections 5.1 to 5.3 and 9): a link works
once, for 15 minutes; limits hold; sessions slide and end; deleting an account removes
everything; and nothing the database stores can be presented as a login."""

import base64
import hashlib
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any, cast

import pytest
from ghostbus_api.mail import Message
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
        issued = signin.request_link(con, email, ip, site_url=SITE)
    return issued.message if issued else None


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
    with db.connect() as con:
        stored = con.execute(text("SELECT email::text FROM app.users")).scalar_one()
    assert stored == "Rider@Example.com"  # the first sign-in's spelling is kept
    assert count(db, "session") == 2  # two devices


def test_a_link_still_works_one_second_before_it_expires(db: Engine) -> None:
    """With the expired case below, this pins the lifetime to 15 minutes: a lifetime in the
    wrong unit (15 seconds, 15 hours) fails one of the two."""
    message = request(db)
    assert message is not None
    age(db, "magic_link", timedelta(minutes=14, seconds=59))
    assert verify(db, token_in(message)) is not None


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


def blocked_then[T](db: Engine, work: Callable[[], T], release: Callable[[], None]) -> T:
    """Run `work` in a thread while another transaction holds what it needs. Assert it is
    really waiting on a lock (not merely slow), then `release` and return its result. An
    exception in the thread is re-raised here, not lost."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["result"] = work()
        except BaseException as error:
            box["error"] = error

    thread = threading.Thread(target=run)
    thread.start()
    waiting = 0
    for _ in range(200):  # up to 10 s for the thread to reach the lock
        with db.connect() as con:
            waiting = con.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
        if waiting or not thread.is_alive():
            break
        time.sleep(0.05)
    still_running = thread.is_alive()
    release()
    thread.join(timeout=30)
    assert not thread.is_alive()
    if "error" in box:
        raise box["error"]
    assert waiting == 1, "the second transaction never waited: the race isn't being tested"
    assert still_running
    return cast(T, box["result"])


def test_a_second_verification_waits_for_the_first_and_then_fails(db: Engine) -> None:
    """A double click, or a scanner racing the rider. The first attempt has consumed the link
    but not committed; the second must wait on that row, then find the link used."""
    message = request(db)
    assert message is not None
    token = token_in(message)
    first = db.connect()
    try:
        assert accounts.consume_link(first, hash_token(token)) == EMAIL
        second = blocked_then(db, lambda: verify(db, token), first.commit)
    finally:
        first.close()
    assert second is None
    assert count(db, "session") == 0  # the first attempt here stopped after consuming


def test_if_the_first_verification_rolls_back_the_second_succeeds(db: Engine) -> None:
    """The link isn't burned by an attempt that failed before committing."""
    message = request(db)
    assert message is not None
    token = token_in(message)
    first = db.connect()
    try:
        assert accounts.consume_link(first, hash_token(token)) == EMAIL
        second = blocked_then(db, lambda: verify(db, token), first.rollback)
    finally:
        first.close()
    assert second is not None
    assert count(db, "session") == 1


def test_parallel_requests_for_one_email_cannot_both_take_the_last_slot(db: Engine) -> None:
    """Two requests arrive together with one slot left. Without the advisory lock both would
    count 2, and both would insert. The second is in another letter case and from another
    address, so only the email lock connects them."""
    for n in range(2):
        assert request(db, ip=f"203.0.113.{n}") is not None
    first = db.connect()
    try:
        third = signin.request_link(first, EMAIL, "203.0.113.50", site_url=SITE)
        assert third is not None
        fourth = blocked_then(db, lambda: request(db, EMAIL.upper(), "198.51.100.9"), first.commit)
    finally:
        first.close()
    assert fourth is None
    assert count(db, "magic_link") == 3


def test_parallel_requests_from_one_address_cannot_both_take_the_last_slot(db: Engine) -> None:
    for n in range(9):
        assert request(db, f"rider{n}@example.com") is not None
    first = db.connect()
    try:
        tenth = signin.request_link(first, "tenth@example.com", IP, site_url=SITE)
        assert tenth is not None
        eleventh = blocked_then(db, lambda: request(db, "eleventh@example.com"), first.commit)
    finally:
        first.close()
    assert eleventh is None
    assert count(db, "magic_link") == 10


def test_every_address_in_an_ipv6_64_shares_the_limit(db: Engine) -> None:
    for n in range(10):
        assert request(db, f"rider{n}@example.com", ip=f"2001:db8:1:2::{n + 1:x}") is not None
    assert request(db, "another@example.com", ip="2001:db8:1:2:ffff::1") is None
    assert request(db, "another@example.com", ip="2001:db8:1:3::1") is not None  # next /64
    with db.connect() as con:
        stored = set(con.execute(text("SELECT host(request_ip) FROM app.magic_link")).scalars())
    assert stored == {"2001:db8:1:2::", "2001:db8:1:3::"}  # the limit's key, not the address


def test_a_request_racing_an_account_deletion_leaves_no_link_behind(db: Engine) -> None:
    message = request(db)
    assert message is not None
    signed_in = verify(db, token_in(message))
    assert signed_in is not None
    first = db.connect()
    try:
        accounts.delete_user(first, signed_in.user_id)
        late = blocked_then(db, lambda: request(db, EMAIL.lower(), "198.51.100.9"), first.commit)
    finally:
        first.close()
    # The request waited for the deletion and then ran as a request for a brand-new email:
    # its link is the only row, created after the account and its links were gone.
    assert late is not None
    assert count(db, "users") == 0
    assert count(db, "magic_link") == 1


def test_the_fourth_request_for_an_email_in_an_hour_sends_nothing(db: Engine) -> None:
    for n in range(3):
        assert request(db, ip=f"203.0.113.{n}") is not None
    assert request(db, "RIDER@example.com", ip="203.0.113.99") is None  # same email, any case
    assert count(db, "magic_link") == 3  # the refused request stores nothing either
    age(db, "magic_link", timedelta(minutes=59))
    assert request(db) is None  # 59 minutes later the hour's limit still holds
    age(db, "magic_link", timedelta(minutes=-59))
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
    # The email limit still holds without an address...
    for _ in range(2):
        assert request(db, "rider0@example.com", ip=None) is not None
    assert request(db, "rider0@example.com", ip=None) is None
    # ...and requests without an address don't count against any known address.
    assert request(db, "fresh@example.com", ip=IP) is not None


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

    age(db, "session", timedelta(minutes=59))
    idle = seen()
    with db.begin() as con:
        assert accounts.session_user(con, id_hash) is not None
    assert seen() == idle  # 59 minutes idle: still no write

    age(db, "session", timedelta(minutes=2))  # 61 minutes idle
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
