"""The sign-in endpoints against a real Postgres (API spec sections 4.2, 5 and 9): the whole
flow through HTTP, the cookie, answers that never say whether an email has an account, a
prefetch-style GET that must not log anyone in, and the session slide surviving the request."""

import re
import threading
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg.errors
import pytest
from fastapi.testclient import TestClient
from ghostbus_api import db as db_module
from ghostbus_api.mail import MailPermanentError, MailQuotaError, MailTemporaryError, Message
from ghostbus_api.main import create_app
from ghostbus_api.migrations import downgrade_to_base, upgrade_to_head
from ghostbus_api.repos import accounts
from ghostbus_api.schemas.auth import LinkRequest
from ghostbus_api.security import signin
from ghostbus_api.settings import Settings
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from pydantic import ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.integration

SITE = "https://www.labusreliability.example"
JSON = {"Origin": SITE, "Content-Type": "application/json"}
EMAIL = "Rider@Example.com"
ADDRESS = "203.0.113.7"


class Outbox:
    def __init__(self) -> None:
        self.sent: list[Message] = []
        self.broken = False
        self.failure: Exception | None = None
        self.database: Engine | None = None
        self.links_committed_at_send: list[int] = []

    def send(self, message: Message) -> str:
        if self.database is not None:
            # A separate connection sees only committed rows: the link must already be there.
            self.links_committed_at_send.append(count(self.database, "magic_link"))
        if self.failure is not None:
            raise self.failure
        if self.broken:
            # A provider's error may quote the recipient; the API must not log it.
            raise ConnectionError(f"provider down while sending to {message.to}")
        self.sent.append(message)
        return f"fake-{len(self.sent)}"

    def token(self) -> str:
        return self.sent[-1].text.split("#token=")[1].split()[0]


@pytest.fixture
def db(empty_db: Engine, database_url: str) -> Iterator[Engine]:
    upgrade_to_head(database_url)
    yield empty_db
    downgrade_to_base(database_url)


@pytest.fixture
def outbox() -> Outbox:
    return Outbox()


def make_client(
    database_url: str, outbox: Outbox | None, host: str = "testserver", **overrides: Any
) -> TestClient:
    app = create_app(
        settings=Settings(database_url=database_url, site_url=SITE, **overrides), mailer=outbox
    )
    # https, or the client would never send back a Secure cookie; a real client address, as
    # uvicorn's proxy-header handling provides behind Caddy.
    return TestClient(
        app, base_url=f"https://{host}", raise_server_exceptions=False, client=(ADDRESS, 50000)
    )


@pytest.fixture
def client(db: Engine, database_url: str, outbox: Outbox) -> Iterator[TestClient]:
    with make_client(database_url, outbox) as c:
        yield c


def ask(client: TestClient, email: str = EMAIL) -> Any:
    return client.post("/v1/auth/magic-link", headers=JSON, json={"email": email})


def sign_in(client: TestClient, outbox: Outbox, email: str = EMAIL) -> None:
    assert ask(client, email).status_code == 202
    response = client.post("/v1/auth/verify", headers=JSON, json={"token": outbox.token()})
    assert response.status_code == 204


def count(db: Engine, table: str) -> int:
    with db.connect() as con:
        return int(con.execute(text(f"SELECT count(*) FROM app.{table}")).scalar_one())


def test_the_whole_flow_request_verify_me_logout(
    client: TestClient, outbox: Outbox, db: Engine
) -> None:
    asked = ask(client)
    assert asked.status_code == 202
    assert asked.headers["cache-control"] == "no-store"
    assert count(db, "users") == 0  # asking creates no account
    [message] = outbox.sent
    assert message.to == EMAIL
    assert f"{SITE}/auth/verify#token=" in message.text
    token = outbox.token()
    assert token not in asked.text

    verified = client.post("/v1/auth/verify", headers=JSON, json={"token": token})
    assert verified.status_code == 204
    assert verified.headers["cache-control"] == "no-store"
    cookie = verified.headers["set-cookie"]
    secret = re.match(r"__Host-session=([A-Za-z0-9_-]{43});", cookie)
    assert secret, cookie
    attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert {"httponly", "secure", "samesite=lax", "path=/"} <= attributes
    assert not any(a.startswith("domain=") for a in attributes)  # host-only unless configured
    assert secret.group(1) != token

    me = client.get("/v1/me")
    assert me.status_code == 200
    assert me.json() == {"email": EMAIL}
    assert me.headers["cache-control"] == "no-store"

    out = client.post("/v1/auth/logout", headers=JSON)
    assert out.status_code == 204
    assert count(db, "session") == 0  # the row is gone, not just the cookie
    assert client.get("/v1/me").status_code == 401
    # The old cookie, replayed by something that kept a copy, opens nothing.
    client.cookies.set("__Host-session", secret.group(1))
    assert client.get("/v1/me").status_code == 401


def test_the_cookie_carries_the_parent_domain_when_one_is_configured(
    db: Engine, database_url: str, outbox: Outbox
) -> None:
    # The client keeps a Domain cookie only when it's talking to a host under that domain.
    parent = {"host": "api.labusreliability.example", "cookie_domain": "labusreliability.example"}
    with make_client(database_url, outbox, **parent) as c:
        ask(c)
        verified = c.post("/v1/auth/verify", headers=JSON, json={"token": outbox.token()})
        assert "domain=labusreliability.example" in verified.headers["set-cookie"].lower()
        # `__Host-` forbids a Domain attribute, so a shared cookie has the plain name.
        assert verified.headers["set-cookie"].startswith("session=")
        assert c.get("/v1/me").status_code == 200
        out = c.post("/v1/auth/logout", headers=JSON)
        # A cookie is only cleared by a Set-Cookie with the same domain and path.
        assert "domain=labusreliability.example" in out.headers["set-cookie"].lower()


def test_the_answer_is_the_same_with_or_without_an_account_and_over_the_limit(
    client: TestClient, outbox: Outbox, db: Engine
) -> None:
    sign_in(client, outbox)  # EMAIL now has an account; this was its first link this hour
    known = ask(client)
    unknown = ask(client, "stranger@example.com")
    assert ask(client).status_code == 202  # the third for EMAIL
    sent_before = len(outbox.sent)
    refused = ask(client)  # the fourth: over the per-email limit
    assert len(outbox.sent) == sent_before  # nothing sent
    assert count(db, "magic_link") == 4  # and nothing stored: 3 for EMAIL, 1 for the stranger
    for response in (unknown, refused):
        assert response.status_code == known.status_code == 202
        assert response.json() == known.json()
        assert response.headers.keys() == known.headers.keys()


def test_the_limit_counts_the_clients_address(client: TestClient, db: Engine) -> None:
    ask(client)
    with db.connect() as con:
        stored = con.execute(text("SELECT host(request_ip) FROM app.magic_link")).scalar_one()
    assert stored == ADDRESS


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_fetching_the_link_like_a_mail_scanner_logs_nobody_in(
    client: TestClient, outbox: Outbox, db: Engine, method: str
) -> None:
    ask(client)
    token = outbox.token()
    for path in ("/v1/auth/verify", f"/v1/auth/verify?token={token}"):
        fetched = client.request(method, path)
        assert fetched.status_code == 405
        assert "set-cookie" not in fetched.headers
    assert count(db, "session") == 0
    # The rider's own click still works afterwards: the scanner used nothing up.
    assert client.post("/v1/auth/verify", headers=JSON, json={"token": token}).status_code == 204


def test_a_link_works_once_and_every_refusal_reads_the_same(
    client: TestClient, outbox: Outbox, db: Engine
) -> None:
    ask(client)
    token = outbox.token()
    assert client.post("/v1/auth/verify", headers=JSON, json={"token": token}).status_code == 204
    client.cookies.clear()
    used = client.post("/v1/auth/verify", headers=JSON, json={"token": token})
    unknown = client.post("/v1/auth/verify", headers=JSON, json={"token": "A" * 43})
    malformed = client.post("/v1/auth/verify", headers=JSON, json={"token": "nope"})
    ask(client)
    with db.begin() as con:
        con.execute(
            text(
                "UPDATE app.magic_link"
                " SET created_at = created_at - :by, expires_at = expires_at - :by"
            ),
            {"by": timedelta(minutes=16)},
        )
    expired = client.post("/v1/auth/verify", headers=JSON, json={"token": outbox.token()})
    for response in (used, unknown, malformed, expired):
        assert response.status_code == 400
        assert "set-cookie" not in response.headers
        body = response.json()
        body.pop("request_id")
        assert body == {k: v for k, v in used.json().items() if k != "request_id"}
    assert count(db, "session") == 1


def test_an_active_session_slides_and_the_slide_is_committed(
    client: TestClient, outbox: Outbox, db: Engine
) -> None:
    """`session_user` writes at most once an hour. If the request's transaction never committed,
    this write would be rolled back and the session would end 30 days after sign-in."""
    sign_in(client, outbox)
    with db.begin() as con:
        con.execute(
            text(
                "UPDATE app.session SET created_at = created_at - :by,"
                " last_seen_at = last_seen_at - :by, expires_at = expires_at - :by"
            ),
            {"by": timedelta(days=29)},
        )
    assert client.get("/v1/me").status_code == 200
    with db.connect() as con:  # another connection: only committed data is visible here
        days_left = con.execute(
            text("SELECT extract(epoch FROM expires_at - now()) / 86400 FROM app.session")
        ).scalar_one()
    assert 29.9 < float(days_left) <= 30


def test_an_expired_session_is_a_401(client: TestClient, outbox: Outbox, db: Engine) -> None:
    sign_in(client, outbox)
    with db.begin() as con:
        con.execute(
            text(
                "UPDATE app.session SET created_at = created_at - :by,"
                " last_seen_at = last_seen_at - :by, expires_at = expires_at - :by"
            ),
            {"by": timedelta(days=30, seconds=1)},
        )
    assert client.get("/v1/me").status_code == 401


def test_deleting_the_account_removes_everything_and_ends_every_session(
    db: Engine, database_url: str, outbox: Outbox
) -> None:
    with make_client(database_url, outbox) as phone, make_client(database_url, outbox) as laptop:
        sign_in(phone, outbox)
        sign_in(laptop, outbox)
        ask(laptop, "someone-else@example.com")
        assert count(db, "session") == 2

        gone = phone.delete("/v1/me", headers=JSON)
        assert gone.status_code == 204
        assert gone.headers["set-cookie"].startswith('__Host-session="";')
        assert count(db, "users") == 0
        assert count(db, "session") == 0
        assert count(db, "magic_link") == 1  # only the other person's link is left
        assert laptop.get("/v1/me").status_code == 401  # the other device is signed out too
        assert phone.delete("/v1/me", headers=JSON).status_code == 401  # twice: nothing to do


def test_deleting_needs_the_origin_check_even_with_a_session(
    client: TestClient, outbox: Outbox, db: Engine
) -> None:
    sign_in(client, outbox)
    forged = client.delete("/v1/me", headers={"Origin": "https://evil.example"})
    assert forged.status_code == 403
    assert count(db, "users") == 1


def test_a_request_stuck_behind_the_lock_is_refused_quietly(
    db: Engine, database_url: str, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Requests for one email queue on an advisory lock. One that waits past the statement
    timeout is answered like any other and sends nothing: a flood for one email can't turn
    into a row of 503s that says "this address is being hammered"."""
    monkeypatch.setattr(db_module, "STATEMENT_TIMEOUT_MS", 300)
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with db.begin() as con:
            con.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(lower(:e), 1))"), {"e": EMAIL}
            )
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(5)
        with make_client(database_url, outbox) as c:
            stuck = ask(c)
            other = ask(c, "stranger@example.com")  # a different email isn't held up
    finally:
        release.set()
        holder.join()
    assert stuck.status_code == other.status_code == 202
    assert stuck.json() == other.json()
    assert [m.to for m in outbox.sent] == ["stranger@example.com"]
    assert count(db, "magic_link") == 1


def test_the_email_is_sent_only_after_the_link_is_committed(
    client: TestClient, outbox: Outbox, db: Engine
) -> None:
    """Hard rule 4: never send from inside the transaction. Sent from inside it, the link's
    row would not yet be visible to any other connection."""
    outbox.database = db
    assert ask(client).status_code == 202
    assert outbox.links_committed_at_send == [1]


def test_an_email_that_could_not_be_sent_is_a_503_and_uses_up_no_limit(
    client: TestClient, outbox: Outbox, db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    outbox.broken = True
    for _ in range(5):  # more failures than the hourly limit of 3
        response = ask(client)
        assert response.status_code == 503
        assert response.json()["title"] == "The sign-in email could not be sent"
        assert EMAIL not in response.text
    assert count(db, "magic_link") == 0  # each unsent link was withdrawn
    assert "ConnectionError" in caplog.text
    assert EMAIL not in caplog.text  # the provider's message named the rider; the log doesn't
    outbox.broken = False
    assert ask(client).status_code == 202  # not a quiet refusal: this one is really sent
    assert len(outbox.sent) == 1
    assert outbox.token() not in caplog.text


def test_a_provider_refusal_is_logged_with_its_status_and_code(
    client: TestClient, outbox: Outbox, db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    outbox.failure = MailTemporaryError(503, "service_unavailable")
    assert ask(client).status_code == 503
    (record,) = [r for r in caplog.records if "sign-in email not sent" in r.getMessage()]
    assert record.levelname == "WARNING"
    assert "status 503, service_unavailable" in record.getMessage()
    assert count(db, "magic_link") == 0


def test_a_used_up_quota_is_logged_as_an_error(
    client: TestClient, outbox: Outbox, db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    # Every sign-in fails until the quota resets, so this one must reach the owner (ADR-032).
    outbox.failure = MailQuotaError(429, "daily_quota_exceeded")
    response = ask(client)
    assert response.status_code == 503
    assert response.json()["title"] == "The sign-in email could not be sent"
    (record,) = [r for r in caplog.records if "sign-in email not sent" in r.getMessage()]
    assert record.levelname == "ERROR"
    assert "daily_quota_exceeded" in record.getMessage()
    assert EMAIL not in caplog.text
    assert count(db, "magic_link") == 0


@pytest.mark.parametrize(("status", "code"), [(401, "missing_api_key"), (403, "invalid_api_key")])
def test_a_rejected_key_is_logged_as_an_error(
    client: TestClient, outbox: Outbox, db: Engine, caplog: pytest.LogCaptureFixture,
    status: int, code: str,
) -> None:  # fmt: skip
    # Like a used-up quota, it fails every rider's sign-in until someone fixes it.
    outbox.failure = MailPermanentError(status, code)
    assert ask(client).status_code == 503
    (record,) = [r for r in caplog.records if "sign-in email not sent" in r.getMessage()]
    assert record.levelname == "ERROR"
    assert code in record.getMessage()


def test_one_refused_address_is_only_a_warning(
    client: TestClient, outbox: Outbox, db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    outbox.failure = MailPermanentError(422, "validation_error")
    assert ask(client).status_code == 503
    (record,) = [r for r in caplog.records if "sign-in email not sent" in r.getMessage()]
    assert record.levelname == "WARNING"


def deadlock_once(real: Any) -> Any:
    calls: list[int] = []

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("UPDATE …", {}, psycopg.errors.DeadlockDetected())
        return real(*args, **kwargs)

    return flaky


def test_verifying_survives_being_the_deadlock_victim_once(
    client: TestClient, outbox: Outbox, db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(client)
    monkeypatch.setattr(signin, "verify", deadlock_once(signin.verify))
    response = client.post("/v1/auth/verify", headers=JSON, json={"token": outbox.token()})
    assert response.status_code == 204
    assert count(db, "session") == 1


def test_deleting_survives_being_the_deadlock_victim_once(
    client: TestClient, outbox: Outbox, db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, outbox)
    monkeypatch.setattr(accounts, "delete_user", deadlock_once(accounts.delete_user))
    assert client.delete("/v1/me", headers=JSON).status_code == 204
    assert count(db, "users") == 0


def test_a_second_deadlock_in_a_row_is_a_503(
    client: TestClient, outbox: Outbox, db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask(client)

    def always(*args: Any, **kwargs: Any) -> Any:
        raise OperationalError("UPDATE …", {}, psycopg.errors.DeadlockDetected())

    monkeypatch.setattr(signin, "verify", always)
    response = client.post("/v1/auth/verify", headers=JSON, json={"token": outbox.token()})
    assert response.status_code == 503
    assert count(db, "session") == 0


def test_the_database_being_down_is_a_503_for_sign_in_too(outbox: Outbox) -> None:
    dead = "postgresql+psycopg://nobody:x@127.0.0.1:1/nothing"
    with make_client(dead, outbox) as c:
        assert ask(c).status_code == 503
        c.cookies.set("__Host-session", "A" * 43)
        assert c.get("/v1/me").status_code == 503
    assert outbox.sent == []


@hypothesis_settings(
    max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    st.one_of(
        st.emails(),
        st.text(max_size=40),
        st.builds(
            "{}@{}.{}".format,
            st.text(min_size=1, max_size=8),
            st.text(min_size=1, max_size=8),
            st.text(min_size=1, max_size=4),
        ),
    )
)
def test_every_email_the_api_accepts_the_table_accepts(db: Engine, candidate: str) -> None:
    """The validator must be at least as strict as the table's check: an email that passed
    validation and then broke the INSERT would be a 500, and one that says "this input is
    special"."""
    try:
        email = LinkRequest(email=candidate).email
    except ValidationError:
        return
    with db.begin() as con:
        con.execute(
            text(
                "INSERT INTO app.magic_link (token_hash, email, created_at, expires_at) "
                "VALUES (sha256(convert_to(:e, 'UTF8')), :e, now(), now() + interval '1 minute') "
                "ON CONFLICT DO NOTHING"
            ),
            {"e": email},
        )
