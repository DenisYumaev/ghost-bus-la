"""What the sign-in endpoints decide before any query runs (API spec sections 4.2, 5.2, 5.3):
the origin check, the 401s, email validation, the mailer rules and the deadlock retry. Offline:
the engine is lazy, so a placeholder URL is never connected to. `test_auth_endpoints.py` runs
the whole flow on a real Postgres."""

from pathlib import Path
from typing import Any

import psycopg.errors
import pytest
from fastapi.testclient import TestClient
from ghostbus_api import main, settings
from ghostbus_api.deps import once_more_on_deadlock
from ghostbus_api.mail import FileMailer, Message
from ghostbus_api.schemas.auth import LinkRequest
from ghostbus_api.settings import Settings
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

URL = "postgresql+psycopg://nobody@localhost/never-connected"
SITE = "https://www.labusreliability.example"
JSON = {"Origin": SITE, "Content-Type": "application/json"}
STATE_CHANGING = [
    ("POST", "/v1/auth/magic-link"),
    ("POST", "/v1/auth/verify"),
    ("POST", "/v1/auth/logout"),
    ("DELETE", "/v1/me"),
]


class Outbox:
    def __init__(self) -> None:
        self.sent: list[Message] = []

    def send(self, message: Message) -> str:
        self.sent.append(message)
        return f"fake-{len(self.sent)}"


def client(mailer: Any = None, **overrides: Any) -> TestClient:
    app = main.create_app(
        settings=Settings(database_url=URL, site_url=SITE, **overrides), mailer=mailer
    )
    return TestClient(app, base_url="https://testserver", raise_server_exceptions=False)


@pytest.mark.parametrize(("method", "path"), STATE_CHANGING)
@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Type": "application/json"},  # no Origin: not a browser on our site
        {"Origin": "https://evil.example", "Content-Type": "application/json"},
        {"Origin": SITE + ".evil.example", "Content-Type": "application/json"},
        {"Origin": "null", "Content-Type": "application/json"},
        {"Origin": SITE, "Content-Type": "text/plain"},  # what a cross-site form can send
        {"Origin": SITE, "Content-Type": "application/x-www-form-urlencoded"},
        {"Origin": SITE},
    ],
)
def test_a_state_changing_request_needs_our_origin_and_json(
    method: str, path: str, headers: dict[str, str]
) -> None:
    response = client(Outbox()).request(method, path, headers=headers, content=b"{}")
    assert response.status_code == 403
    assert response.headers["content-type"] == "application/problem+json"


def test_a_json_content_type_may_carry_a_charset() -> None:
    headers = {"Origin": SITE, "Content-Type": "application/json; charset=utf-8"}
    response = client(Outbox()).post("/v1/auth/verify", headers=headers, content=b'{"token":""}')
    assert response.status_code == 400  # past the origin check; the token is what's wrong


def test_extra_origins_are_allowed_only_when_listed() -> None:
    preview = "https://preview.labusreliability.example"
    headers = {"Origin": preview, "Content-Type": "application/json"}
    body = b'{"token":""}'
    unlisted = client(Outbox()).post("/v1/auth/verify", headers=headers, content=body)
    assert unlisted.status_code == 403
    listed = client(Outbox(), allowed_origins=(SITE, preview))
    assert listed.post("/v1/auth/verify", headers=headers, content=body).status_code == 400


@pytest.mark.parametrize("cookie", [None, "", "not-a-session", "A" * 42 + "B", "x" * 5000])
@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_without_a_well_formed_session_cookie_me_is_a_401(method: str, cookie: str | None) -> None:
    c = client(Outbox())
    if cookie is not None:
        c.cookies.set("__Host-session", cookie)
    response = c.request(method, "/v1/me", headers=JSON)
    assert response.status_code == 401
    assert response.json()["title"] == "Not signed in"


@pytest.mark.parametrize("token", ["", "nope", "A" * 42 + "B"])
def test_a_malformed_token_is_refused_like_any_bad_link(token: str) -> None:
    response = client(Outbox()).post("/v1/auth/verify", headers=JSON, json={"token": token})
    assert response.status_code == 400
    assert response.json()["title"] == "Sign-in link not valid"
    assert "set-cookie" not in response.headers


def test_logging_out_without_a_session_still_clears_the_cookie() -> None:
    response = client(Outbox()).post("/v1/auth/logout", headers=JSON)
    assert response.status_code == 204
    assert response.headers["set-cookie"].startswith('__Host-session="";')
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "email",
    [
        "", "rider", "rider@", "@nowhere.org", "rider@example", "a@b@c.com", "ri der@example.com",
        "rider@exam ple.com", "rider@example.com\x00", "rider@exa​mple.com", "a\tb@example.com",
        "r" * 250 + "@example.com", "r" * 5000 + "@example.com", 7, None,
        # Address syntax: none of these may become a second spelling of victim@nowhere.org.
        "a<victim@nowhere.org>", "victim@nowhere.org,b@nowhere.org", '"a b"@nowhere.org',
        "a(comment)@nowhere.org", "a;b@nowhere.org", "a\\b@nowhere.org", "a:b@nowhere.org",
    ],
)  # fmt: skip
def test_an_email_that_cannot_be_one_is_a_422_that_does_not_echo_it(email: object) -> None:
    outbox = Outbox()
    response = client(outbox).post("/v1/auth/magic-link", headers=JSON, json={"email": email})
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "email"
    if isinstance(email, str) and len(email) > 3:
        assert email not in response.text
    assert outbox.sent == []


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("rider@example.com", "rider@example.com"),
        ("  Rider@Example.com\n", "Rider@Example.com"),  # pasted with spaces; case is kept
        ("jürgen@exämple.de", "jürgen@exämple.de"),
        ("a+tag@sub.example.co.uk", "a+tag@sub.example.co.uk"),
    ],
)
def test_a_plausible_email_is_trimmed_and_accepted(typed: str, kept: str) -> None:
    assert LinkRequest(email=typed).email == kept


def test_an_invalid_email_error_carries_no_input() -> None:
    with pytest.raises(ValidationError) as caught:
        LinkRequest(email="someone at example.com")
    assert "someone" not in str(caught.value.errors(include_input=False))


def test_without_a_mailer_sign_in_says_so_and_the_rest_of_the_api_still_starts() -> None:
    c = client(mailer=None)
    response = c.post("/v1/auth/magic-link", headers=JSON, json={"email": "rider@example.com"})
    assert response.status_code == 503
    assert response.json()["title"] == "Sign-in is not available yet"
    assert c.get("/healthz").status_code == 200


def test_the_file_mailer_is_refused_on_a_public_site(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="FileMailer"):
        main.build_mailer(Settings(database_url=URL, site_url=SITE, mail_dir=str(tmp_path)))
    assert not (tmp_path / "messages.jsonl").exists()


def test_the_file_mailer_serves_local_development(tmp_path: Path) -> None:
    local = Settings(database_url=URL, site_url="http://localhost:3000", mail_dir=str(tmp_path))
    assert isinstance(main.build_mailer(local), FileMailer)
    assert main.build_mailer(Settings(database_url=URL)) is None


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHOSTBUS_DATABASE_URL", URL)
    monkeypatch.setenv("GHOSTBUS_SITE_URL", SITE + "/")
    for name in ("GHOSTBUS_ALLOWED_ORIGINS", "GHOSTBUS_COOKIE_DOMAIN", "GHOSTBUS_MAIL_DIR"):
        monkeypatch.delenv(name, raising=False)
    plain = settings.from_env()
    assert plain.site_url == SITE  # no trailing slash: links and the origin check build on it
    assert plain.origins == (SITE,)  # the site itself, unless more are listed
    assert plain.cookie_domain is None
    assert plain.mail_dir is None

    monkeypatch.setenv("GHOSTBUS_ALLOWED_ORIGINS", f"{SITE}, https://preview.example/ ,")
    monkeypatch.setenv("GHOSTBUS_COOKIE_DOMAIN", "labusreliability.example")
    monkeypatch.setenv("GHOSTBUS_MAIL_DIR", "/var/lib/outbox")
    full = settings.from_env()
    assert full.origins == (SITE, "https://preview.example")
    assert full.cookie_domain == "labusreliability.example"
    assert full.mail_dir == "/var/lib/outbox"


@pytest.mark.parametrize("origins", [("*",), ("https://a.example", "*"), ("null",), ("a.example",)])
def test_a_wildcard_or_schemeless_origin_is_refused_at_startup(origins: tuple[str, ...]) -> None:
    with pytest.raises(RuntimeError, match="origin"):
        main.create_app(settings=Settings(database_url=URL, allowed_origins=origins))


def test_browsers_on_our_site_may_send_credentials_and_others_get_no_cors_headers() -> None:
    c = client(Outbox())
    ask = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    ours = c.options("/v1/auth/verify", headers={"Origin": SITE, **ask})
    assert ours.status_code == 200
    assert ours.headers["access-control-allow-origin"] == SITE  # the origin itself, never "*"
    assert ours.headers["access-control-allow-credentials"] == "true"
    theirs = c.options("/v1/auth/verify", headers={"Origin": "https://evil.example", **ask})
    assert "access-control-allow-origin" not in theirs.headers
    read = c.get("/healthz", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in read.headers


def test_a_session_cookie_planted_by_a_sibling_subdomain_is_not_read() -> None:
    """Host-only cookies are named `__Host-session`, which a browser refuses to accept with a
    Domain attribute. A plain `session` cookie (what another subdomain could set for the
    parent domain) is ignored; with a configured parent domain the plain name is the one."""
    host_only = client(Outbox())
    host_only.cookies.set("session", "A" * 43)
    assert (
        host_only.post("/v1/auth/logout", headers=JSON)
        .headers["set-cookie"]
        .startswith('__Host-session="";')
    )
    shared = client(Outbox(), cookie_domain="labusreliability.example")
    cleared = shared.post("/v1/auth/logout", headers=JSON).headers["set-cookie"]
    assert cleared.startswith('session="";')
    assert "Domain=labusreliability.example" in cleared


def test_a_database_error_is_logged_by_class_not_by_message(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL's error text quotes row values ("Key (email)=(rider@…)"), so it stays out of
    the log."""
    from ghostbus_api.routers import auth
    from sqlalchemy.exc import IntegrityError

    def boom(*args: object, **kwargs: object) -> None:
        raise IntegrityError("INSERT …", {}, Exception("Key (email)=(rider@nowhere.org) exists"))

    monkeypatch.setattr(auth, "session_hash", boom)
    response = client(Outbox()).post("/v1/auth/logout", headers=JSON)
    assert response.status_code == 500
    assert "IntegrityError" in caplog.text
    assert "rider@nowhere.org" not in caplog.text
    assert "rider@nowhere.org" not in response.text


def deadlock() -> OperationalError:
    return OperationalError("UPDATE …", {}, psycopg.errors.DeadlockDetected())


def test_a_deadlock_victim_is_run_once_more() -> None:
    calls: list[int] = []

    def work() -> str:
        calls.append(1)
        if len(calls) == 1:
            raise deadlock()
        return "done"

    assert once_more_on_deadlock(work) == "done"
    assert len(calls) == 2


def test_a_second_deadlock_is_not_retried_again() -> None:
    calls: list[int] = []

    def work() -> str:
        calls.append(1)
        raise deadlock()

    with pytest.raises(OperationalError):
        once_more_on_deadlock(work)
    assert len(calls) == 2


def test_other_database_errors_are_not_retried() -> None:
    calls: list[int] = []

    def work() -> str:
        calls.append(1)
        raise OperationalError("SELECT 1", {}, psycopg.errors.QueryCanceled())

    with pytest.raises(OperationalError):
        once_more_on_deadlock(work)
    assert len(calls) == 1
